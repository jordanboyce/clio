"""Embedded MCP server configuration endpoints."""

import logging
from typing import Optional
from pydantic import BaseModel, Field, StrictBool

from fastapi import Depends, HTTPException, Query, status, Request

from middleware.user_context import get_current_user_id
from services.config_manager import config_manager
from services import mcp_tokens
from services.mcp_server import (
    MCP_CONFIG_FIELDS,
    get_mcp_settings_payload,
)

from fastapi import APIRouter
from api.deps import require_admin

logger = logging.getLogger(__name__)

router = APIRouter()


class MCPTokenRequest(BaseModel):
    name: str = Field("", max_length=200)
    collection_scope: list[str] = Field(default_factory=list, max_length=100)
    can_write: StrictBool = False
    # Days until the token stops working; omit for a non-expiring token.
    expires_in_days: Optional[int] = Field(None, ge=1, le=mcp_tokens.MAX_EXPIRY_DAYS)
    # When true, collection_scope is the ONLY set of collections the token
    # may see over MCP (any sensitivity), not merely a restricted grant.
    allowlist: StrictBool = False
    # Lets agents replace a source a person uploaded. Needs can_write.
    can_overwrite_uploads: StrictBool = False
    # In-enclave trust + hierarchical classification ceiling for air-gapped desktop/agent integrations.
    enclave_trusted: StrictBool = False
    classification_ceiling: str = Field("PUBLIC", max_length=40)


@router.get(
    "/api/mcp/config",
    summary="Get MCP configuration",
    tags=["mcp"],
)
async def get_mcp_config():
    """Get the embedded MCP server configuration."""
    return get_mcp_settings_payload()


@router.get(
    "/api/mcp/catalog",
    summary="Tools, resources and prompts the MCP server exposes",
    tags=["mcp"],
)
async def get_mcp_catalog(user_id: Optional[str] = Depends(get_current_user_id)):
    """What an MCP client will see: every tool with its title, opening
    description, read-only/destructive hints and parameter names; every
    resource URI template; every prompt with its arguments. Built from the
    live server registry so it cannot drift from what /mcp/ advertises."""
    from services.mcp_server import mcp_catalog

    return await mcp_catalog()


@router.get(
    "/api/mcp/health",
    summary="Verify embedded MCP server readiness and live tool catalog",
    tags=["mcp"],
)
async def get_mcp_health(request: Request, user_id: Optional[str] = Depends(get_current_user_id)):
    """Live self-check for the Connect tab so users can confirm MCP is enabled,
    its tool registry responds cleanly, and see how many collections and tools
    are reachable."""
    import time
    from config import settings
    from services import mcp_oauth
    from services.collection_service import collection_service
    from services.mcp_server import mcp_catalog

    t0 = time.perf_counter()
    origin = str(request.base_url).rstrip("/")
    enabled = bool(settings.enable_mcp)
    if not enabled:
        return {
            "ok": False,
            "enabled": False,
            "endpoint": f"{origin}/mcp",
            "legacy_sse_endpoint": f"{origin}/mcp/sse",
            "reason": "MCP server is disabled in settings.",
            "tools_count": 0,
            "resources_count": 0,
            "prompts_count": 0,
            "ask_available": False,
            "oauth_enabled": bool(mcp_oauth.summary(request).get("enabled")),
            "visible_collections": 0,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
        }

    try:
        catalog = await mcp_catalog()
        tools = catalog.get("tools") or []
        resources = catalog.get("resources") or []
        prompts = catalog.get("prompts") or []
        visible = collection_service.get_all_collections(user_id)
        return {
            "ok": True,
            "enabled": True,
            "endpoint": f"{origin}/mcp",
            "legacy_sse_endpoint": f"{origin}/mcp/sse",
            "tools_count": len(tools),
            "resources_count": len(resources),
            "prompts_count": len(prompts),
            "ask_available": any(t.get("name") == "ask" for t in tools),
            "oauth_enabled": bool(mcp_oauth.summary(request).get("enabled")),
            "visible_collections": len(visible),
            "latency_ms": max(1, int((time.perf_counter() - t0) * 1000)),
        }
    except Exception as exc:
        logger.warning(f"MCP health check failed: {exc}")
        return {
            "ok": False,
            "enabled": True,
            "endpoint": f"{origin}/mcp",
            "legacy_sse_endpoint": f"{origin}/mcp/sse",
            "reason": str(exc),
            "tools_count": 0,
            "resources_count": 0,
            "prompts_count": 0,
            "ask_available": False,
            "oauth_enabled": False,
            "visible_collections": 0,
            "latency_ms": max(1, int((time.perf_counter() - t0) * 1000)),
        }


