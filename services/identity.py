"""Verified request identity, from whichever source the site actually runs.

``PRIVATE_COLLECTIONS`` enforces per-person ownership, and it is only as
trustworthy as the identity it enforces against. Clio itself has no accounts:
a default install is an open appliance for whoever can reach it (fine on
your own machine; add ``AUTH_PASSWORD`` when others can). An organisation
that already runs its own sign-in can plug it in here.

This module is the seam. One verifier per deployment, chosen by
``IDENTITY_PROVIDER``:

  oidc               Authorization: Bearer <JWT> from the site's own IdP
                     (Keycloak, Entra ID, Okta, PingFederate). Signature,
                     issuer, audience and expiry are verified against the
                     issuer's JWKS; an optional claim requirement narrows
                     admission further (e.g. groups=clio-users).
  trusted_header     An authenticating reverse proxy (mTLS terminator, SSO
                     proxy, SPNEGO/Kerberos front end) has already
                     authenticated the caller and passes the result in a
                     header.

The trusted-header mode is the one that can be forged, so it refuses to
start without a guard that actually holds. Two do:

  * the app is bound to loopback, so nothing but a process on the host —
    i.e. the proxy — can open a connection to it at all; or
  * the proxy signs the identity and the current time with a shared secret
    (HMAC-SHA256), which holds no matter what the network path looks like.

``TRUSTED_HEADER_PROXIES`` is available on top of those, but never as the
only guard, and the distinction matters: uvicorn's proxy-header handling
rewrites the peer address from ``X-Forwarded-For`` for connections from
``FORWARDED_ALLOW_IPS`` (127.0.0.1 by default), so the address this code
sees is not always the real socket peer. A check that an attacker can
influence is defence in depth, not a boundary. This is the same reason the
rest of the app refuses half-boundaries rather than shipping them.

Every backend answers the same question: given this request's headers and
peer address, who is this? A string identity, or None. Callers never see
raw claims; ``middleware/user_context.py`` and the ownership choke points
consume the string.

The /mcp subtree is the one place a second *configuration* of the OIDC
backend applies: OAuth 2.1 for MCP clients (docs/IDENTITY.md). The app is
only the resource server there - the site's IdP is the authorization
server - and the bearer JWT it receives is verified by the same
``OIDCIdentity`` code path, with the MCP resource URL accepted as an
audience and an optional required scope. ``get_identity_verifier(path)``
picks that verifier for /mcp so the middleware still asks one question in
one place.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import threading
import time
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Protocol, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_JWKS_TTL_SECONDS = 3600
# An unknown key id forces a refetch, and anyone can send a JWS-shaped bearer
# naming one, so forced refetches are rate limited per key set: at most one
# per this many seconds. A real rotation is picked up by the first token
# after the cooldown; a failed fetch is not retried sooner either.
_JWKS_REFRESH_COOLDOWN_SECONDS = 60.0

# Providers that establish identity. "" means none: an open appliance.
IDENTITY_PROVIDERS = ("oidc", "trusted_header")


def is_mcp_path(path: str) -> bool:
    """The /mcp subtree: the only paths OAuth bearer tokens are challenged
    for and the only paths personal MCP tokens are accepted on."""
    return path == "/mcp" or path.startswith("/mcp/")


class InsufficientScope(Exception):
    """A token that IS valid for this app but lacks the scope /mcp requires.

    Raised instead of returning None so the middleware can answer the 403
    ``insufficient_scope`` challenge the MCP authorization spec defines,
    which is what lets a client step up to the right scope rather than
    loop on a 401 it cannot fix.
    """

    def __init__(self, scope: str):
        super().__init__(f"token lacks the required scope {scope!r}")
        self.scope = scope


class IdentityRefused(Exception):
    """A credential that verified, but cannot be turned into an identity.

    Raised rather than returning None so the middleware can answer 401 with
    the reason: the person holds a token their own IdP issued, and "Not
    authenticated" alone would not tell them or their administrator what to
    fix. ``reason`` is safe to show the caller.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class IdentityVerifier(Protocol):
    """Resolves a request to a verified identity string, or None."""

    via: str

    def has_candidate(self, headers: Mapping[str, str]) -> bool:
        """Cheap, I/O-free: could this request carry an identity at all?

        The auth middleware runs ``verify_request`` in a worker thread, since
        verifying can refresh a key set over the network. That threadpool is
        shared with chat and indexing, so a request carrying no credential
        must not spend a slot to learn it carries no credential.
        """
        ...

    def verify_request(
        self, headers: Mapping[str, str], client_ip: Optional[str]
    ) -> Optional[str]:
        """The verified identity, or None. May raise InsufficientScope."""
        ...


# ── Shared JWKS cache ───────────────────────────────────────────────────────
# Both JWT backends need the same thing: fetch a key set, cache it, and
# refresh on an unknown key id so the IdP can rotate keys without a
# restart. Kept here rather than duplicated per backend.


