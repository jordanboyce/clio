"""Deployment readiness: is this install actually ready to run where it is going?

One list of checks, three consumers: ``GET /api/system/readiness`` (the About
dialog and any monitoring), ``scripts/preflight.py`` (run before an image is
carried into a secure environment, and again on arrival), and the startup
guard for ``CLIO_PROFILE=secure``, which refuses to start when a *fatal*
posture check fails instead of logging a warning nobody reads.

Each check answers a question an accreditation reviewer asks: is the network
boundary what we said it is, is everything the product needs already on the
machine, and where could data leave. Nothing here changes state; the only
network traffic is the optional ``probe`` of the configured model endpoint.

The report also lists every outbound path the current configuration allows
(``egress``) so "what can this talk to?" has a single answer that is
generated from the live settings rather than written from memory.
"""

from __future__ import annotations

import logging
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from config import CLOUD_AI_PROVIDERS, MIN_AUTH_PASSWORD_LENGTH, settings

logger = logging.getLogger(__name__)

PASS, WARN, FAIL = "pass", "warn", "fail"

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_LOW_DISK_WARN = 2 * 1024 ** 3
_LOW_DISK_FAIL = 200 * 1024 ** 2


def _check(id: str, group: str, title: str, status: str, detail: str, fix: str = "") -> Dict[str, Any]:
    return {"id": id, "group": group, "title": title, "status": status, "detail": detail, "fix": fix}


def is_secure_profile() -> bool:
    return settings.clio_profile == "secure"


def is_public_profile() -> bool:
    return settings.clio_profile == "public"


def _secure_or(secure_status: str, other: str = WARN) -> str:
    """A posture gap is a failure under the secure profile and a warning otherwise."""
    return secure_status if is_secure_profile() else other


def _strict_or(strict_status: str, other: str = WARN) -> str:
    """A posture gap is a failure under secure or public profiles."""
    return strict_status if (is_secure_profile() or is_public_profile()) else other


def reachable_beyond_host(cfg=None) -> bool:
    """Can another machine open the port?

    HOST decides, except inside a container, where HOST is always 0.0.0.0
    and the published interface (BIND_ADDRESS, passed through by compose) is
    what actually limits exposure. A loopback publish is loopback.

    ``cfg`` lets a caller that holds a fresher Settings (main.py after a
    reload under test) be judged on that rather than the one imported here.
    """
    cfg = cfg if cfg is not None else settings
    if cfg.host in _LOOPBACK_HOSTS:
        return False
    bind = cfg.bind_address.strip()
    return not bind or bind not in _LOOPBACK_HOSTS


_reachable_beyond_host = reachable_beyond_host


def auth_gate(cfg=None) -> Optional[str]:
    """What turns an anonymous request away, if anything.

    Naming an identity provider is not on this list. IDENTITY_PROVIDER says how
    to work out who a caller is; on its own it admits callers with no credential,
    as main.py's auth middleware does for any deployment with no gate.

    ``cfg`` works as it does for ``reachable_beyond_host``.
    """
    cfg = cfg if cfg is not None else settings
    if cfg.auth_password:
        return "AUTH_PASSWORD"
    if cfg.auth_require_identity:
        return f"identity provider ({cfg.identity_provider})"
    if cfg.private_collections:
        return f"private collections, identity provider ({cfg.identity_provider})"
    return None


def _no_gate_problem() -> tuple[str, str]:
    """(what is wrong, how to fix it) for a reachable deployment with no gate."""
    from services import identity

    if identity.active_provider():
        return (
            f"IDENTITY_PROVIDER={settings.identity_provider} is set, but nothing requires it: a request with "
            f"no credential is still served, on {settings.host}. Anyone who can reach the port can read, "
            "change and delete every document.",
            "Set AUTH_REQUIRE_IDENTITY=true (or PRIVATE_COLLECTIONS=true), or set AUTH_PASSWORD.",
        )
    return (
        f"Listening on {settings.host} with no password or identity provider: anyone who can "
        "reach the port can read, change and delete every document.",
        "Set AUTH_PASSWORD, set IDENTITY_PROVIDER with AUTH_REQUIRE_IDENTITY=true, or bind "
        "HOST=127.0.0.1 behind a proxy.",
    )


