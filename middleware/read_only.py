"""Read-only and admin-disable enforcement middleware for CLIO_PROFILE=public.

When ``READ_ONLY_MODE=true``, anonymous visitors can read collections, view
documents, search, ask questions, and use read-only MCP tools, while every
mutating HTTP request (uploads, deletes, collection edits, config writes,
admin actions) is refused with 403.

When ``ADMIN_UI_ENABLED=false``, all ``/api/admin`` endpoints fail closed with
403 regardless of authentication posture.
"""

from __future__ import annotations

import re

from fastapi import Request
from fastapi.responses import JSONResponse

from config import settings

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# Read-only POST endpoints allowed for anonymous visitors in read-only mode.
_READ_ONLY_POST_PATHS = frozenset({
    "/search",
    "/api/chat",
    "/api/chat/",
    "/api/chat/stream",
    "/api/chat/starters",
    "/api/chat/feedback",
    "/api/research/graph",
    "/api/research/network",
    "/api/research/entities/ego",
    "/mcp",
    "/mcp/",
})

_V1_READ_ONLY_POST_RE = re.compile(r"^/api/v1/collections/[^/]+/(search|ask)$")


def _is_admin_path(path: str) -> bool:
    return path == "/api/admin" or path.startswith("/api/admin/")


def _is_allowed_read_only_post(path: str) -> bool:
    if path in _READ_ONLY_POST_PATHS:
        return True
    if _V1_READ_ONLY_POST_RE.match(path):
        return True
    return False


async def enforce_public_posture(request: Request, call_next):
    """Enforce ADMIN_UI_ENABLED and READ_ONLY_MODE on incoming HTTP requests."""
    path = request.url.path

    if not settings.admin_ui_enabled and _is_admin_path(path):
        return JSONResponse(
            status_code=403,
            content={"detail": "Administration is disabled on this deployment."},
        )

    if settings.read_only_mode:
        method = request.method.upper()
        if method not in _SAFE_METHODS:
            if not (method == "POST" and _is_allowed_read_only_post(path)):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "This Clio deployment is in read-only mode."},
                )

    return await call_next(request)