class JWKSCache:
    def __init__(self, url: str):
        self.url = url
        self._keys: Dict[str, Any] = {}
        self._fetched_at = 0.0
        # Monotonic times of the last forced refetch and the last failed
        # fetch. Each holds further fetches off for the cooldown, so neither
        # a stream of forged key ids nor an unreachable IdP turns every
        # request into an outbound fetch under this lock.
        self._forced_at: Optional[float] = None
        self._failed_at: Optional[float] = None
        self._lock = threading.Lock()

    @staticmethod
    def _within_cooldown(since: Optional[float], now: float) -> bool:
        return since is not None and now - since < _JWKS_REFRESH_COOLDOWN_SECONDS

    def _load(self, force: bool = False) -> None:
        with self._lock:
            now = time.monotonic()
            if not force and self._keys and time.time() - self._fetched_at < _JWKS_TTL_SECONDS:
                return
            if self._within_cooldown(self._failed_at, now):
                return
            if force:
                # Checked inside the lock: requests that queued behind a
                # refetch find it already done and do not repeat it.
                if self._within_cooldown(self._forced_at, now):
                    logger.debug("JWKS refetch for %s skipped: cooling down", self.url)
                    return
                self._forced_at = now
            try:
                self._fetch()
            except Exception:
                self._failed_at = now
                raise
            self._failed_at = None

    def _fetch(self) -> None:
        """Fetch and parse the key set. Called with the lock held."""
        from jwt.algorithms import RSAAlgorithm, ECAlgorithm

        with urllib.request.urlopen(self.url, timeout=10) as resp:
            jwks = json.load(resp)
        keys: Dict[str, Any] = {}
        for key in jwks.get("keys", []):
            kid = key.get("kid")
            if not kid:
                continue
            kty = key.get("kty")
            try:
                if kty == "RSA":
                    keys[kid] = RSAAlgorithm.from_jwk(json.dumps(key))
                elif kty == "EC":
                    keys[kid] = ECAlgorithm.from_jwk(json.dumps(key))
            except Exception as e:
                logger.warning(f"JWKS key {kid} could not be parsed: {e}")
        if not keys:
            # Counts as a failed fetch, so it is not retried on every request.
            raise ValueError("the key set holds no usable signing keys")
        self._keys = keys
        self._fetched_at = time.time()
        logger.info(f"JWKS refreshed: {len(keys)} keys from {self.url}")

    def get(self, kid: str) -> Optional[Any]:
        """Return the signing key for ``kid``, refreshing if it is unknown
        and no forced refresh ran within the cooldown."""
        try:
            self._load()
        except Exception as e:
            logger.warning(f"JWKS fetch failed for {self.url}: {e}")
            if not self._keys:
                return None
        if kid not in self._keys:
            try:
                self._load(force=True)
            except Exception as e:
                logger.warning(f"JWKS refresh failed for {self.url}: {e}")
                return None
        return self._keys.get(kid)


# ── Generic OIDC / OAuth 2 bearer ───────────────────────────────────────────


