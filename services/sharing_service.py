"""Collection sharing service.

Allows users to create shareable links to their indexed collections.
Other users on the same deployment can accept shares and access collections
with read or read-write permissions.
"""

import logging
from typing import Optional, Dict, Any, List
from datetime import timedelta
from services.clock import utcnow

from middleware.user_context import get_request_app
from services.app_database import app_db
from config import settings

logger = logging.getLogger(__name__)


# Typed reasons a share cannot be accepted, so the API can answer with the
# right status instead of a blanket 400. All stay ValueErrors for callers
# that only catch that.
class ShareError(ValueError):
    pass


class ShareNoIdentity(ShareError):
    pass


class ShareNotFound(ShareError):
    pass


class ShareRevoked(ShareError):
    pass


class ShareOwnCollection(ShareError):
    pass


class GroupsUnavailable(ShareError):
    """Sharing with a group on a deployment whose sign-in reports no groups."""


def team_permission(user_id: Optional[str]) -> str:
    """What a caller may do with a team collection (one with no single owner).

    Once an admin list is in force (ADMIN_EMAILS with an identity provider),
    the owner-tier actions — delete, relabel, reindex, export with sources,
    change how it is built — belong to the admins; everyone else contributes
    sources. Without one (a one-person install, a shared password) there is
    nobody to hand them to, so every caller keeps them.
    """
    from services.admins import admin_gate_active, is_admin

    if not admin_gate_active() or is_admin(user_id):
        return "owner"
    return "readwrite"


