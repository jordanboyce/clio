"""Who counts as an administrator.

Two operator lists in the environment name them: ``ADMIN_EMAILS``, a list
of identities, and ``ADMIN_GROUPS``, groups at the identity provider whose
members are admins (services/groups.py). Either is enough. Clio has no
accounts of its own, so both only mean something when the identity comes
from an external provider (OIDC, a trusted proxy) or from an MCP token's
owner. With both empty nobody is an admin, and settings that apply to the
whole deployment stay open only on an open appliance (see
``api.deps.require_admin``).
"""

from __future__ import annotations

from typing import List, Optional, Tuple


def admin_emails() -> List[str]:
    import config

    return [e.strip().lower() for e in (config.settings.admin_emails or "").split(",") if e.strip()]


def admin_groups() -> Tuple[str, ...]:
    from services.groups import admin_groups as configured

    return configured()


def admins_named() -> bool:
    """Whether the operator has named any admin, by identity or by group."""
    return bool(admin_emails() or admin_groups())


def admin_gate_active() -> bool:
    """Whether admin-only endpoints are actually restricted.

    An operator list can only be matched against a verified identity. With
    none configured (the default open appliance) no caller could ever match
    it, so enforcing it would lock the owner out of their own settings; the
    gate applies once an identity provider exists.
    """
    from services.identity import active_provider

    return admins_named() and bool(active_provider())


def is_admin(user_id: Optional[str], groups: Optional[Tuple[str, ...]] = None) -> bool:
    """Whether ``user_id`` is an admin.

    ``groups`` are that person's groups when the caller knows them. Left
    out, the groups bound to this request are used, and only when the
    request is from ``user_id``: asking about anyone else answers from
    ADMIN_EMAILS alone.
    """
    if not user_id:
        return False
    if user_id.strip().lower() in admin_emails():
        return True
    wanted = admin_groups()
    if not wanted:
        return False
    if groups is None:
        from middleware.user_context import get_request_groups

        groups = get_request_groups(user_id)
    return bool(set(wanted) & set(groups))