class OIDCIdentity:
    """Validate a bearer JWT minted by the site's own identity provider.

    The token arrives as ``Authorization: Bearer <jwt>`` — the same header
    the shared password and personal MCP tokens use, so this backend only
    considers values that look like a JWS (three dot-separated segments).
    A password or an ``asy_mcp_`` token is left for main.py's other
    branches, which is what lets all three coexist on one deployment.
    """

    via = "oidc"

    def __init__(
        self,
        issuer: str,
        audiences: list[str],
        jwks_url: str = "",
        identity_claim: str = "email",
        required_claims: str = "",
        required_scope: str = "",
        fallback_claims: str = "",
        require_email_verified: bool = False,
        groups_claim: str = "",
    ):
        # The claim listing the person's groups; "" reads none.
        self.groups_claim = (groups_claim or "").strip()
        self.issuer = issuer.strip().rstrip("/")
        self.audiences = [a.strip() for a in audiences if a.strip()]
        self.identity_claim = identity_claim.strip() or "email"
        # Claims tried, in order, when the identity claim is missing. Empty
        # by default: a token without the identity claim is refused.
        self.fallback_claims = [
            c.strip() for c in (fallback_claims or "").split(",")
            if c.strip() and c.strip() != self.identity_claim
        ]
        self.require_email_verified = bool(require_email_verified)
        self.required = _parse_required_claims(required_claims)
        # An OAuth scope the token must carry (the /mcp verifier). Checked
        # after signature, issuer, audience and expiry: a token that fails
        # any of those is simply invalid, whereas a valid token without the
        # scope is the one case that deserves a different answer.
        self.required_scope = required_scope.strip()
        self._explicit_jwks_url = jwks_url.strip()
        self._jwks: Optional[JWKSCache] = None
        self._discovery_lock = threading.Lock()

    def _jwks_cache(self) -> Optional[JWKSCache]:
        if self._jwks is not None:
            return self._jwks
        with self._discovery_lock:
            if self._jwks is not None:
                return self._jwks
            url = self._explicit_jwks_url
            if not url:
                # Standard OIDC discovery. An air-gapped install that cannot
                # reach the discovery document can set OIDC_JWKS_URL directly.
                discovery = f"{self.issuer}/.well-known/openid-configuration"
                try:
                    with urllib.request.urlopen(discovery, timeout=10) as resp:
                        url = json.load(resp).get("jwks_uri", "")
                except Exception as e:
                    logger.warning(f"OIDC discovery failed at {discovery}: {e}")
                    return None
            if not url:
                logger.warning(f"OIDC discovery at {self.issuer} advertised no jwks_uri")
                return None
            self._jwks = JWKSCache(url)
            return self._jwks

    @staticmethod
    def _bearer_jws(headers: Mapping[str, str]) -> str:
        """The bearer value, but only when it is shaped like a JWS.

        A password or an ``asy_mcp_`` token rides the same header and belongs
        to main.py's other branches; leaving those alone is what lets all
        three credential kinds coexist on one deployment.
        """
        scheme, _, value = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            return ""
        token = value.strip()
        return token if token.count(".") == 2 else ""

    def has_candidate(self, headers: Mapping[str, str]) -> bool:
        return bool(self._bearer_jws(headers))

    def verify_request(
        self, headers: Mapping[str, str], client_ip: Optional[str]
    ) -> Optional[str]:
        token = self._bearer_jws(headers)
        return self._verify_token(token) if token else None

    def verify_detailed(
        self, headers: Mapping[str, str], client_ip: Optional[str]
    ) -> Tuple[Optional[str], Tuple[str, ...]]:
        """The verified identity and the groups the same token lists."""
        token = self._bearer_jws(headers)
        admitted = self._admit(token) if token else None
        return admitted if admitted else (None, ())

    def _verify_token(self, token: str) -> Optional[str]:
        admitted = self._admit(token)
        return admitted[0] if admitted else None

    def _admit(self, token: str) -> Optional[Tuple[str, Tuple[str, ...]]]:
        claims = self.verified_claims(token)
        if claims is None:
            return None
        if not _claims_satisfy(claims, self.required):
            return None
        if self.required_scope and self.required_scope not in _token_scopes(claims):
            raise InsufficientScope(self.required_scope)
        return self.identity_from_claims(claims), self.groups_from_claims(claims)

    def groups_from_claims(self, claims: Mapping[str, Any]) -> Tuple[str, ...]:
        """The person's groups, from OIDC_GROUPS_CLAIM. None when the claim is
        absent: a token that does not say is a token with no groups."""
        if not self.groups_claim:
            return ()
        from services.groups import normalize

        value = claims.get(self.groups_claim)
        if value is None:
            names = claims.get("_claim_names")
            if isinstance(names, Mapping) and self.groups_claim in names:
                _note_groups_overage(self.issuer, self.groups_claim)
            return ()
        return normalize(value)

    def verified_claims(self, token: str) -> Optional[Dict[str, Any]]:
        """The token's claims if its signature, issuer, audience and expiry hold.

        Says nothing about who may do what: ``_verify_token`` adds the admission
        rules for people, and services/api_apps.py matches a registered app.
        """
        import jwt

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            return None
        kid = header.get("kid")
        alg = header.get("alg", "")
        if not kid or not alg.startswith(("RS", "ES", "PS")):
            # Symmetric or unsigned tokens are never accepted: the key would
            # have to be shared with every client that mints one.
            return None

        cache = self._jwks_cache()
        if cache is None:
            return None
        key = cache.get(kid)
        if key is None:
            return None

        claims = None
        for aud in self.audiences:
            try:
                claims = jwt.decode(
                    token,
                    key=key,
                    algorithms=[alg],
                    audience=aud,
                    issuer=self.issuer,
                    # A token with no expiry would be valid forever; PyJWT
                    # only checks `exp` when it is present, so require it.
                    options={"require": ["exp"]},
                )
                break
            except jwt.InvalidAudienceError:
                continue
            except jwt.PyJWTError:
                return None
        return claims

    def identity_from_claims(self, claims: Dict[str, Any]) -> str:
        """The identity string for a verified token, or IdentityRefused.

        The result is matched against owners and ADMIN_EMAILS, so it must
        never be one person's value in another person's namespace:

        * the email claim counts only when the IdP has not said it is
          unverified (``email_verified: false``), and, with
          OIDC_REQUIRE_EMAIL_VERIFIED, only when it says it is verified;
        * a missing identity claim is refused, not replaced by another
          claim. Fallbacks apply only when OIDC_IDENTITY_FALLBACK_CLAIMS
          names them, and a fallback value is prefixed with its claim name
          (``sub:4f1c…``), so it can never equal an email address or the
          identity claim of someone else.
        """
        value = _claim_text(claims.get(self.identity_claim))
        if value:
            if self.identity_claim == "email":
                self._check_email_verified(claims)
            return value
        for name in self.fallback_claims:
            fallback = _claim_text(claims.get(name))
            if fallback:
                return f"{name}:{fallback}"
        logger.warning(
            "OIDC token from %s refused: it has no %r claim. Have the IdP "
            "release it to this client, change OIDC_IDENTITY_CLAIM, or name "
            "OIDC_IDENTITY_FALLBACK_CLAIMS. Claims present: %s",
            self.issuer, self.identity_claim, ", ".join(sorted(claims)) or "none",
        )
        raise IdentityRefused(
            f"Your sign-in token has no '{self.identity_claim}' claim, which "
            "this deployment uses to identify people. Ask your administrator "
            "to release it to this application."
        )

    def _check_email_verified(self, claims: Mapping[str, Any]) -> None:
        verified = _claim_flag(claims.get("email_verified"))
        if verified is True:
            return
        if verified is None and not self.require_email_verified:
            # Entra ID and ADFS do not send email_verified at all; refusing
            # its absence by default would lock those sites out.
            return
        logger.warning(
            "OIDC token from %s refused: email_verified is %s.",
            self.issuer,
            "absent and OIDC_REQUIRE_EMAIL_VERIFIED is on" if verified is None else "not true",
        )
        raise IdentityRefused(
            "Your email address is not verified at your identity provider, "
            "so it cannot identify you here. Verify it there and sign in again."
        )


_groups_overage_noted = False


def _note_groups_overage(issuer: str, claim: str) -> None:
    """Log once that the IdP left the groups out of the token.

    Entra ID does this for a person in more than 200 groups: the token
    carries a pointer to Microsoft Graph in place of the list. Clio does not
    follow it, so such a person has no groups here until the IdP sends a
    shorter list.
    """
    global _groups_overage_noted
    if _groups_overage_noted:
        return
    _groups_overage_noted = True
    logger.warning(
        "A token from %s points elsewhere for its %r claim instead of listing "
        "the groups (too many to fit). That person has no groups here. Have "
        "the IdP send only the groups assigned to this application. See "
        "docs/IDENTITY.md.",
        issuer, claim,
    )


