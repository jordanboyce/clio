# Identity: who a request is

**Clio has no accounts.** There is no sign-up, no login page, no user list
and no roles. Out of the box it is an open appliance: whoever can reach it
uses it, and everyone sees the same collections. That is the right model for
a laptop, a home server, or any network you trust, and it needs no setup.

**You probably need nothing from this page.** Read on only if one of these
applies:

- **Others can reach the port and you want a gate.** Set `AUTH_PASSWORD` in
  `.env`. Browsers prompt for it natively (HTTP Basic, any username); API and
  MCP clients send `Authorization: Bearer <password>`. Everyone who knows it
  sees the same corpus. See [DEPLOYMENT.md](DEPLOYMENT.md).
- **Agents need to connect.** Mint a personal MCP token in Settings -> MCP
  (prefix `asy_mcp_`). Tokens are read-only unless minted with writes allowed,
  and last at most `MCP_TOKEN_MAX_DAYS` (a year by default).
- **An application needs to call Clio.** An admin registers it, and it gets a key
  or uses your IdP's client credentials, limited to the collections you grant.
  See [APP_API.md](APP_API.md).
- **Your organisation already runs sign-in** (Keycloak, Entra ID, Okta, an
  SSO or mTLS proxy) and you want per-person collections and sharing. That is
  the advanced case, and the only one the rest of this page covers.

## Advanced: an identity from your own sign-in

Two separate questions are easy to confuse:

- **Can this caller get in at all?** The network (loopback, a VPN, a
  firewall) or `AUTH_PASSWORD`. `AUTH_REQUIRE_IDENTITY=true` additionally
  demands a verified identity from the provider below. Setting
  `IDENTITY_PROVIDER` does not answer this question: without one of these, or
  `PRIVATE_COLLECTIONS=true`, a request with no credential is still served.
- **Who is this caller?** `IDENTITY_PROVIDER`. It matters only when something
  acts on it: `PRIVATE_COLLECTIONS` (per-person ownership and sharing),
  `ADMIN_EMAILS` (who is an administrator) and the audit trail (`actor` on
  every recorded event).

| `IDENTITY_PROVIDER` | Use when | Identity comes from |
| --- | --- | --- |
| *(empty)* | The default. No accounts. | Nobody: an open appliance, optionally behind `AUTH_PASSWORD` |
| `oidc` | You run Keycloak, Entra ID, Okta, PingFederate, ADFS (on-prem or air-gapped) | `Authorization: Bearer <JWT>` |
| `trusted_header` | An authenticating proxy already fronts the app (mTLS, SPNEGO/Kerberos, a site SSO proxy) | A header that proxy sets |

`PRIVATE_COLLECTIONS=true` is for these deployments only. **The app refuses
to start with it on and no identity provider**, because ownership enforced
against an identity anyone could forge would be a boundary in name only. For a
personal or small-team install leave it `false`.

