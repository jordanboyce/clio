"""System, environment, and configuration endpoints."""

import asyncio
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional
from pathlib import Path

from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from config import settings
from services.ai_service import detect_ollama
from services.config_manager import config_manager
from services.indexer_manager import indexer_manager
from services.embedder import embedding_availability
from services.embedding_status import embedding_status
from api import deps
from api.deps import require_admin

from fastapi import APIRouter

logger = logging.getLogger(__name__)

router = APIRouter()


def _health_embedding() -> dict:
    """The cheap embedding readiness block: the cache probe plus whatever the
    warm-up singleton already knows (no model load, no network)."""
    from services import compute_device

    info = embedding_availability()
    st = embedding_status.status()
    info.update({
        "status": st["status"],
        "backend": st["backend"],
        "progress": st["progress"],
        "error": st["error"],
        # cuda, directml or cpu once a local model has loaded; None before,
        # and for a provider that embeds elsewhere.
        "device": compute_device.in_use().get("embedding") if info.get("provider") == "local" else None,
    })
    return info


@router.get(
    "/api/system/settings-sources",
    summary="Settings set by the environment",
    tags=["system"],
)
async def settings_sources_report():
    """Every setting the environment (or the env file) set, read-only, and
    each one a value saved in Settings overrides (roadmap U10). Admin only:
    values can be internal addresses or paths; credentials show only as set."""
    require_admin("view where settings come from")
    from services import settings_sources

    return {
        "environment": settings_sources.from_environment(settings),
        "overridden": settings_sources.overrides(),
    }


@router.get(
    "/api/system/readiness",
    summary="Is this deployment ready to run where it is going?",
    tags=["system"],
)
def deployment_readiness(probe: bool = False):
    """Posture, models, capabilities and storage checks, plus every outbound
    path the configuration allows (``egress``). ``ready`` is false when any
    check fails. ``probe=true`` also contacts the configured model endpoint.

    Deployment-wide facts, so it follows the same admin rule as the other
    deployment settings: open on a personal appliance, admin-only once an
    identity provider and ADMIN_EMAILS exist.
    """
    from api.deps import require_admin
    from services import readiness

    require_admin("view the deployment readiness report")
    return readiness.run_checks(probe=probe)


@router.get(
    "/api/system/hardware",
    summary="Detected GPU, CPU, RAM, disk, and compute-device acceleration status",
    tags=["system"],
)
def system_hardware(refresh: bool = False):
    """Hardware and GPU acceleration report for Settings -> System & Hardware."""
    from services import compute_device

    if refresh:
        compute_device.reset_caches()
    return compute_device.hardware_profile()


@router.get("/health", tags=["health"])
def health(request: Request, collection_id: str = "default"):
    """Is the app up, plus collection counts for a caller entitled to them.

    Open to anyone, so a platform probe needs no credential. main.py works out
    whether this caller could have seen the rest of the app, and anyone who
    could not gets the bare status: no counts, no model, no deployment profile,
    and no index loaded into memory on their say-so. Use /livez and /readyz for
    probes, which never touch a collection.
    """
    if not getattr(request.state, "health_detail", False):
        return {"status": "healthy"}
    if settings.private_collections:
        from services.sharing_service import sharing_service

        identity = getattr(request.state, "auth_identity", None)
        if not sharing_service.check_collection_access(collection_id, identity):
            # The same answer as for a collection that does not exist.
            collection_id = None
    if collection_id is None:
        return {
            "status": "healthy",
            "offline_mode": settings.offline_mode,
            "profile": settings.clio_profile,
            "indexed_chunks": 0,
            "total_documents": 0,
            "total_pages": 0,
            "embedding": _health_embedding(),
        }
    try:
        stats = indexer_manager.get_collection_stats(collection_id)
        return {
            "status": "healthy",
            "offline_mode": settings.offline_mode,
            "profile": settings.clio_profile,
            "collection_id": collection_id,
            "indexed_chunks": stats["total_chunks"],
            "total_documents": stats["total_documents"],
            "total_pages": stats["total_pages"],
            "embedding": _health_embedding(),
        }
    except Exception as e:
        return {
            "status": "degraded",
            "offline_mode": settings.offline_mode,
            "indexed_chunks": 0,
            "error": str(e),
            "embedding": _health_embedding(),
        }