# ── Posture ──────────────────────────────────────────────────────────────

def _posture_checks() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if is_secure_profile():
        profile_detail = "secure: offline, fail-closed on unsafe exposure"
    elif is_public_profile():
        profile_detail = "public: read-only anonymous Ask, per-IP rate limits, daily budget, AI label, admin UI off"
    else:
        profile_detail = "standard (set CLIO_PROFILE=secure or CLIO_PROFILE=public for hardened defaults)"
    out.append(_check("profile", "posture", "Deployment profile", PASS, profile_detail))

    if settings.offline_mode:
        out.append(_check("offline", "posture", "Offline mode", PASS,
                          "Cloud AI providers, hosted embeddings, web links and model downloads are disabled."))
    else:
        out.append(_check("offline", "posture", "Offline mode", _secure_or(FAIL),
                          "OFFLINE_MODE is off: cloud providers and downloads are permitted.",
                          "Set OFFLINE_MODE=1 (the secure profile does this for you)."))

    gate = auth_gate()
    if gate:
        out.append(_check("auth", "posture", "Access control", PASS, f"Requests need a credential ({gate})."))
        if settings.auth_password and len(settings.auth_password) < MIN_AUTH_PASSWORD_LENGTH:
            out.append(_check("password", "posture", "Password strength", _secure_or(FAIL),
                              f"AUTH_PASSWORD is shorter than {MIN_AUTH_PASSWORD_LENGTH} characters.",
                              "Set a longer one: python scripts/setup.py --password generates one."))
    elif settings.read_only_mode and not settings.admin_ui_enabled:
        out.append(_check("auth", "posture", "Access control", PASS,
                          "Public read-only mode: anonymous visitors may search and ask; mutations and admin UI are disabled."))
    elif _reachable_beyond_host():
        problem, fix = _no_gate_problem()
        out.append(_check("auth", "posture", "Access control", _secure_or(FAIL), problem, fix))
    else:
        out.append(_check("auth", "posture", "Access control", PASS,
                          "Bound to loopback only; the machine's own users are the audience."))

    if settings.cors_allow_origins.strip() == "*":
        out.append(_check("cors", "posture", "Cross-origin access", _strict_or(FAIL),
                          "CORS_ALLOW_ORIGINS=* lets any web page the user visits read this API.",
                          "List the origins that need access, or leave it empty."))
    else:
        out.append(_check("cors", "posture", "Cross-origin access", PASS,
                          "Only listed origins" if settings.cors_allow_origins.strip() else "No cross-origin access."))

    if is_public_profile():
        out.append(_check(
            "public_read_only", "posture", "Read-only mode",
            PASS if settings.read_only_mode else FAIL,
            "Mutations and uploads are disabled for anonymous visitors." if settings.read_only_mode
            else "READ_ONLY_MODE is off under CLIO_PROFILE=public.",
            "" if settings.read_only_mode else "Set READ_ONLY_MODE=true.",
        ))
        out.append(_check(
            "public_admin_off", "posture", "Admin UI disabled",
            PASS if not settings.admin_ui_enabled else FAIL,
            "Admin UI and /api/admin/* endpoints are disabled." if not settings.admin_ui_enabled
            else "ADMIN_UI_ENABLED is on under CLIO_PROFILE=public.",
            "" if not settings.admin_ui_enabled else "Set ADMIN_UI_ENABLED=false.",
        ))
        rl_ok = settings.rate_limit_enabled and settings.rate_limit_chat_per_minute > 0
        out.append(_check(
            "public_rate_limits", "posture", "Per-IP rate limits",
            PASS if rl_ok else FAIL,
            f"Enabled (Ask {settings.rate_limit_chat_per_minute}/min, Search {settings.rate_limit_search_per_minute}/min)."
            if rl_ok else "Per-IP rate limiting for Ask is disabled under CLIO_PROFILE=public.",
            "" if rl_ok else "Set RATE_LIMIT_ENABLED=true and RATE_LIMIT_CHAT_PER_MINUTE > 0.",
        ))
        budget_ok = settings.chat_daily_token_budget > 0
        out.append(_check(
            "public_token_budget", "posture", "Daily token budget",
            PASS if budget_ok else FAIL,
            f"Daily token cap set to {settings.chat_daily_token_budget:,} tokens."
            if budget_ok else "CHAT_DAILY_TOKEN_BUDGET is unlimited (0) under CLIO_PROFILE=public.",
            "" if budget_ok else "Set CHAT_DAILY_TOKEN_BUDGET to a positive daily cap.",
        ))
        label_ok = settings.require_ai_disclaimer and bool((settings.ai_disclaimer_text or "").strip())
        out.append(_check(
            "public_ai_disclaimer", "posture", "AI disclaimer label",
            PASS if label_ok else FAIL,
            f"Required label active: {settings.ai_disclaimer_text!r}."
            if label_ok else "REQUIRE_AI_DISCLAIMER is off or AI_DISCLAIMER_TEXT is empty under CLIO_PROFILE=public.",
            "" if label_ok else "Set REQUIRE_AI_DISCLAIMER=true and a non-empty AI_DISCLAIMER_TEXT.",
        ))
        retention_ok = (
            settings.audit_retention_days > 0
            and settings.search_history_retention_days <= 30
            and settings.usage_retention_days <= 180
        )
        out.append(_check(
            "public_retention", "posture", "Log retention policy",
            PASS if retention_ok else FAIL,
            f"Search {settings.search_history_retention_days}d, usage {settings.usage_retention_days}d, "
            f"feedback {settings.answer_feedback_retention_days}d, audit {settings.audit_retention_days}d."
            if retention_ok else "Unbounded or excessive log retention under CLIO_PROFILE=public.",
            "" if retention_ok else "Set AUDIT_RETENTION_DAYS > 0, SEARCH_HISTORY_RETENTION_DAYS <= 30, USAGE_RETENTION_DAYS <= 180.",
        ))

    if _reachable_beyond_host() and not (settings.ssl_certfile and settings.ssl_keyfile):
        if settings.auth_password:
            # The shared password rides on every request, so this is the case
            # that matters most. Still a warning: a proxy in front is invisible here.
            detail = ("Not serving TLS itself, and AUTH_PASSWORD is sent with every request. Unless a "
                      "TLS-terminating proxy is in front, the password and every document cross the "
                      "network in clear text.")
        else:
            detail = ("Not serving TLS itself. Fine behind a TLS-terminating proxy; otherwise traffic "
                      "crosses the network in clear text.")
        out.append(_check("tls", "posture", "Transport encryption", WARN, detail,
                          "Set SSL_CERTFILE/SSL_KEYFILE, or terminate TLS at a reverse proxy."))
    else:
        out.append(_check("tls", "posture", "Transport encryption", PASS,
                          "TLS configured." if settings.ssl_certfile else "Loopback only; no network exposure."))

    from middleware.boundary import allowed_hostnames

    names = allowed_hostnames(settings)
    if names is None and _reachable_beyond_host():
        out.append(_check("hosts", "posture", "Host names", WARN,
                          "Reachable from the network and answering to any Host name, so a web page "
                          "can reach it through DNS rebinding.",
                          "Set ALLOWED_HOSTS to the names people use to reach it."))
    elif names is None:
        out.append(_check("hosts", "posture", "Host names", PASS,
                          "Loopback only, with a credential required; any Host name a proxy in front "
                          "forwards is accepted. ALLOWED_HOSTS narrows that."))
    else:
        out.append(_check("hosts", "posture", "Host names", PASS,
                          "Answers only to: " + ", ".join(sorted(names)) + "."))

    out.append(_check(
        "audit", "posture", "Agent access audit",
        PASS if settings.mcp_audit_tool_calls else WARN,
        "Every MCP tool call is recorded." if settings.mcp_audit_tool_calls
        else "MCP reads are not individually audited (writes always are).",
        "" if settings.mcp_audit_tool_calls else "Set MCP_AUDIT_TOOL_CALLS=true.",
    ))
    return out