def _claim_text(value: Any) -> str:
    """A claim value usable as an identity: a non-empty string or number."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return ""
    return str(value).strip()


def _claim_flag(value: Any) -> Optional[bool]:
    """A boolean claim as the IdP meant it. None when absent; some IdPs send
    the string "true"; anything else unrecognised is not a yes."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() == "true":
        return True
    return False


def _parse_required_claims(spec: str) -> list[tuple[str, str]]:
    """Parse "groups=clio-users, dept=research" into pairs."""
    pairs: list[tuple[str, str]] = []
    for clause in (spec or "").split(","):
        clause = clause.strip()
        if not clause or "=" not in clause:
            continue
        name, _, wanted = clause.partition("=")
        name, wanted = name.strip(), wanted.strip()
        if name and wanted:
            pairs.append((name, wanted))
    return pairs


def _token_scopes(claims: Mapping[str, Any]) -> set[str]:
    """The scopes a token carries, whichever way the IdP spells them.

    RFC 8693 / Keycloak / Auth0 use a space-separated ``scope`` string;
    Entra ID and Okta use ``scp``, as a string or a list.
    """
    scopes: set[str] = set()
    for name in ("scope", "scp"):
        value = claims.get(name)
        if isinstance(value, str):
            scopes.update(value.split())
        elif isinstance(value, (list, tuple, set)):
            scopes.update(str(v) for v in value)
    return scopes


def _claims_satisfy(claims: Mapping[str, Any], required: list[tuple[str, str]]) -> bool:
    """Every required claim must be present, matching scalar or list member."""
    for name, wanted in required:
        actual = claims.get(name)
        if actual is None:
            return False
        if isinstance(actual, (list, tuple, set)):
            if wanted not in {str(v) for v in actual}:
                return False
        elif str(actual) != wanted:
            return False
    return True


# ── Trusted reverse-proxy header ────────────────────────────────────────────