@router.get("/livez", tags=["health"], summary="Is the process serving requests?")
async def liveness():
    """Liveness. async and touching nothing: it must answer even when every
    worker thread is busy, because a busy server does not need restarting."""
    return {"status": "alive"}


# One thread of its own, so a full worker pool reads as busy rather than as a
# dependency failure, which would take the only replica out of a load balancer.
_readiness_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="clio-readyz")
_READINESS_TIMEOUT_SECONDS = 5.0


def _readiness_problem() -> Optional[str]:
    """What stops this process from doing its work, as a short code. No detail:
    this answers anyone, and search-model state is not on the list because search
    still works by keyword without it (see /api/system/readiness for all of that)."""
    from services.app_database import app_db

    if not deps.is_initialized():
        return "initializing"
    try:
        app_db.get_collection("default")
    except Exception as e:  # noqa: BLE001 - whichever way the database failed
        logger.warning(f"Readiness: database check failed: {e}")
        return "database"
    if not os.access(settings.data_dir, os.W_OK):
        return "storage"
    from services import storage_quota

    keep, free = storage_quota.min_free_bytes(), storage_quota.free_disk_bytes()
    if keep and free is not None and free < keep:
        return "disk"
    return None


@router.get("/readyz", tags=["health"], summary="Can this process do its work?")
async def readiness_probe():
    """Readiness: 200, or 503 with a short reason code."""
    loop = asyncio.get_running_loop()
    try:
        problem = await asyncio.wait_for(
            loop.run_in_executor(_readiness_pool, _readiness_problem), _READINESS_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError:
        problem = "timeout"
    if problem:
        return JSONResponse({"status": "not_ready", "reason": problem}, status_code=503)
    return {"status": "ready"}

@router.post(
    "/api/file-picker",
    summary="Open native file picker dialog",
    tags=["local"],
)
def open_file_picker(multiple: bool = True, include_sizes: bool = False):
    # sync: the tkinter dialog blocks until dismissed — in the threadpool that
    # stalls one worker, not the whole server (UI + MCP kept freezing before)
    """
    Open a native OS file picker dialog.

    Only meaningful for a local install where the server runs on the user's
    own machine — the dialog opens on the *server's* display. Headless and
    Docker deployments report native_file_picker=false via /api/capabilities
    and the frontend falls back to browser upload.

    Args:
        multiple: If True, allow selecting multiple files (default: True)
        include_sizes: If True, include file sizes in response (default: False)

    Returns:
        {"paths": ["C:/path/to/file1.pdf", ...], "sizes": {"C:/path/to/file1.pdf": 12345, ...}}
    """
    # The dialog opens on the server's own display and reveals server paths;
    # under private collections that is an operator action, not a user one.
    require_admin("browse the server filesystem")
    from services.file_picker import open_file_dialog
    import os

    try:
        paths = open_file_dialog(multiple=multiple)
        result = {"paths": paths}

        if include_sizes and paths:
            sizes = {}
            for path in paths:
                try:
                    sizes[path] = os.path.getsize(path)
                except OSError:
                    sizes[path] = 0
            result["sizes"] = sizes

        return result
    except Exception as e:
        logger.error(f"File picker error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to open file picker: {str(e)}",
        )


@router.post(
    "/api/folder-picker",
    summary="Open native folder picker dialog",
    tags=["local"],
)
def open_folder_picker_endpoint():  # sync: see open_file_picker
    """
    Open a native OS folder picker dialog.

    Local-install only — see open_file_picker.

    Returns:
        {"path": "C:/path/to/folder"} or {"path": null} if cancelled
    """
    require_admin("browse the server filesystem")
    from services.file_picker import open_folder_dialog

    try:
        path = open_folder_dialog()
        return {"path": path}
    except Exception as e:
        logger.error(f"Folder picker error: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to open folder picker: {str(e)}",
        )


@router.get(
    "/api/capabilities",
    summary="Query server capabilities for adaptive UI",
    tags=["system"],
)
async def get_capabilities():
    """
    Returns server-side capability flags so the frontend can adapt.

    native_file_picker: False in headless/Docker environments where
    tkinter cannot open a display; the frontend should fall back to
    browser-native <input type="file"> upload in that case.

    ocr_available / audio_available / postgres_available: whether the
    corresponding optional dependency set (requirements-ocr.txt,
    requirements-audio.txt, requirements-postgres.txt) is installed, so the
    UI can hide or annotate features that need an extra install.
    """
    from importlib.util import find_spec
    from services.file_picker import is_native_picker_available
    from services.link_fetcher import link_indexing_available
    from services.git_source import git_available
    return {
        "native_file_picker": is_native_picker_available(),
        "ocr_available": find_spec("docling") is not None or find_spec("pytesseract") is not None,
        "audio_available": find_spec("faster_whisper") is not None,
        "postgres_available": find_spec("psycopg2") is not None,
        # Off under OFFLINE_MODE or LINK_INDEXING_ENABLED=false; the Sources
        # panel hides "Link" rather than offering a button that always fails.
        "link_indexing": link_indexing_available(),
        # Remote git repositories: needs the git binary, and in offline mode
        # an allowlisted internal git host (GIT_ALLOWED_HOSTS).
        "git_sources": git_available() and (
            not settings.offline_mode or bool(settings.git_allowed_hosts.strip())
        ),
    }


@router.get(
    "/api/features",
    summary="Which features work right now, for the footer",
    tags=["system"],
)
def get_features():
    """Each feature's state (on, limited, off, unavailable), why, and how to
    fix it. Reads settings and the local disk only, so nothing leaves the
    network; see services/feature_status.py."""
    from services.feature_status import feature_status

    return {"features": feature_status()}


@router.get(
    "/api/about",
    summary="Version and deployment facts for the About dialog",
    tags=["system"],
)
async def get_about():
    """What the About dialog shows: the running version (the image's
    CLIO_VERSION, or the git describe of a source checkout, or "dev"), the
    commit and origin it was built from, the embedding model in use, and
    whether MCP and offline mode are on. No
    secrets, no paths — it is readable by anyone who can open the app."""
    from services import provenance
    build = provenance.build_info()
    return {
        "version": build["version"],
        "commit": build["commit"],
        # Lineage: the project this server descends from (services/provenance.py).
        "origin": build["origin"],
        "embedding_model": settings.embedding_model,
        "mcp_enabled": settings.enable_mcp,
        "offline_mode": settings.offline_mode,
        "profile": settings.clio_profile,
    }


class ScanFolderRequest(BaseModel):
    """Request body for scanning a folder."""
    path: str
    recursive: bool = True
    file_extensions: Optional[List[str]] = None


@router.post(
    "/api/scan-folder",
    summary="Scan folder and return list of supported files",
    tags=["local"],
)
def scan_folder(request: ScanFolderRequest):  # sync: filesystem walk runs in the threadpool
    """
    Scan a folder and return the list of supported files found.

    This is a lightweight operation that just lists files - no indexing.
    Use this to preview what files will be indexed before starting.
    """
    # Takes an arbitrary server path and reports what exists there — a
    # path-probing oracle under private collections, so operator-only.
    require_admin("browse the server filesystem")
    import os
    from services import local_roots

    if not local_roots.allowed(request.path):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=local_roots.REFUSAL)

    folder_path = Path(request.path)

    if not folder_path.exists():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Path does not exist: {request.path}",
        )

    if not folder_path.is_dir():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Path is not a directory: {request.path}",
        )

    # Default exclude patterns
    default_excludes = [
        'node_modules', '.git', '__pycache__', 'venv', '.venv',
        'dist', 'build', '.idea', '.vscode', 'target', 'bin', 'obj'
    ]

    # Determine which extensions to look for
    from services.document_extractor import is_supported_file
    extensions_filter = set(e.lower() for e in request.file_extensions) if request.file_extensions else None

    def wanted(path: Path) -> bool:
        if extensions_filter is not None:
            return path.suffix.lower() in extensions_filter
        return is_supported_file(path)

    files_found = []

    def should_skip_dir(dirname: str) -> bool:
        return dirname in default_excludes or dirname.startswith('.')

    if request.recursive:
        for root, dirs, files in os.walk(folder_path):
            # Filter out excluded directories
            dirs[:] = [d for d in dirs if not should_skip_dir(d)]

            for filename in files:
                file_path = Path(root) / filename
                if wanted(file_path):
                    files_found.append({
                        "path": str(file_path),
                        "name": filename,
                        "relative_path": str(file_path.relative_to(folder_path)),
                        "size": file_path.stat().st_size if file_path.exists() else 0
                    })
    else:
        for file_path in folder_path.iterdir():
            if file_path.is_file() and wanted(file_path):
                files_found.append({
                    "path": str(file_path),
                    "name": file_path.name,
                    "relative_path": file_path.name,
                    "size": file_path.stat().st_size if file_path.exists() else 0
                })

    # Sort by relative path for consistent display
    files_found.sort(key=lambda f: f["relative_path"])

    return {
        "folder": request.path,
        "files": files_found,
        "total": len(files_found)
    }