def _proxy_address_check() -> List[Dict[str, Any]]:
    """Every request from one private address: a proxy uvicorn does not trust."""
    import os

    from middleware.request_context import single_private_source

    source = single_private_source()
    if not source or not reachable_beyond_host():
        return []
    if not auth_gate() and not (is_public_profile() or settings.read_only_mode):
        return []
    trusted = os.environ.get("FORWARDED_ALLOW_IPS", "")
    impact = (
        "Per-IP rate limits are counted per address, so every public visitor shares one bucket"
        if (is_public_profile() or settings.read_only_mode) and not auth_gate()
        else "Failed sign-ins are counted per address, so one person guessing a password locks everyone out"
    )
    return [_check(
        "proxy_address", "posture", "Client addresses", WARN,
        f"Every request so far came from {source}, which looks like a reverse proxy. {impact}"
        + (f" (FORWARDED_ALLOW_IPS is {trusted!r}, which does not cover it)." if trusted else "."),
        f"Set FORWARDED_ALLOW_IPS={source} (the proxy's address) so the client's own address from "
        "X-Forwarded-For is used, and have the proxy set that header. docker-compose.proxy.yml does both.",
    )]


def public_profile_errors() -> List[str]:
    """Fatal problems under ``CLIO_PROFILE=public`` (empty for any other profile)."""
    if not is_public_profile():
        return []
    return [
        c["detail"] + (f" {c['fix']}" if c["fix"] else "")
        for c in _posture_checks()
        if c["status"] == FAIL
    ]


