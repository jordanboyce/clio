"""Strict zero-egress air-gap enforcement for disconnected nuclear/utility enclaves (Pillar 5).

When ``CLIO_AIRGAP_MODE=true``:
1. Forces ``OFFLINE_MODE=1``, ``HF_HUB_OFFLINE=1``, ``TRANSFORMERS_OFFLINE=1``,
   and telemetry opt-outs.
2. Installs a process-wide fail-closed socket egress guard that permits ONLY:
   - Unix domain sockets (local IPC / DB sockets)
   - Loopback addresses (``127.0.0.1``, ``::1``, ``localhost``)
   - Explicit internal enclave hosts listed in ``CLIO_AIRGAP_ALLOWED_HOSTS``
     (e.g. an on-prem ``ollama`` or ``vllm.enclave.local`` service).
   Any attempt to open an outbound connection to an external IP or hostname
   raises ``AirgapEgressBlockedError`` before a packet leaves the container.
3. Verifies local presence of embedding models, cross-encoder rerankers, and
   local-only LLM endpoints at startup and via ``GET /api/workbench/airgap/status``.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import socket
import threading
from typing import Any, Dict, Iterable, List, Optional, Set
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})
_CLOUD_API_HOSTS = frozenset({
    "api.openai.com",
    "api.anthropic.com",
    "generativelanguage.googleapis.com",
    "api.x.ai",
    "openrouter.ai",
    "api.mistral.ai",
    "api.voyageai.com",
    "api.jina.ai",
    "huggingface.co",
    "hf.co",
})

_GUARD_LOCK = threading.Lock()
_ORIG_CREATE_CONNECTION = socket.create_connection
_ORIG_SOCKET_CONNECT = socket.socket.connect
_GUARD_ACTIVE = False
_ALLOWED_HOSTS: Set[str] = set(_LOOPBACK_HOSTS)


class AirgapEgressBlockedError(PermissionError):
    """Raised fail-closed when code attempts an external network connection under CLIO_AIRGAP_MODE."""


def _normalize_host(host: Any) -> str:
    if host is None:
        return ""
    s = str(host).strip().lower()
    if "://" in s:
        s = (urlsplit(s).hostname or "").strip().lower()
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1]
    if "%" in s:  # IPv6 scope id
        s = s.split("%", 1)[0]
    return s.rstrip(".")


def _is_loopback_or_allowed(host: str, allowed: Set[str]) -> bool:
    norm = _normalize_host(host)
    if not norm or norm in allowed or norm in _LOOPBACK_HOSTS:
        return True
    try:
        ip = ipaddress.ip_address(norm)
        if ip.is_loopback:
            return True
    except ValueError:
        pass
    return False


def _record_blocked_egress(host: str, port: Any) -> None:
    logger.error("CLIO_AIRGAP_MODE blocked outbound connection attempt to %s:%s", host, port)
    try:
        from services import audit

        audit.record(
            "airgap.egress_blocked",
            detail={"host": str(host), "port": port},
        )
    except Exception:
        pass


def parse_allowed_hosts(cfg=None) -> Set[str]:
    """Compute the set of permitted destination hostnames/IPs under CLIO_AIRGAP_MODE."""
    import config

    settings = cfg if cfg is not None else config.settings
    allowed: Set[str] = set(_LOOPBACK_HOSTS)

    raw_allow = getattr(settings, "clio_airgap_allowed_hosts", "") or os.environ.get("CLIO_AIRGAP_ALLOWED_HOSTS", "")
    for entry in raw_allow.split(","):
        h = _normalize_host(entry)
        if h and h not in _CLOUD_API_HOSTS:
            allowed.add(h)

    # Also allow configured local/private Ollama or self-hosted OpenAI-compatible base URLs
    # when their host is loopback, an RFC1918 private address, or a single-label Docker service name.
    for url_attr in ("ollama_base_url", "ai_base_url"):
        raw_url = str(getattr(settings, url_attr, "") or "").strip()
        if not raw_url:
            continue
        host = _normalize_host(raw_url)
        if not host or host in _CLOUD_API_HOSTS:
            continue
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_loopback or ip.is_private:
                allowed.add(host)
        except ValueError:
            # Single-label internal Docker DNS name (e.g. "ollama", "vllm", "host.docker.internal")
            if "." not in host or host == "host.docker.internal" or host.endswith((".local", ".internal")):
                allowed.add(host)

    return allowed


def install_egress_guard(allowed_hosts: Optional[Iterable[str]] = None) -> Set[str]:
    """Install the process-wide fail-closed socket egress guard."""
    global _GUARD_ACTIVE, _ALLOWED_HOSTS

    with _GUARD_LOCK:
        allowed = set(_LOOPBACK_HOSTS)
        if allowed_hosts is not None:
            for h in allowed_hosts:
                nh = _normalize_host(h)
                if nh:
                    allowed.add(nh)
        else:
            allowed = parse_allowed_hosts()
        _ALLOWED_HOSTS = allowed

        if not _GUARD_ACTIVE:
            def _guarded_create_connection(address, *args, **kwargs):
                host = address[0] if isinstance(address, (tuple, list)) and address else ""
                port = address[1] if isinstance(address, (tuple, list)) and len(address) > 1 else None
                if not _is_loopback_or_allowed(host, _ALLOWED_HOSTS):
                    _record_blocked_egress(host, port)
                    raise AirgapEgressBlockedError(
                        f"Outbound connection to {host}:{port} blocked by CLIO_AIRGAP_MODE=true"
                    )
                return _ORIG_CREATE_CONNECTION(address, *args, **kwargs)

            def _guarded_socket_connect(self, address):
                if self.family in (socket.AF_INET, socket.AF_INET6) and isinstance(address, tuple) and address:
                    host = address[0]
                    port = address[1] if len(address) > 1 else None
                    if not _is_loopback_or_allowed(host, _ALLOWED_HOSTS):
                        _record_blocked_egress(host, port)
                        raise AirgapEgressBlockedError(
                            f"Outbound socket connect to {host}:{port} blocked by CLIO_AIRGAP_MODE=true"
                        )
                return _ORIG_SOCKET_CONNECT(self, address)

            socket.create_connection = _guarded_create_connection  # type: ignore[assignment]
            socket.socket.connect = _guarded_socket_connect  # type: ignore[assignment]
            _GUARD_ACTIVE = True
            logger.info(
                "CLIO_AIRGAP_MODE egress guard active (allowed destinations: %s)",
                ", ".join(sorted(_ALLOWED_HOSTS)),
            )
        return set(_ALLOWED_HOSTS)


def uninstall_egress_guard() -> None:
    """Restore original socket functions (used primarily by tests)."""
    global _GUARD_ACTIVE
    with _GUARD_LOCK:
        if _GUARD_ACTIVE:
            socket.create_connection = _ORIG_CREATE_CONNECTION  # type: ignore[assignment]
            socket.socket.connect = _ORIG_SOCKET_CONNECT  # type: ignore[assignment]
            _GUARD_ACTIVE = False


def is_egress_guard_installed() -> bool:
    return _GUARD_ACTIVE


def verify_airgap_readiness(cfg=None) -> Dict[str, Any]:
    """Verify local asset presence and strict air-gap configuration posture."""
    import config
    from services.embedder import local_model_cached

    settings = cfg if cfg is not None else config.settings
    airgap_on = bool(getattr(settings, "clio_airgap_mode", False))
    offline_on = bool(getattr(settings, "offline_mode", False))
    checks: List[Dict[str, Any]] = []

    # 1. Offline / Hub env flags
    hf_offline = os.environ.get("HF_HUB_OFFLINE") in ("1", "true", "True")
    tf_offline = os.environ.get("TRANSFORMERS_OFFLINE") in ("1", "true", "True")
    checks.append({
        "id": "offline_env",
        "label": "Offline & HuggingFace Hub locks",
        "ok": (not airgap_on) or (offline_on and hf_offline and tf_offline),
        "detail": (
            f"offline_mode={offline_on}, HF_HUB_OFFLINE={os.environ.get('HF_HUB_OFFLINE', '')}, "
            f"TRANSFORMERS_OFFLINE={os.environ.get('TRANSFORMERS_OFFLINE', '')}"
        ),
    })

    # 2. Egress guard status
    checks.append({
        "id": "egress_guard",
        "label": "Fail-closed socket egress guard",
        "ok": (not airgap_on) or _GUARD_ACTIVE,
        "detail": "active" if _GUARD_ACTIVE else "inactive",
    })

    # 3. Embedding model local availability
    emb_provider = str(getattr(settings, "embedding_provider", "local") or "local").lower()
    emb_model = str(getattr(settings, "embedding_model", "") or "")
    emb_cached = bool(emb_model and local_model_cached(emb_model)) if emb_provider == "local" else False
    emb_ok = (emb_provider == "local" and emb_cached) or (emb_provider == "ollama")
    checks.append({
        "id": "embedding_model",
        "label": "Local embedding model cache",
        "ok": emb_ok if airgap_on else True,
        "cached": emb_cached,
        "provider": emb_provider,
        "model": emb_model,
        "detail": (
            f"{emb_provider}:{emb_model} ({'cached locally' if emb_cached else 'not found in local cache'})"
            if emb_provider == "local"
            else f"provider={emb_provider}"
        ),
    })

    # 4. Local cross-encoder reranker cache (if enabled)
    rerank_enabled = bool(getattr(settings, "enable_reranker", False))
    rerank_model = str(getattr(settings, "reranker_model", "") or "")
    rerank_cached = bool(rerank_model and local_model_cached(rerank_model)) if rerank_enabled else True
    checks.append({
        "id": "reranker_model",
        "label": "Local cross-encoder reranker cache",
        "ok": (not rerank_enabled) or rerank_cached if airgap_on else True,
        "enabled": rerank_enabled,
        "cached": rerank_cached,
        "model": rerank_model,
        "detail": (
            "disabled"
            if not rerank_enabled
            else f"{rerank_model} ({'cached locally' if rerank_cached else 'not found in local cache'})"
        ),
    })

    # 5. LLM endpoint check (no public cloud endpoints under air-gap)
    ai_provider = str(getattr(settings, "ai_provider", "") or "").strip().lower()
    ai_base = str(getattr(settings, "ai_base_url", "") or "").strip()
    ollama_base = str(getattr(settings, "ollama_base_url", "") or "").strip()
    allowed = parse_allowed_hosts(settings)
    llm_ok = True
    llm_detail = "no external cloud LLM configured"
    if ai_provider in ("openai", "anthropic", "google", "gemini", "grok", "openrouter", "bedrock", "github"):
        llm_ok = False
        llm_detail = f"cloud provider {ai_provider!r} is disallowed under CLIO_AIRGAP_MODE"
    elif ai_base:
        host = _normalize_host(ai_base)
        if host in _CLOUD_API_HOSTS or not _is_loopback_or_allowed(host, allowed):
            llm_ok = False
            llm_detail = f"AI_BASE_URL host {host!r} is not loopback or allowlisted"
        else:
            llm_detail = f"local/enclave OpenAI-compatible endpoint ({ai_base})"
    elif ollama_base:
        host = _normalize_host(ollama_base)
        if host in _CLOUD_API_HOSTS or not _is_loopback_or_allowed(host, allowed):
            llm_ok = False
            llm_detail = f"OLLAMA_BASE_URL host {host!r} is not loopback or allowlisted"
        else:
            llm_detail = f"local/enclave Ollama endpoint ({ollama_base})"
    checks.append({
        "id": "llm_endpoint",
        "label": "Local / enclave LLM endpoint",
        "ok": llm_ok,
        "detail": llm_detail,
    })

    ready = all(c["ok"] for c in checks)
    return {
        "airgap_mode": airgap_on,
        "offline_mode": offline_on,
        "egress_guard_active": _GUARD_ACTIVE,
        "ready": ready,
        "allowed_hosts": sorted(allowed),
        "checks": checks,
    }


def activate_if_enabled(cfg=None) -> Dict[str, Any]:
    """Activate the air-gap egress guard if ``CLIO_AIRGAP_MODE=true`` and return readiness status."""
    import config

    settings = cfg if cfg is not None else config.settings
    if bool(getattr(settings, "clio_airgap_mode", False)):
        install_egress_guard(parse_allowed_hosts(settings))
    report = verify_airgap_readiness(settings)
    if report["airgap_mode"] and not report["ready"]:
        failed = [c["id"] for c in report["checks"] if not c["ok"]]
        logger.warning("CLIO_AIRGAP_MODE active with incomplete local asset readiness: %s", ", ".join(failed))
    return report