# The deployment settings that decide which vectors every index holds.
_EMBEDDING_CONFIG_FIELDS = ("embedding_provider", "embedding_model", "remote_embedding_model",
                            "embedding_base_url")


def _audit_config_change(result: dict) -> None:
    """Record a saved deployment-settings change: field names, never values.

    A change to the embedding provider or model gets its own event as well,
    with the provider and model ids (configuration, not secrets): it is the
    one change that leaves every existing index on the old model.
    """
    from services import audit

    changed = sorted(result.get("changed_fields") or [])
    if not changed:
        return
    audit.record("config.update", detail={
        "fields": changed,
        "requires_reindex": bool(result.get("requires_reindex")),
        "requires_restart": bool(result.get("requires_restart")),
    })
    embedding = [f for f in changed if f in _EMBEDDING_CONFIG_FIELDS]
    if embedding:
        provider = settings.embedding_provider or "local"
        audit.record("embedding.change", detail={
            "fields": embedding,
            "provider": provider,
            "model": settings.embedding_model if provider == "local" else settings.remote_embedding_model,
        })


@router.get(
    "/api/config",
    summary="Get current configuration",
    tags=["config"],
)
async def get_config():
    """
    Get current configuration settings.

    Returns all configurable settings including embedding model,
    chunking parameters, and storage type.
    """
    return config_manager.get_current_config()