def secure_profile_errors() -> List[str]:
    """Fatal problems under ``CLIO_PROFILE=secure`` (empty for any other profile).

    The startup guard raises with these, so a hardened deployment cannot come
    up in a weaker shape than it was declared to have.
    """
    if not is_secure_profile():
        return []
    problems = [c["detail"] + (f" {c['fix']}" if c["fix"] else "")
                for c in _posture_checks() if c["status"] == FAIL]
    if settings.embedding_provider not in ("local", "ollama", "openai_compatible"):
        problems.append(
            f"EMBEDDING_PROVIDER={settings.embedding_provider} sends your documents to a hosted service. "
            "Use local, ollama or openai_compatible (your own endpoint)."
        )
    if settings.ai_provider and settings.ai_provider in CLOUD_AI_PROVIDERS and settings.ai_provider != "openai_compatible":
        problems.append(
            f"AI_PROVIDER={settings.ai_provider} is a hosted service. Use ollama or openai_compatible "
            "(your own endpoint)."
        )
    return problems


# ── Models and capabilities ──────────────────────────────────────────────

def _embedding_check() -> Dict[str, Any]:
    from services import embedder

    provider = settings.embedding_provider
    if provider != "local":
        from services.embedding_providers import PROVIDER_IDS  # noqa: F401 - validated at settings load
        hosted = provider not in ("ollama", "openai_compatible")
        if hosted:
            return _check("embedding", "models", "Embedding model",
                          FAIL if (settings.offline_mode or is_secure_profile()) else WARN,
                          f"Provider '{provider}' is a hosted service: chunk text and queries leave the machine.",
                          "Use EMBEDDING_PROVIDER=local (default) or your own endpoint.")
        endpoint = settings.embedding_base_url or settings.ollama_base_url
        from services.embedding_status import embedding_status

        failed = embedding_status.failure_for(settings.remote_embedding_model)
        if failed:
            # Matrix row 6: a site embedding server that was down at start
            # passed here while the footer said search is keyword-only.
            return _check("embedding", "models", "Embedding model", WARN,
                          f"{provider} at your own endpoint ({endpoint}) did not answer: {failed} "
                          "Until it does, sources still index and search works by keyword only.",
                          "Start the embedding server or make it reachable from this one, then use Check again "
                          "in Settings, Indexing.")
        return _check("embedding", "models", "Embedding model", PASS,
                      f"{provider} at your own endpoint ({endpoint}).")

    model = settings.embedding_model
    try:
        backend = embedder.resolve_local_backend(model)
    except RuntimeError as e:
        return _check("embedding", "models", "Embedding model", FAIL, str(e),
                      "Install fastembed (default) or the PyTorch extras, or use the prebuilt image.")
    if embedder.local_model_cached(model, backend):
        return _check("embedding", "models", "Embedding model", PASS,
                      f"{model} is in the local cache ({backend}); nothing is downloaded at run time.")
    from services.embedding_status import embedding_status

    failed = embedding_status.failure_for(model)
    if failed:
        # Matrix row 3: the download was tried and failed; "it will download
        # on first use" contradicted the first-run screen and the footer.
        return _check("embedding", "models", "Embedding model", WARN,
                      f"{model} is not in the local cache, and downloading it failed: {failed} "
                      "Until it is there, sources still index and search works by keyword only.",
                      "Make the download host reachable from this server, pre-seed the cache (docs/AIRGAP.md), "
                      "or choose Ollama or your own embedding server in Settings.")
    return _check("embedding", "models", "Embedding model", FAIL if embedder.hub_offline() else WARN,
                  f"{model} is not in the local cache" + ("; offline mode cannot download it." if embedder.hub_offline()
                                                          else "; it will download on first use.")
                  + " Until it is there, sources still index and search works by keyword only.",
                  "Build the image with OFFLINE_BUNDLE=1, or run scripts/prefetch_offline_models.py on a connected "
                  "machine and carry the cache across.")


