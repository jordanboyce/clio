"""
Clio — privacy-focused document indexing, grounded chat, and MCP access.

This module only assembles the app: middleware, lifespan, routers, and
frontend serving. Endpoints live in `api/` (one router module per domain);
business logic lives in `services/`.
"""

import asyncio
import base64
import logging
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from config import settings
from services.indexer_manager import indexer_manager
from services.reindex_service import reindex_service
from services.mcp_server import embedded_mcp_app, mcp_server_lifespan
from api import deps
from services import api_apps, api_docs, log_format
from services import identity as identity_service
from services import mcp_server
from api.v1 import v1_app
from api import (
    admin,
    apps,
    artifacts,
    bootstrap,
    chat,
    collections,
    custom_file_types,
    documents,
    expertise,
    finance,
    governance,
    llamacpp,
    mcp,
    pra,
    research,
    research_portfolio,
    search,
    sharing,
    system,
    tasks,
    workbench,
)

log_format.configure(settings.log_format, settings.log_level)
logger = logging.getLogger(__name__)


# ── Security posture ────────────────────────────────────────────────────────
# The app has no authentication unless AUTH_PASSWORD or an identity provider
# is set, and every route —
# search, upload, delete, chat on your provider keys, the whole /mcp tool
# surface — is reachable by anyone who can open a socket to it. So the two
# settings that decide who can open that socket are checked before we serve.

_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost"}


def _check_security_posture() -> None:
    """Refuse or warn on configurations that promise more safety than we deliver.

    Raises:
        RuntimeError: multi-user mode is requested. Ownership is enforced on
            collection metadata only — search, documents, chat and MCP all take
            a collection_id and never check it — so the flag would advertise an
            isolation boundary that does not exist. See docs/DEPLOYMENT.md.
    """
    # These strings stay ASCII-only: they surface on consoles (Windows cp1252,
    # Docker logs) where an em-dash renders as mojibake.
    if settings.enable_multi_user:
        raise RuntimeError(
            "ENABLE_MULTI_USER is not supported. The flag only filtered the "
            "collection LIST - search, document retrieval, chat and the /mcp "
            "tools accept any collection_id without an ownership check, so it "
            "never isolated anything. Remove ENABLE_MULTI_USER. For per-person "
            "collections with enforced ownership, set PRIVATE_COLLECTIONS=true "
            "behind your own identity provider - see docs/IDENTITY.md."
        )

    # Identity source (your own OIDC provider, or an
    # authenticating reverse proxy). Validated whether or not private
    # collections are on: a deployment that configured an identity source at
    # all should learn immediately that it is wrong.
    from services import identity as identity_service

    identity_service.validate_config()

    from services import secret_box

    secret_box.validate_config()

    if settings.auth_require_identity and not identity_service.active_provider():
        raise RuntimeError(
            "AUTH_REQUIRE_IDENTITY requires a verified identity source. Set "
            "IDENTITY_PROVIDER to oidc or trusted_header. See docs/IDENTITY.md."
        )

    if settings.private_collections and not identity_service.active_provider():
        raise RuntimeError(
            "PRIVATE_COLLECTIONS requires a verified identity source. Clio has "
            "no accounts of its own, so set IDENTITY_PROVIDER to oidc "
            "(OIDC_ISSUER + OIDC_AUDIENCE - your own IdP) or trusted_header "
            "(an authenticating reverse proxy). Without one, ownership would be "
            "enforced against an identity anyone can forge, which is the "
            "half-boundary this app refuses to ship. For a personal or "
            "small-team install, set PRIVATE_COLLECTIONS=false. See "
            "docs/IDENTITY.md."
        )

    # The secure profile turns the warnings below into refusals: a deployment
    # that declared itself hardened must not come up in a weaker shape.
    from services import readiness

    problems = readiness.secure_profile_errors()
    if problems:
        raise RuntimeError(
            "CLIO_PROFILE=secure refuses to start:\n  - " + "\n  - ".join(problems) +
            "\nFix these, or run with CLIO_PROFILE=standard. See docs/SECURE_PROFILE.md."
        )

    public_problems = readiness.public_profile_errors()
    if public_problems:
        raise RuntimeError(
            "CLIO_PROFILE=public refuses to start:\n  - " + "\n  - ".join(public_problems) +
            "\nFix these, or run with CLIO_PROFILE=standard."
        )

    # Deployment default LLM (on-prem private endpoints). A typo here would
    # otherwise surface as a failed chat hours later, on someone else's
    # screen, so it fails at startup like the other deployment-shape flags.
    if settings.ai_provider:
        from config import ALL_AI_PROVIDERS
        if settings.ai_provider not in ALL_AI_PROVIDERS:
            raise RuntimeError(
                f"AI_PROVIDER={settings.ai_provider!r} is not a provider this "
                f"app knows. Use one of: {', '.join(ALL_AI_PROVIDERS)}."
            )
        if settings.ai_provider == "openai_compatible" and not settings.ai_base_url:
            raise RuntimeError(
                "AI_PROVIDER=openai_compatible needs AI_BASE_URL - the "
                "OpenAI-style endpoint to call, e.g. "
                "http://vllm.internal:8000/v1. See docs/ONPREM.md."
            )
        logger.info(
            "Deployment AI provider: %s%s%s",
            settings.ai_provider,
            f" at {settings.ai_base_url}" if settings.ai_base_url else "",
            f" (model {settings.ai_model})" if settings.ai_model else "",
        )

    # Which model endpoints a chat request may name. Unset, this follows the
    # bind (services/ai_service.allowed_base_urls), so the line says what it
    # decided and why.
    from services.ai_service import allowed_base_urls_log_line

    logger.info(allowed_base_urls_log_line(settings))

    # Inside Docker HOST is always 0.0.0.0; readiness also looks at the
    # published interface (BIND_ADDRESS) so a loopback-only container does
    # not warn about a network it is not on.
    if readiness.reachable_beyond_host(settings) and not readiness.auth_gate(settings):
        if settings.read_only_mode and not settings.admin_ui_enabled:
            logger.info(
                "Public read-only posture active on %s (CLIO_PROFILE=%s): anonymous visitors "
                "may search and ask within per-IP rate limits and daily token budget; writes "
                "and admin UI are disabled.",
                settings.host,
                settings.clio_profile,
            )
        else:
            logger.warning(
                "SECURITY: bound to %s (reachable from the network) with no "
                "authentication requirement set. Anyone who can reach this port can read, "
                "modify and delete every document, and spend your AI provider "
                "credits. Set AUTH_PASSWORD (python scripts/setup.py --password), set "
                "IDENTITY_PROVIDER with AUTH_REQUIRE_IDENTITY=true (IDENTITY_PROVIDER alone "
                "turns nobody away), or set HOST=127.0.0.1 to bind loopback only. See "
                "docs/DEPLOYMENT.md.",
                settings.host,
            )

    from config import MIN_AUTH_PASSWORD_LENGTH

    if settings.auth_password and len(settings.auth_password) < MIN_AUTH_PASSWORD_LENGTH:
        logger.warning(
            "SECURITY: AUTH_PASSWORD is shorter than %d characters, so it can be guessed. Set a "
            "longer one (python scripts/setup.py --password generates one). The secure profile "
            "refuses to start with it.",
            MIN_AUTH_PASSWORD_LENGTH,
        )

    if settings.cors_allow_origins.strip() == "*" and not readiness.auth_gate(settings):
        logger.warning(
            "SECURITY: CORS_ALLOW_ORIGINS=* with no authentication requirement set. Any web "
            "page the user visits can read this API from their browser and "
            "exfiltrate indexed documents. List the origins that need access "
            "instead."
        )