@router.post(
    "/api/config",
    summary="Update configuration",
    tags=["config"],
)
async def update_config(updates: dict):
    """
    Update configuration settings. Admin only under private collections.

    These settings apply to the whole deployment — the embedding model here
    decides whether every existing index still matches, and the provider
    keys are shared by everyone. Under private collections the app admits
    people who are only meant to read one shared collection, so this is
    gated on ADMIN_EMAILS rather than merely being signed in.

    Args:
        updates: Dictionary of configuration key-value pairs

    Returns:
        Object with success status, whether restart/reindex needed,
        and list of updated fields. 422 when a value is rejected.

    Note: Some changes (like embedding model) require server restart
    and re-indexing all documents.
    """
    require_admin("change deployment settings")
    result = config_manager.update_config(updates)
    if not result.get("success"):
        # Rejected values are a client error, not a 200 with success=false.
        raise HTTPException(
            status_code=422,
            detail="; ".join(result.get("errors") or ["could not save"]),
        )
    _audit_config_change(result)
    return result



@router.get(
    "/api/ollama/status",
    summary="Check Ollama availability",
    tags=["ai"],
)
async def get_ollama_status():
    """
    Check if Ollama is running and list available models.

    Returns:
        - available: Whether Ollama is accessible
        - models: List of available models with names and sizes
        - error: Error message if detection failed
    """
    return detect_ollama(settings.ollama_base_url)


def _ollama_models(base_url: str, timeout: float = 2.0) -> Optional[List[dict]]:
    """Capability records for every model an Ollama server has, or None when
    it does not answer. Each record keeps the listing's ``size``,
    ``modified_at`` and ``detected_by`` (capabilities, families, or None for
    "by name") next to the catalog's fields."""
    from services import model_catalog
    from services.ai_service import ollama_model_records

    try:
        raw = ollama_model_records(base_url, timeout=timeout)
    except Exception:
        return None
    out = []
    for r in raw:
        record = model_catalog.complete_record("ollama", r)
        record.update({k: r.get(k) for k in ("size", "modified_at", "detected_by")})
        if record["detected_by"] is None and record["pattern_fields"]:
            record["detected_by"] = "name"
        out.append(record)
    return out