def _reranker_check() -> Dict[str, Any]:
    from services import reranker

    if settings.enable_reranker is False:
        return _check("reranker", "models", "Result reranker", PASS, "Disabled by ENABLE_RERANKER=false.")
    state = reranker.status()
    if state["active"] and state["cached"]:
        return _check("reranker", "models", "Result reranker", PASS,
                      f"{settings.reranker_model} is on disk ({state['backend']}) and active.")
    if state["backend"] is None:
        return _check("reranker", "models", "Result reranker", WARN,
                      f"No backend can serve {settings.reranker_model}: neither fastembed nor "
                      "sentence-transformers is installed. Search works; ordering of the best results "
                      "is slightly less accurate.",
                      "pip install fastembed (part of requirements.txt).")
    return _check("reranker", "models", "Result reranker", WARN,
                  f"{settings.reranker_model} is not on disk for {state['backend']}. "
                  "Search works; ordering of the best results is slightly less accurate.",
                  "Build the image with BAKE_EMBEDDING=1 (the default) or OFFLINE_BUNDLE=1, or run "
                  "scripts/prefetch_offline_models.py on a connected machine and carry the cache across.")


def _compute_check() -> Dict[str, Any]:
    """Whether the models run on a GPU, and why not when one is here."""
    from services import compute_device

    report = compute_device.status()
    title = "GPU"
    whisper = report.get("transcription")
    speech = (f" Recordings are transcribed on the {'GPU' if whisper['device'] == 'cuda' else 'CPU'} "
              f"({whisper['compute_type']})." if whisper else "")
    if report["setting"] == "cpu":
        return _check("compute", "models", title, PASS,
                      "COMPUTE_DEVICE=cpu: the search model, reranker and Whisper run on the CPU.")
    unused = compute_device.gpu_unused_reason(report)
    if unused:
        return _check("compute", "models", title, WARN, unused + speech,
                      "Use the standard amd64 image with the GPU passed in (docker run --gpus all, or "
                      "docker-compose.gpu.yml), or on a native install replace onnxruntime with "
                      "onnxruntime-gpu (requirements-gpu.txt).")
    if report["planned"] != "cpu":
        gpu = f" ({report['gpus'][0]})" if report["gpus"] else ""
        loaded = [name for name in ("embedding", "reranker") if report.get(name)]
        # Nothing loaded yet: CTranslate2, where it is installed, can say
        # whether a CUDA GPU is reachable at all (nvidia-smi is absent from a
        # container given no GPU, but also from some that have one).
        unreachable = (not loaded and report["planned"] == "cuda" and not report["gpus"]
                       and compute_device.cuda_devices() == 0)
        if unreachable or (loaded and all(report[name] == "cpu" for name in loaded)):
            # Standard images now ship CUDA support by default, so on a CPU-only
            # host COMPUTE_DEVICE=auto falling back to CPU is normal (PASS).
            # Only warn if the operator explicitly requested CUDA/DirectML.
            if report["setting"] in ("cuda", "directml"):
                return _check("compute", "models", title, WARN,
                              f"COMPUTE_DEVICE={report['setting']} is set, but no GPU is reachable, "
                              f"so the models run on the CPU.{speech}",
                              "Pass the GPU to the container (docker run --gpus all, docker-compose.gpu.yml, or "
                              "apptainer run --nv), or set COMPUTE_DEVICE=auto / cpu.")
            return _check("compute", "models", title, PASS,
                          f"GPU support ({report['planned']}) is ready, and no GPU is attached here, "
                          f"so the models run on the CPU.{speech}")
        if not loaded:
            return _check("compute", "models", title, PASS,
                          f"The search model and reranker will load on the GPU{gpu} through "
                          f"{report['planned']}; neither has loaded yet.{speech}")
        on = ", ".join(f"{name} on {report[name]}" for name in loaded)
        return _check("compute", "models", title, PASS,
                      f"Models use the GPU{gpu} through {report['planned']} ({on}).{speech}")
    if report["setting"] in ("cuda", "directml"):
        return _check("compute", "models", title, WARN,
                      f"COMPUTE_DEVICE={report['setting']}, but {report['onnxruntime'] or 'onnxruntime'} cannot "
                      f"use it, so the search model and reranker run on the CPU.{speech}",
                      "Install the matching onnxruntime build (requirements-gpu.txt), or use a GPU-enabled image.")
    return _check("compute", "models", title, PASS,
                  f"No GPU this install can use; the search model and reranker run on the CPU.{speech}")


