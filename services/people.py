"""The people who use this deployment, and what becomes of their work when they leave.

Clio has no accounts. A person exists here because an identity provider
vouched for them on a request, and what they leave behind is whatever
carries their name: the collections they own, the agent tokens they made, a
suspension. This module gathers those into one list for the Admin tab, and
holds the one operation that list needs: giving a collection to someone else.

Why that operation exists. With PRIVATE_COLLECTIONS nobody but its owner
reaches a private collection, admins included. When the owner leaves, or
their address changes at the identity provider, the collection would be out
of everyone's reach for good.

Why it is narrow. An admin may move a collection to another person only
away from an owner who is suspended. Someone who can still sign in keeps
what is theirs: an admin who wants it has to suspend them first, which the
person and the audit trail both see. The new owner must be someone who has
signed in here, so a mistyped address cannot strand a collection again. A
team collection has no owner to replace. A collection labelled restricted
moves like any other and keeps its label; it still reaches one person only.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class PeopleError(ValueError):
    """Something about the request is wrong; the message says what."""


class NotFound(PeopleError):
    pass


class UnknownPerson(PeopleError):
    """The person named as the new owner has never signed in here."""


class Refused(PeopleError):
    """The request is understood and is not allowed as things stand."""


def _key(identity: Optional[str]) -> str:
    """Identities are compared without case, as suspension compares them."""
    return (identity or "").strip().casefold()


def _is_team(owner: Optional[str]) -> bool:
    from config import settings

    return (owner or "").strip() in ("", settings.default_user_id)


def _known() -> Dict[str, str]:
    """Everyone who has signed in, as ``{key: the identity as it arrived}``."""
    from config import settings
    from services.app_database import app_db

    known: Dict[str, str] = {}
    for row in app_db.list_identity_groups():
        identity = (row.get("identity") or "").strip()
        if identity:
            known.setdefault(_key(identity), identity)
    # The users table wins: its spelling is the one ownership is recorded under.
    for row in app_db.get_all_users():
        identity = (row.get("id") or "").strip()
        if identity and identity != settings.default_user_id:
            known[_key(identity)] = identity
    return known


def resolve(name: Optional[str]) -> Optional[str]:
    """The identity of someone who has signed in here, whatever case ``name`` is in."""
    return _known().get(_key(name)) if _key(name) else None


def _owned_by(identity: str) -> List[Dict[str, Any]]:
    from services.app_database import app_db

    wanted = _key(identity)
    return [
        c for c in app_db.get_all_collections()
        if not _is_team(c.get("owner_id")) and _key(c.get("owner_id")) == wanted
    ]


def _collection_summary(collection: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": collection.get("id"),
        "name": collection.get("name"),
        "document_count": int(collection.get("document_count") or 0),
        "storage_bytes": int(collection.get("storage_bytes") or 0),
        "sensitivity": collection.get("sensitivity"),
        "published": bool(collection.get("published")),
    }


# ── The list ────────────────────────────────────────────────────────────────


def list_people() -> List[Dict[str, Any]]:
    """Everyone this deployment knows of, most recently seen first.

    A person is listed if they have signed in, own a collection, hold a live
    agent token or are suspended. ``last_seen_at`` is when a request last
    carried their identity, to within ten minutes; ``groups`` are the ones
    their last sign-in listed, however old (``groups_seen_at``).
    """
    from config import settings
    from services import mcp_tokens
    from services.admins import is_admin
    from services.app_database import app_db
    from services.groups import normalize

    people: Dict[str, Dict[str, Any]] = {}

    def person(identity: Optional[str]) -> Optional[Dict[str, Any]]:
        key = _key(identity)
        if not key:
            return None
        if key not in people:
            people[key] = {
                "identity": (identity or "").strip(),
                "first_seen_at": None,
                "last_seen_at": None,
                "suspended": False,
                "suspended_at": None,
                "suspended_by": None,
                "suspended_reason": None,
                "admin": False,
                "groups": [],
                "groups_seen_at": None,
                "token_count": 0,
                "token_last_used_at": None,
                "collections": [],
                "collection_count": 0,
                "storage_bytes": 0,
            }
        return people[key]

    for row in app_db.get_all_users():
        if (row.get("id") or "").strip() == settings.default_user_id:
            continue
        entry = person(row.get("id"))
        if entry is not None:
            entry["identity"] = (row.get("id") or "").strip()
            entry["first_seen_at"] = row.get("first_seen_at")
            entry["last_seen_at"] = row.get("last_seen_at")

    for row in app_db.list_identity_groups():
        entry = person(row.get("identity"))
        if entry is None:
            continue
        entry["groups"] = list(row.get("group_names") or [])
        entry["groups_seen_at"] = row.get("seen_at")
        seen = row.get("seen_at")
        if seen and (not entry["last_seen_at"] or seen > entry["last_seen_at"]):
            entry["last_seen_at"] = seen
        if seen and (not entry["first_seen_at"] or seen < entry["first_seen_at"]):
            entry["first_seen_at"] = seen

    for collection in app_db.get_all_collections():
        if _is_team(collection.get("owner_id")):
            continue
        entry = person(collection.get("owner_id"))
        if entry is not None:
            entry["collections"].append(_collection_summary(collection))

    for token in mcp_tokens.list_all_tokens():
        entry = person(token.get("user_id"))
        if entry is None:
            continue
        entry["token_count"] += 1
        used = token.get("last_used_at")
        if used and (not entry["token_last_used_at"] or used > entry["token_last_used_at"]):
            entry["token_last_used_at"] = used

    for row in app_db.list_suspended_identities():
        entry = person(row.get("identity"))
        if entry is not None:
            entry["suspended"] = True
            entry["suspended_at"] = row.get("suspended_at")
            entry["suspended_by"] = row.get("suspended_by")
            entry["suspended_reason"] = row.get("reason") or None

    for entry in people.values():
        entry["collections"].sort(key=lambda c: (-c["storage_bytes"], c["name"] or ""))
        entry["collection_count"] = len(entry["collections"])
        entry["storage_bytes"] = sum(c["storage_bytes"] for c in entry["collections"])
        entry["admin"] = is_admin(entry["identity"], groups=normalize(entry["groups"]))

    return sorted(people.values(), key=lambda p: (p["last_seen_at"] or "", p["identity"]), reverse=True)


# ── Giving a collection to someone else ─────────────────────────────────────


def _require_private() -> None:
    from config import settings

    if not settings.private_collections:
        raise Refused(
            "Collections are open to everyone on this deployment, so none has an owner "
            "to change. Ownership needs PRIVATE_COLLECTIONS."
        )


def _recipient(name: Optional[str], *, instead_of: Optional[str]) -> str:
    """Who a collection may be given to: someone who has signed in, can still
    sign in, and is not the person it is being taken from."""
    from services import governance

    wanted = (name or "").strip()
    if not wanted:
        raise PeopleError("Name the person to give it to.")
    recipient = resolve(wanted)
    if recipient is None:
        raise UnknownPerson(
            f"Nobody called {wanted} has signed in here. Check the address, or ask them "
            "to sign in once and try again."
        )
    if _key(recipient) == _key(instead_of):
        raise Refused(f"{recipient} already owns it.")
    if governance.is_suspended(recipient):
        raise Refused(f"{recipient} is suspended, so they could not open it.")
    return recipient


def _require_suspended(owner: str) -> None:
    from services import governance

    if not governance.is_suspended(owner):
        raise Refused(
            f"{owner} can still sign in, and an admin does not take a collection from "
            "someone who is using it. Suspend them first, or ask them to share it."
        )


def _move(collection: Dict[str, Any], recipient: str, actor: Optional[str]) -> Dict[str, Any]:
    from services import audit
    from services.app_database import app_db

    collection_id = collection["id"]
    previous = app_db.transfer_collection(collection_id, recipient)
    if previous is None:
        raise NotFound(f"Collection '{collection_id}' not found")
    audit.record(
        "collection.transfer", actor=actor, collection_id=collection_id, target=recipient,
        detail={"from": previous, "to": recipient, "name": collection.get("name"),
                "sensitivity": collection.get("sensitivity"), "by_admin": True},
    )
    logger.info("Collection %s moved from %s to %s by %s", collection_id, previous, recipient, actor)
    return {"id": collection_id, "name": collection.get("name"), "from": previous, "to": recipient}


def transfer_collection(collection_id: str, to: Optional[str], *, actor: Optional[str]) -> Dict[str, Any]:
    """Give one collection of a suspended person to someone else."""
    from services.app_database import app_db

    _require_private()
    collection = app_db.get_collection(collection_id)
    if not collection:
        raise NotFound(f"Collection '{collection_id}' not found")
    owner = (collection.get("owner_id") or "").strip()
    if _is_team(owner):
        raise Refused("This is a team collection: it has no owner to replace.")
    recipient = _recipient(to, instead_of=owner)
    _require_suspended(owner)
    return _move(collection, recipient, actor)


def transfer_all(identity: Optional[str], to: Optional[str], *, actor: Optional[str]) -> Dict[str, Any]:
    """Give every collection a suspended person owns to someone else."""
    target = (identity or "").strip()
    if not target:
        raise PeopleError("Name the person whose collections to move.")
    _require_private()
    recipient = _recipient(to, instead_of=target)
    _require_suspended(target)
    moved = [_move(c, recipient, actor) for c in _owned_by(target)]
    return {"identity": target, "transferred_to": recipient, "transferred": moved}


def offboard(
    identity: Optional[str], *, transfer_to: Optional[str] = None, reason: str = "", actor: Optional[str]
) -> Dict[str, Any]:
    """Everything a leaver needs done, in one step.

    Suspends the identity, which also revokes their agent tokens, and, when
    ``transfer_to`` names someone, gives that person every collection the
    leaver owned. The new owner is checked before anything changes, so a
    mistyped address leaves the leaver as they were. Without ``transfer_to``
    their collections stay where they are, reachable by nobody, until an
    admin moves them; ``collections_left`` lists them.
    """
    from services import governance

    target = (identity or "").strip()
    if not target:
        raise PeopleError("Name the person who is leaving.")
    recipient = None
    if (transfer_to or "").strip():
        _require_private()
        recipient = _recipient(transfer_to, instead_of=target)

    already = governance.is_suspended(target)
    tokens_revoked = 0
    if not already:
        tokens_revoked = governance.suspend_user(target, actor=actor, reason=reason)["tokens_revoked"]

    owned = _owned_by(target)
    moved = [_move(c, recipient, actor) for c in owned] if recipient else []
    return {
        "identity": target,
        "suspended": True,
        "already_suspended": already,
        "tokens_revoked": tokens_revoked,
        "transferred_to": recipient,
        "transferred": moved,
        "collections_left": [] if recipient else [{"id": c["id"], "name": c.get("name")} for c in owned],
    }