@router.get(
    "/api/ollama/vision-models",
    summary="List Ollama models that support vision/image input",
    tags=["ai"],
)
async def get_ollama_vision_models():
    """
    Return only the Ollama models that take images and answer in text.

    Ollama 0.6+ reports this itself (the ``vision`` and ``completion``
    capabilities); that is what decides. For older Ollama the vision encoder
    in the model's families (clip, mllama) decides, and failing that the
    model name: ``vision_detected_by`` says which (capabilities, families,
    name). ``suggested`` is a model worth pulling when none is installed.
    """
    from services import model_catalog

    suggested = model_catalog.suggested("ollama", "vision")
    records = await asyncio.to_thread(_ollama_models, settings.ollama_base_url, 5.0)
    if records is None:
        return {"available": False, "models": [], "suggested": suggested,
                "error": "Ollama is not running or not accessible"}

    vision = [
        {"name": r["id"], "size": r["size"], "modified_at": r["modified_at"],
         "vision_detected_by": r["detected_by"] or "name",
         "context_tokens": r["context_tokens"], "tools": r["tools"]}
        for r in records if r["vision"] is True and "chat" in r["kinds"]
    ]
    return {
        "available": True,
        "models": vision,
        "total_models": len(records),
        "suggested": suggested,
    }


@router.get(
    "/api/me",
    summary="Who is signed in, and how",
    tags=["system"],
)
async def whoami(request: Request):
    """
    Identity and sign-out info for the header menu.

    - Behind an identity provider, `identity` is the verified person.
    - Password-authenticated or open deployments report those modes instead;
      browsers cache Basic credentials, so there is no reliable app-side
      sign-out for the password path.
    """

    via = getattr(request.state, "auth_via", None) or ("open" if not settings.auth_password else "password")
    identity = getattr(request.state, "auth_identity", None)
    return {
        "authenticated_via": via,
        "identity": identity,
        # Where "Sign out and clear this browser" goes once it has cleared
        # this browser's copy of the person's state (an authenticating
        # proxy's sign-out page); empty = just clear and reload.
        "sign_out_url": settings.sign_out_url if identity else "",
    }


# ── Embedding provider picker ───────────────────────────────────────────────


class EmbeddingTestRequest(BaseModel):
    """Unsaved embedding settings to probe. Field names match /api/config."""

    embedding_provider: str
    embedding_model: Optional[str] = None
    remote_embedding_model: Optional[str] = None
    embedding_base_url: Optional[str] = None
    embedding_api_key: Optional[str] = None
    ollama_base_url: Optional[str] = None


def _embedding_key_source(p: dict) -> Optional[str]:
    """Where a usable key for a catalog entry would come from: "embedding"
    (the embedding-specific key, when this is the current provider),
    "provider_card" (the team key saved under AI Providers), or None."""
    if not (p["needs_key"] or p["id"] == "openai_compatible"):
        return None
    if settings.embedding_api_key and p["id"] == settings.embedding_provider:
        return "embedding"
    if p["id"] == "ollama_cloud" and settings.ollama_cloud_api_key:
        return "embedding"
    if p.get("key_provider"):
        try:
            from services.app_database import app_db
            if app_db.get_agent_api_key(p["key_provider"]):
                return "provider_card"
        except Exception:
            pass
    return None


@router.get(
    "/api/embedding/providers",
    summary="Embedding providers the picker can offer",
    tags=["config"],
)
async def list_embedding_providers():
    """
    The embedding catalog with, per provider, whether a usable key is already
    on file (`key_configured`) and where it would come from (`key_source`:
    "embedding" for the embedding-specific key, "provider_card" for the team
    key saved under AI Providers, or null). Hidden entries are included only
    when they are the current selection, so an old config still renders.
    Keys themselves are never returned.
    """
    from services.embedding_providers import EMBEDDING_PROVIDERS, CLOUD_EMBEDDING_PROVIDERS
    from services.embedder import embedding_signature, retrieval_prompts

    current = settings.embedding_provider
    out = []
    for p in EMBEDDING_PROVIDERS:
        if p.get("hidden") and p["id"] != current:
            continue
        key_source = _embedding_key_source(p)
        entry = {k: v for k, v in p.items()}
        entry["key_configured"] = key_source is not None
        entry["key_source"] = key_source
        entry["blocked_offline"] = bool(settings.offline_mode and p["id"] in CLOUD_EMBEDDING_PROVIDERS)
        # Where the text goes: "hosted" sends it to a company; the others
        # stay on this server or on a machine the operator runs.
        entry["hosted"] = p["id"] in CLOUD_EMBEDDING_PROVIDERS
        models = []
        for m in p.get("models") or []:
            m = dict(m)
            m["recommended"] = m["id"] == p.get("default_model")
            if p["id"] == "local":
                # The built-in runtimes add each model's query/passage
                # prefixes themselves (services.embedder.retrieval_prompts).
                m["adds_prefixes"] = any(retrieval_prompts(m["id"]))
            models.append(m)
        entry["models"] = models
        out.append(entry)

    return {
        "providers": out,
        "current": {
            "provider": current,
            "signature": embedding_signature(),
            "offline_mode": settings.offline_mode,
        },
    }