@router.get(
    "/api/mcp/activity",
    summary="Recent MCP calls, for checking that a client is connected",
    tags=["mcp"],
)
async def get_mcp_activity(
    after: int = Query(0, ge=0, description="Return only entries newer than this sequence number"),
    user_id: Optional[str] = Depends(get_current_user_id),
):
    """The last few dozen calls agents made to /mcp: which client, which tool,
    prompt or resource, which collection it targeted, when, and whether it
    failed. Metadata only and held in memory (see services/mcp_activity.py).
    With private collections a person sees only the calls made with their own
    credentials."""
    from config import settings
    from services import mcp_activity

    feed = mcp_activity.recent(
        after=after, identity=user_id, only_own=bool(settings.private_collections),
    )
    return {**feed, "enabled": bool(settings.enable_mcp)}


@router.post(
    "/api/mcp/config",
    summary="Update MCP configuration",
    tags=["mcp"],
)
async def update_mcp_config(updates: dict):
    """Update embedded MCP settings without restarting the app."""
    require_admin("change MCP server settings")
    filtered_updates = {
        key: value
        for key, value in updates.items()
        if key in MCP_CONFIG_FIELDS
    }
    if not filtered_updates:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No MCP configuration fields were provided.",
        )

    result = config_manager.update_config(filtered_updates)
    if not result.get("success"):
        raise HTTPException(
            status_code=422,
            detail="; ".join(result.get("errors") or ["could not save"]),
        )
    return result


# ── Personal MCP access tokens ──────────────────────────────────────────────
# Anyone who can already reach the app mints their own bearer credential for
# headless MCP clients here, instead of hand-editing .env/.mcp.json.
# These endpoints sit behind the normal app auth (account / password), same as
# /api/shares; the token they hand out is separately scoped to /mcp only by
# the auth middleware in main.py.

