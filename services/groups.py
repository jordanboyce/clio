"""Groups from the identity provider.

Clio keeps no directory of its own. A person's groups are whatever the
site's sign-in said they were on this request: a claim in the OIDC token
(``OIDC_GROUPS_CLAIM``) or a header the authenticating proxy sets
(``TRUSTED_HEADER_GROUPS_NAME``). They decide two things:

  * who is an administrator (``ADMIN_GROUPS``, services/admins.py);
  * who reaches a collection its owner shared with a group
    (services/sharing_service.py).

So adding someone to a group at the IdP is all it takes, and removing them
there takes the access away at their next request, with no restart and
nothing to edit here.

A personal MCP token is the one caller that cannot ask the IdP: it is an
opaque string an agent presents, possibly for months. It uses the groups
seen at its owner's last sign-in while those are no older than
``GROUP_MEMBERSHIP_MAX_AGE_HOURS``, and none after that. Someone removed
from a group therefore loses it over their tokens within that window even
if they never sign in again.

Names are compared ignoring case, which is how Active Directory and most
directories treat them.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# A token listing more groups than this is cut, sorted, so the cut is stable.
MAX_GROUPS = 500
MAX_GROUP_NAME = 256

PERMISSIONS = ("read", "readwrite")
_RANK = {"read": 1, "readwrite": 2}

# How often one person's unchanged groups are written again, which is what
# keeps the "seen at" time fresh for their tokens.
_STORE_EVERY_SECONDS = 300
_STORED_MAX = 50_000
_stored: Dict[str, Tuple[Tuple[str, ...], float]] = {}
_stored_lock = threading.Lock()


def normalize(value: Any) -> Tuple[str, ...]:
    """Group names as this app compares them: trimmed, case-folded, unique, sorted.

    Takes what an IdP sends: a list, or one comma-separated string. A name
    that itself holds a comma (an LDAP distinguished name) only survives in
    a list.
    """
    if isinstance(value, str):
        items = value.split(",")
    elif isinstance(value, (list, tuple, set, frozenset)):
        items = list(value)
    else:
        return ()
    names = set()
    for item in items:
        if isinstance(item, bool) or not isinstance(item, (str, int)):
            continue
        name = str(item).strip().casefold()
        if name and len(name) <= MAX_GROUP_NAME:
            names.add(name)
    return tuple(sorted(names)[:MAX_GROUPS])


def normalize_one(value: Any) -> str:
    """One group name typed by a person, or "" when it is not usable."""
    if not isinstance(value, str):
        return ""
    name = value.strip().casefold()
    return name if name and len(name) <= MAX_GROUP_NAME else ""


def admin_groups() -> Tuple[str, ...]:
    """ADMIN_GROUPS. Separated by semicolons when one is present, so a name
    with commas in it can be listed; otherwise by commas."""
    from config import settings

    spec = settings.admin_groups or ""
    parts = spec.split(";") if ";" in spec else spec.split(",")
    return normalize([p for p in parts])


def source_configured() -> bool:
    """Whether this deployment's sign-in can tell us anyone's groups at all."""
    from config import settings
    from services.identity import active_provider

    provider = active_provider()
    if provider == "oidc":
        return bool((settings.oidc_groups_claim or "").strip())
    if provider == "trusted_header":
        return bool((settings.trusted_header_groups_name or "").strip())
    return False


def source_setting() -> str:
    """The setting an operator turns on to read groups, for messages."""
    from services.identity import active_provider

    return "TRUSTED_HEADER_GROUPS_NAME" if active_provider() == "trusted_header" else "OIDC_GROUPS_CLAIM"


# ── What the IdP last said, kept for personal tokens ────────────────────────


def due(identity: Optional[str], groups: Tuple[str, ...]) -> bool:
    """Whether ``store`` should run for this sign-in. No I/O: the auth
    middleware asks on every request and only spends a thread on a yes."""
    if not identity:
        return False
    now = time.monotonic()
    with _stored_lock:
        last = _stored.get(identity)
        if last is not None and last[0] == groups and now - last[1] < _STORE_EVERY_SECONDS:
            return False
        if len(_stored) >= _STORED_MAX:
            _stored.clear()
        _stored[identity] = (groups, now)
    return True


def store(identity: str, groups: Tuple[str, ...]) -> None:
    from services.app_database import app_db

    try:
        app_db.set_identity_groups(identity, list(groups))
    except Exception as exc:  # noqa: BLE001 - a missed write only ages the copy
        logger.warning("Could not record the groups of %s: %s", identity, exc)
        with _stored_lock:
            _stored.pop(identity, None)


def remembered(identity: Optional[str]) -> Tuple[str, ...]:
    """The groups a personal token inherits from its owner's last sign-in."""
    from config import settings

    max_age = settings.group_membership_max_age_hours
    if not identity or max_age <= 0:
        return ()
    from services.app_database import app_db
    from services.clock import utcnow

    try:
        row = app_db.get_identity_groups(identity)
        if not row:
            return ()
        seen = datetime.fromisoformat(row["seen_at"])
    except Exception as exc:  # noqa: BLE001 - unknown is "no groups", never "all"
        logger.warning("Could not read the groups of %s: %s", identity, exc)
        return ()
    if utcnow() - seen > timedelta(hours=max_age):
        return ()
    return normalize(row["group_names"])


def last_seen(identity: Optional[str]) -> Optional[Dict[str, Any]]:
    """The stored copy as it is, however old, for the Admin tab."""
    if not identity:
        return None
    from services.app_database import app_db

    return app_db.get_identity_groups(identity)


def forget_stored_cache() -> None:
    """Tests only: drop the in-process record of what was written."""
    with _stored_lock:
        _stored.clear()


# ── Collections shared with a group ─────────────────────────────────────────


def stronger(first: Optional[str], second: Optional[str]) -> Optional[str]:
    """The wider of two permissions; either may be None."""
    return max((first, second), key=lambda p: _RANK.get(p or "", 0)) or None


def collection_permission(collection_id: str, groups: Tuple[str, ...]) -> Optional[str]:
    """What membership of ``groups`` grants on a collection, or None."""
    if not groups:
        return None
    from services.app_database import app_db

    mine = set(groups)
    best: Optional[str] = None
    for grant in app_db.list_collection_group_grants(collection_id):
        if grant.get("group_name") in mine:
            best = stronger(best, grant.get("permission"))
    return best


def grants_for(groups: Tuple[str, ...]) -> List[Dict[str, Any]]:
    """Every collection grant that applies to someone in ``groups``."""
    if not groups:
        return []
    from services.app_database import app_db

    return app_db.list_group_grants(list(groups))