def _index_totals() -> dict:
    """Collections, sources and passages across every collection on disk.

    Read straight from each collection's metadata.db (SQL counts, no index
    load), so it stays cheap however many collections there are.
    """
    import sqlite3
    from contextlib import closing

    from services.sqlite_utils import sqlite_connect

    totals = {"collections": 0, "sources": 0, "passages": 0}
    root = Path(settings.data_dir) / "collections"
    if not root.is_dir():
        return totals
    for db in sorted(root.glob("*/indexes/metadata.db")):
        try:
            with closing(sqlite_connect(db)) as conn:
                passages = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
                try:
                    sources = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
                except sqlite3.OperationalError:
                    sources = conn.execute("SELECT COUNT(DISTINCT document_id) FROM chunks").fetchone()[0]
        except Exception as e:
            logger.warning(f"Could not count {db}: {e}")
            continue
        if passages:
            totals["collections"] += 1
            totals["sources"] += int(sources or 0)
            totals["passages"] += int(passages)
    return totals


@router.get(
    "/api/embedding/switch-cost",
    summary="What changing the embedding model would mean re-indexing",
    tags=["config"],
)
async def embedding_switch_cost():
    """
    How much is indexed now: `collections` (those with anything in them),
    `sources` and `passages` (chunks), across the whole deployment. Every one
    of them is embedded again after a model change, so Settings can state the
    cost before the switch rather than after. Counts only, never names.
    Admin-gated like the setting itself, since it spans everyone's
    collections.
    """
    import asyncio

    require_admin("see what an embedding change would cost")
    return await asyncio.to_thread(_index_totals)


@router.post(
    "/api/embedding/test",
    summary="Try an embedding configuration before saving it",
    tags=["config"],
)
async def test_embedding_settings(req: EmbeddingTestRequest):
    """
    Builds an embedding service from the submitted (unsaved) values and embeds
    one short probe string. Returns the vector dimension and round-trip time on
    success, or a plain-language reason on failure — the same message indexing
    would fail with later. Admin-only under private collections, like saving.
    """
    import asyncio
    import time

    from services.config_manager import MASKED_SECRET
    from services.embedder import create_embedding_service

    require_admin("test embedding settings")

    overrides = {k: v for k, v in req.model_dump().items() if v is not None}
    # The form echoes the mask for a stored key; that means "use what is saved".
    if overrides.get("embedding_api_key") == MASKED_SECRET:
        overrides.pop("embedding_api_key")

    def probe():
        t0 = time.perf_counter()
        svc = create_embedding_service(overrides=overrides)
        return {
            "ok": True,
            "model": svc.model_name,
            "dimensions": int(svc.embedding_dim),
            "seconds": round(time.perf_counter() - t0, 2),
        }

    try:
        return await asyncio.to_thread(probe)
    except Exception as e:
        return {"ok": False, "error": str(e)}


# ── First-run experience: readiness, options, selection ─────────────────────


def _huggingface_reachable(timeout: float = 3.0) -> bool:
    """HEAD the model source — can this host download a model at all?

    The source is huggingface.co, or the mirror HF_ENDPOINT names: probing
    huggingface.co behind a network that blocks it but allows the mirror would
    turn away a download that works. Any answer below 500 (a mirror's root can
    say 401 or 404) means the host is there.
    """
    import httpx

    from services.embedder import hub_endpoint

    try:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.head(hub_endpoint())
            return resp.status_code < 500
    except Exception:
        return False


@router.get(
    "/api/embedding/status",
    summary="Is the embedding model ready, loading, downloading, missing?",
    tags=["config"],
)
async def get_embedding_status():
    """The warm-up singleton's view (see services/embedding_status.py) plus
    whether the deployment is offline. Cheap: no probing, no model load."""
    return {**embedding_status.status(), "offline_mode": settings.offline_mode}