@router.post(
    "/api/mcp/tokens",
    summary="Create a personal MCP access token",
    tags=["mcp"],
    status_code=status.HTTP_201_CREATED,
)
async def create_mcp_token(body: MCPTokenRequest, user_id: Optional[str] = Depends(get_current_user_id)):
    """Mint a token. The plaintext is returned once and cannot be recovered.

    Body:
        name: label for the device/client
        collection_scope: optional list of *restricted* collection ids this
            token may reach over MCP. Restricted collections are otherwise
            invisible to every MCP client; the scope is the explicit grant.
            Only collections the caller can already access are accepted.
        can_write: optional bool (default false). Lets agents holding this
            token add and update sources via the write_document tool.
        expires_in_days: optional lifetime; the token stops verifying after
            it. At most MCP_TOKEN_MAX_DAYS (400 beyond it). Omitted means that
            maximum, or never expires when MCP_TOKEN_MAX_DAYS is 0.
        allowlist: optional bool (default false). Makes collection_scope the
            only collections the token may see over MCP, whatever their
            sensitivity. Requires a non-empty scope.
        can_overwrite_uploads: optional bool (default false). Lets agents
            holding this token replace a source a person uploaded; without
            it such a replace is refused. Requires can_write.
    """
    from services import audit
    from services.collection_service import collection_service

    name = body.name
    can_write = body.can_write
    raw_scope = body.collection_scope
    visible = {c["id"] for c in collection_service.get_all_collections(user_id) if c.get("id")}
    scope = []
    for cid in raw_scope:
        cid = str(cid).strip()
        if cid and cid not in visible:
            raise HTTPException(status_code=404, detail=f"Collection '{cid}' not found")
        if cid and cid not in scope:
            scope.append(cid)

    if body.enclave_trusted:
        from services import admins
        from config import settings as _settings
        if _settings.private_collections and user_id and not admins.is_admin(user_id):
            raise HTTPException(
                status_code=403,
                detail="Only an administrator may mint an enclave-trusted MCP token.",
            )

    try:
        record = mcp_tokens.generate_token(
            user_id, name, collection_scope=scope or None, can_write=can_write,
            expires_in_days=body.expires_in_days, allowlist=body.allowlist,
            can_overwrite_uploads=body.can_overwrite_uploads,
            enclave_trusted=bool(body.enclave_trusted),
            classification_ceiling=body.classification_ceiling,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    audit.record("mcp_token.create", actor=user_id, target=record.get("id"),
                 detail={"name": record.get("name"), "collection_scope": scope or None,
                         "can_write": can_write, "expires_at": record.get("expires_at"),
                         "allowlist": bool(body.allowlist),
                         "can_overwrite_uploads": bool(body.can_overwrite_uploads),
                         "enclave_trusted": bool(record.get("enclave_trusted")),
                         "classification_ceiling": record.get("classification_ceiling")})
    return record


@router.get(
    "/api/mcp/tokens",
    summary="List my personal MCP access tokens",
    tags=["mcp"],
)
async def list_mcp_tokens(user_id: Optional[str] = Depends(get_current_user_id)):
    """Each token carries ``exceeds_max_lifetime`` when it was minted before
    MCP_TOKEN_MAX_DAYS with a longer (or no) expiry. ``max_days`` is that cap,
    0 for none, so the UI offers only lifetimes the server accepts."""
    return {"tokens": mcp_tokens.list_tokens(user_id), "max_days": mcp_tokens.max_lifetime_days()}


@router.delete(
    "/api/mcp/tokens/{token_id}",
    summary="Revoke a personal MCP access token",
    tags=["mcp"],
)
async def revoke_mcp_token(token_id: str, user_id: Optional[str] = Depends(get_current_user_id)):
    if not mcp_tokens.revoke_token(token_id, user_id):
        raise HTTPException(status_code=404, detail="Token not found")
    from services import audit
    audit.record("mcp_token.revoke", actor=user_id, target=token_id)
    return {"revoked": True}


# ── OAuth 2.1 for MCP clients ───────────────────────────────────────────────
# RFC 9728 protected-resource metadata: the document an MCP client reads
# (from the /mcp 401 challenge, or by probing these well-known paths) to
# learn which authorization server signs people in. Public by design -
# main.py exempts the prefix from auth - and it names the IdP and nothing
# else. 404 when no authorization server applies to /mcp, which is the
# signal the spec gives a client to fall back or ask the user.

@router.get("/.well-known/oauth-protected-resource", include_in_schema=False)
@router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
async def oauth_protected_resource_metadata(request: Request):
    from fastapi.responses import JSONResponse
    from services import mcp_oauth

    document = mcp_oauth.protected_resource_metadata(request)
    if document is None:
        raise HTTPException(
            status_code=404,
            detail="OAuth is not configured for the MCP endpoint. Set IDENTITY_PROVIDER=oidc "
                   "or MCP_OAUTH_ISSUER; see docs/IDENTITY.md.",
        )
    return JSONResponse(
        document,
        headers={
            "Cache-Control": "public, max-age=3600",
            # Browser-hosted MCP clients (an inspector, a web app) fetch this
            # cross-origin before they have any credential; it is public.
            "Access-Control-Allow-Origin": "*",
        },
    )


@router.get(
    "/api/mcp/oauth",
    summary="How OAuth-capable MCP clients connect",
    tags=["mcp"],
)
async def get_mcp_oauth(request: Request):
    """Whether connector-style clients (Claude Desktop, claude.ai, ChatGPT,
    Claude Code without a token) can sign in, and the URL they paste."""
    from services import mcp_oauth

    return mcp_oauth.summary(request)


# Bare /mcp (no trailing slash) is served directly: main.py rewrites the path
# to /mcp/ before routing (see _MCPPathNormalizer there). It used to be a 307
# here, which cost every MCP client a second round-trip per call and broke
# clients that refuse to follow a redirected POST.