class TrustedHeaderIdentity:
    """Accept an identity a front-end proxy already authenticated.

    This is the mode that covers mTLS (the terminator passes the certificate
    subject), Kerberos/SPNEGO, and any SSO proxy the site already operates.
    The header is trivially forgeable by anything that can reach the app
    directly, so a guard is mandatory — enforced at startup by
    ``validate_config``, not here, so a misconfiguration fails loudly rather
    than silently admitting everyone.

    The optional CIDR check is defence in depth only: see this module's
    docstring on why the peer address is not always the real socket peer.
    """

    via = "trusted-header"

    def __init__(
        self,
        header_name: str,
        trusted_proxies: str = "",
        shared_secret: str = "",
        signature_header: str = "",
        timestamp_header: str = "",
        max_skew_seconds: int = 300,
        allow_legacy_signature: bool = True,
        groups_header: str = "",
    ):
        # The header the proxy lists the person's groups in; "" reads none.
        self.groups_header = (groups_header or "").strip().lower()
        self.header_name = (header_name or "").strip().lower()
        self.networks = _parse_networks(trusted_proxies)
        self.shared_secret = (shared_secret or "").strip()
        self.signature_header = (signature_header or "").strip().lower()
        self.timestamp_header = (timestamp_header or "").strip().lower()
        self.max_skew_seconds = int(max_skew_seconds)
        self.allow_legacy_signature = bool(allow_legacy_signature)

    def has_candidate(self, headers: Mapping[str, str]) -> bool:
        return bool((headers.get(self.header_name) or "").strip())

    def verify_request(
        self, headers: Mapping[str, str], client_ip: Optional[str]
    ) -> Optional[str]:
        return self.verify_detailed(headers, client_ip)[0]

    def verify_detailed(
        self, headers: Mapping[str, str], client_ip: Optional[str]
    ) -> Tuple[Optional[str], Tuple[str, ...]]:
        """The identity the proxy vouched for, and the groups it listed."""
        identity = (headers.get(self.header_name) or "").strip()
        if not identity:
            return None, ()

        if self.networks and not _ip_in_networks(client_ip, self.networks):
            logger.warning(
                "Rejected %s header from %s: not a trusted proxy address.",
                self.header_name,
                client_ip or "unknown",
            )
            return None, ()

        listed = (headers.get(self.groups_header) or "").strip() if self.groups_header else ""
        if self.shared_secret:
            covered = self._signature_covers(identity, headers, listed)
            if covered is None:
                return None, ()
            if not covered:
                if listed:
                    _note_unsigned_groups(self.groups_header)
                listed = ""

        from services.groups import normalize

        return identity, normalize(listed)

    def _signature_holds(self, identity: str, headers: Mapping[str, str]) -> bool:
        """Whether the proxy's HMAC admits ``identity`` (groups aside)."""
        listed = (headers.get(self.groups_header) or "").strip() if self.groups_header else ""
        return self._signature_covers(identity, headers, listed) is not None

    def _signature_covers(
        self, identity: str, headers: Mapping[str, str], listed: str
    ) -> Optional[bool]:
        """Check the proxy's HMAC. None: refused. True: it covers the groups
        header as well. False: it covers the identity only.

        The proxy signs ``identity|timestamp``, or, when it also passes
        groups, ``identity|timestamp|groups`` with the groups header's value
        exactly as sent. The timestamp is what stops a captured header set
        from being replayed later: a value outside
        TRUSTED_HEADER_MAX_SKEW_SECONDS of this server's clock is refused.
        A signature over ``identity|timestamp`` alone still admits the person
        when a groups header is configured, but an unsigned list of groups is
        ignored: anything on the path could have written it.

        Without a timestamp header the signature is checked over the identity
        alone (the format before the timestamp existed) while
        TRUSTED_HEADER_ALLOW_LEGACY_SIGNATURE allows it; that format never
        carries groups.
        """
        presented = (headers.get(self.signature_header) or "").strip().lower()
        stamp = (headers.get(self.timestamp_header) or "").strip() if self.timestamp_header else ""
        if not presented:
            return self._refused("signature missing")
        if self.groups_header and "|" in identity:
            # With three signed parts, "x|T" as an identity could be read as
            # the identity "x" at time T. No real identity holds a "|".
            return self._refused("identity contains '|'")
        if stamp:
            if not (stamp.isascii() and stamp.isdigit() and len(stamp) <= 12):
                return self._refused("timestamp is not a Unix time in seconds")
            if abs(time.time() - int(stamp)) > self.max_skew_seconds:
                return self._refused("timestamp outside the allowed clock skew")
            if self.groups_header and self._matches(presented, f"{identity}|{stamp}|{listed}"):
                return True
            if self._matches(presented, f"{identity}|{stamp}"):
                return False
            return self._refused("signature invalid")
        if not self.allow_legacy_signature:
            return self._refused(f"no {self.timestamp_header or 'timestamp'} header")
        if "|" in identity:
            # Would let a timestamped signature for "x" at time T pass as
            # a legacy signature for the identity "x|T".
            return self._refused("identity contains '|'")
        if not self._matches(presented, identity):
            return self._refused("signature invalid")
        _note_legacy_signature(self.header_name, self.timestamp_header)
        return False

    def _matches(self, presented: str, message: str) -> bool:
        expected = hmac.new(
            self.shared_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(presented.encode(), expected.encode())

    def _refused(self, why: str) -> None:
        self._refuse(why)
        return None

    def _refuse(self, why: str) -> bool:
        logger.warning("Rejected %s header: %s.", self.header_name, why)
        return False


_legacy_signature_noted = False
_unsigned_groups_noted = False


def _note_unsigned_groups(groups_header: str) -> None:
    """Log once that the proxy sends groups its signature does not cover."""
    global _unsigned_groups_noted
    if _unsigned_groups_noted:
        return
    _unsigned_groups_noted = True
    logger.warning(
        "Ignored the %s header: the proxy's signature covers the identity and "
        "time only, so the groups could have been written by anything on the "
        "path. Have the proxy sign \"identity|unix_time|groups\". Until then "
        "people sign in with no groups. See docs/IDENTITY.md.",
        groups_header,
    )


def _note_legacy_signature(header_name: str, timestamp_header: str) -> None:
    """Log once per process that the proxy still signs the identity alone."""
    global _legacy_signature_noted
    if _legacy_signature_noted:
        return
    _legacy_signature_noted = True
    logger.warning(
        "Accepted a %s signature with no %s header. Signatures over the "
        "identity alone can be replayed indefinitely and are deprecated: have "
        "the proxy sign \"identity|unix_time\" and send the time in %s, then "
        "set TRUSTED_HEADER_ALLOW_LEGACY_SIGNATURE=false. See docs/IDENTITY.md.",
        header_name, timestamp_header or "timestamp", timestamp_header or "a timestamp header",
    )


def _parse_networks(spec: str) -> list:
    networks = []
    for raw in (spec or "").split(","):
        raw = raw.strip()
        if not raw:
            continue
        try:
            networks.append(ipaddress.ip_network(raw, strict=False))
        except ValueError:
            logger.warning(f"TRUSTED_HEADER_PROXIES entry {raw!r} is not a valid CIDR or address")
    return networks


def _ip_in_networks(client_ip: Optional[str], networks: list) -> bool:
    if not client_ip:
        return False
    try:
        addr = ipaddress.ip_address(client_ip)
    except ValueError:
        return False
    return any(addr in net for net in networks)


# ── Selection ───────────────────────────────────────────────────────────────


def active_provider() -> str:
    """The identity provider this deployment uses, or "" for none."""
    from config import settings

    return (settings.identity_provider or "").strip().lower()


def requires_identity() -> bool:
    """True when every request must carry a verified identity to be served."""
    from config import settings

    return bool(settings.auth_require_identity)


def validate_config() -> None:
    """Raise RuntimeError on an identity configuration that cannot be trusted.

    Called from main.py's startup posture check, next to the other
    deployment-shape refusals, so a broken identity source is a boot failure
    rather than a silent downgrade to "everyone is anonymous".
    """
    from config import settings

    provider = active_provider()
    if not provider:
        _validate_mcp_oauth()
        return
    if provider not in IDENTITY_PROVIDERS:
        raise RuntimeError(
            f"IDENTITY_PROVIDER={provider!r} is not a provider this app knows. "
            f"Use one of: {', '.join(IDENTITY_PROVIDERS)}."
        )

    if provider == "oidc":
        if not settings.oidc_issuer:
            raise RuntimeError(
                "IDENTITY_PROVIDER=oidc needs OIDC_ISSUER - the issuer URL of "
                "your identity provider, e.g. "
                "https://sso.agency.gov/realms/main. See docs/IDENTITY.md."
            )
        if not settings.oidc_audience:
            raise RuntimeError(
                "IDENTITY_PROVIDER=oidc needs OIDC_AUDIENCE - the client id or "
                "API audience tokens for this app carry. Without it any token "
                "your IdP ever issued, for any application, would be accepted "
                "here. See docs/IDENTITY.md."
            )
        if not settings.oidc_issuer.lower().startswith("https://") and not _is_local_issuer(
            settings.oidc_issuer
        ):
            raise RuntimeError(
                "OIDC_ISSUER must be https:// - token signatures are fetched "
                "from it, so a plaintext issuer lets anyone on the path mint "
                "identities. Use https, or a loopback issuer for local testing."
            )

    elif provider == "trusted_header":
        if not settings.trusted_header_name:
            raise RuntimeError(
                "IDENTITY_PROVIDER=trusted_header needs TRUSTED_HEADER_NAME - "
                "the header your proxy sets, e.g. X-Forwarded-User. See "
                "docs/IDENTITY.md."
            )
        # A guard that actually holds: loopback binding (only a process on
        # this host can connect) or an HMAC the proxy computes. A CIDR
        # allowlist is NOT sufficient on its own - see the module docstring.
        bound_loopback = _is_loopback_host(settings.host)
        if not bound_loopback and not settings.trusted_header_secret:
            raise RuntimeError(
                "IDENTITY_PROVIDER=trusted_header needs a guard that holds. "
                f"This deployment binds {settings.host!r}, so anything that can "
                "reach the port can set "
                f"{settings.trusted_header_name} and become anyone. Either set "
                "HOST=127.0.0.1 so your proxy is the only route in, or set "
                "TRUSTED_HEADER_SECRET so the proxy signs the identity. "
                "TRUSTED_HEADER_PROXIES alone does not count: uvicorn rewrites "
                "the peer address from X-Forwarded-For, so the value checked "
                "is not always the real socket peer. See docs/IDENTITY.md."
            )
        if settings.trusted_header_secret and not settings.trusted_header_signature_name:
            raise RuntimeError(
                "TRUSTED_HEADER_SECRET is set but TRUSTED_HEADER_SIGNATURE_NAME "
                "is empty - the signature would never be read. Name the header "
                "your proxy puts the HMAC in."
            )
        if settings.trusted_header_secret:
            if settings.trusted_header_max_skew_seconds < 1:
                raise RuntimeError(
                    "TRUSTED_HEADER_MAX_SKEW_SECONDS must be at least 1 - no "
                    "signed timestamp could ever be accepted."
                )
            if (
                not settings.trusted_header_timestamp_name
                and not settings.trusted_header_allow_legacy_signature
            ):
                raise RuntimeError(
                    "TRUSTED_HEADER_TIMESTAMP_NAME is empty and "
                    "TRUSTED_HEADER_ALLOW_LEGACY_SIGNATURE is off - no signature "
                    "could ever be accepted. Name the header your proxy puts "
                    "the signed Unix time in."
                )
        groups_header = (settings.trusted_header_groups_name or "").strip()
        if groups_header:
            if groups_header.lower() == settings.trusted_header_name.strip().lower():
                raise RuntimeError(
                    "TRUSTED_HEADER_GROUPS_NAME names the same header as "
                    "TRUSTED_HEADER_NAME. The groups need a header of their "
                    "own, e.g. X-Forwarded-Groups."
                )
            if settings.trusted_header_secret and not settings.trusted_header_timestamp_name:
                raise RuntimeError(
                    "TRUSTED_HEADER_GROUPS_NAME is set with TRUSTED_HEADER_SECRET "
                    "but TRUSTED_HEADER_TIMESTAMP_NAME is empty. Groups are only "
                    "accepted in a signature over \"identity|unix_time|groups\", "
                    "so name the header your proxy puts the signed time in."
                )
        if bound_loopback and not settings.trusted_header_secret:
            logger.info(
                "Identity: trusted header %s, guarded by the loopback bind. "
                "Anything able to run on this host can impersonate any user; "
                "set TRUSTED_HEADER_SECRET to close that too.",
                settings.trusted_header_name,
            )

    from services import groups as group_service

    if group_service.admin_groups() and not group_service.source_configured():
        raise RuntimeError(
            "ADMIN_GROUPS is set, but this deployment does not read anyone's "
            f"groups, so nobody could ever match it. Set {group_service.source_setting()} "
            "to where your sign-in lists them, or clear ADMIN_GROUPS. See "
            "docs/IDENTITY.md."
        )

    _validate_mcp_oauth()


def _is_loopback_host(host: str) -> bool:
    host = (host or "").strip().strip("[]").lower()
    if host in {"localhost", ""}:
        return host == "localhost"
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _is_local_issuer(issuer: str) -> bool:
    lowered = issuer.lower()
    return lowered.startswith("http://localhost") or lowered.startswith("http://127.0.0.1")


# ── OAuth 2.1 on /mcp ───────────────────────────────────────────────────────
# The app is the OAuth *resource server* for its MCP endpoint and nothing
# more: it names the site's IdP as the authorization server (RFC 9728
# metadata, served by api/mcp.py from services/mcp_oauth.py) and verifies
# the bearer JWT that comes back. An embedded authorization server is
# exactly what a security review rejects, and would be a second copy of
# the identity the IdP already holds.


@dataclass(frozen=True)
class MCPOAuthConfig:
    """What /mcp advertises and enforces. Built from settings each call."""

    issuer: str
    audiences: tuple[str, ...]
    jwks_url: str
    scope: str
    identity_claim: str
    required_claims: str
    fallback_claims: str
    require_email_verified: bool
    groups_claim: str
    # Canonical MCP URL from settings ("" = derive from the request; only
    # the advertised metadata is ever derived, never an accepted audience).
    public_url: str


def mcp_public_url() -> str:
    """The canonical /mcp URL as settings know it, or "" if only a request
    can tell. MCP_PUBLIC_URL wins; ALLOWED_HOSTS - already required for
    any hostname deployment - is the fallback."""
    from config import settings

    explicit = (settings.mcp_public_url or "").strip()
    if explicit:
        return explicit.rstrip("/")
    for host in (settings.allowed_hosts or "").split(","):
        host = host.strip()
        if host:
            scheme = "http" if _is_loopback_host(host.rsplit(":", 1)[0]) else "https"
            return f"{scheme}://{host}/mcp"
    return ""


def mcp_oauth_config() -> Optional[MCPOAuthConfig]:
    """The authorization server that applies to /mcp, or None.

    MCP_OAUTH_ISSUER names one explicitly (any deployment shape); otherwise
    an ``oidc`` identity provider is reused as-is, so an OIDC deployment
    admits connector clients with no further settings. A trusted-header
    deployment without MCP_OAUTH_ISSUER has no OAuth on
    /mcp - its MCP clients keep using personal tokens.
    """
    from config import settings

    issuer = (settings.mcp_oauth_issuer or "").strip().rstrip("/")
    if issuer:
        audience_spec = settings.mcp_oauth_audience
        jwks_url = settings.mcp_oauth_jwks_url
    elif active_provider() == "oidc":
        issuer = (settings.oidc_issuer or "").strip().rstrip("/")
        audience_spec = settings.oidc_audience
        jwks_url = settings.oidc_jwks_url
    else:
        return None
    if not issuer:
        return None

    audiences = [a.strip() for a in (audience_spec or "").split(",") if a.strip()]
    public_url = mcp_public_url()
    # RFC 8707: a client asks the IdP for a token for `resource=<this URL>`,
    # and an IdP that honours it mints exactly that audience. Our own
    # canonical URL is, by definition, us - but only the configured one; a
    # value derived from the request's Host header would let a token minted
    # for some other host be replayed here.
    if public_url and public_url not in audiences:
        audiences.append(public_url)
    return MCPOAuthConfig(
        issuer=issuer,
        audiences=tuple(audiences),
        jwks_url=(jwks_url or "").strip(),
        scope=(settings.mcp_oauth_scope or "").strip(),
        identity_claim=settings.oidc_identity_claim,
        required_claims=settings.oidc_required_claims,
        fallback_claims=settings.oidc_identity_fallback_claims,
        require_email_verified=bool(settings.oidc_require_email_verified),
        groups_claim=(settings.oidc_groups_claim or "").strip(),
        public_url=public_url,
    )


def _validate_mcp_oauth() -> None:
    """Startup refusals for the /mcp OAuth settings, same instinct as above:
    a challenge that names an authorization server we could not verify
    tokens from would send people through a login that admits nobody, or
    - without an audience - everybody."""
    from config import settings

    issuer = (settings.mcp_oauth_issuer or "").strip()
    if issuer:
        if not (settings.mcp_oauth_audience or "").strip():
            raise RuntimeError(
                "MCP_OAUTH_ISSUER needs MCP_OAUTH_AUDIENCE - the client id or "
                "API audience tokens for the MCP endpoint carry. Without it "
                "any token that IdP ever issued, for any application, would "
                "be accepted on /mcp. See docs/IDENTITY.md."
            )
        if not issuer.lower().startswith("https://") and not _is_local_issuer(issuer):
            raise RuntimeError(
                "MCP_OAUTH_ISSUER must be https:// - token signatures are "
                "fetched from it, so a plaintext issuer lets anyone on the "
                "path mint identities for /mcp. Use https, or a loopback "
                "issuer for local testing."
            )

    public = (settings.mcp_public_url or "").strip()
    if public:
        parts = urlsplit(public)
        if parts.scheme not in ("http", "https") or not parts.netloc or parts.query or parts.fragment:
            raise RuntimeError(
                f"MCP_PUBLIC_URL={public!r} is not a usable resource URL. It "
                "must be the absolute http(s) URL MCP clients reach the "
                "endpoint at, with no query or fragment, e.g. "
                "https://clio.agency.gov/mcp."
            )
        if parts.scheme == "http" and not _is_loopback_host(parts.hostname or ""):
            logger.warning(
                "MCP_PUBLIC_URL is plaintext http (%s): OAuth bearer tokens "
                "for /mcp would travel unencrypted. Use https for anything "
                "but a loopback address.",
                public,
            )

    config = mcp_oauth_config()
    if (settings.mcp_oauth_scope or "").strip() and config is None:
        raise RuntimeError(
            "MCP_OAUTH_SCOPE is set but no authorization server applies to "
            "/mcp. Set IDENTITY_PROVIDER=oidc, or name one with "
            "MCP_OAUTH_ISSUER + MCP_OAUTH_AUDIENCE. See docs/IDENTITY.md."
        )
    if config is not None:
        if not config.public_url:
            logger.warning(
                "OAuth on /mcp: MCP_PUBLIC_URL is empty, so the resource URL "
                "in the metadata is derived from each request's Host header "
                "and is NOT accepted as a token audience. Set MCP_PUBLIC_URL "
                "(e.g. https://clio.agency.gov/mcp) for a deployment "
                "reachable under a hostname."
            )
        logger.info(
            "OAuth on /mcp: authorization server %s, resource %s, audiences %s%s",
            config.issuer,
            config.public_url or "(from request)",
            ", ".join(config.audiences),
            f", required scope {config.scope}" if config.scope else "",
        )


class _ChainedVerifier:
    """Try each verifier that sees a candidate credential, first hit wins.

    Used on /mcp for a deployment whose browser identity is not a bearer
    JWT (a trusted proxy header) but whose MCP clients
    sign in at an IdP: the OAuth verifier looks only at a JWS-shaped bearer,
    the deployment's own verifier only at its own header, so the two never
    contend for one request. InsufficientScope and IdentityRefused propagate
    untouched.
    """

    via = "chained"

    def __init__(self, verifiers: list[IdentityVerifier]):
        self._verifiers = verifiers

    def has_candidate(self, headers: Mapping[str, str]) -> bool:
        return any(v.has_candidate(headers) for v in self._verifiers)

    def verify_request(
        self, headers: Mapping[str, str], client_ip: Optional[str]
    ) -> Optional[str]:
        return self.verify_detailed(headers, client_ip)[0]

    def verify_detailed(
        self, headers: Mapping[str, str], client_ip: Optional[str]
    ) -> Tuple[Optional[str], Tuple[str, ...]]:
        for verifier in self._verifiers:
            if verifier.has_candidate(headers):
                who, groups = verify_caller(verifier, headers, client_ip)
                if who:
                    self.via = verifier.via
                    return who, groups
        return None, ()


def verify_caller(
    verifier: IdentityVerifier, headers: Mapping[str, str], client_ip: Optional[str]
) -> Tuple[Optional[str], Tuple[str, ...]]:
    """Who a request is from, and the groups its credential lists.

    The one call the auth middleware makes. A verifier that knows nothing
    of groups (only ``verify_request``) answers with none. Raises what
    ``verify_request`` raises.
    """
    detailed = getattr(verifier, "verify_detailed", None)
    if detailed is None:
        return verifier.verify_request(headers, client_ip), ()
    who, groups = detailed(headers, client_ip)
    return who, (tuple(groups) if who else ())


_mcp_verifier: Optional[OIDCIdentity] = None
_mcp_signature: Optional[MCPOAuthConfig] = None


def get_mcp_oauth_verifier() -> Optional[OIDCIdentity]:
    """The verifier for OAuth bearer tokens on /mcp, or None when no
    authorization server applies there. Cached on its config, like the
    deployment OIDC verifier, because it owns a JWKS cache."""
    global _mcp_verifier, _mcp_signature

    config = mcp_oauth_config()
    if config is None:
        return None
    if _mcp_verifier is None or _mcp_signature != config:
        verifier = OIDCIdentity(
            issuer=config.issuer,
            audiences=list(config.audiences),
            jwks_url=config.jwks_url,
            identity_claim=config.identity_claim,
            required_claims=config.required_claims,
            required_scope=config.scope,
            fallback_claims=config.fallback_claims,
            require_email_verified=config.require_email_verified,
            groups_claim=config.groups_claim,
        )
        verifier.via = "oauth"
        _mcp_verifier, _mcp_signature = verifier, config
    return _mcp_verifier


# Only the OIDC backend is cached, and only because it owns a JWKS cache
# worth keeping warm across requests. The other two are cheap value objects
# built per request on purpose, so a config reload or a test that swaps the
# underlying store is never shadowed by a stale wrapper.
_oidc_verifier: Optional[OIDCIdentity] = None
_oidc_signature: Optional[tuple] = None


def get_identity_verifier(path: str = "") -> Optional[IdentityVerifier]:
    """The verifier for a request at ``path``, or None when nothing applies.

    Everywhere but /mcp that is the deployment's identity source. On /mcp
    an OAuth bearer JWT from the authorization server the endpoint
    advertises is verified too: it *replaces* an ``oidc`` deployment's
    verifier there (same IdP, plus the MCP audience and scope rules - a
    token lacking the scope must not fall through to a verifier that would
    admit it), and sits in front of any other provider's verifier, whose
    credential rides a different header.
    """
    global _oidc_verifier, _oidc_signature
    from config import settings

    provider = active_provider()
    if path and is_mcp_path(path):
        mcp_verifier = get_mcp_oauth_verifier()
        if mcp_verifier is not None:
            if provider == "oidc":
                return mcp_verifier
            base = get_identity_verifier()
            return _ChainedVerifier([mcp_verifier, base]) if base is not None else mcp_verifier
    if not provider:
        return None

    if provider == "oidc":
        signature = (
            settings.oidc_issuer,
            settings.oidc_audience,
            settings.oidc_jwks_url,
            settings.oidc_identity_claim,
            settings.oidc_required_claims,
            settings.oidc_identity_fallback_claims,
            settings.oidc_require_email_verified,
            settings.oidc_groups_claim,
        )
        if _oidc_verifier is None or _oidc_signature != signature:
            _oidc_verifier = OIDCIdentity(
                issuer=settings.oidc_issuer,
                audiences=settings.oidc_audience.split(","),
                jwks_url=settings.oidc_jwks_url,
                identity_claim=settings.oidc_identity_claim,
                required_claims=settings.oidc_required_claims,
                fallback_claims=settings.oidc_identity_fallback_claims,
                require_email_verified=settings.oidc_require_email_verified,
                groups_claim=settings.oidc_groups_claim,
            )
            _oidc_signature = signature
        return _oidc_verifier

    if provider == "trusted_header":
        return TrustedHeaderIdentity(
            header_name=settings.trusted_header_name,
            trusted_proxies=settings.trusted_header_proxies,
            shared_secret=settings.trusted_header_secret,
            signature_header=settings.trusted_header_signature_name,
            timestamp_header=settings.trusted_header_timestamp_name,
            max_skew_seconds=settings.trusted_header_max_skew_seconds,
            allow_legacy_signature=settings.trusted_header_allow_legacy_signature,
            groups_header=settings.trusted_header_groups_name,
        )

    return None