`ADMIN_EMAILS` names administrators only when the identity comes from `oidc`
or `trusted_header` (or from an MCP token's owner); `ADMIN_GROUPS` names them
by a group at your identity provider instead (see
[Groups](#groups-admins-and-shared-collections-from-your-directory)). On an
open appliance with both empty, the Admin tab is open to everyone who can
reach the app.
Under private collections the admins also hold the owner tier of *team*
collections (delete, relabel, re-index, export); everyone else contributes
sources to them. See [DEPLOYMENT.md](DEPLOYMENT.md#private-collections).

The app also **refuses to start** on any identity configuration it cannot
enforce. That is deliberate: a boundary that is advertised but not enforced is
worse than no boundary, because people put things behind it.

---

## `oidc` — your own identity provider

The on-prem answer. Tokens your IdP already issues become identities here.

```bash
IDENTITY_PROVIDER=oidc
OIDC_ISSUER=https://sso.agency.gov/realms/main
OIDC_AUDIENCE=clio               # the client id / API audience
OIDC_IDENTITY_CLAIM=email             # default
PRIVATE_COLLECTIONS=true
```

**`OIDC_AUDIENCE` is not optional.** Without it, any token your IdP ever
issued — for any application in the realm — would be accepted here. The app
refuses to start without it.

What is verified on every request: the signature against the issuer's JWKS,
the issuer, the audience, and the expiry. Asymmetric algorithms only
(`RS*`/`ES*`/`PS*`) — an `HS256` token is refused even when it names a known
key id, because otherwise the published JWKS modulus becomes a signing key
anyone can use.

### Which claim identifies a person

The value of `OIDC_IDENTITY_CLAIM` (default `email`) is the person's
identity: it owns their collections and is what `ADMIN_EMAILS` is matched
against. So it has to be a value only that person can have.

- **A token without that claim is refused**, with a 401 that says which
  claim is missing. It is not replaced by another claim. Have your IdP
  release the claim to this client, or pick a claim every token carries.
- **Fallbacks are opt-in and kept apart.** To admit tokens without the
  claim anyway, name the claims to try instead, in order:

  ```bash
  OIDC_IDENTITY_FALLBACK_CLAIMS=preferred_username,sub
  ```

  A fallback identity is stored with its claim name in front
  (`preferred_username:jsmith`, `sub:4f1c…`), so it can never equal an email
  address, an `ADMIN_EMAILS` entry or someone else's identity. To make such a
  person an admin, list the prefixed value.
- **An email the IdP marks unverified is refused.** With the email claim as
  the identity, a token carrying `email_verified: false` is refused.
  Whether a token with no `email_verified` claim at all is accepted is up to
  you:

  ```bash
  OIDC_REQUIRE_EMAIL_VERIFIED=true      # default false
  ```

  Keycloak, Okta, Auth0 and Google send `email_verified`; turn this on for
  them. Entra ID and ADFS do not send it: on those, leave it off and rely
  on the IdP only issuing addresses it controls, or use a claim such as
  `upn` or `oid` as the identity instead.

Changing `OIDC_IDENTITY_CLAIM` changes everyone's identity, so collections
owned under the old value no longer belong to them. Pick the claim before
people start creating collections.

### Narrowing admission by claim

```bash
OIDC_REQUIRED_CLAIMS=groups=clio-users
```

Comma-separated `name=value` pairs, all required. Each matches a scalar
claim or membership in a list claim, so one IdP group can gate the whole
deployment. Have your IdP release that claim to this client.

### Air-gapped: skip discovery

By default the issuer's `/.well-known/openid-configuration` is fetched to
find the JWKS URL. If that is unreachable, name the key set directly:

```bash
OIDC_JWKS_URL=https://sso.internal/realms/main/protocol/openid-connect/certs
```

Keys are cached for an hour and refreshed on an unknown key id, so IdP key
rotation needs no restart. That refresh runs at most once a minute per key
set, whatever the tokens say, and a failed fetch is not retried for a
minute either; after a rotation, tokens signed with the new key are accepted
within that minute. If the JWKS cannot be fetched at all, requests are
**refused**, never admitted.

### Certificates

An internal IdP usually presents a private CA certificate. Mount the CA at
`/certs/ca` — the container installs it into both the system store and
certifi's bundle at start up. See [ONPREM.md](ONPREM.md).

### What the agent clients do

Two ways in, both ending as the same person:

- **Personal MCP tokens** (Settings → MCP) for clients that take a static
  bearer header — Codex, VS Code, AnythingLLM, Claude Code with a pasted
  token. Minted by someone already signed in; carries their identity.
- **OAuth sign-in** for connector-style clients — Claude Desktop, claude.ai,
  ChatGPT, and `claude mcp login`. The client sends the person to this IdP
  and presents the token it gets; nothing to paste. Set `MCP_PUBLIC_URL`
  and see [OAuth for MCP clients](#oauth-for-mcp-clients) below.

---

## `trusted_header` — an authenticating proxy

For sites whose front door is already a proxy that authenticates: an mTLS
terminator passing the certificate subject, a Kerberos/SPNEGO front end, or
an existing SSO proxy.

```bash
IDENTITY_PROVIDER=trusted_header
TRUSTED_HEADER_NAME=X-Forwarded-User
HOST=127.0.0.1                 # the guard: your proxy is the only route in
PRIVATE_COLLECTIONS=true
```

The header is forgeable by anything that can open a socket to the app, so
one of two guards is **mandatory** — the app will not start otherwise:

1. **`HOST` is loopback.** Only a process on the host can connect, so the
   proxy is the only route in. Simplest, and correct for the usual
   nginx/Apache-in-front shape.
2. **`TRUSTED_HEADER_SECRET`.** The proxy signs the identity and the
   current time with HMAC-SHA256. Holds regardless of network path — use it
   when the proxy is on another host.

```bash
TRUSTED_HEADER_SECRET=<32+ random bytes>
TRUSTED_HEADER_SIGNATURE_NAME=X-Forwarded-User-Signature
TRUSTED_HEADER_TIMESTAMP_NAME=X-Forwarded-User-Timestamp
TRUSTED_HEADER_MAX_SKEW_SECONDS=300
```

On every request the proxy sends three headers:

```
X-Forwarded-User:            analyst@agency.gov
X-Forwarded-User-Timestamp:  1763475000            # Unix time, seconds
X-Forwarded-User-Signature:  hex( HMAC-SHA256( TRUSTED_HEADER_SECRET,
                                               "analyst@agency.gov|1763475000" ) )
```

The signed message is the identity, a `|`, and the timestamp exactly as sent.
The app refuses a timestamp more than `TRUSTED_HEADER_MAX_SKEW_SECONDS` away
from its own clock, in either direction, so keep both hosts on NTP. A
captured set of headers therefore stops working within that window. Signing
the value — not just sending a shared secret — is what stops a proxy bug, or
anything that learns a header from a log, from claiming to be someone else.

**The older format** — a signature over the identity alone, with no
timestamp header — is still accepted for this release, with a warning in the
log the first time it is seen, because it never expires. Move the proxy to
the format above, then turn it off:

```bash
TRUSTED_HEADER_ALLOW_LEGACY_SIGNATURE=false   # default true; false under CLIO_PROFILE=secure
```

A request that carries a timestamp header is always checked in the new
format, never the old one.

### Shared workstations and signing out

Some state lives in the browser, not on the server: provider keys a person
typed in, chat and search history, notes, panel choices. Whenever the server
knows who is signed in (`oidc` or `trusted_header`), the app keeps that state
under keys tied to the person (a hash of the identity, not the identity
itself), so the next person to use the same browser profile starts empty
rather than with the last one's history and keys. Password and open
deployments have no identity and keep one set, as before.

The account menu (the name in the header) has **Sign out and clear this
browser**: it removes everything Clio kept in this browser, for every
person, then goes to `SIGN_OUT_URL`, the sign-out page of your proxy or
identity provider (`/oauth2/sign_out` for oauth2-proxy). Without
`SIGN_OUT_URL` the item reads **Clear this browser** and reloads, because
Clio holds no browser session of its own to end.

### Why `TRUSTED_HEADER_PROXIES` is not a guard by itself

```bash
TRUSTED_HEADER_PROXIES=10.8.0.0/24    # defence in depth, never the only guard
```

uvicorn's proxy-header handling rewrites the peer address from
`X-Forwarded-For` for connections from `FORWARDED_ALLOW_IPS` (127.0.0.1 by
default). So the address this check sees is not always the real socket peer,
and a check the caller can influence is not a boundary. The app enforces
this: a configuration whose only guard is a CIDR list refuses to start.

### mTLS

Terminate TLS at the proxy, then pass the subject:

```nginx
# nginx, loopback bind: the subject is enough
proxy_set_header X-Forwarded-User $ssl_client_s_dn_cn;
```

With the app on another host, the proxy computes the signature. Stock nginx
has no HMAC, so use njs (or OpenResty's Lua):

```nginx
# nginx with njs
js_import clio from /etc/nginx/clio_sign.js;
js_set $clio_ts  clio.timestamp;
js_set $clio_sig clio.signature;

location / {
    proxy_set_header X-Forwarded-User           $ssl_client_s_dn_cn;
    proxy_set_header X-Forwarded-User-Timestamp $clio_ts;
    proxy_set_header X-Forwarded-User-Signature $clio_sig;
    proxy_pass http://clio-upstream:8473;
}
```

```js
// /etc/nginx/clio_sign.js
const crypto = require('crypto');
const SECRET = process.env.TRUSTED_HEADER_SECRET;   // needs `env TRUSTED_HEADER_SECRET;` in nginx.conf

function timestamp(r) {
    return String(Math.floor(Date.now() / 1000));
}

function signature(r) {
    // Read the timestamp through its variable, which nginx evaluates once
    // per request, so the signed value is the one sent.
    const who = r.variables.ssl_client_s_dn_cn || '';
    return crypto.createHmac('sha256', SECRET).update(`${who}|${r.variables.clio_ts}`).digest('hex');
}

export default { timestamp, signature };
```

Make sure the proxy **strips any inbound copy** of the identity,
timestamp and signature headers before setting its own. `proxy_set_header`
replaces rather than appends, which covers the usual case.

---

## Groups: admins and shared collections from your directory

Clio keeps no directory of its own. It reads each person's groups from the
same sign-in that says who they are, on every request, and uses them for two
things:

- **Admins.** `ADMIN_GROUPS=clio-admins` makes every member of that group an
  administrator. `ADMIN_EMAILS` still works, and either list is enough.
- **Collections.** With `PRIVATE_COLLECTIONS=true`, a collection's owner can
  share it with a group, read or read-write, from the Share dialog. Nobody
  accepts a link: everyone in the group sees the collection.

Because membership is read from the sign-in, a joiner gets access by being
added to the group at the identity provider, and a leaver loses it at their
next request. Nothing is edited here and nothing restarts.

### Where the groups come from

```bash
# oidc: the claim that lists them. "groups" is the default.
OIDC_GROUPS_CLAIM=groups

# trusted_header: the header your proxy lists them in, comma-separated.
TRUSTED_HEADER_GROUPS_NAME=X-Forwarded-Groups

ADMIN_GROUPS=clio-admins,platform-team
```

Names are compared ignoring case, and are whatever your provider sends: a
name (`clio-admins`), a path (Keycloak: `/dept/research`) or an object id
(Entra ID). A name that itself holds a comma, such as an LDAP distinguished
name, must arrive in a list claim, and is listed in `ADMIN_GROUPS` with
semicolons between the entries.

| Provider | What to set up |
| --- | --- |
| Keycloak | A *Group Membership* mapper on the client, token claim name `groups`. |
| Entra ID | *Token configuration → Add groups claim*, and choose *Groups assigned to the application*. Someone in more than 200 groups otherwise gets a pointer to Microsoft Graph in place of the list, which Clio does not follow: that person has no groups here, and the log says so once. |
| Okta | A `groups` claim on the authorization server, with a filter for the groups this app should see. |
| oauth2-proxy | `--pass-user-headers` (or `--set-xauthrequest`) sends `X-Forwarded-Groups`. |

`ADMIN_GROUPS` set on a deployment that reads no groups could never match
anyone, so **the app refuses to start** and names the setting to add.

### Groups behind a signing proxy

With `TRUSTED_HEADER_SECRET`, an unsigned list of groups is worth nothing:
anything on the path could have written it. The proxy signs the groups with
the identity:

```
X-Forwarded-User:            analyst@agency.gov
X-Forwarded-User-Timestamp:  1763475000
X-Forwarded-Groups:          clio-admins,research
X-Forwarded-User-Signature:  hex( HMAC-SHA256( TRUSTED_HEADER_SECRET,
                               "analyst@agency.gov|1763475000|clio-admins,research" ) )
```

The third part is the groups header's value exactly as sent, empty for a
person in no groups. A signature over `identity|time` alone still admits the
person, but their groups are ignored and the log says so once, so a proxy
can be moved to the new format without locking anyone out. Groups are never
read from the older signature that has no timestamp.

Behind a loopback bind with no secret, the header is taken as sent. As with
the identity header, the proxy must set it on every request or strip the
copy a client sent.

### Personal MCP tokens

A personal MCP token is an opaque string an agent may present for months,
so it cannot ask the identity provider who its owner is today. It uses the
groups seen at its owner's last sign-in, while those are no older than
`GROUP_MEMBERSHIP_MAX_AGE_HOURS` (default 24). Someone removed from a group
loses it over their tokens within that window even if they never sign in
again; `0` means tokens never inherit group access at all. MCP clients that
sign in with OAuth (below) carry their groups in the token, like a browser.

### What a group share does not do

- It never reaches a collection labelled *restricted*; labelling one
  restricted removes its group shares.
- It never grants the owner tier: a member can read, or add and remove
  sources, but not delete, re-index or relabel the collection.
- Team collections are open to everyone already, so they have no group
  shares.

Granting and removing a group share are in the audit trail
(`share.group_grant`, `share.group_revoke`).

---

## When someone leaves

Removing someone at the identity provider stops them signing in, and ends
any access they had through a group. Two things it does not reach:

- **Their personal MCP tokens.** A token is checked by Clio alone, so an
  agent holding one keeps working until the token expires or is revoked.
- **Their private collections.** With `PRIVATE_COLLECTIONS=true` nobody but
  its owner opens a private collection, admins included. Left with a leaver,
  it is out of everyone's reach.

**Admin → People** lists everyone who has signed in, owns a collection or
holds a live agent token: when a request last carried their identity (to
within ten minutes), the groups their last sign-in listed, their tokens, and
their collections with sizes. **Offboard** on a person does what a leaver
needs in one step:

1. suspends the identity, so every request it makes is refused however it
   signs in;
2. revokes every agent token it holds;
3. gives every collection it owns to the person you name.

The third step is optional. Leave the new owner empty and the collections
stay as they are until you choose one with **Give collections**.

The rules, which the API enforces as well as the page:

- An admin moves a collection only away from someone who is **suspended**.
  A person who can still sign in keeps what is theirs (409). To take it, an
  admin has to suspend them first, which they notice and the audit trail
  records.
- The new owner must have **signed in here** and must not be suspended. A
  mistyped address is refused (422) before anything changes, so it cannot
  strand the collections a second time.
- Share links go with the collection, so the new owner can see and revoke
  them, and group shares stay. A collection labelled *restricted* moves and
  keeps its label: it still reaches one person only.
- A team collection has no owner to replace (409).
- An admin cannot offboard themselves.

Someone whose address changed at the identity provider (a new surname, a
new domain) arrives as a new person. Have them sign in once under the new
address, then offboard the old one and give its collections to the new.

```bash
# Everyone, with what they hold
curl -H "Authorization: Bearer $TOKEN" https://clio.corp.example/api/admin/people

# Offboard, handing the collections over
curl -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
     -d '{"transfer_to": "new.owner@corp.example", "reason": "left 2026-11-30"}' \
     https://clio.corp.example/api/admin/people/leaver@corp.example/offboard

# Later: give a suspended person's collections to someone, all or one
curl -X POST ... -d '{"to": "new.owner@corp.example"}' \
     https://clio.corp.example/api/admin/people/leaver@corp.example/transfer
curl -X POST ... -d '{"to": "new.owner@corp.example"}' \
     https://clio.corp.example/api/admin/collections/<collection id>/transfer
```

The audit trail has one `admin.suspend_user` row for the suspension, with
the reason and the number of tokens revoked, and one `collection.transfer`
row per collection, naming who it came from and who it went to.

What this does not do: it deletes nothing. The leaver's sources, their
uploads' attribution and their rows in the audit trail stay. **Reinstate**
lets a suspended person back in; their revoked tokens stay revoked and
collections already given away stay with their new owner. An owner cannot
yet hand a collection to a colleague themselves: they share it, or an admin
moves it once they have left.

---

## OAuth for MCP clients

Connector-style MCP clients — Claude Desktop, claude.ai, ChatGPT, and
Claude Code when you run `claude mcp login` instead of pasting a token —
follow the MCP authorization spec: they treat `/mcp` as an OAuth 2.1
*resource server*, discover its *authorization server* from RFC 9728
metadata, send the person through a browser sign-in there, and present the
bearer token they get back.

Clio implements exactly the resource-server half. **The authorization
server is your IdP.** There is deliberately no embedded one: an agency
already runs an IdP, an embedded authorization server would be a second
copy of every identity, and it is precisely the component a security review
rejects.

### With `oidc`: one more setting

`IDENTITY_PROVIDER=oidc` already names the issuer and audience. Add the URL
clients reach the endpoint at:

```bash
MCP_PUBLIC_URL=https://clio.agency.gov/mcp
```

That is the RFC 9728 `resource`. Clients always ask the IdP for a token
*for that resource* (RFC 8707), and an IdP that honours the request mints a
token whose audience is that URL — which is accepted, alongside
`OIDC_AUDIENCE`, for IdPs that ignore the resource parameter (Entra ID
among them). Left empty, the URL is derived from `ALLOWED_HOSTS`, and
failing that from each request's `Host` header; a derived value is only
ever advertised, never accepted as an audience.

What happens when a client connects:

1. `POST /mcp` with no token → `401` with
   `WWW-Authenticate: Bearer resource_metadata="https://…/.well-known/oauth-protected-resource/mcp"`
   (plus `scope="…"` if one is required).
2. The client reads that document: `authorization_servers: ["<OIDC_ISSUER>"]`.
   Both `/.well-known/oauth-protected-resource` and the `/mcp`-suffixed form
   are served, unauthenticated, and answer 404 when no authorization server
   applies.
3. The client fetches the IdP's own metadata
   (`/.well-known/oauth-authorization-server` or
   `/.well-known/openid-configuration`), obtains a client id (next section),
   and runs the PKCE authorization-code flow in the browser.
4. It presents the token on every request. The token is verified by the
   **same code path as a browser session** — signature against the JWKS,
   issuer, audience, `exp`, `OIDC_REQUIRED_CLAIMS`, asymmetric algorithms
   only — so the caller *is* that person: private collections scope to
   them, the audit trail names them, and `ADMIN_EMAILS` applies.

### Client registration is the IdP's job

The metadata names no registration endpoint on purpose. The current MCP
spec (2026-07-28) deprecates dynamic client registration and tells clients
to prefer, in order: a pre-registered client id, a Client ID Metadata
Document (the client identifies itself by an HTTPS URL the IdP fetches),
then dynamic registration. Every client that matters accepts a
pre-registered id, so nothing here depends on the IdP supporting more.

| IdP | Zero-touch path | Otherwise |
| --- | --- | --- |
| Keycloak | Anonymous dynamic registration is built in (`registration_endpoint` is advertised). Allow the client's host in the realm's *Client registration → Anonymous access policies → Trusted Hosts*, or hand out an initial access token. | Create a public client with the client's redirect URI; give people its client id. |
| Okta, Auth0 | Dynamic registration where enabled on the tenant; both are adding Client ID Metadata Document support. | An *Application* of type native/SPA (public, PKCE) with the client's redirect URI. |
| Entra ID | None — no dynamic registration. | An *App registration* (public client, PKCE) with the client's redirect URI; set `OIDC_AUDIENCE` to its Application ID URI or client id, since Entra ignores `resource`. |

Where the client id goes: Claude Desktop / claude.ai — *Add custom
connector → Advanced settings*; ChatGPT — the OAuth client fields of the
connector; Claude Code — `claude mcp add --transport http --client-id <id>
[--callback-port <port>] clio https://…/mcp`. Redirect URIs the clients
use (confirm in the client's docs, they change): Claude Code
`http://localhost:<port>/callback` (random port unless `--callback-port`),
claude.ai / Claude Desktop `https://claude.ai/api/mcp/auth_callback`,
ChatGPT `https://chatgpt.com/connector_platform_oauth_redirect`. The hosted
clients connect from Anthropic's and OpenAI's servers, so both the endpoint
and the IdP must be reachable from the internet for them.

### Requiring a scope

```bash
MCP_OAUTH_SCOPE=clio-mcp
```

Then a token must carry that scope (`scope` or `scp` claim, string or
list) to be accepted on `/mcp`, while the same token stays a fine browser
session. It is advertised as `scopes_supported` and in the 401 challenge,
so clients request it; a token that is valid for the app but lacks it gets
`403` with `WWW-Authenticate: Bearer error="insufficient_scope", scope="…"`,
which is the step-up signal the spec defines. Define the scope at the IdP
(a Keycloak client scope, an Entra *Expose an API* scope). Leave it empty
unless you want MCP access to be a separately granted permission.

One consequence worth knowing before you turn it on: a client that
registers itself dynamically asks the IdP for exactly the scope in the
challenge, and Keycloak then gives that client *only* that scope. The
token it mints carries no audience and no email unless the scope itself
provides them, and the app refuses it — correctly. So on Keycloak, put the
audience mapper and the identity-claim mapper on the MCP client scope, not
only on the realm defaults; `scripts/oauth_smoke/keycloak_realm.py` shows
the shape. Pre-registered clients are configured by hand and do not have
this problem.

### A different IdP for `/mcp` only

With `trusted_header` (or no identity provider) the browser identity is not
a bearer JWT, so the app has no authorization server to advertise. If you do
run an OIDC provider, name it for `/mcp` only:

```bash
MCP_OAUTH_ISSUER=https://sso.agency.gov/realms/main
MCP_OAUTH_AUDIENCE=clio-mcp
MCP_OAUTH_JWKS_URL=                                    # optional, skips discovery
MCP_PUBLIC_URL=https://clio.agency.gov/mcp
```

Tokens from that issuer are accepted on `/mcp` and nowhere else, and the
browser identity keeps working beside them. Anything in front of the app
must let `/mcp` and `/.well-known/oauth-protected-resource` through
unauthenticated, so the 401 challenge and the metadata reach the client. Use
the identity claim that matches how people are known to the app (their
email), so a person is the same person on both paths.

### What is refused

Wrong audience, wrong issuer, expired, no `exp`, a signature the JWKS does
not verify, `HS256` even with a known key id, a token for another
resource, a token without the required scope (403, above). At startup:
`MCP_OAUTH_ISSUER` without `MCP_OAUTH_AUDIENCE`, a plaintext issuer,
`MCP_OAUTH_SCOPE` with no authorization server to enforce it, and an
`MCP_PUBLIC_URL` that is not an absolute http(s) URL.

### Checking it

```bash
curl -si -X POST https://clio.agency.gov/mcp | grep -i www-authenticate
curl -s https://clio.agency.gov/.well-known/oauth-protected-resource/mcp
claude mcp add --transport http clio https://clio.agency.gov/mcp
claude mcp login clio          # opens the browser at your IdP
```

Settings → MCP shows the same URL and per-client steps whenever an
authorization server applies. For a full rehearsal against a throwaway
Keycloak — dynamic registration, a pre-registered client, the SDK's
reference client, the scope step-up — see
[scripts/oauth_smoke/README.md](../scripts/oauth_smoke/README.md).

---

## Auditing what agents read

Writes have always been audited. Reads over MCP are not, unless you ask:

```bash
MCP_AUDIT_TOOL_CALLS=true
```

Then every MCP tool call appends an `mcp.tool_call` event: the tool, the
verified identity, the personal token id, the collection, the documents
touched and how many results came back. Export it from Admin → Audit.

Deliberately **not** recorded: passage text, queries, and result contents.
The audit table is read by more people and kept longer than the corpus it
describes, so it must not become a second copy of it.

Retention follows `AUDIT_RETENTION_DAYS` (0 = forever). Expect roughly one
row per tool call — an agent turn is typically several.

---

## Upgrading an existing deployment

What changed in identity handling, and what to check:

- **`oidc`: no silent claim fallback.** Earlier releases used
  `preferred_username`, then `sub`, when a token had no `email`. Those
  tokens are now refused with a 401 naming the claim. If some of your users
  have no email claim, either have the IdP release one, or set
  `OIDC_IDENTITY_FALLBACK_CLAIMS=preferred_username,sub`. Their identity is
  then `preferred_username:<value>`, a new identity: collections they owned
  under the bare value need their owner changed, and `ADMIN_EMAILS` needs the
  prefixed value.
- **`oidc`: `email_verified: false` is refused.** Set
  `OIDC_REQUIRE_EMAIL_VERIFIED=true` as well if your IdP sends the claim.
- **`trusted_header` with `TRUSTED_HEADER_SECRET`: timestamped signatures.**
  The old format keeps working for this release (a warning is logged), except
  under `CLIO_PROFILE=secure`, where it is refused at once. Change the proxy
  to send `X-Forwarded-User-Timestamp` and sign `identity|timestamp`, check
  the hosts' clocks agree, then set `TRUSTED_HEADER_ALLOW_LEGACY_SIGNATURE=false`.
  A secure-profile site that cannot change its proxy first can set it to
  `true` for the transition.
- **Personal MCP tokens expire.** New tokens last at most
  `MCP_TOKEN_MAX_DAYS` (365 days; 90 under the secure profile). Existing
  tokens are untouched and keep working; Settings → MCP marks those longer
  than the limit *Rotate*.

---

## Checklist

Only for deployments using `oidc` or `trusted_header`:

- [ ] `IDENTITY_PROVIDER` set, and the app starts (a refusal names exactly
      what is missing)
- [ ] `OIDC_AUDIENCE` is this app's client id, not a shared or wildcard value
- [ ] `PRIVATE_COLLECTIONS=true` if people should not see each other's sources
- [ ] For `oidc`: every token carries `OIDC_IDENTITY_CLAIM`;
      `OIDC_REQUIRE_EMAIL_VERIFIED=true` if your IdP sends `email_verified`
- [ ] For `trusted_header`: loopback bind or HMAC secret, and the proxy
      strips inbound copies of the identity header
- [ ] With an HMAC secret: the proxy sends the timestamp header and
      `TRUSTED_HEADER_ALLOW_LEGACY_SIGNATURE=false`
- [ ] `MCP_AUDIT_TOOL_CALLS=true` where reads must be accountable
- [ ] `ADMIN_EMAILS` lists identities as this provider reports them (the
      email claim, the certificate CN - whatever `OIDC_IDENTITY_CLAIM` or the
      proxy header actually contains)
- [ ] Or `ADMIN_GROUPS` names a group your sign-in really sends: sign in and
      read `groups` in `GET /api/user/me`
- [ ] With an HMAC secret and a groups header: the proxy signs
      `identity|unix_time|groups`
- [ ] Someone owns offboarding: removing a leaver at the identity provider
      does not revoke their MCP tokens or free their private collections
      ([When someone leaves](#when-someone-leaves))