def _audio_check() -> Dict[str, Any]:
    from importlib.util import find_spec

    if find_spec("faster_whisper") is None:
        return _check("audio", "models", "Audio transcription", WARN,
                      "Audio and video recordings cannot be transcribed. Everything else works.",
                      "Install requirements-audio.txt or use the full image.")

    from services import audio_transcriber, embedder

    model = settings.whisper_model
    if audio_transcriber.model_on_disk(model):
        return _check("audio", "models", "Audio transcription", PASS,
                      f"Whisper model '{model}' is on disk; nothing is downloaded at run time.")
    return _check("audio", "models", "Audio transcription", WARN,
                  f"Whisper model '{model}' is not on disk"
                  + ("; offline mode cannot download it, so recordings will be refused. Everything else works."
                     if embedder.hub_offline()
                     else "; it will download on the first recording, and recordings are refused if this "
                          "network blocks that. Everything else works."),
                  "Use the full image (it includes 'base'), build with OFFLINE_BUNDLE=1, or copy the model to "
                  f"{audio_transcriber.whisper_download_dir()} from a connected machine.")


def _capability_checks() -> List[Dict[str, Any]]:
    from services.ocr_engine import get_available_engines

    out = []
    engines = ", ".join(get_available_engines())
    if not settings.enable_ocr:
        out.append(_check(
            "ocr", "models", "Scanned-document OCR", WARN,
            "Turned off: a PDF that is only scanned pages is refused, and scanned pages in other PDFs "
            f"are skipped. Local engines that could run: {engines or 'none'}.",
            "Turn OCR on in Settings, or set ENABLE_OCR=true.",
        ))
    else:
        out.append(_check(
            "ocr", "models", "Scanned-document OCR", PASS if engines else WARN,
            f"Local OCR available ({engines})." if engines
            else "No local OCR engine can run: scanned pages are not read unless a vision model is set.",
            "" if engines else "Install Tesseract and Poppler, or use the full image.",
        ))
    out.append(_audio_check())
    from services import git_source
    git_ok = git_source.git_available()
    out.append(_check(
        "git", "models", "Git repositories", PASS if git_ok else WARN,
        "git is installed; local checkouts and allowlisted remotes can be indexed." if git_ok
        else "git is not installed: repositories are indexed as plain folders and remote clones are unavailable.",
        "" if git_ok else "Install git (the image includes it).",
    ))
    return out