def _refuse_newer_databases() -> None:
    """Stop before anything opens a collection a newer Clio wrote.

    app.db is checked when it is opened, at import (services/app_database.py);
    collection databases open lazily, so a newer one would otherwise surface
    as a failing search later. Read-only: nothing is migrated or stamped here.
    """
    from services.collection_service import collection_service
    from services.schema_versions import METADATA_SCHEMA_VERSION, NewerSchemaError, is_newer, \
        newer_message, read_version

    for db_path in sorted(collection_service.base_dir.glob("*/indexes/metadata.db")):
        found = read_version(db_path)
        if found and is_newer(found, METADATA_SCHEMA_VERSION):
            raise NewerSchemaError(newer_message(
                "The collection database", db_path, found, METADATA_SCHEMA_VERSION))


def _log_renamed_settings() -> None:
    """Name each pre-R9 setting still in use, so an operator renames it
    before the old spelling is dropped. The value itself is honoured."""
    from config import legacy_setting_names

    for old, new in legacy_setting_names():
        logger.warning("%s is the old name of %s; it still works for now, but rename it.", old, new)


def _size_worker_pools() -> None:
    """Give both thread pools WORKER_THREADS slots.

    Every MCP tool and the sync endpoints run in a worker thread so the event
    loop stays free to accept connections; how many run at once is decided
    here, not by Python's CPU-count defaults (asyncio: min(32, cpus + 4),
    anyio: 40). One number for both so capacity planning has one knob
    (docs/DEPLOYMENT.md, "Capacity & scaling").
    """
    size = max(4, int(settings.worker_threads))
    from concurrent.futures import ThreadPoolExecutor

    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(max_workers=size, thread_name_prefix="clio-worker")
    )
    try:
        import anyio.to_thread

        anyio.to_thread.current_default_thread_limiter().total_tokens = size
    except Exception as e:  # noqa: BLE001 - anyio internals; the asyncio pool still applies
        logger.warning(f"Could not resize the anyio worker pool: {e}")
    logger.info(f"Worker threads: {size}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan manager - initialize and cleanup services."""
    async with mcp_server_lifespan():
        logger.info("Initializing Clio API...")
        from services import airgap as _airgap

        _airgap.activate_if_enabled(settings)
        _refuse_newer_databases()
        _log_renamed_settings()
        _size_worker_pools()

        # Jobs do not survive the process that ran them, but their rows do.
        # Reconcile before anything can enqueue work, so a restart mid-index
        # does not leave a job that shows as running forever and blocks the
        # collection it was indexing into.
        from services.upload_service import upload_service
        upload_service.recover_orphaned_jobs()
        # Reports being written when the process stopped (E7).
        from services import artifact_jobs
        from services.collection_service import collection_service
        artifact_jobs.fail_interrupted(collection_service.base_dir)

        # Credentials saved by a version that stored them in plain text.
        from services.app_database import app_db
        sealed = app_db.seal_stored_secrets()
        if sealed:
            logger.info(f"Encrypted {sealed} stored credentials")

        # Get the embedding model ready in the background with visible
        # progress (GET /api/embedding/status) instead of blocking startup on
        # a download; the job opens the default collection once the model is
        # loaded. Skipped under pytest or CLIO_SKIP_EMBEDDING_WARMUP=1, in
        # which case the default indexer is pre-loaded inline as before.
        from services.embedding_status import embedding_status
        if not embedding_status.warm_on_startup():
            logger.info("Loading default collection indexer...")
            try:
                default_indexer = indexer_manager.get_indexer("default")
                total_chunks = default_indexer.vector_store.get_total_chunks()
                logger.info(f"Default collection indexed chunks: {total_chunks}")
            except Exception as e:
                logger.warning(f"Could not load default indexer: {e}")

        # Set up reload callback for re-indexing service (collection-aware)
        def reload_indexer(collection_id: str = "default"):
            """Rebuild an indexer after re-indexing.

            A rebuild (not a reload) so that a re-index run under a newly
            chosen embedding provider — different vector dimension — swaps
            in cleanly instead of failing the old store's dimension check.
            """
            try:
                logger.info("=" * 60)
                logger.info(f"RELOAD CALLBACK TRIGGERED for collection: {collection_id}")
                logger.info("=" * 60)

                indexer_manager.rebuild_indexer(collection_id)

                stats = indexer_manager.get_collection_stats(collection_id)
                logger.info(f"Reload complete. Collection {collection_id} indexed chunks: {stats['total_chunks']}")
                logger.info("=" * 60)

            except Exception as e:
                logger.error(f"RELOAD FAILED for collection {collection_id}: {e}", exc_info=True)

        reindex_service.reload_callback = reload_indexer

        deps.mark_initialized()

        # Retention sweeps for the unbounded log tables (search_history
        # stores result snippets; chat_usage grows per turn). First run is
        # delayed past startup, then daily.
        from services.retention import retention_loop
        retention_task = asyncio.create_task(retention_loop())

        # Watched sources (folders and git repositories) re-sync on their own
        # and raise Updates; a no-op until someone turns Watch on.
        from services.source_watcher import watcher_loop
        watcher_task = asyncio.create_task(watcher_loop())

        # Collections nobody is using give their vectors' memory back.
        from services.indexer_manager import index_unload_loop
        index_unload_task = asyncio.create_task(index_unload_loop())

        # B11: pay the first request's one-time costs (route state, the
        # native file picker check) here, before anyone is waiting on them.
        from api.bootstrap import warm_startup_paths
        await asyncio.to_thread(warm_startup_paths, app)

        logger.info("Clio API ready")
        logger.info(f"Data directory: {settings.data_dir}")
        logger.info(f"Embedded MCP server: {'enabled' if settings.enable_mcp else 'disabled'}")

        yield

        # Cleanup on shutdown
        logger.info("Shutting down Clio API...")
        retention_task.cancel()
        watcher_task.cancel()
        index_unload_task.cancel()
        reindex_service.request_shutdown()
        try:
            from services.research import jobs as research_jobs
            await asyncio.to_thread(research_jobs.request_shutdown, 3.0)
        except Exception as e:
            logger.warning(f"Failed to drain Library jobs during shutdown: {e}")
        try:
            from services.llamacpp_service import llamacpp_manager
            await asyncio.to_thread(llamacpp_manager.shutdown)
        except Exception as e:
            logger.warning(f"Failed to stop managed llama-server during shutdown: {e}")
        await asyncio.to_thread(upload_service.request_shutdown, 5.0)
        indexer_manager.save_all()
        logger.info("Shutdown complete")


_check_security_posture()

from services import provenance as _provenance  # noqa: E402

app = FastAPI(
    title="Clio API",
    description=(
        "Clio, named for the Muse of history: index your own documents and data, "
        "ask questions answered with citations, and give the same knowledge to AI "
        "agents over MCP. The record remembers."
    ),
    version=_provenance.version(),
    license_info={"name": _provenance.LICENSE, "url": f"{_provenance.SOURCE_URL}/blob/master/LICENSE"},
    lifespan=lifespan,
    # Served below from local files: the defaults load Swagger UI from a CDN.
    docs_url=None,
    redoc_url=None,
)


# The search model may be unreachable behind a firewall or not installed;
# that is a 503 with the reason, not a 500, and it never hides the rest of
# the app (see services.embedder.DeferredEmbeddingService).
from services.embedder import EmbeddingUnavailable  # noqa: E402


async def _embedding_unavailable(request, exc: EmbeddingUnavailable):
    return JSONResponse(
        status_code=503,
        content={
            "detail": f"The search model is not available yet: {exc}",
            "code": "embedding_unavailable",
        },
        headers={"Retry-After": "20"},
    )


from services.db_backend import DatabaseBusy  # noqa: E402


async def _database_busy(request, exc: DatabaseBusy):
    logger.warning(f"Refused {request.method} {request.url.path}: {exc}")
    return JSONResponse(
        status_code=503,
        content={"detail": "The server is busy. Try again shortly.", "code": "database_busy"},
        headers={"Retry-After": "5"},
    )


from fastapi.exception_handlers import http_exception_handler as _default_http_exception_handler  # noqa: E402
from starlette.exceptions import HTTPException as _StarletteHTTPException  # noqa: E402


# D7: one error envelope across the main API: {detail, code, request_id}.
# `code` is stable for a client to branch on; `request_id` finds the request
# in the server log and is on the X-Request-ID header too.
_ERROR_CODES = {
    400: "bad_request", 401: "unauthenticated", 403: "forbidden", 404: "not_found",
    405: "method_not_allowed", 409: "conflict", 410: "gone", 413: "too_large",
    415: "unsupported_media_type", 422: "invalid", 429: "rate_limited", 500: "internal_error",
    502: "upstream_error", 503: "unavailable", 504: "upstream_timeout",
}
# A failure upstream (a model provider, a catalogue, a mirror) or in the
# server itself: its raw text can carry an internal address, a path or a
# provider's error body, so it goes to the log, and the caller gets a fixed
# sentence that says retrying is safe.
_REDACTED_STATUSES = (500, 502, 504)


def _request_id(request) -> str:
    return getattr(request.state, "request_id", None) or "-"


def _reason_visible() -> bool:
    """Whether this caller reads a server failure's own text: an identified
    admin, or anyone on a one-person install (no password, no identity
    provider). A password-only deployment is shared by everyone who knows the
    password, so there it goes to the log only."""
    from api.deps import require_admin

    if (settings.auth_password or "").strip() and not (settings.identity_provider or "").strip():
        return False
    try:
        require_admin("see the reason for a server error")
        return True
    except HTTPException:
        return False


def _fixed_reason(status: int, request_id: str) -> str:
    if status == 500:
        return (f"Something went wrong on the server. An admin can find the details in the server log "
                f"under request {request_id}.")
    return (f"A service this needed (a model provider or another server) did not answer as expected. "
            f"Retrying is safe. An admin can find the details in the server log under request {request_id}.")


def _envelope(request, status: int, detail, code: str = None, headers=None) -> JSONResponse:
    rid = _request_id(request)
    if isinstance(detail, dict) and not code:
        code = detail.get("code")
    response = JSONResponse(
        status_code=status,
        content={"detail": detail, "code": code or _ERROR_CODES.get(status, "error"), "request_id": rid},
        headers=headers,
    )
    response.headers.setdefault("X-Request-ID", rid)
    return response


async def _http_exception(request, exc: _StarletteHTTPException):
    """Every HTTPException in the one envelope. A 500, 502 or 504's text is
    for whoever runs the server (see _reason_visible); other statuses keep
    their detail, which is about the caller's own request or names the
    upstream on purpose."""
    if exc.status_code in (204, 304):
        return await _default_http_exception_handler(request, exc)
    detail = exc.detail
    if exc.status_code in _REDACTED_STATUSES and not _reason_visible():
        rid = _request_id(request)
        logger.error(f"{exc.status_code} on {request.method} {request.url.path} rid={rid}: {exc.detail}")
        detail = _fixed_reason(exc.status_code, rid)
    return _envelope(request, exc.status_code, detail, headers=getattr(exc, "headers", None))


from fastapi.exceptions import RequestValidationError  # noqa: E402
from fastapi.encoders import jsonable_encoder  # noqa: E402


async def _validation_error(request, exc: RequestValidationError):
    """FastAPI's 422 list, in the envelope (the list stays under detail)."""
    return _envelope(request, 422, jsonable_encoder(exc.errors()), code="invalid")


async def _unhandled(request, exc: Exception):
    """D7: an exception no route handled. Before this it was a plain-text
    500 with no request id and none of the security headers (the request
    middleware re-raises before setting them); now it is the envelope, with
    both, and the reason in the log."""
    from middleware import security_headers

    rid = _request_id(request)
    logger.exception(f"Unhandled error on {request.method} {request.url.path} rid={rid}")
    detail = f"{type(exc).__name__}: {exc}" if _reason_visible() else _fixed_reason(500, rid)
    response = _envelope(request, 500, detail, code="internal_error")
    try:
        security_headers.apply(request, response)
    except Exception:  # noqa: BLE001 - the error answer must still go out
        pass
    return response


# A mounted app handles its own exceptions, so /api/v1 needs them registered too.
for _target in (app, v1_app):
    _target.add_exception_handler(EmbeddingUnavailable, _embedding_unavailable)
    _target.add_exception_handler(DatabaseBusy, _database_busy)
# Not on /api/v1: that surface has its own error envelope (api/v1.py), which is
# part of the published contract.
app.add_exception_handler(_StarletteHTTPException, _http_exception)
app.add_exception_handler(RequestValidationError, _validation_error)
app.add_exception_handler(Exception, _unhandled)


# CORS: origins come from CORS_ALLOW_ORIGINS (comma-separated). Empty — the
# default — installs no CORS middleware at all, so the same-origin policy keeps
# other sites from reading responses. The bundled frontend is same-origin and
# the Vite dev server proxies to the backend, so neither needs an exception;
# non-browser clients (MCP, curl, SDKs) are unaffected by CORS entirely.
# Credentialed cross-origin requests are allowed only for explicitly listed
# origins — wildcard + credentials would make Starlette echo any Origin back,
# letting arbitrary web pages drive the API with the browser's stored
# credentials.
_cors_origins = [o.strip() for o in settings.cors_allow_origins.split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=_cors_origins != ["*"],
        allow_methods=["*"],
        allow_headers=["*"],
    )


# ── Upload size ─────────────────────────────────────────────────────────────
# Innermost of the request checks, so auth and rate limiting answer first; it
# refuses an oversized document upload before the body is spooled.
from middleware.upload_limit import UploadSizeLimit as _UploadSizeLimit

app.add_middleware(_UploadSizeLimit)


# ── Rate limiting ───────────────────────────────────────────────────────────
# Registered BEFORE the auth block on purpose: Starlette runs the last-added
# middleware first, so auth ends up outermost and resolves
# request.state.auth_identity before the limiter reads it. Deliberately
# always-on (including on a local/open deployment) — an open deployment still deserves limits.
from middleware.rate_limit import enforce_rate_limit as _enforce_rate_limit
from middleware.read_only import enforce_public_posture as _enforce_public_posture
from middleware.auth_failures import failed_auth_limiter, too_many_failures

app.middleware("http")(_enforce_public_posture)
app.middleware("http")(_enforce_rate_limit)


# ── Request authentication ─────────────────────────────────────────────────
# AUTH_PASSWORD accepts a shared secret; AUTH_REQUIRE_IDENTITY instead
# requires an assertion from a configured identity provider.
# browser flow zero-UI; Bearer covers API and MCP clients. /health stays open
# so platform probes work unauthenticated.

def _password_from_auth_header(header: str) -> str:
    """Extract the presented password from a Basic or Bearer Authorization header."""
    scheme, _, value = header.partition(" ")
    scheme = scheme.lower()
    value = value.strip()
    if scheme == "bearer":
        return value
    if scheme == "basic":
        try:
            decoded = base64.b64decode(value).decode("utf-8")
        except Exception:
            return ""
        return decoded.partition(":")[2]
    return ""


# Paths a person can reach before they have any identity: the probes. /health
# is here too, but require_auth works out how much of it this caller may see.
_PUBLIC_PATHS = {
    "/health",
    "/livez",
    "/readyz",
}
# On /api/v1 only an app's credential counts, apart from its description. Whoever
# can reach the rest of the app can read that, to find out what /api/v1 offers.
_APP_API_DESCRIPTION_PATHS = {"/api/v1/docs", "/api/v1/openapi.json"}
# The built frontend bundle's hashed assets and brand files are public too,
# so the browser can load them while it is still answering a Basic challenge. The
# bundle holds no secrets — every fact about the deployment comes from the
# API, which stays gated.
_PUBLIC_STATIC = {"/favicon.ico", "/manifest.webmanifest", "/apple-touch-icon.png",
                  "/clio-mark.png", "/clio-mark-dark.png", "/clio-icon-maskable.png",
                  "/clio-og.png"}



def _client_ip(request) -> str | None:
    """Peer address as the server sees it, for the identity layer's optional
    CIDR check. Deliberately NOT read from X-Forwarded-For here — a value the
    caller supplies cannot guard anything (services/identity.py explains why
    even this one is defence in depth only)."""
    return request.client.host if request.client else None


def _is_public_path(path: str) -> bool:
    return (
        path in _PUBLIC_PATHS
        or path in _PUBLIC_STATIC
        or path.startswith("/assets/")
        or path.startswith("/icons/")
        or path.startswith("/vendor/")
        # RFC 9728 protected-resource metadata: an MCP client reads it
        # before it has any credential. It names the authorization server
        # and nothing else (services/mcp_oauth.py).
        or path.startswith("/.well-known/oauth-protected-resource")
    )


def _client_key(request) -> str:
    """Whose failed sign-ins these are: the address uvicorn reports, which
    behind a proxy listed in FORWARDED_ALLOW_IPS is the client's own."""
    return _client_ip(request) or "unknown"


def _presents_credential(request, verifier) -> bool:
    """Is this request trying a credential at all? Only those are counted as
    failed sign-ins, and only those are turned away once an address is out of
    attempts, so a browser that has not been asked for the password yet, or a
    local UI with nothing to send, is never locked out by someone else's guesses."""
    if request.headers.get("authorization", "").strip():
        return True
    return verifier is not None and verifier.has_candidate(request.headers)


def _refuse_credential(request, kind: str, body: dict, www_authenticate: str) -> JSONResponse:
    """401 for a credential that did not verify, counted against the address."""
    failed_auth_limiter.record_failure(_client_key(request), kind, request.url.path)
    return JSONResponse(body, status_code=401, headers={"WWW-Authenticate": www_authenticate})


def _password_matches(presented: str) -> bool:
    # Bytes: compare_digest refuses a str with non-ASCII characters, which a
    # header can hold, and that used to answer an unauthenticated caller with a 500.
    return bool(presented) and secrets.compare_digest(presented.encode(), settings.auth_password.encode())


async def _caller_may_see_health_details(request) -> bool:
    """Whether this /health caller could have seen the rest of the app.

    /health itself never refuses anyone. Works it out the way require_auth does,
    and leaves the identity on the request for the per-collection check.
    """
    if getattr(request.state, "foreign_host", False):
        return False  # a probe under a name this deployment does not answer to
    if not (settings.auth_password or identity_service.requires_identity() or settings.private_collections):
        return True  # an open appliance has nothing to withhold
    verifier = identity_service.get_identity_verifier()
    credentialed = _presents_credential(request, verifier)
    # The detail is an answer to "was that password right?", so it obeys the
    # same failed-sign-in budget as every other route.
    if credentialed and failed_auth_limiter.retry_after(_client_key(request)) is not None:
        return False
    if verifier is not None and verifier.has_candidate(request.headers):
        try:
            who = await asyncio.to_thread(verifier.verify_request, request.headers, _client_ip(request))
        except identity_service.IdentityRefused:
            who = None
        if who:
            request.state.auth_identity = who
            return True
    if (settings.auth_password and not identity_service.requires_identity()
            and _password_matches(_password_from_auth_header(request.headers.get("authorization", "")))):
        return True
    if credentialed:
        failed_auth_limiter.record_failure(_client_key(request), "health detail", request.url.path)
    return False


async def _carries_app_credential(request, presented: str) -> bool:
    """Does this request present a registered app's key or IdP token?

    Decides whose rules apply, not whether the credential is good. Such a request
    is refused anywhere but /api/v1, and is never tried as a person's token.
    """
    if presented.startswith(api_apps.KEY_PREFIX):
        return True
    if identity_service.active_provider() != "oidc":
        return False
    token = identity_service.OIDCIdentity._bearer_jws(request.headers)
    return bool(token) and await asyncio.to_thread(api_apps.jwt_subject_is_registered, token)


async def _serve_registered_app(request, call_next, presented: str):
    """/api/v1: a registered app's credential, and nothing else, on every deployment
    shape. An open appliance is no exception, so every call names the app making it."""
    app_record = None
    if presented.startswith(api_apps.KEY_PREFIX):
        app_record = await asyncio.to_thread(api_apps.verify_key, presented)
        via = "app_key"
    else:
        token = identity_service.OIDCIdentity._bearer_jws(request.headers)
        app_record = await asyncio.to_thread(api_apps.verify_jwt, token) if token else None
        via = "app_oidc"
    if app_record is None:
        body = {
            "detail": "This API takes a registered app's key or IdP token. See /api/v1/docs.",
            "code": "unauthenticated",
        }
        challenge = 'Bearer realm="Clio App API"'
        if presented:  # a key or token that did not verify, not just a missing one
            return _refuse_credential(request, "app credential", body, challenge)
        return JSONResponse(body, status_code=401, headers={"WWW-Authenticate": challenge})
    request.state.api_app = app_record
    request.state.auth_identity = app_record["actor"]
    request.state.auth_via = via
    request.state.rate_limit_key = f"app:{app_record['id']}"
    request.state.rate_limit_overrides = api_apps.rate_limit_overrides(app_record)
    await _audit_sign_in(request)
    with mcp_server.app_request_scope(app_record):
        return await call_next(request)


@app.middleware("http")
async def require_auth(request, call_next):
    if request.url.path == "/health":
        request.state.health_detail = await _caller_may_see_health_details(request)
        return await call_next(request)
    if _is_public_path(request.url.path):
        return await call_next(request)
    # CORS preflights are sent without credentials by spec, and this
    # middleware runs outside CORSMiddleware — pass them through so the
    # preflight can be answered; the actual request still authenticates.
    if request.method == "OPTIONS":
        return await call_next(request)

    from services.identity import IdentityRefused, InsufficientScope, get_identity_verifier, is_mcp_path
    verifier = get_identity_verifier(request.url.path)
    # Failed sign-ins are budgeted per address before any credential is
    # checked (middleware/auth_failures.py); the request rate limiter runs
    # after auth and never sees a refused one.
    credentialed = _presents_credential(request, verifier)
    if credentialed:
        wait = failed_auth_limiter.retry_after(_client_key(request))
        if wait is not None:
            return too_many_failures(request, wait)

    presented = _password_from_auth_header(request.headers.get("authorization", ""))
    app_credential = await _carries_app_credential(request, presented)
    if request.url.path.startswith("/api/v1/") and (
        app_credential or request.url.path not in _APP_API_DESCRIPTION_PATHS
    ):
        return await _serve_registered_app(request, call_next, presented)

    # A scraper's token opens /metrics and nothing else.
    if request.url.path == "/metrics" and settings.metrics_token:
        scraper_token = _password_from_auth_header(request.headers.get("authorization", ""))
        if secrets.compare_digest(scraper_token.encode(), settings.metrics_token.encode()):
            return await call_next(request)

    # Verified identity: a bearer JWT from the site's own IdP, or a header an
    # authenticating proxy already vouched for (services/identity.py). Any of these is stronger auth than the shared
    # password — per-identity and revocable at the source — and accepting one
    # removes the browser's second login prompt after SSO. Verification runs
    # in a thread: it can hit the network for a JWKS refresh.
    # ...but only for a request that actually carries one: has_candidate is a
    # cheap header look, so a password-authenticated call never spends a
    # threadpool slot to discover it has no assertion.
    # On /mcp the verifier also covers OAuth bearer tokens from the
    # authorization server the endpoint advertises (services/mcp_oauth.py).
    if not app_credential and verifier is not None and verifier.has_candidate(request.headers):
        try:
            who, who_groups = await asyncio.to_thread(
                identity_service.verify_caller, verifier, request.headers, _client_ip(request)
            )
        except InsufficientScope as exc:
            # A token that is valid for this app but not for /mcp. 403 with
            # the scope named, per the MCP authorization spec, so the client
            # can step up instead of looping on a 401 it cannot satisfy.
            from services.mcp_oauth import challenge
            return JSONResponse(
                {"detail": f"This token lacks the scope '{exc.scope}' required for the MCP endpoint."},
                status_code=403,
                headers={"WWW-Authenticate": challenge(request, error="insufficient_scope")},
            )
        except IdentityRefused as exc:
            # A valid IdP token that names no usable identity: say why. It
            # counts against the address like any other refused credential.
            from services.mcp_oauth import challenge
            failed_auth_limiter.record_failure(_client_key(request), "identity refused", request.url.path)
            return JSONResponse(
                {"detail": exc.reason, "code": "identity_refused"},
                status_code=401,
                headers={"WWW-Authenticate": challenge(request, error="invalid_token")
                         if is_mcp_path(request.url.path) else 'Bearer error="invalid_token"'},
            )
        if who:
            request.state.auth_identity = who
            request.state.auth_via = verifier.via
            # The groups the same credential lists (services/groups.py): who
            # is an admin by group, and which group-shared collections open.
            # Kept for this person's MCP tokens, which cannot ask the IdP.
            request.state.auth_groups = who_groups
            from services import groups as group_service
            if group_service.source_configured() and group_service.due(who, who_groups):
                await asyncio.to_thread(group_service.store, who, who_groups)
            return await _call_with_user_context(request, call_next)

    if settings.auth_password and not identity_service.requires_identity():
        if _password_matches(presented):
            request.state.auth_identity = None
            request.state.auth_via = "password"
            return await _call_with_user_context(request, call_next)

    # Personal MCP access tokens: a bearer credential for headless agent
    # clients, minted from the app itself (Settings → MCP)
    # by anyone who can already reach it. Deliberately scoped to /mcp —
    # a leaked token cannot touch the rest of the API or the UI. Under
    # private collections it resolves to the identity that created it,
    # so an MCP client sees exactly that person's collections.
    if (request.url.path == "/mcp" or request.url.path.startswith("/mcp/")) and presented and presented.startswith("asy_mcp_"):
        from services.mcp_tokens import verify_token
        token_record = await asyncio.to_thread(verify_token, presented)
        if token_record is not None:
            request.state.auth_identity = token_record.get("user_id")
            request.state.auth_via = "mcp_token"
            # A token inherits its owner's groups as last seen at sign-in,
            # while that is recent enough (GROUP_MEMBERSHIP_MAX_AGE_HOURS).
            from services import groups as group_service
            request.state.auth_groups = await asyncio.to_thread(
                group_service.remembered, token_record.get("user_id")
            )
            # Restricted collections are only reachable over MCP through
            # a token explicitly scoped to them (services/governance.py).
            request.state.mcp_token_scope = token_record.get("collection_scope") or None
            # An allowlisted token sees ONLY its scoped collections.
            request.state.mcp_token_allowlist = bool(token_record.get("allowlist"))
            # Adding/updating sources over MCP is opt-in per token.
            request.state.mcp_token_can_write = bool(token_record.get("can_write"))
            # Replacing a person's upload is a separate, narrower grant.
            request.state.mcp_token_can_overwrite_uploads = bool(token_record.get("can_overwrite_uploads"))
            # Which credential made the call, for the MCP audit trail. The
            # id, never the token — the plaintext is unrecoverable by design.
            request.state.mcp_token_id = token_record.get("id")
            # And its name, which is who a note says wrote it (D2): two
            # agents on tokens one person made are still two authors.
            request.state.mcp_token_name = token_record.get("name")
            # Enclave trust & classification ceiling (Sprint 2 lattice policy).
            request.state.mcp_enclave_trusted = bool(token_record.get("enclave_trusted"))
            request.state.mcp_classification_ceiling = str(token_record.get("classification_ceiling") or "PUBLIC").upper()
            # Any MCP rate budget is per token, not per identity or IP.
            request.state.rate_limit_key = f"mcp-token:{token_record.get('id')}"
            return await _call_with_user_context(request, call_next)

    # An explicit MCP or app credential must retain its limits even on a
    # local/open appliance. Never silently turn a revoked token, or a key used
    # outside /api/v1, into an anonymous (fully trusted) request.
    if (
        not settings.auth_password
        and not identity_service.requires_identity()
        and not settings.private_collections
        and not presented.startswith("asy_mcp_")
        and not app_credential
    ):
        request.state.auth_via = "open"  # nothing to sign in with; the audit trail says so
        return await call_next(request)

    # Browsers get the Basic challenge so the native prompt still works. The
    # /mcp subtree gets the Bearer challenge of the MCP authorization spec:
    # with an authorization server configured it carries the RFC 9728
    # resource_metadata URL an OAuth client discovers from, otherwise a
    # plain Bearer realm for bearer-header clients.
    if is_mcp_path(request.url.path):
        from services.mcp_oauth import challenge
        www_authenticate = challenge(request, error="invalid_token" if presented else None)
    else:
        www_authenticate = 'Basic realm="Clio"'
    if credentialed:
        if presented.startswith("asy_mcp_"):
            kind = "MCP token"
        elif app_credential:
            kind = "app credential outside /api/v1"
        elif verifier is not None and verifier.has_candidate(request.headers):
            kind = "identity assertion"
        else:
            kind = "password"
        return _refuse_credential(request, kind, {"detail": "Not authenticated"}, www_authenticate)
    return JSONResponse(
        {"detail": "Not authenticated"},
        status_code=401,
        headers={"WWW-Authenticate": www_authenticate},
    )

# Every request carries its credential, so "signed in" is recorded once per
# caller, method and address in this window rather than on every call.
_SIGN_IN_AUDIT_WINDOW_SECONDS = 3600
_SIGN_IN_AUDIT_MAX = 10_000
_SIGN_IN_AUDIT_GROUPS = 25
_signed_in: dict = {}


async def _audit_sign_in(request) -> None:
    """An auth.sign_in row the first time a caller succeeds in a while."""
    import time as _time

    via = getattr(request.state, "auth_via", None)
    who = getattr(request.state, "auth_identity", None)
    key = (via, who, _client_ip(request))
    now = _time.monotonic()
    last = _signed_in.get(key)
    if last is not None and now - last < _SIGN_IN_AUDIT_WINDOW_SECONDS:
        return
    if len(_signed_in) >= _SIGN_IN_AUDIT_MAX:
        _signed_in.clear()
    _signed_in[key] = now
    from services import audit

    detail = {"method": via}
    token_id = getattr(request.state, "mcp_token_id", None)
    if token_id:
        detail["token_id"] = token_id
    # The groups this sign-in carried, so a reviewer can see what access it
    # had at the time. The first few by name; the count says if there were more.
    groups = tuple(getattr(request.state, "auth_groups", ()) or ())
    if groups:
        detail["groups"] = list(groups[:_SIGN_IN_AUDIT_GROUPS])
        detail["group_count"] = len(groups)
    await asyncio.to_thread(audit.record, "auth.sign_in", actor=who, detail=detail)


async def _refuse_if_suspended(request, identity: str):
    from services import governance

    try:
        suspended = await asyncio.to_thread(governance.is_suspended, identity)
    except Exception:  # noqa: BLE001 - fail closed: an unknown state is not a pass
        logger.exception("Could not check whether %s is suspended", identity)
        return JSONResponse(
            {"detail": "Your account could not be checked just now. Try again in a moment.",
             "code": "account_check_failed"},
            status_code=503, headers={"Retry-After": "5"},
        )
    if not suspended:
        return None
    logger.info("Refused %s %s: %s is suspended", request.method, request.url.path, identity)
    return JSONResponse(
        {"detail": "This account is suspended. Ask an administrator to reinstate it.",
         "code": "account_suspended"},
        status_code=403,
    )


async def _call_with_user_context(request, call_next):
    """Bind the verified identity and collection scope to this request.

    Routers read identity from request.state; service-layer code that has
    no Request in reach (deps.get_indexer, the chat tool loop) reads the
    contextvars. Set before call_next so the downstream task inherits them.
    """
    from middleware.user_context import (
        set_request_groups,
        reset_request_groups,
        set_request_identity,
        reset_request_identity,
        set_request_user,
        reset_request_user,
    )
    identity = getattr(request.state, "auth_identity", None)
    # A suspended identity is refused here, where every verified credential
    # (IdP token, proxy header, MCP token) lands, not only by revoking its
    # MCP tokens (services/governance.suspend_user).
    if identity:
        refused = await _refuse_if_suspended(request, identity)
        if refused is not None:
            return refused
    await _audit_sign_in(request)
    identity_token = set_request_identity(identity)
    groups_token = set_request_groups(identity, getattr(request.state, "auth_groups", ()))
    user_token = set_request_user(identity) if settings.private_collections else None
    try:
        return await call_next(request)
    finally:
        if user_token is not None:
            reset_request_user(user_token)
        reset_request_groups(groups_token)
        reset_request_identity(identity_token)

for module in (system, documents, search, chat, artifacts, collections, custom_file_types, mcp, sharing, expertise, admin, apps, governance, research, research_portfolio, pra, finance, tasks, bootstrap, llamacpp, workbench):
    app.include_router(module.router)


@app.get("/docs", include_in_schema=False)
async def api_reference():
    return api_docs.docs_page(app.title, app.openapi_url)


# ── Host allowlist and cross-site writes (middleware/boundary.py) ──────────
# Outside auth, so a request under a foreign Host name or a write from another
# site is refused before any credential is tried or counted; inside the
# request metadata below, so the refusal is logged and carries the headers.
from middleware.boundary import enforce_boundary as _enforce_boundary

app.middleware("http")(_enforce_boundary)


# ── Request metadata (ids, access log, in-flight counters) ─────────────────
# Added last, which makes it the OUTERMOST middleware: it times auth and rate
# limiting too, and reads the identity auth left on request.state for its
# access line. /api/admin/stats reads its counters.
# Inside track_request (registered next, so outside this), which puts the
# request id in scope["state"]: binds the scope for the audit trail and the
# request id on log lines (middleware/request_context.py).
from middleware.request_context import RequestContext as _RequestContext

app.add_middleware(_RequestContext)

from middleware.request_meta import track_request as _track_request

app.middleware("http")(_track_request)


# ── Frontend serving ────────────────────────────────────────────────────────
# The Vue app is built by Vite into frontend/dist (not committed to git).
# Hashed assets under /assets are immutable and cached for a year; index.html
# always revalidates so a new deploy is picked up immediately.

FRONTEND_DIST = Path(__file__).parent / "frontend" / "dist"


class SPAStaticFiles(StaticFiles):
    """StaticFiles with cache headers tuned for a Vite SPA build."""

    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        if "/assets/" in scope.get("path", ""):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "no-cache"
        return response


def _spa_response() -> HTMLResponse:
    index_path = FRONTEND_DIST / "index.html"
    if index_path.exists():
        return HTMLResponse(
            content=index_path.read_text(encoding="utf-8"),
            status_code=200,
            headers={"Cache-Control": "no-cache"},
        )
    return HTMLResponse(
        content=(
            "<h1>Clio API</h1>"
            "<p>Frontend build not found — run <code>cd frontend && npm run build</code>, "
            "or visit <a href='/docs'>/docs</a> for API documentation.</p>"
        ),
        status_code=200,
    )


@app.get("/metrics", tags=["system"], include_in_schema=False)
async def prometheus_metrics():
    """Prometheus metrics. async on purpose: reading how busy the worker pool is
    needs the event loop, and a scrape must still answer when that pool is full."""
    if not settings.metrics_enabled:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    from services import metrics

    return Response(content=metrics.render(), media_type=metrics.CONTENT_TYPE)


@app.get("/", response_class=HTMLResponse, tags=["ui"], include_in_schema=False)
async def web_interface():
    """Serve the web interface."""
    return _spa_response()


@app.get("/workbench/{path:path}", response_class=HTMLResponse, tags=["ui"], include_in_schema=False)
async def workbench_deep_link(path: str):
    """Serve the Vue SPA for SAPHIRE and engineering workbench deep links."""
    return _spa_response()


# Mounts must come after all routes so they don't override API routes.
app.mount("/mcp", embedded_mcp_app, name="mcp")
app.mount("/api/v1", v1_app, name="api-v1")


class _MCPPathNormalizer:
    """Serve `/mcp` itself, not just `/mcp/`.

    A Starlette mount only matches paths under its prefix, so the bare path
    used to answer with a 307 to `/mcp/`. That doubled every MCP round-trip
    (clients paste the URL without a slash), and some clients refuse to
    follow a redirected POST at all. Rewriting the path before routing makes
    both spellings the same request; the auth and rate-limit middleware
    already treat them alike.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") == "/mcp":
            scope = dict(scope)
            scope["path"] = "/mcp/"
            scope["raw_path"] = b"/mcp/"
        await self.app(scope, receive, send)


app.add_middleware(_MCPPathNormalizer)

if (FRONTEND_DIST / "index.html").exists():
    app.mount("/", SPAStaticFiles(directory=str(FRONTEND_DIST), html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    # Auto-reload is opt-in (RELOAD=1) because uvicorn's reloader runs the
    # actual server in a multiprocessing child. Anything that stops the parent
    # without a clean Ctrl+C — a task kill, a crashed terminal — orphans that
    # child, which keeps running and holds the port.
    # With reload off, this process IS the server: kill it and the port frees.
    dev_reload = os.environ.get("RELOAD", "").lower() in ("1", "true", "yes")

    uvicorn_kwargs: dict = {
        "host": settings.host,
        "port": settings.port,
        "reload": dev_reload,
        "server_header": False,
    }

    cert_path = Path(settings.ssl_certfile).expanduser() if settings.ssl_certfile else None
    key_path = Path(settings.ssl_keyfile).expanduser() if settings.ssl_keyfile else None
    if cert_path and key_path and cert_path.is_file() and key_path.is_file():
        uvicorn_kwargs["ssl_certfile"] = str(cert_path)
        uvicorn_kwargs["ssl_keyfile"] = str(key_path)
        logger.info(f"HTTPS enabled — serving on https://{settings.host}:{settings.port}")
    elif settings.ssl_certfile or settings.ssl_keyfile:
        logger.warning(
            "ssl_certfile / ssl_keyfile configured but one or both files are missing — "
            "falling back to plain HTTP. Run certs/generate-cert.sh to create a dev pair."
        )

    uvicorn.run("main:app", **uvicorn_kwargs)