class SharingService:
    """Manages collection sharing between users."""

    def create_share(
        self,
        collection_id: str,
        owner_id: str,
        permission: str = "read",
        expires_days: Optional[int] = None,
        invited_email: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Create a share link for a collection.

        Args:
            collection_id: Collection to share
            owner_id: User creating the share (must own the collection)
            permission: 'read' or 'readwrite'
            expires_days: Optional expiry in days (None = never expires)
            invited_email: Address this share was emailed to, recorded so
                revoking it can also withdraw the recipient's edge admission

        Returns:
            Share details including the share token
        """
        # Verify ownership
        collection = app_db.get_collection(collection_id)
        if not collection:
            raise ValueError(f"Collection {collection_id} not found")
        if collection.get("owner_id") != owner_id:
            raise PermissionError("Only the collection owner can create shares")

        # A restricted collection is the one label that is a boundary rather
        # than a hint: it never leaves its owner by share link. Re-label it
        # first if sharing is really intended.
        from services.governance import is_restricted

        if is_restricted(collection):
            raise PermissionError(
                "This collection is labelled restricted and cannot be shared. "
                "Change its sensitivity label first if sharing is intended."
            )

        expires_at = None
        if expires_days:
            expires_at = (utcnow() + timedelta(days=expires_days)).isoformat()

        share_id = app_db.create_share(
            collection_id=collection_id,
            owner_id=owner_id,
            permission=permission,
            expires_at=expires_at,
            invited_email=invited_email,
        )

        logger.info(f"Created share {share_id} for collection {collection_id} (permission={permission})")

        return {
            "share_id": share_id,
            "collection_id": collection_id,
            "permission": permission,
            "expires_at": expires_at,
            "invited_email": invited_email,
        }

    def accept_share(self, share_token: str, user_id: str) -> Dict[str, Any]:
        """Accept a share link.

        Args:
            share_token: The share ID/token from the share link
            user_id: User accepting the share

        Returns:
            Accepted share details
        """
        if not user_id:
            raise ShareNoIdentity(
                "Accepting a share needs an identity — sign in with your "
                "account rather than the shared password."
            )
        share = app_db.get_share(share_token)
        if not share:
            raise ShareNotFound("Share link not found")
        if not share.get("is_active"):
            raise ShareRevoked("Share link has expired or been revoked")
        if share["owner_id"] == user_id:
            raise ShareOwnCollection("Cannot accept your own share")

        # Auto-provision user
        app_db.upsert_user(user_id)

        app_db.accept_share(share_token, user_id)

        collection = app_db.get_collection(share["collection_id"])
        # Only a prefix: the token is the credential.
        logger.info(f"User {user_id} accepted share {share_token[:6]}… for collection {share['collection_id']}")

        return {
            "share_id": share_token,
            "collection_id": share["collection_id"],
            "collection_name": collection["name"] if collection else "Unknown",
            "permission": share["permission"],
            "owner_id": share["owner_id"],
        }

    def get_shares_for_collection(self, collection_id: str, owner_id: str) -> List[Dict[str, Any]]:
        """List active shares for a collection.

        Args:
            collection_id: Collection ID
            owner_id: Must be the collection owner

        Returns:
            List of share details
        """
        collection = app_db.get_collection(collection_id)
        if not collection or collection.get("owner_id") != owner_id:
            raise PermissionError("Only the collection owner can view shares")

        return app_db.get_shares_for_collection(collection_id)

    def revoke_share(self, share_id: str, owner_id: str) -> Dict[str, Any]:
        """Revoke a share link.

        Args:
            share_id: Share to revoke
            owner_id: Must be the share owner

        Returns:
            The revoked share, so the caller can withdraw any edge admission
            that was granted for its invited address.
        """
        share = app_db.get_share(share_id)
        if not share:
            raise ValueError("Share not found")
        if share["owner_id"] != owner_id:
            raise PermissionError("Only the share creator can revoke it")

        app_db.revoke_share(share_id)
        logger.info(f"Revoked share {share_id}")
        return share

    def revoke_all_shares(self, collection_id: str) -> List[Dict[str, Any]]:
        """Revoke every active share of a collection; return the revoked ones.

        For a collection labelled restricted: the access check already stops
        honouring its shares, and revoking them keeps a later relabel from
        quietly bringing them back. The caller has checked ownership.
        """
        shares = app_db.get_shares_for_collection(collection_id)
        for share in shares:
            app_db.revoke_share(share["id"])
        if shares:
            logger.info(f"Revoked {len(shares)} share(s) of restricted collection {collection_id}")
        return shares

    # ── Sharing with a group ─────────────────────────────────

    def _owned_for_groups(self, collection_id: str, owner_id: Optional[str]) -> Dict[str, Any]:
        collection = app_db.get_collection(collection_id)
        if not collection:
            raise ValueError(f"Collection {collection_id} not found")
        if not owner_id or collection.get("owner_id") != owner_id:
            raise PermissionError("Only the collection owner can share it with a group")
        return collection

    def get_group_grants(self, collection_id: str, owner_id: Optional[str]) -> List[Dict[str, Any]]:
        """The groups a collection is shared with. Owner only."""
        self._owned_for_groups(collection_id, owner_id)
        return app_db.list_collection_group_grants(collection_id)

    def set_group_grant(
        self, collection_id: str, owner_id: Optional[str], group_name: str, permission: str = "read"
    ) -> Dict[str, Any]:
        """Share a collection with everyone in a group, or change what they may do.

        Nobody accepts anything: a person in the group reaches the collection
        at their next request, and stops reaching it when the identity
        provider stops listing them in the group.
        """
        from services import groups as group_service

        if not settings.private_collections:
            # Without private collections everyone already reaches everything,
            # so a group share would record a boundary that does not exist.
            raise GroupsUnavailable(
                "Collections are open to everyone on this deployment, so there is "
                "nothing to share with a group. Group shares need PRIVATE_COLLECTIONS."
            )
        collection = self._owned_for_groups(collection_id, owner_id)
        if not group_service.source_configured():
            raise GroupsUnavailable(
                "This deployment does not read groups from its sign-in, so a group "
                f"share would reach nobody. An administrator can set {group_service.source_setting()}."
            )
        name = group_service.normalize_one(group_name)
        if not name:
            raise ShareError("Give the group's name as your identity provider lists it.")
        if permission not in group_service.PERMISSIONS:
            raise ShareError("permission must be 'read' or 'readwrite'")

        from services.governance import is_restricted

        if is_restricted(collection):
            raise PermissionError(
                "This collection is labelled restricted and cannot be shared. "
                "Change its sensitivity label first if sharing is intended."
            )
        grant = app_db.set_collection_group_grant(collection_id, name, permission, owner_id)
        logger.info(f"Shared collection {collection_id} with group {name!r} (permission={permission})")
        return grant

    def remove_group_grant(self, collection_id: str, owner_id: Optional[str], group_name: str) -> bool:
        """Stop sharing a collection with a group. False when it was not shared."""
        from services import groups as group_service

        self._owned_for_groups(collection_id, owner_id)
        removed = app_db.remove_collection_group_grant(collection_id, group_service.normalize_one(group_name))
        if removed:
            logger.info(f"Stopped sharing collection {collection_id} with group {group_name!r}")
        return removed

    def revoke_all_group_grants(self, collection_id: str) -> List[Dict[str, Any]]:
        """Drop every group a collection is shared with; return what was dropped.

        The counterpart of ``revoke_all_shares`` for a collection labelled
        restricted. The caller has checked ownership.
        """
        grants = app_db.list_collection_group_grants(collection_id)
        if grants:
            app_db.remove_collection_group_grants(collection_id)
            logger.info(f"Removed {len(grants)} group share(s) of restricted collection {collection_id}")
        return grants

    def check_collection_access(self, collection_id: str, user_id: Optional[str]) -> Optional[str]:
        """Check if a user has access to a collection.

        Returns the permission level: 'owner', 'readwrite', 'read', or None.
        With private collections off, always returns 'owner' (shared appliance:
        everyone sees everything).

        With private collections on:
          - Team collections (owner_id empty or "default" — everything created
            before the mode existed, plus anything created by anonymous
            password callers) grant every caller ``team_permission``: 'owner'
            when no admin list is in force, otherwise 'owner' for an admin and
            'readwrite' (contributor) for everyone else.
          - The recorded owner gets 'owner'.
          - A collection labelled restricted grants nothing else: shares and
            publication stop counting (see governance.is_restricted).
          - A published collection grants 'read' to everyone else: it has been
            reviewed and released, so the whole deployment can search it and
            reach it over MCP, but only its owner decides how it is built.
            Publishing is what makes a collection reachable *and* safe from
            edits; it is refused on team collections precisely because those
            have no single owner to keep that authority (see api/collections).
          - An accepted share grants its 'read'/'readwrite' permission.
          - So does membership of a group the owner shared it with, for a
            caller whose sign-in lists that group (services/groups.py).
          - Anonymous callers (user_id None) reach team and published
            collections only.

        A registered app (services/api_apps.py) is the exception to all of
        that, in every mode: its admin-set allowlist is the whole answer. It
        never owns anything, so it can add and remove sources at most, and can
        never change how a collection is built.
        """
        app = get_request_app()
        if app is not None:
            if collection_id not in app["collections"]:
                return None
            return "readwrite" if app["can_write"] else "read"

        if not settings.private_collections:
            return "read" if settings.read_only_mode else "owner"

        collection = app_db.get_collection(collection_id)
        if not collection:
            return None

        owner = (collection.get("owner_id") or "").strip()
        if owner in ("", settings.default_user_id):
            return team_permission(user_id)

        if user_id and owner == user_id:
            return "owner"

        # Restricted never leaves its owner: an existing share or an earlier
        # publication stops granting anything the moment the label is set.
        from services.governance import is_restricted

        if is_restricted(collection):
            return None

        # A share is the stronger grant (it can carry write), so it wins over
        # the blanket read that publishing gives everyone. A collection shared
        # with a group the caller is in counts the same way, and where both
        # apply the wider one holds.
        share = app_db.check_share_access(collection_id, user_id) if user_id else None
        if user_id:
            from middleware.user_context import get_request_groups
            from services import groups as group_service

            share = group_service.stronger(
                share, group_service.collection_permission(collection_id, get_request_groups(user_id))
            )
        if share:
            return share

        if collection.get("published"):
            return "read"

        return None


# Global instance
sharing_service = SharingService()