def _ai_check(probe: bool) -> Dict[str, Any]:
    provider, base_url = settings.ai_provider, settings.ai_base_url
    if not provider:
        return _check("ai", "models", "Chat model", WARN,
                      "No deployment-wide model is set. Search, indexing and agent access work; chat needs a model "
                      "chosen in the browser.",
                      "Set AI_PROVIDER, AI_BASE_URL and AI_MODEL to your private endpoint.")
    hosted = provider in CLOUD_AI_PROVIDERS and provider != "openai_compatible"
    if hosted:
        return _check("ai", "models", "Chat model", FAIL if (settings.offline_mode or is_secure_profile()) else WARN,
                      f"{provider} is a hosted service: questions and retrieved passages leave the machine.",
                      "Use AI_PROVIDER=ollama or openai_compatible with your own endpoint.")
    target = base_url or (settings.ollama_base_url if provider == "ollama" else "")
    if not probe or not target:
        return _check("ai", "models", "Chat model", PASS,
                      f"{provider}" + (f" at {target}" if target else "") +
                      (f", model {settings.ai_model}" if settings.ai_model else "") +
                      ("" if probe else " (not probed; run with probe to test the connection)."))
    import httpx

    url = target.rstrip("/") + ("/api/tags" if provider == "ollama" else "/models")
    try:
        r = httpx.get(url, timeout=4.0, headers={"Authorization": f"Bearer {settings.ai_api_key}"} if settings.ai_api_key else None)
        if r.status_code < 400:
            return _check("ai", "models", "Chat model", PASS, f"{target} answered ({provider}).")
        return _check("ai", "models", "Chat model", FAIL, f"{url} returned HTTP {r.status_code}.",
                      "Check AI_BASE_URL and AI_API_KEY.")
    except Exception as e:  # noqa: BLE001
        return _check("ai", "models", "Chat model", FAIL, f"Could not reach {url}: {type(e).__name__}.",
                      "Check AI_BASE_URL, the network route and any private CA (mount it at /certs/ca).")


# ── Storage ──────────────────────────────────────────────────────────────

def _storage_checks() -> List[Dict[str, Any]]:
    out = []
    data_dir = Path(settings.data_dir)
    try:
        probe_file = data_dir / ".readiness-write-test"
        probe_file.write_text("ok")
        probe_file.unlink()
        writable = True
    except OSError as e:
        writable = False
        err = str(e)
    if not writable:
        out.append(_check("data_dir", "storage", "Data directory", FAIL, f"{data_dir} is not writable: {err}",
                          "Fix the volume permissions for the user the container runs as."))
    else:
        free = shutil.disk_usage(data_dir).free
        status = FAIL if free < _LOW_DISK_FAIL else WARN if free < _LOW_DISK_WARN else PASS
        out.append(_check("data_dir", "storage", "Data directory", status,
                          f"{data_dir} is writable; {free / 1024 ** 3:.1f} GiB free.",
                          "" if status == PASS else "Free disk space or move DATA_DIR to a larger volume."))
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(x)")
        conn.close()
        out.append(_check("fts5", "storage", "Keyword index engine", PASS, "SQLite FTS5 is available."))
    except sqlite3.Error:
        out.append(_check("fts5", "storage", "Keyword index engine", FAIL,
                          "This SQLite build lacks FTS5, which keyword search requires.",
                          "Use a standard CPython build or the provided image."))
    return out


# ── Egress ───────────────────────────────────────────────────────────────