@router.post(
    "/api/embedding/warm",
    summary="Download/load the configured embedding model now",
    tags=["config"],
)
async def warm_embedding():
    """Starts (or restarts) the warm-up in the background and returns the
    status right away; poll GET /api/embedding/status for progress. A
    download is a deployment-wide action, so this is admin-gated like
    saving settings."""
    require_admin("download the embedding model")
    return embedding_status.warm(force=True)


def _caller_is_operator() -> bool:
    """Whether the caller may see deployment addresses (an admin, or anyone
    on an open one-person install)."""
    try:
        require_admin("see the embedding servers' addresses")
        return True
    except HTTPException:
        return False


@router.get(
    "/api/embedding/options",
    summary="What the first-run picker can offer on this host",
    tags=["config"],
)
async def embedding_options():
    """
    Everything the first-run screen needs in one call: which local backend
    is installed and whether its model is already on disk, whether
    huggingface.co is reachable (null when offline — not probed), whether an
    Ollama server answers and which embedding models it has, which hosted
    providers already have a key, and a single recommendation.
    """
    import asyncio

    from services.embedder import (
        fastembed_importable,
        hub_host,
        local_model_cached,
        resolve_local_backend,
        sentence_transformers_importable,
        INSTALL_FASTEMBED,
        INSTALL_TORCH,
    )
    from services import model_catalog
    from services.embedding_providers import (
        EMBEDDING_PROVIDERS,
        CLOUD_EMBEDDING_PROVIDERS,
        get_provider,
        local_model_entry,
    )

    offline = settings.offline_mode
    current_provider = settings.embedding_provider
    if current_provider == "local":
        current_model = settings.embedding_model
    else:
        current_model = settings.remote_embedding_model or (get_provider(current_provider) or {}).get("default_model", "")

    # Local backend
    local_model = settings.embedding_model or (get_provider("local") or {}).get("default_model", "")
    backend: Optional[str] = None
    install_hint: Optional[str] = None
    try:
        backend = resolve_local_backend(local_model)
    except RuntimeError as e:
        install_hint = str(e)
        if not fastembed_importable() and not sentence_transformers_importable():
            install_hint = f"{INSTALL_FASTEMBED} (recommended) or {INSTALL_TORCH}"
    available = backend is not None
    cached = local_model_cached(local_model, backend) if available else False
    entry = local_model_entry(local_model) or {}

    hf_reachable: Optional[bool]
    tags: Optional[List[str]]
    if offline:
        hf_reachable = None
        tags = await asyncio.to_thread(_ollama_models, settings.ollama_base_url)
    else:
        hf_reachable, tags = await asyncio.gather(
            asyncio.to_thread(_huggingface_reachable),
            asyncio.to_thread(_ollama_models, settings.ollama_base_url),
        )

    hosted = []
    for p in EMBEDDING_PROVIDERS:
        if p["id"] not in CLOUD_EMBEDDING_PROVIDERS or p.get("hidden"):
            continue
        hosted.append({
            "id": p["id"],
            "label": p["label"],
            "key_configured": _embedding_key_source(p) is not None,
            "default_model": p["default_model"],
            "blocked_offline": bool(offline),
        })

    ollama_reachable = tags is not None
    installed_embedding = [r["id"] for r in (tags or []) if "embedding" in r["kinds"]]
    # B2: "nomic-embed-text" is installed when "nomic-embed-text:latest" is.
    ollama_suggested = model_catalog.same_ollama_model_in(
        model_catalog.suggested("ollama", "embedding"), installed_embedding)
    if available and (cached or hf_reachable):
        recommended = "local"
    elif ollama_reachable:
        recommended = "ollama"
    elif any(h["key_configured"] for h in hosted) and not offline:
        recommended = "hosted"
    else:
        recommended = "local"

    status_backend = embedding_status.status().get("backend")
    operator = _caller_is_operator()
    # B5: the site's own embedding server (OpenAI-compatible: vLLM, TEI, a
    # gateway). Offered in offline mode too: it is on the site's network.
    custom_configured = bool((settings.embedding_base_url or "").strip())
    custom = {
        "configured": custom_configured,
        "model": settings.remote_embedding_model if current_provider == "openai_compatible" else "",
        # An internal address: only for whoever may change it.
        "base_url": (settings.embedding_base_url or "") if operator else "",
    }
    return {
        "current": {
            "provider": current_provider,
            "model": current_model,
            "backend": status_backend if current_provider == "local" else None,
        },
        "offline_mode": offline,
        "recommended": recommended,
        "local": {
            "available": available,
            "backend": backend,
            "model": local_model,
            "model_label": entry.get("label") or local_model,
            "size_mb": int(entry.get("size_mb") or 0),
            "cached": cached,
            # Named for the default; true for whichever source model_source is.
            "huggingface_reachable": hf_reachable,
            # A mirror's host is an internal address: named to operators only.
            "model_source": hub_host() if operator or hub_host() == "huggingface.co" else "the download mirror",
            "install_hint": install_hint,
        },
        "ollama": {
            "reachable": ollama_reachable,
            "base_url": settings.ollama_base_url if operator else "this site's Ollama server",
            # Ollama's own "embedding" capability decides; the name patterns
            # only stand in for Ollama too old to report one.
            "embedding_models": installed_embedding,
            "suggested": ollama_suggested,
        },
        "hosted": hosted,
        "custom": custom,
    }


