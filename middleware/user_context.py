"""Request-scoped user identity for private-collections mode.

Identity is never taken from a client-controlled header. The auth middleware
in main.py verifies the credential (an OIDC bearer JWT or a
proxy-vouched header) and records the result on
``request.state.auth_identity`` - a person's email, the owner of a personal
MCP token for agent clients, or ``None`` for AUTH_PASSWORD callers, who are
authenticated but anonymous.

Two consumers need that identity:

- FastAPI routers, via ``Depends(get_current_user_id)`` — they have the
  Request object.
- Service-layer code with no Request in reach (the chat tool loop, the
  mounted /mcp app's tools, ``deps.get_indexer``) — they read the contextvar,
  which the auth middleware (and the MCP ASGI wrapper) sets per request.

With PRIVATE_COLLECTIONS off, both paths return ``default_user_id`` and
nothing here has any effect — the shared-appliance behaviour is unchanged.
"""

import logging
import time
from contextvars import ContextVar, Token
from typing import Optional

from fastapi import Request

from config import settings

logger = logging.getLogger(__name__)

# None = anonymous (password-authenticated, or private mode off and unset).
_request_user_id: ContextVar[Optional[str]] = ContextVar(
    "clio_request_user_id", default=None
)
_request_identity: ContextVar[Optional[str]] = ContextVar(
    "clio_request_identity", default=None
)

# The groups the sign-in reported for this request, with the identity they
# belong to (services/groups.py). Held as a pair so groups can only ever be
# read back for the person they were issued for.
_request_groups: ContextVar[tuple] = ContextVar("clio_request_groups", default=(None, ()))

# The registered app behind this request, on /api/v1 only (services/api_apps.py).
_request_app: ContextVar[Optional[dict]] = ContextVar("clio_request_app", default=None)

# When this process last recorded each user as seen (monotonic seconds). One
# write per person per interval instead of one per request; the Admin tab's
# "last seen" is as fine as this.
_provisioned_users: dict[str, float] = {}
_PROVISION_EVERY_SECONDS = 600.0
_PROVISIONED_MAX = 20_000


def set_request_app(app: Optional[dict]) -> Token:
    """Bind the registered app making this request."""
    return _request_app.set(app)


def reset_request_app(token: Token) -> None:
    _request_app.reset(token)


def get_request_app() -> Optional[dict]:
    """The registered app making this request, or None for everyone else."""
    return _request_app.get()


def set_request_user(user_id: Optional[str]) -> Token:
    """Bind the verified identity to the current request context."""
    return _request_user_id.set(user_id)


def reset_request_user(token: Token) -> None:
    _request_user_id.reset(token)


def set_request_identity(identity: Optional[str]) -> Token:
    """Bind the verified caller identity for admin checks in every mode."""
    return _request_identity.set(identity)


def reset_request_identity(token: Token) -> None:
    _request_identity.reset(token)


def set_request_groups(identity: Optional[str], groups) -> Token:
    """Bind the caller's groups, as the identity provider reported them."""
    return _request_groups.set((identity, tuple(groups or ())))


def reset_request_groups(token: Token) -> None:
    _request_groups.reset(token)


def get_request_groups(identity: Optional[str]) -> tuple:
    """This request's groups, if ``identity`` is who the request is from.

    Anyone else's name gets nothing: a check made about another person (an
    owner, a share recipient) must never borrow the caller's memberships.
    """
    bound, groups = _request_groups.get()
    if not identity or not bound or identity != bound:
        return ()
    return groups


def get_request_user() -> Optional[str]:
    """The verified identity for the current request, or None if anonymous.

    Only meaningful in private-collections mode; callers gate on
    ``settings.private_collections`` before treating None as anonymous.

    A registered app answers as itself in every mode, so whatever it does (an
    upload, a deletion, tokens spent on an answer) is attributed to that app.
    """
    app = _request_app.get()
    if app is not None:
        return app["actor"]
    if not settings.private_collections:
        return settings.default_user_id
    return _request_user_id.get()


def get_request_identity() -> Optional[str]:
    """The verified identity for this request, independent of collection mode."""
    return _request_identity.get()


def _provision(user_id: str) -> None:
    now = time.monotonic()
    last = _provisioned_users.get(user_id)
    if last is not None and now - last < _PROVISION_EVERY_SECONDS:
        return
    try:
        from services.app_database import app_db

        app_db.upsert_user(user_id)
        if len(_provisioned_users) >= _PROVISIONED_MAX:
            _provisioned_users.clear()
        _provisioned_users[user_id] = now
    except Exception as e:
        logger.warning(f"Could not upsert user {user_id}: {e}")


def get_current_user_id(request: Request) -> Optional[str]:
    """FastAPI dependency: the current user's verified identity.

    Single-user mode: always ``settings.default_user_id``.
    Private-collections mode: the verified identity, or None for
    password-authenticated (anonymous) callers.
    """
    if not settings.private_collections:
        return settings.default_user_id

    identity = getattr(request.state, "auth_identity", None)
    if identity:
        _provision(identity)
        return identity
    return None