def egress_paths() -> List[Dict[str, str]]:
    """Every outbound path the live configuration permits, with where it goes."""
    offline = settings.offline_mode
    paths: List[Dict[str, str]] = []

    def add(kind: str, destination: str, state: str, note: str = "") -> None:
        paths.append({"kind": kind, "destination": destination, "state": state, "note": note})

    # Embeddings
    if settings.embedding_provider == "local":
        add("Embeddings", "in-process", "none", "Chunks and queries never leave the machine.")
    elif settings.embedding_provider in ("ollama", "openai_compatible"):
        add("Embeddings", settings.embedding_base_url or settings.ollama_base_url, "internal", "Your own endpoint.")
    else:
        add("Embeddings", f"hosted ({settings.embedding_provider})", "blocked" if offline else "open",
            "Chunk text and queries are sent out.")

    # Chat model
    if not settings.ai_provider:
        add("Chat model", "chosen per browser", "blocked" if offline else "open",
            "Cloud providers are refused in offline mode; local ones go to the URL entered.")
    elif settings.ai_provider in ("ollama", "openai_compatible"):
        add("Chat model", settings.ai_base_url or settings.ollama_base_url, "internal", "Your own endpoint.")
    else:
        add("Chat model", f"hosted ({settings.ai_provider})", "blocked" if offline else "open",
            "Questions and retrieved passages are sent out.")

    # Web links
    from services.link_fetcher import link_indexing_available
    links_on = link_indexing_available()
    add("Web links", "any public web host" if links_on else "disabled", "open" if links_on else "blocked",
        "Fetched by the server when someone adds a link." if links_on else "The server never fetches web pages.")

    # Scholarly registries (research workspace metadata and references)
    from services.research.lookup import lookup_available
    lookups_on = lookup_available()
    add("Scholarly registries", "api.openalex.org, api.crossref.org, export.arxiv.org, openlibrary.org" if lookups_on else "disabled",
        "open" if lookups_on else "blocked",
        "Only identifiers (DOI, arXiv id, ISBN) and cited titles are sent, never passages."
        if lookups_on else "Paper metadata comes from the paper's own text only.")

    # Git
    allowed = [h.strip() for h in settings.git_allowed_hosts.split(",") if h.strip()]
    if allowed:
        add("Git remotes", ", ".join(allowed), "internal", "Only these hosts may be cloned.")
    elif offline:
        add("Git remotes", "disabled", "blocked", "Remote clones are refused in offline mode.")
    else:
        add("Git remotes", "any public git host", "open", "Private networks still need GIT_ALLOWED_HOSTS.")

    # Alerts
    if settings.alert_webhook_url:
        host = urlparse(settings.alert_webhook_url).hostname or settings.alert_webhook_url
        add("Change alerts", host, "internal", "Change summaries are POSTed here (operator-configured).")

    # Vision OCR / content review with a model
    if settings.vision_ocr_provider not in ("", "none"):
        local = settings.vision_ocr_provider == "ollama"
        add("Image OCR", settings.vision_ocr_provider, "internal" if local else ("blocked" if offline else "open"),
            "Page images are sent to the model." )
    if settings.content_policy_llm_review:
        from services.ai_service import choose_default_provider
        reviewer, _ = choose_default_provider(settings.content_policy_llm_provider)
        if reviewer:
            local = reviewer in ("ollama", "openai_compatible")
            add("Content review", reviewer, "internal" if local else ("blocked" if offline else "open"),
                "Sampled pages are sent for review.")

    from services.embedder import DEFAULT_HUB_ENDPOINT, HUB_DOWNLOAD_HOSTS, hub_endpoint, hub_host

    mirrored = hub_endpoint() != DEFAULT_HUB_ENDPOINT
    # "open", mirror or not: HF_ENDPOINT may name a public mirror as well as an
    # internal one, and this report must not understate an outbound path.
    # B10: every host a download can reach. Through a mirror, only the
    # mirror (config.py turns off the Xet client, which would otherwise go
    # to Hugging Face's storage directly); without one, the hub and the
    # storage hosts its file downloads redirect to.
    add("Model downloads", hub_host() if mirrored else ", ".join(HUB_DOWNLOAD_HOSTS),
        "blocked" if offline else "open",
        "Models load from the local cache only." if offline else (
            "Models download on first use if missing, from this mirror (HF_ENDPOINT) and nowhere else."
            if mirrored else "Models download on first use if missing."))
    add("Telemetry / analytics", "none", "none", "The server and the frontend make no analytics calls.")
    return paths


# ── Report ───────────────────────────────────────────────────────────────

def run_checks(probe: bool = False) -> Dict[str, Any]:
    """The full readiness report. Never raises: a check that errors is a failed check."""
    checks: List[Dict[str, Any]] = []
    builders = [
        ("posture", _posture_checks),
        ("proxy_address", _proxy_address_check),
        ("embedding", lambda: [_embedding_check()]),
        ("reranker", lambda: [_reranker_check()]),
        ("compute", lambda: [_compute_check()]),
        ("capabilities", _capability_checks),
        ("ai", lambda: [_ai_check(probe)]),
        ("storage", _storage_checks),
    ]
    for name, build in builders:
        try:
            checks.extend(build())
        except Exception as e:  # noqa: BLE001
            logger.warning(f"Readiness check '{name}' errored: {e}")
            checks.append(_check(name, "errors", f"{name} check", FAIL, f"The check itself failed: {e}"))

    try:
        egress = egress_paths()
    except Exception as e:  # noqa: BLE001
        logger.warning(f"Readiness egress listing failed: {e}")
        egress = []

    counts = {s: sum(1 for c in checks if c["status"] == s) for s in (PASS, WARN, FAIL)}
    return {
        "ready": counts[FAIL] == 0,
        "profile": settings.clio_profile,
        "offline_mode": settings.offline_mode,
        "counts": counts,
        "checks": checks,
        "egress": egress,
        "probed": probe,
    }