class EmbeddingSelectRequest(BaseModel):
    """One choice from the first-run picker."""

    provider: str
    model: Optional[str] = None
    api_key: Optional[str] = None
    base_url: Optional[str] = None
    warm: bool = True
    # Ollama only: the model is not on the Ollama server yet; pull it, and
    # warm up when the pull ends (B3).
    pull: bool = False


@router.post(
    "/api/embedding/select",
    summary="Choose the embedding provider and start warming it",
    tags=["config"],
)
async def select_embedding(req: EmbeddingSelectRequest):
    """
    Saves the choice through the same path as POST /api/config (so the
    re-index rule is the same: `needs_reindex` is true only when something
    that changes the vectors actually changed), then kicks off the warm-up
    unless `warm` is false. Admin-gated like every deployment-wide setting.
    """
    from services.config_manager import MASKED_SECRET
    from services.embedding_providers import CLOUD_EMBEDDING_PROVIDERS, get_provider

    require_admin("change the embedding provider")

    entry = get_provider(req.provider)
    if entry is None:
        raise HTTPException(status_code=400, detail=f"Unknown embedding provider: {req.provider}")
    if settings.offline_mode and req.provider in CLOUD_EMBEDDING_PROVIDERS:
        raise HTTPException(
            status_code=400,
            detail=(
                f"{entry['label']} sends document text to an external service, which this "
                f"deployment forbids (OFFLINE_MODE). Choose the built-in model, Ollama, or a "
                f"self-hosted endpoint."
            ),
        )

    updates: dict = {"embedding_provider": req.provider}
    if req.model is not None:
        updates["embedding_model" if req.provider == "local" else "remote_embedding_model"] = req.model
    if req.api_key is not None and req.api_key != MASKED_SECRET:
        updates["embedding_api_key"] = req.api_key
    if req.base_url is not None:
        # Ollama's address lives in its own field; every other custom
        # endpoint is EMBEDDING_BASE_URL.
        updates["ollama_base_url" if req.provider == "ollama" else "embedding_base_url"] = req.base_url

    result = config_manager.update_config(updates)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail="; ".join(result.get("errors") or ["could not save"]))
    _audit_config_change(result)

    if req.provider == "ollama" and req.pull and req.model:
        status = embedding_status.select_and_pull_ollama(req.model.strip())
    elif req.warm:
        status = embedding_status.warm(force=True)
    else:
        embedding_status.reset()
        status = embedding_status.status()
    return {
        "saved": True,
        "needs_reindex": bool(result.get("requires_reindex")),
        "status": status,
    }


class OllamaPullRequest(BaseModel):
    model: str


@router.post(
    "/api/embedding/ollama/pull",
    summary="Pull an embedding model on the Ollama server",
    tags=["config"],
)
async def pull_ollama_embedding_model(req: OllamaPullRequest):
    """Starts `ollama pull <model>` on the configured Ollama server in the
    background and returns the status; while the provider is `ollama` the
    pull's byte counts show up as `downloading` progress, and the warm-up
    re-runs when the pull finishes."""
    require_admin("pull an Ollama model")
    model = (req.model or "").strip()
    if not model:
        raise HTTPException(status_code=400, detail="model is required")
    return embedding_status.pull_ollama_model(model)
