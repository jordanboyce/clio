"""Configuration management for Clio API."""

import os
from pathlib import Path
from typing import Literal, Optional
from pydantic import AliasChoices, Field, PrivateAttr
from pydantic_settings import BaseSettings, SettingsConfigDict

# Cloud providers that authenticate with a simple API key, passed per-request
# via the X-AI-Key header or stored server-side as a team key via
# /api/agent/config. AWS Bedrock is intentionally absent: it uses the AWS
# SigV4 credential chain (configured server-side), not a header key.
CLOUD_AI_PROVIDERS = ("anthropic", "openai", "grok", "google", "openrouter", "ollama_cloud", "openai_compatible")
ALL_AI_PROVIDERS = CLOUD_AI_PROVIDERS + ("ollama", "llamacpp")

# Providers that no longer exist. A saved config naming one gets this
# sentence instead of a call to an endpoint that is gone.
RETIRED_AI_PROVIDERS = {
    "github": "GitHub Models was retired on 2026-07-30. Choose another provider under Settings, AI Providers.",
}

# What CLIO_PROFILE=secure turns on. Each is only a *default*: a value the
# operator sets explicitly (environment or .env) always wins, so a site can
# still, say, run the secure profile with link indexing re-enabled.
SECURE_PROFILE_DEFAULTS = {
    "offline_mode": True,            # no cloud providers, hosted embeddings or downloads
    "mcp_audit_tool_calls": True,    # every agent read is attributable
    "link_indexing_enabled": False,  # the server does not fetch arbitrary web pages
    "mcp_token_max_days": 90,        # personal MCP tokens are re-minted each quarter
    "trusted_header_allow_legacy_signature": False,  # proxy signatures must carry a time
    "ai_allowed_base_urls": "none",  # model calls go only to AI_BASE_URL / OLLAMA_BASE_URL
    "trust_no_one": True,            # sources are screened for injected instructions and personal data
}

# What CLIO_PROFILE=public turns on for anonymous public visitor deployments
# (e.g. a public portal backed by STI-released reports): read-only Ask/Search,
# per-IP rate limits, a daily token budget, a required AI disclaimer label,
# bounded log retention, and the admin UI/API disabled.
PUBLIC_PROFILE_DEFAULTS = {
    "read_only_mode": True,
    "admin_ui_enabled": False,
    "rate_limit_enabled": True,
    "rate_limit_chat_per_minute": 6,
    "rate_limit_search_per_minute": 30,
    "rate_limit_documents_per_minute": 120,
    "rate_limit_default_per_minute": 60,
    "rate_limit_mcp_per_minute": 60,
    "chat_daily_token_budget": 500_000,
    "require_ai_disclaimer": True,
    "ai_disclaimer_text": "AI-generated, check the citations",
    "search_history_retention_days": 7,
    "usage_retention_days": 30,
    "audit_retention_days": 90,
    "answer_feedback_retention_days": 30,
    "link_indexing_enabled": False,
    "mcp_audit_tool_calls": True,
    "trust_no_one": True,
}


# Environment names renamed in R9 (2026-11-16), new name -> old name. Both
# are read through each field's AliasChoices, new name first; the old one is
# kept for one release and named in a startup log line (main.py) when it is
# the only one set.
RENAMED_SETTINGS = {
    "DEEP_SEARCH_MAX_CONCURRENT": "RESEARCH_MAX_CONCURRENT",
    "DEEP_SEARCH_QUEUE_TIMEOUT_SECONDS": "RESEARCH_QUEUE_TIMEOUT_SECONDS",
    "LIBRARY_MAX_CONCURRENT_JOBS": "RESEARCH_MAX_CONCURRENT_JOBS",
    "LIBRARY_MAX_JOB_DOCUMENTS": "RESEARCH_MAX_JOB_DOCUMENTS",
    # Not R9: the Host allowlist used to guard /mcp only (2026-11-18).
    "ALLOWED_HOSTS": "MCP_ALLOWED_HOSTS",
}

# The env file Settings reads, made absolute when this module is imported.
# Saving in the Settings tab mirrors values back into this same file
# (services/config_manager.py), so a change of working directory, or a second
# instance started in the same folder with its own CLIO_ENV_FILE, never
# rewrites another deployment's file. The variable exists so the test suite
# can run against the shipped defaults; it is not a documented knob.
ENV_FILE = Path(os.environ.get("CLIO_ENV_FILE") or os.environ.get("ASYMPTOTE_ENV_FILE") or ".env").absolute()


# The values each numeric setting can take, as (lowest, highest); None is
# open-ended. A value outside its range used to be accepted and fail only when
# it was used (a zero chunk size at the first upload, a zero worker pool at
# the first request). Settings.__init__ refuses to start with one, and a save
# in Settings (services/config_manager.py) refuses one, each with a message
# that names the setting and the range. Where 0 means "off" or "no limit"
# (the setting's comment says so), 0 is in range.
_UNBOUNDED = None
SETTING_RANGES: dict[str, tuple] = {
    "chat_model_timeout_seconds": (1, 86_400),
    "answer_cache_threshold": (0.0, 1.0),
    "answer_cache_max_per_scope": (0, _UNBOUNDED),
    "chunk_size": (50, 100_000),
    "chunk_overlap": (0, 100_000),
    "default_top_k": (1, 1000),
    "max_top_k": (1, 1000),
    "reranker_candidate_multiplier": (1, 100),
    "rerank_max_concurrent": (0, 1024),
    "rerank_queue_timeout_seconds": (0, 3600),
    "scan_max_concurrent": (0, 1024),
    "entity_boost_weight": (0.0, 10.0),
    "entity_boost_max_candidates": (0, 10_000),
    "chunk_boost_weight": (0.0, 10.0),
    "superseded_penalty": (0.0, 1.0),
    "duplicate_similarity_threshold": (0.0, 1.0),
    "port": (1, 65_535),
    "mcp_top_k": (1, 1000),
    "mcp_semantic_weight": (0.0, 1.0),
    "mcp_max_source_length": (0, _UNBOUNDED),
    "mcp_token_max_days": (0, 36_500),
    "group_membership_max_age_hours": (0, 87_600),
    "postgres_pool_max": (1, 10_000),
    "postgres_pool_timeout_seconds": (0, 3600),
    "hsts_max_age_seconds": (0, _UNBOUNDED),
    "index_idle_unload_seconds": (0, _UNBOUNDED),
    "rate_limit_chat_per_minute": (0, _UNBOUNDED),
    "rate_limit_search_per_minute": (0, _UNBOUNDED),
    "rate_limit_default_per_minute": (0, _UNBOUNDED),
    "rate_limit_documents_per_minute": (0, _UNBOUNDED),
    "rate_limit_mcp_per_minute": (0, _UNBOUNDED),
    "auth_failure_limit": (0, _UNBOUNDED),
    "auth_failure_window_seconds": (1, 86_400),
    "worker_threads": (1, 4096),
    "deep_search_max_concurrent": (0, 1024),
    "deep_search_queue_timeout_seconds": (0, 3600),
    "chat_daily_token_budget": (0, _UNBOUNDED),
    "max_concurrent_index_jobs": (1, 64),
    "job_stall_timeout_seconds": (0, _UNBOUNDED),
    "collection_storage_limit_bytes": (0, _UNBOUNDED),
    "min_free_disk_mb": (0, _UNBOUNDED),
    "search_history_retention_days": (0, _UNBOUNDED),
    "usage_retention_days": (0, _UNBOUNDED),
    "answer_feedback_retention_days": (0, _UNBOUNDED),
    "pii_flag_threshold": (1, 1000),
    "content_policy_llm_sample_pages": (1, 1000),
    "audit_retention_days": (0, _UNBOUNDED),
    "ocr_max_pages": (0, _UNBOUNDED),
    "ocr_max_file_mb": (0, _UNBOUNDED),
    "ollama_num_ctx": (0, 10_000_000),
    "llm_schema_inference_threshold": (0.0, 1.0),
    "bulk_flush_chunks": (1, 100_000),
    "bulk_extract_workers": (1, 256),
    "max_upload_file_mb": (0, _UNBOUNDED),
    "archive_max_uncompressed_mb": (0, _UNBOUNDED),
    "archive_max_members": (0, _UNBOUNDED),
    "archive_max_compression_ratio": (0, _UNBOUNDED),
    "archive_max_xml_elements": (0, _UNBOUNDED),
    "bundle_max_members": (0, _UNBOUNDED),
    "bundle_max_uncompressed_mb": (0, _UNBOUNDED),
    "bundle_max_manifest_mb": (0, _UNBOUNDED),
    "pra_max_file_mb": (0, _UNBOUNDED),
    "pra_max_elements": (0, _UNBOUNDED),
    "extract_timeout_seconds": (1, 86_400),
    "extract_memory_limit_mb": (0, _UNBOUNDED),
    "ocr_timeout_seconds": (1, 86_400),
    "ocr_memory_limit_mb": (0, _UNBOUNDED),
    "transcribe_timeout_seconds": (1, 86_400),
    "transcribe_memory_limit_mb": (0, _UNBOUNDED),
    "git_timeout_seconds": (1, 86_400),
    "source_watch_tick_seconds": (0, 86_400),
    "source_watch_default_minutes": (1, 525_600),
    "link_max_bytes": (1, _UNBOUNDED),
    "link_fetch_timeout_seconds": (1, 3600),
    "research_lookup_timeout_seconds": (1, 600),
    "library_max_job_documents": (1, 100_000),
    "library_max_concurrent_jobs": (1, 64),
}

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def _range_text(low, high) -> str:
    if high is None:
        return f"at least {low}"
    return f"between {low} and {high}"


def setting_problems(values, *, env_names: bool = True) -> list[str]:
    """What is wrong with ``values`` (setting name -> value), one sentence each.

    Only the names present are checked, so a save can pass just what it
    changes merged over what is in force. ``env_names`` names a setting the
    way the environment spells it (CHUNK_SIZE), for the startup error;
    otherwise as the Settings API does (chunk_size).
    """
    def label(name: str) -> str:
        return name.upper() if env_names else name

    problems = []
    for name, (low, high) in SETTING_RANGES.items():
        if name not in values or values[name] is None:
            continue
        value = values[name]
        try:
            number = float(value)
        except (TypeError, ValueError):
            problems.append(f"{label(name)} must be a number {_range_text(low, high)} (it is {value!r}).")
            continue
        if number < low or (high is not None and number > high):
            problems.append(f"{label(name)} must be {_range_text(low, high)} (it is {value}).")
    try:
        if "chunk_size" in values and "chunk_overlap" in values \
                and int(values["chunk_overlap"]) >= int(values["chunk_size"]):
            problems.append(
                f"{label('chunk_overlap')} must be smaller than {label('chunk_size')} "
                f"(they are {values['chunk_overlap']} and {values['chunk_size']})."
            )
        if "default_top_k" in values and "max_top_k" in values \
                and int(values["default_top_k"]) > int(values["max_top_k"]):
            problems.append(
                f"{label('default_top_k')} must not be larger than {label('max_top_k')} "
                f"(they are {values['default_top_k']} and {values['max_top_k']})."
            )
    except (TypeError, ValueError):
        pass  # already reported as not a number
    if "log_level" in values and str(values["log_level"]).upper() not in LOG_LEVELS:
        problems.append(f"{label('log_level')} must be one of {', '.join(LOG_LEVELS)} (it is {values['log_level']!r}).")
    if values.get("db_backend") == "postgresql" and not str(values.get("postgres_url") or "").strip():
        problems.append(f"{label('postgres_url')} is required when {label('db_backend')} is postgresql.")
    return problems


def legacy_setting_names(env_file: str | os.PathLike | None = None) -> list[tuple[str, str]]:
    """(old, new) for every renamed setting set only under its old name, in
    the process environment or the env file. Names compare case-insensitively,
    as the settings themselves do."""
    present = {k.upper() for k in os.environ}
    path = Path(env_file if env_file is not None else ENV_FILE)
    try:
        from dotenv import dotenv_values
        if path.is_file():
            present |= {k.upper() for k in dotenv_values(path)}
    except Exception:  # noqa: BLE001 - a log line must never stop startup
        pass
    return [(old, new) for new, old in RENAMED_SETTINGS.items()
            if old in present and new not in present]


# What the bundled frontend needs and nothing more. Inline styles are for Vue's
# style bindings; data: and blob: images for page previews and generated figures.
DEFAULT_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; font-src 'self' data:; connect-src 'self'; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
)


# The shortest AUTH_PASSWORD the app accepts without a warning (and, under the
# secure profile, at all). scripts/setup.py enforces the same number.
MIN_AUTH_PASSWORD_LENGTH = 12


# Default hybrid-search balance (semantic vs keyword). Shared by the vector
# store, the indexer and the retrieval planner so the three cannot drift.
DEFAULT_SEMANTIC_WEIGHT = 0.7


def _half_the_cpus() -> int:
    """About one per physical core, on the CPUs this process may actually use."""
    usable = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count()
    return max(1, (usable or 2) // 2)


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env file."""

    # Air-gapped / offline mode. When True:
    #   - Cloud AI providers (Anthropic, OpenAI, Grok, Google, GitHub,
    #     OpenRouter, Ollama Cloud, Bedrock) are disabled — only local Ollama
    #     and self-hosted OpenAI-compatible endpoints can be used.
    #   - HuggingFace hub access is disabled (HF_HUB_OFFLINE/TRANSFORMERS_OFFLINE),
    #     so models load from the local cache only and never attempt a download.
    # The app makes NO outbound network connections beyond the endpoints you
    # explicitly configure on your own network. See docs/AIRGAP.md.
    offline_mode: bool = False

    # Strict zero-egress enclave mode (Pillar 5). Implies offline_mode=True,
    # locks HuggingFace/Transformers offline, disables telemetry, installs a
    # fail-closed socket egress guard (services/airgap.py), and verifies local
    # model/LLM readiness at startup.
    clio_airgap_mode: bool = False
    clio_airgap_allowed_hosts: str = ""

    # Where models download from, when a network blocks huggingface.co but
    # allows a mirror of it: an Artifactory or Nexus remote repository for
    # Hugging Face, or any other host serving the same API. HF_ENDPOINT is the
    # name the Hugging Face libraries themselves read, so a value already in
    # the environment works too. Empty = https://huggingface.co.
    hf_endpoint: str = ""

    # Deployment profile. "standard" is the open, zero-configuration appliance.
    # "secure" is for environments that must be able to prove their posture:
    # it defaults the settings in SECURE_PROFILE_DEFAULTS (offline mode, full
    # agent-read audit, no server-side web fetching) and, unlike the standard
    # profile, REFUSES TO START instead of warning when the deployment is
    # reachable without authentication, allows any CORS origin, or points at a
    # hosted model or embedding service (services/readiness.py).
    # "public" bundles the settings for anonymous public visitor deployments
    # (PUBLIC_PROFILE_DEFAULTS): read-only Ask/Search, per-IP rate limits, a
    # daily token budget, a required "AI-generated, check the citations" label,
    # bounded log retention, and the admin UI/API off.
    # Check a deployment with `python scripts/preflight.py` or GET /api/system/readiness.
    clio_profile: Literal["standard", "secure", "public"] = "standard"

    # Public / read-only posture knobs (bundled by CLIO_PROFILE=public, and
    # also individually configurable on standard/secure deployments).
    read_only_mode: bool = False
    admin_ui_enabled: bool = True
    require_ai_disclaimer: bool = False
    ai_disclaimer_text: str = "AI-generated, check the citations"
    answer_feedback_retention_days: int = 30

    # Data storage
    data_dir: Path = Path("./data")

    # Embedding configuration — where document chunks and queries become
    # vectors. The full catalog (labels, costs, models, endpoints) lives in
    # services/embedding_providers.py; ids as of writing:
    #   local              sentence-transformers in-process (default)
    #   google | mistral | voyage | jina | openrouter | openai
    #                      hosted APIs speaking the OpenAI embeddings shape;
    #                      chunks are sent out at index time and queries at
    #                      search time, so pick these only when that egress
    #                      is acceptable (OFFLINE_MODE refuses them)
    #   ollama             a self-hosted Ollama daemon at OLLAMA_BASE_URL
    #   openai_compatible  any OpenAI-style endpoint at EMBEDDING_BASE_URL
    #   ollama_cloud | xai hidden from the picker: neither serves an
    #                      embedding model today (ollama.com rejects the
    #                      call; xAI documents the route but lists no model)
    embedding_provider: str = "local"
    # Model for the "local" provider (a sentence-transformers name).
    embedding_model: str = "all-MiniLM-L6-v2"
    # Which in-process runtime serves the "local" provider:
    #   auto                  fastembed (ONNX, no PyTorch) when it is installed
    #                         and knows the model, else sentence-transformers
    #   fastembed             only fastembed (`pip install fastembed`)
    #   sentence-transformers only the PyTorch backend
    #                         (`pip install -r requirements-torch.txt`)
    # Both backends run the same weights, so switching never forces a
    # re-index (see services/embedder.py: embedding_signature).
    local_embedding_backend: Literal["auto", "fastembed", "sentence-transformers"] = "auto"
    # Where Clio's own models run: the local embedding model, the reranker,
    # Whisper, and managed llama.cpp local LLMs (services/compute_device.py).
    #   auto      a GPU when the installed runtime can drive one, else the CPU
    #   cpu       never a GPU
    #   cuda      an NVIDIA GPU (built into standard amd64 images, or onnxruntime-gpu)
    #   directml  any DirectX 12 GPU on Windows (onnxruntime-directml);
    #             Whisper stays on the CPU
    # A GPU that cannot be used falls back to the CPU and the readiness
    # report says why. GPU or CPU, the vectors are the same, so changing it
    # never re-indexes.
    compute_device: Literal["auto", "cpu", "cuda", "directml"] = "auto"
    # Managed local llama.cpp server settings (Hermes-style built-in local LLMs).
    # Models are downloaded as GGUF files into DATA_DIR/models/gguf/ and served
    # locally via llama-server on loopback.
    llamacpp_base_url: str = "http://127.0.0.1:8089/v1"
    llamacpp_port: int = 8089
    llamacpp_binary: str = ""
    llamacpp_active_model: str = ""
    llamacpp_ctx_size: int = 0            # 0 = auto-fit from hardware memory
    llamacpp_gpu_layers: int = -1         # -1 = auto-fit from detected GPU/VRAM
    llamacpp_idle_unload_minutes: int = 15  # 0 = keep loaded until stopped
    # Model for every non-local provider; empty = the provider's default.
    # OLLAMA_EMBEDDING_MODEL is the pre-2026-09 name and still works.
    remote_embedding_model: str = Field(
        "", validation_alias=AliasChoices("REMOTE_EMBEDDING_MODEL", "OLLAMA_EMBEDDING_MODEL")
    )
    # Base URL for embedding_provider="openai_compatible" (…/v1).
    embedding_base_url: str = ""
    # Key for the selected embedding provider. Empty falls back to the team
    # key saved on the matching AI Providers card (Google, OpenAI,
    # OpenRouter, …), so a key added for chat is reused. Providers without a
    # chat card (Mistral, Voyage, Jina) need this set.
    embedding_api_key: str = ""
    # Ollama Cloud API key, used by embedding_provider="ollama_cloud" and as
    # the automatic key for vision OCR when VISION_OCR_PROVIDER=ollama_cloud.
    # Accepted under either env name (people reasonably write both). Empty
    # falls back to the team key saved on the Ollama Cloud provider card
    # (Settings → AI Providers).
    ollama_cloud_api_key: str = Field(
        "", validation_alias=AliasChoices("OLLAMA_CLOUD_API_KEY", "OLLAMA_CLOUD_TOKEN")
    )
    ollama_base_url: str = "http://localhost:11434"   # used for embeddings and inference

    # ── Deployment default AI provider ───────────────────────────────────
    # The LLM this deployment uses when a caller does not bring its own.
    # Without it, every person configures a provider in their own browser
    # (keys and endpoint URLs live in localStorage) — workable for a laptop
    # install, wrong for an on-prem appliance where the operator owns the
    # model and nobody should be typing an internal URL into a settings
    # form. Set these and chat, artifacts, vision OCR, schema inference and
    # the content-policy reviewer all reach the same endpoint out of the
    # box; the frontend offers it as an already-connected provider.
    #
    #   AI_PROVIDER=openai_compatible   any OpenAI-shaped server you run —
    #                                   vLLM, LM Studio, llama.cpp, TGI,
    #                                   Ollama's /v1, LiteLLM, a gateway
    #   AI_PROVIDER=ollama              an Ollama daemon (AI_BASE_URL or
    #                                   OLLAMA_BASE_URL)
    #   AI_PROVIDER=anthropic|openai|…  a cloud provider, key in AI_API_KEY
    #
    # AI_BASE_URL is required for openai_compatible (the app refuses to
    # start without it) and optional elsewhere. AI_API_KEY may be empty for
    # endpoints that need no auth. A per-request X-AI-* header still wins,
    # so a person can bring their own key on a deployment that has one.
    ai_provider: str = ""
    ai_base_url: str = ""
    ai_model: str = ""
    ai_api_key: str = ""
    # Model endpoints a request may name in X-AI-Base-URL (with its own key),
    # comma-separated. The server makes that call, so an open choice lets
    # anyone who can chat make it send requests into this network. "any" (or
    # "*"): any endpoint. "none": only the operator's own AI_BASE_URL and
    # OLLAMA_BASE_URL (the secure profile's default). Empty: automatic, "any"
    # while only this machine can reach the port and "none" once the network
    # can (services/ai_service.allowed_base_urls; the startup log says which).
    # Those two are always allowed. An entry matches itself and any path
    # beneath it, e.g. "https://llm.corp.example, http://vllm.internal:8000/v1".
    ai_allowed_base_urls: str = ""
    # What the UI calls it. Empty falls back to the provider id, which reads
    # badly for a private endpoint ("openai_compatible" is not a product
    # anyone recognises); name it after the thing people know.
    ai_provider_label: str = ""
    # How long one call to a hosted AI model may take during a chat answer
    # before it is given up and tried once more where the person can see it.
    # Answers are not streamed from the provider, so this has to cover writing
    # a whole long reply; the SDK default it replaces is 600 s with two silent
    # retries. Local Ollama keeps its own 300 s: slow hardware is not an outage.
    chat_model_timeout_seconds: int = 180

    # Semantic answer cache: single-turn chat questions that closely match a
    # previously answered one are candidate cache hits. The chat layer also
    # requires matching question text and currently accessible sources. Query
    # embeddings use the configured local or hosted embedding provider. Entries are invalidated when any source document the
    # answer cited changes or disappears, and a request with use_cache=false
    # (the Regenerate button) bypasses and replaces the entry. Note the
    # deliberate scope of invalidation: NEW unrelated documents don't evict
    # existing answers, so a cached answer reflects the corpus as of when it
    # was generated until its sources change or it's regenerated.
    enable_answer_cache: bool = True
    answer_cache_threshold: float = 0.9   # default reuse similarity; ChatRequest.cache_threshold overrides per turn
    answer_cache_max_per_scope: int = 200  # LRU cap per collection/scope

    # Share invitations by email via Resend (https://resend.com). When the
    # key is set, a collection owner can email a share invitation directly
    # from the share dialog: the recipient gets the share token and a join
    # link. RESEND_FROM must be a sender your Resend account may use — an
    # address on a domain you verified there (e.g. "Clio
    # <clio@your-domain>"); the default onboarding sender only delivers
    # to your own Resend account's email, so it's for testing. Disabled in
    # OFFLINE_MODE like every outbound integration.
    resend_api_key: str = ""
    resend_from: str = "Clio <onboarding@resend.dev>"

    # Text chunking configuration
    chunk_size: int = 1000
    chunk_overlap: int = 200

    # Search configuration
    default_top_k: int = 10
    max_top_k: int = 50

    # Local cross-encoder reranker (second-stage relevance reordering).
    # Runs locally (no API tokens, no PII egress) and applies to every search
    # caller, including the MCP tools. When enabled, retrieval fetches a wider
    # candidate pool (top_k * reranker_candidate_multiplier, capped) and the
    # cross-encoder reorders it down to top_k.
    # Unset (the default) means automatic: on exactly when the model is already
    # on disk for an installed backend. Search never waits on a download: the
    # Docker image bakes the model next to the embedding model, and on a
    # connected install the startup warm-up fetches it once in the background
    # (never under OFFLINE_MODE / HF_HUB_OFFLINE). Set true to force it on
    # (the model may download on first use), false to force it off.
    enable_reranker: Optional[bool] = None
    reranker_model: str = "cross-encoder/ms-marco-MiniLM-L-6-v2"
    # Which in-process runtime serves the model: auto picks fastembed (the
    # ONNX export on onnxruntime — already installed for embeddings, no
    # PyTorch) when it has the model, else sentence-transformers.
    reranker_backend: Literal["auto", "fastembed", "sentence-transformers"] = "auto"
    # Candidates the cross-encoder scores: top_k * multiplier (capped at 50).
    # Its cost is linear in that pool, and the gain is in reordering the top
    # of it: 3x reorders what matters at under half the cost of 5x.
    # Measured (scripts/retrieval_bench.py, 2026-10-23): 2x, 3x and 5x ranked
    # the fixture corpus identically while p50 latency went 315 / 500 / 792 ms,
    # so 5x buys nothing; 3x keeps headroom for first-stage misses on large
    # collections that the small fixture cannot show.
    reranker_candidate_multiplier: int = 3
    # Cross-encoder passes in flight at once (0 = unbounded). One pass uses
    # every core, so more parallel passes only thrash. A search that waits
    # longer than the timeout for a slot answers in retrieval order instead
    # (`retrieval.reranked` is false on that response): bounded latency under
    # a burst of agent calls beats a precise ordering that arrives too late.
    # Measured (scripts/retrieval_bench.py, 2026-10-23, eight parallel callers,
    # 12 cores): 2 slots gave 5.6 queries/s and p95 1.9 s against 2.7 queries/s
    # and p95 3.3 s unbounded, shedding 60% of searches to retrieval order at
    # no measured recall cost.
    rerank_max_concurrent: int = 2
    rerank_queue_timeout_seconds: float = 1.0

    # Vector scans of large collections running at once, across all collections
    # (0 = unbounded). Default: half the usable CPUs, measured on 6 cores, 12
    # threads. Past that, scans only take CPU from each other and from the
    # embedding every search needs first, and that is what other collections and
    # writes feel: with 64 callers on a million vectors, a search of a small
    # neighbouring collection fell from 630-2300 ms to 6-12 ms. See Capacity &
    # scaling in docs/DEPLOYMENT.md, including what it costs.
    scan_max_concurrent: int = Field(default_factory=_half_the_cpus)

    # Entity-graph retrieval boost (services/entity_graph.py). Entities are
    # extracted heuristically per chunk at index time (proper nouns, acronyms,
    # capitalized phrases — no LLM pass and no egress) and stored in the
    # collection database. At query time, chunks that share entities with the
    # query are fused into the semantic/hybrid ranking: cross-document matches
    # enter as candidates and chunks sharing >= 2 distinct query entities get
    # a saturating score bonus, rarer entities weighing more. This is the
    # cheap approximation to GraphRAG's entity-step — it fixes "who worked
    # with X on Y?" questions where the decisive chunk names the entities but
    # doesn't resemble the question. Disable if the heuristic extractor is
    # too noisy on a corpus of e.g. sentence-case acronyms.
    enable_entity_boost: bool = True
    entity_boost_weight: float = 0.2       # max bonus added to a chunk's score
    entity_boost_max_candidates: int = 25  # graph-only chunks fused into the pool

    # Manual per-chunk ranking intervention (services/metadata_store.py).
    # A reviewer can pin a chunk higher for queries it matches by setting a
    # positive boost (or lower with a negative one) from the chunk inspector.
    # The boost is an additive bonus applied to the chunk's similarity score
    # after retrieval, so it reorders candidates that were already retrieved
    # but does not inject chunks that failed to retrieve (that is the entity
    # graph's job). RAGFlow's "add keywords/weight to a chunk" affordance,
    # scoped to what a single-machine index can honestly promise.
    enable_chunk_boosts: bool = True
    chunk_boost_weight: float = 0.5        # scales the stored boost (-1..1)

    # Retrieval coverage report (services/coverage_report.py). Probe queries
    # are derived from the collection's own chunks with no model. Setting
    # this on lets the deployment's default chat model write natural
    # questions from the sampled chunks instead (sent to that provider, so
    # off by default; air-gapped mode only ever reaches a local one). Any
    # model failure falls back to the heuristic probes and the report says so.
    coverage_llm_questions: bool = False
    # "Replaced by" relationships between documents (services/supersede.py).
    # A document an owner marked as replaced is demoted by `superseded_penalty`
    # (same 0-1 scale as the reranker probability / retrieval score), never
    # removed: it still answers when it is the only match, and a request can
    # turn the penalty off (filters.include_superseded) for "what did v2 say".
    # 0.15 flips an older passage below an equally relevant current one but
    # not below a clearly better match from another document; it never
    # outranks its own replacement's best passage (supersede.effective_scores).
    superseded_penalty: float = 0.15
    # Collapse results whose text is a near-duplicate of a higher-ranked one
    # into that result (it gains `duplicates`), then backfill to top_k.
    # Jaccard over word 3-grams of the normalised text; numbers and
    # negation/modal words must also agree, so "30 days" never merges with
    # "45 days" and "may" never merges with "must".
    collapse_duplicates: bool = True
    duplicate_similarity_threshold: float = 0.95


    # Server configuration. The default binds loopback only: the app has no
    # auth unless AUTH_PASSWORD is set, so reaching the network has to be a
    # deliberate act. Docker and PaaS images set HOST=0.0.0.0 explicitly
    # because there the container boundary is what limits exposure.
    host: str = "127.0.0.1"
    port: int = 8473
    # The host interface a container's port is published on. docker-compose
    # passes its BIND_ADDRESS through so the posture checks can tell a
    # loopback-only publish (nobody else can reach it, no password needed)
    # from a network one, even though HOST is always 0.0.0.0 inside the
    # container. Empty outside Docker: HOST alone decides.
    bind_address: str = ""

    # CORS: comma-separated list of allowed browser origins, or "*" for any.
    # Empty (the default) sends no CORS headers, so only the same origin can
    # read a response — the bundled frontend is served same-origin and the Vite
    # dev server proxies to the backend, so neither needs this. Set it only for
    # a separate web app on another origin, and prefer listing that origin over
    # "*": with "*" any page the user visits can read this API. Credentialed
    # requests are allowed only for explicitly listed origins, never for "*".
    cors_allow_origins: str = ""

    # Host names the app answers to, comma-separated (e.g. "clio.example.com";
    # a port is ignored). A request naming any other Host is refused with 421,
    # which stops a web page from reaching the app through DNS rebinding.
    # localhost, 127.0.0.1 and [::1] are always allowed. Empty (the default):
    # a loopback install answers to those names only; one reachable from the
    # network (HOST=0.0.0.0 with no loopback BIND_ADDRESS) answers to any name,
    # and the readiness report warns until the names are listed. The same list
    # guards /mcp. MCP_ALLOWED_HOSTS is its earlier name and is still read.
    allowed_hosts: str = Field(
        "", validation_alias=AliasChoices("ALLOWED_HOSTS", "MCP_ALLOWED_HOSTS")
    )

    # HTTPS / TLS. If both files exist, uvicorn serves HTTPS on `port`.
    # Leave empty to run plain HTTP (default). Paths are relative to the
    # project root unless absolute. Use `certs/generate-cert.sh` to create
    # a dev self-signed pair.
    ssl_certfile: str = ""
    ssl_keyfile: str = ""

    # MCP configuration
    enable_mcp: bool = True
    mcp_server_id: str = "clio"
    mcp_default_collection: str = "default"
    # Single-shot search defaults for agents. Hybrid with 8 passages: an agent
    # that reaches for search_collection instead of deep_search still
    # sees enough to notice when the corpus disagrees with its first guess.
    mcp_top_k: int = 8
    mcp_mode: Literal["auto", "semantic", "keyword", "hybrid"] = "auto"
    mcp_semantic_weight: float = 0.7
    mcp_include_sources: bool = True
    mcp_max_source_length: int = 500
    # Ollama model ask_documents uses when the deployment's model is Ollama
    # and none is named (services/ai_service.py).
    mcp_ollama_model: str = ""

    # Record every MCP tool call in the audit trail, not just writes. Off by
    # default: on a personal or small-team appliance it is noise that grows
    # the audit table for no accountability gain. Turn it ON for any
    # deployment that has to answer "which credential read which document,
    # when" — the AU-family control every regulated or government install is
    # measured against. Recorded per call: tool, credential, collection,
    # document ids and result counts. Never the passage text or the query's
    # results, so the trail cannot itself become a copy of the corpus.
    # AUDIT_RETENTION_DAYS applies as it does to every other audit row.
    mcp_audit_tool_calls: bool = False

    # Longest lifetime, in days, of a personal MCP token. A token minted with
    # no expiry gets this one, and a longer one is refused. 0 = no cap: tokens
    # may be minted that never expire. Tokens minted before the cap keep
    # working and are flagged in Settings -> MCP and in the log when used.
    # 90 under CLIO_PROFILE=secure.
    mcp_token_max_days: int = 365

    # Database backend for app metadata (collections, shares, jobs, usage).
    # "postgresql" moves ONLY app.db — per-collection vector/BM25/metadata
    # stores, structured tables, the answer cache, and faiss.index all stay
    # as local files, so this is not HA and does not enable multi-replica.
    # See docs/DEPLOYMENT.md "Capacity & scaling".
    db_backend: Literal["sqlite", "postgresql"] = "sqlite"
    postgres_url: str = ""  # e.g. postgresql://user:pass@localhost:5432/clio
    # The most connections this process opens; they open as needed and stay open.
    # Callers beyond it wait up to the timeout, then get a 503 with Retry-After.
    # Calls are short, so this can be well below WORKER_THREADS; keep it below
    # the server's max_connections.
    postgres_pool_max: int = 20
    postgres_pool_timeout_seconds: float = 10.0

    # Encrypts the credentials stored in the app database (team API keys and the
    # *_API_KEY settings saved from the UI). Any string of 16+ characters; use
    # `openssl rand -base64 32` and keep it in your secret manager. Empty means
    # a key generated at DATA_DIR/secret.key, which protects a database that
    # leaves on its own but not a stolen data directory. Changing this makes
    # stored credentials unreadable until they are entered again.
    secret_encryption_key: str = ""

    # Serve Prometheus metrics at GET /metrics. Off by default: an appliance
    # nobody scrapes does not need it. The endpoint sits behind the app's normal
    # authentication; METRICS_TOKEN adds a bearer token that opens /metrics and
    # nothing else, for a scraper that should not hold a real credential.
    metrics_enabled: bool = False
    metrics_token: str = ""

    # Where "Sign out and clear this browser" sends a signed-in person after it
    # clears what this browser kept for them: the sign-out page of the
    # identity provider or the authenticating proxy (oauth2-proxy:
    # /oauth2/sign_out). Empty: clear and reload only. Clio itself holds no
    # browser session to end (docs/IDENTITY.md).
    sign_out_url: str = ""

    # "json" writes one JSON object per log line, for a log shipper or SIEM.
    log_format: Literal["text", "json"] = "text"
    # The least severe line the app writes: DEBUG, INFO, WARNING, ERROR or
    # CRITICAL. uvicorn's own access and error lines follow its --log-level.
    log_level: str = "INFO"

    # Response hardening (middleware/security_headers.py). Blank CSP sends none,
    # for a site whose proxy sets its own. HSTS is only ever sent on a request
    # that arrived over HTTPS; 0 turns it off.
    content_security_policy: str = DEFAULT_CONTENT_SECURITY_POLICY
    hsts_max_age_seconds: int = 31536000

    # Release a collection's vectors from memory after this many seconds without
    # a search or write, and read them back on the next use (about a second per
    # 400,000 chunks). Without it, every collection opened since the last
    # restart stays in RAM. 0 = keep them all loaded.
    index_idle_unload_seconds: int = 1800

    # Multi-user mode is NOT supported and the app refuses to start with it on.
    # The flag only ever filtered the collection list — search, document
    # retrieval, chat and the /mcp tools take a collection_id and never checked
    # ownership — so it looked like an isolation boundary without being one.
    # The setting stays here (rather than being deleted) so existing .env files
    # fail loudly instead of silently changing behaviour. The supported
    # replacement is PRIVATE_COLLECTIONS below.
    enable_multi_user: bool = False
    default_user_id: str = "default"  # Owner recorded on every collection

    # Private collections: per-person ownership and sharing, enforced at every
    # entry point that takes a collection_id (search, documents, chat, /mcp).
    # Off by default, and Clio has no accounts of its own: this is for an
    # organisation that already runs sign-in (an OIDC provider, or an
    # authenticating reverse proxy - IDENTITY_PROVIDER below). The app
    # refuses to start with this flag on and no identity source, because
    # without one the boundary would be cosmetic.
    #
    # Semantics when on:
    #   - Collections owned by a person are visible only to the owner and to
    #     users who accepted a share link (read or readwrite).
    #   - Collections owned by "default" (everything created before this mode,
    #     and anything created by password-authenticated callers) are team
    #     collections: visible and writable to everyone, unchanged behaviour.
    #   - AUTH_PASSWORD callers have no identity: they see team collections
    #     only. MCP clients get the identity of the person who minted their
    #     personal token (Settings -> MCP), so they see what that person sees.
    private_collections: bool = False

    # Shared-secret auth. When set, every request (except /health) must present
    # this password via HTTP Basic auth (any username) or
    # `Authorization: Bearer <password>`. Browsers prompt natively, so no login
    # UI is needed. Use AUTH_REQUIRE_IDENTITY instead when a verified proxy
    # identity is the intended gate.
    auth_password: str = ""
    # Require a verified identity even when AUTH_PASSWORD is unset.
    auth_require_identity: bool = False

    # ── Verified identity (services/identity.py) ─────────────────────────
    # Which source establishes *who* a request is. AUTH_REQUIRE_IDENTITY can
    # also make this source the app's admission gate.
    #
    #   ""                 none: an open appliance (the default).
    #   oidc               a bearer JWT from your own IdP (Keycloak, Entra ID,
    #                      Okta, PingFederate). The on-prem / air-gapped answer.
    #   trusted_header     a header set by an authenticating reverse proxy —
    #                      mTLS terminator, SSO proxy, Kerberos front end.
    #
    # See docs/IDENTITY.md. Misconfiguration is a startup failure, never a
    # silent downgrade to "everyone is anonymous".
    identity_provider: str = ""

    # OIDC (IDENTITY_PROVIDER=oidc). OIDC_AUDIENCE is not optional: without
    # it, any token the IdP ever issued for any application would be accepted
    # here. OIDC_JWKS_URL skips discovery for an install that cannot reach the
    # issuer's .well-known document. OIDC_REQUIRED_CLAIMS narrows admission
    # further, e.g. "groups=clio-users" — comma-separated name=value
    # pairs, each matching a scalar claim or a member of a list claim.
    oidc_issuer: str = ""            # e.g. "https://sso.agency.gov/realms/main"
    oidc_audience: str = ""          # comma-separated client ids / API audiences
    oidc_jwks_url: str = ""
    oidc_identity_claim: str = "email"
    oidc_required_claims: str = ""
    # A token without OIDC_IDENTITY_CLAIM is refused. Name fallback claims
    # here (e.g. "preferred_username,sub") to admit it anyway: a fallback
    # identity is prefixed with its claim name ("sub:4f1c...") so it can never
    # equal an email address in ADMIN_EMAILS or someone else's collections.
    oidc_identity_fallback_claims: str = ""
    # With the email claim as identity, email_verified=false is always
    # refused. On, a token with no email_verified claim is refused too. Off by
    # default because Entra ID and ADFS never send it; turn it on for
    # Keycloak, Okta, Auth0 and Google, which do.
    oidc_require_email_verified: bool = False
    # The claim that lists a person's groups (a list, or one comma-separated
    # string). Groups are what ADMIN_GROUPS and a collection shared with a
    # group are matched against, ignoring case. Empty: groups are not read.
    oidc_groups_claim: str = "groups"

    # Trusted reverse-proxy header (IDENTITY_PROVIDER=trusted_header). The
    # header is forgeable by anything that can reach the port directly, so
    # the app refuses to start without a guard that holds: either HOST is
    # loopback (your proxy is the only route in) or TRUSTED_HEADER_SECRET is
    # set, so the proxy proves the identity with HMAC-SHA256 over
    # "identity|unix_time", hex-encoded, in TRUSTED_HEADER_SIGNATURE_NAME,
    # and sends the time in TRUSTED_HEADER_TIMESTAMP_NAME. A time more than
    # TRUSTED_HEADER_MAX_SKEW_SECONDS from this server's clock is refused, so a
    # captured header set stops working within minutes.
    #
    # TRUSTED_HEADER_ALLOW_LEGACY_SIGNATURE keeps accepting the older format
    # (HMAC over the identity alone, no timestamp header) for one release,
    # with a logged deprecation warning. Off under CLIO_PROFILE=secure.
    #
    # TRUSTED_HEADER_PROXIES is defence in depth, never the sole guard:
    # uvicorn rewrites the peer address from X-Forwarded-For for connections
    # from FORWARDED_ALLOW_IPS, so the address checked is not always the real
    # socket peer. See docs/IDENTITY.md.
    trusted_header_name: str = "X-Forwarded-User"
    trusted_header_proxies: str = ""  # comma-separated CIDRs or addresses
    trusted_header_secret: str = ""
    trusted_header_signature_name: str = "X-Forwarded-User-Signature"
    trusted_header_timestamp_name: str = "X-Forwarded-User-Timestamp"
    trusted_header_max_skew_seconds: int = 300
    trusted_header_allow_legacy_signature: bool = True
    # The header your proxy lists the person's groups in, comma-separated
    # (oauth2-proxy: X-Forwarded-Groups). Empty: groups are not read. With
    # TRUSTED_HEADER_SECRET the proxy must sign them too, as
    # "identity|unix_time|groups" with the header's value exactly as sent; a
    # signature that covers only "identity|unix_time" still admits the person,
    # with no groups.
    trusted_header_groups_name: str = ""

    # Operator allowlist, comma-separated: how administrators are named when
    # identity comes from an external provider. Empty means nobody, so on a
    # deployment with private collections, settings that apply to the whole
    # deployment fail closed rather than open.
    admin_emails: str = ""  # comma-separated
    # Groups whose members are administrators, comma-separated, as your
    # identity provider names them. Either list makes someone an admin, so
    # joiners and leavers are handled at the IdP with no restart here.
    admin_groups: str = ""
    # A personal MCP token cannot ask the IdP who its owner is today, so it
    # uses the groups seen at that person's last sign-in while they are no
    # older than this. 0: a token never inherits group access.
    group_membership_max_age_hours: int = 24

    # ── Load protection ──────────────────────────────────────────────────
    # These exist so one person can't starve everyone else on a shared
    # deployment — the shared free-tier LLM key and the single embedding
    # model are common resources. All limits are per identity (the signed-in
    # person when there is one, else client IP), 0 disables that limit.

    # Requests per minute, by expense class. Chat turns can cost up to ~11
    # provider round-trips each; search is a local embed + FAISS scan;
    # everything else is cheap metadata traffic.
    rate_limit_enabled: bool = True
    rate_limit_chat_per_minute: int = 6
    rate_limit_search_per_minute: int = 60
    rate_limit_default_per_minute: int = 120
    # /documents/*: uploads, listings, page previews and job polling. High
    # because one page of results or one folder upload is many requests, and
    # every background job polls its status while it runs.
    rate_limit_documents_per_minute: int = 600
    # /mcp is unlimited by default: an agent turn fans out several tool calls
    # at once and handles 429s badly (immediate retry or abandoning the
    # question). Set a per-token budget only for abuse protection on a shared
    # deployment; it is keyed on the personal token, not the IP.
    rate_limit_mcp_per_minute: int = 0
    # Failed sign-ins (a wrong password, MCP token, app key or identity
    # assertion) one client address may make within the window before every
    # credentialed request from it is answered 429 until the oldest failure
    # ages out. Checked before authentication, so it holds while the limits
    # above are off. Keyed on the address uvicorn reports: behind a reverse
    # proxy set FORWARDED_ALLOW_IPS, or one guesser locks everyone out.
    # 0 disables it.
    auth_failure_limit: int = 10
    auth_failure_window_seconds: int = 60

    # Worker threads for everything the event loop hands off: sync endpoints
    # (chat turns, uploads), every MCP tool, document reads and table queries.
    # Both pools the app uses — asyncio's default executor (asyncio.to_thread,
    # which the MCP tools use) and anyio's limiter (FastAPI's sync handlers) —
    # are set to this size at startup. Python's own default for the former is
    # min(32, cpus + 4): on a 4-vCPU host that is 8 threads, so the ninth
    # concurrent agent call queued behind the others. 64 keeps a few dozen
    # agents' tool calls in flight; the threads are cheap when idle, and the
    # real ceiling is CPU. A chat turn holds one slot for its whole loop.
    worker_threads: int = 64

    # deep_search runs up to seven retrieval branches against the vector
    # index and metadata store. Parallel deep searches compete for CPU on
    # large collections, so callers queue for a slot instead of slowing each
    # other down; a call that waits longer than the timeout is refused with a
    # retryable error. 0 = no gate. The RESEARCH_* names are the pre-R9
    # spellings and are still read (RENAMED_SETTINGS below).
    deep_search_max_concurrent: int = Field(
        3, validation_alias=AliasChoices("DEEP_SEARCH_MAX_CONCURRENT", "RESEARCH_MAX_CONCURRENT")
    )
    deep_search_queue_timeout_seconds: float = Field(
        60.0, validation_alias=AliasChoices("DEEP_SEARCH_QUEUE_TIMEOUT_SECONDS",
                                            "RESEARCH_QUEUE_TIMEOUT_SECONDS")
    )

    # Provider tokens (input+output) one identity may spend on chat per UTC
    # day. 0 = unlimited. Cached answers are free and still served once the
    # budget is spent. Anonymous password callers share a single budget.
    chat_daily_token_budget: int = 0

    # Indexing jobs that may run concurrently across all collections. Every
    # job funnels through one process-wide embedding lock anyway, so more
    # parallel jobs mostly shuffle the queue while starving live search.
    max_concurrent_index_jobs: int = 2
    # A running index job that reports no progress for this long is stopped
    # and marked failed with "Run again", so a hung job stops holding its
    # collection's place in the queue until a restart. Progress is reported
    # at least once per file and while a large file embeds. 0 turns it off.
    job_stall_timeout_seconds: int = 3600

    # Storage a single collection may hold, in bytes, measured as the sum of
    # its indexed source files (uploads, staged copies, in-place references
    # and agent-written sources alike). Every ingest path checks it before
    # accepting a file, so one collection cannot fill the disk or the
    # embedding queue for everyone else. 0 = unlimited. Default 5 GiB.
    collection_storage_limit_bytes: int = 5 * 1024 * 1024 * 1024
    # Free space the data directory keeps, in MB. An upload or other ingest
    # that would leave less is refused (507), and /readyz reports "disk" once
    # free space is below it, so a full disk is a clear refusal rather than a
    # half-written index. 0 turns the check off.
    min_free_disk_mb: int = 500

    # Retention (days). search_history stores result snippets, so it is a
    # privacy liability with no expiry; chat_usage is small but unbounded.
    search_history_retention_days: int = 30
    usage_retention_days: int = 180

    # ── Content governance ───────────────────────────────────────────────
    # What happens when the ingest-time content-policy scanner flags a
    # document. "flag" indexes it and shows a badge (the same posture as
    # the prompt-injection scan); "quarantine" indexes it but hides it from
    # search, chat and MCP until an admin approves; "reject" refuses to
    # index it at all; "off" skips the scan. A finding in a critical
    # category (child sexual abuse material indicators, attack planning or
    # incitement) is always at least quarantined under "flag" — the knob is
    # a floor, not a ceiling. Rule packs are local regex; nothing leaves the
    # machine unless CONTENT_POLICY_LLM_REVIEW is on.
    content_policy_action: Literal["off", "flag", "quarantine", "reject"] = "flag"

    # "Trust no one": screen every source for instructions aimed at a model
    # (the prompt-injection scan) and for personal data (the PII scan and,
    # with PII_REDACT_OUTPUTS, masking). Off, the people adding sources are
    # trusted and neither scan runs, whatever INJECTION_SCAN_ACTION and
    # PII_SCAN_ACTION say; those two choose what the scans do once it is on.
    # The content policy and the blocklist are not part of it and always
    # apply. Off by default; on under CLIO_PROFILE=secure.
    trust_no_one: bool = False

    # What the prompt-injection text scan does with what it finds. The scan
    # is wording-based and can misread ordinary prose, so the posture is
    # adjustable without losing the badge on the source: "review" badges the
    # document and queues medium/high verdicts for an admin, "warn" badges
    # the document but never queues it, "off" skips the scan entirely.
    injection_scan_action: Literal["review", "warn", "off"] = "review"

    # Personal data (PII) in sources. Detected by Microsoft Presidio when it
    # is installed (pip install -r requirements-pii.txt) and by a built-in
    # regex set (emails, phone numbers, card numbers, IBANs, SSNs, IP
    # addresses) otherwise; nothing leaves the machine either way. A page
    # counts as personal data when it holds at least PII_FLAG_THRESHOLD
    # entities — a signature block is not a customer list. "label" records
    # the finding and defaults the document to confidential without making
    # it anyone's task; "flag" also queues it for review like a content-
    # policy finding; "quarantine" hides it until an admin approves; "off"
    # skips the scan. Only the summary (counts and masked previews) is
    # stored, never the personal data itself.
    pii_scan_action: Literal["off", "label", "flag", "quarantine"] = "label"
    pii_flag_threshold: int = 10
    # Comma-separated Presidio entity types to look for; empty = the default
    # set (EMAIL_ADDRESS, PHONE_NUMBER, CREDIT_CARD, IBAN_CODE, US_SSN,
    # US_PASSPORT, US_DRIVER_LICENSE, US_BANK_NUMBER, UK_NHS, IP_ADDRESS).
    # Add PERSON or LOCATION for names and addresses (noisier; Presidio only).
    pii_entities: str = ""
    # Mask personal data in everything retrieval hands out: search results,
    # chat context and sources, MCP excerpts, chunk views. Each entity is
    # replaced by its type in angle brackets. The stored file is untouched,
    # so downloading the original still shows the data.
    pii_redact_outputs: bool = False

    # Second opinion from an LLM: a sample of pages is classified against
    # the same categories through the provider named here (or, when empty,
    # the deployment's default chat provider). Sends content to a provider
    # the deployment already trusts for chat, but it costs tokens per
    # upload, so it is off by default. Its verdict can escalate a document
    # to flagged/quarantined; it never clears a rule-pack finding.
    content_policy_llm_review: bool = False
    content_policy_llm_provider: str = ""
    content_policy_llm_model: str = ""
    content_policy_llm_sample_pages: int = 6

    # Acceptable-use acknowledgement. When on, every identity must accept
    # the policy (once per version) before adding sources; bump the version
    # to re-prompt everyone. Acceptance is recorded per identity, so this
    # only takes effect under PRIVATE_COLLECTIONS, where every request has
    # one. Empty text uses the built-in default policy (markdown).
    aup_required: bool = False
    aup_version: str = "1"
    aup_text: str = ""

    # Classification markings (services/data_controls.py). A collection or a
    # document can be marked, and a marking that is "local only" keeps its
    # data away from everything outside this deployment: hosted models and
    # embedding services, MCP clients, registered apps, catalogue lookups,
    # emails and webhooks. DATA_CLASSIFICATIONS is a JSON list of
    # {"id", "label", "description", "local_only", "export_policy"}; empty
    # uses the built-in list (export controlled, CUI, OUO, NDA, proprietary,
    # all local only). Normally edited in Admin, Policy.
    data_classifications: str = ""
    # When true, runtime changes to DATA_CLASSIFICATIONS, CONTROLLED_DATA_HOSTS
    # and EXPORT_DENY_TERMS are refused from the API/UI (enclave policy lock).
    data_classifications_locked: bool = False
    # Hosts that count as inside the deployment for local-only data, comma
    # separated, "*.corp.example" allowed. Loopback, private addresses written
    # as addresses, and single-label names (a compose service) already count.
    # List the name of an internal model or embedding server here; a name is
    # never looked up to decide, because the answer could change later.
    controlled_data_hosts: str = ""
    # Comma- or newline-separated forbidden terms (codenames, contract numbers,
    # counterparty names) that the static export spill scanner blocks fail-closed.
    export_deny_terms: str = ""
    # When true and multi-user identity is active, approving a collection-level
    # static export disclosure notice requires an approver different from the
    # author (two-person integrity). On solo/open self-hosts, self-review applies.
    export_require_two_person_review: bool = False

    # Audit events (uploads, deletions, shares, tokens, policy decisions,
    # admin actions) are the accountability trail and are kept far longer
    # than the search log. 0 = keep forever.
    audit_retention_days: int = 365

    # ── OAuth 2.1 on /mcp (docs/IDENTITY.md "OAuth for MCP clients") ─────
    # Connector-style MCP clients (Claude Desktop, claude.ai, ChatGPT, and
    # Claude Code without a pasted token) discover an authorization server
    # from the /mcp 401 challenge and RFC 9728 metadata, sign the person in
    # there, and present the resulting bearer JWT. The app is only ever the
    # resource server: the site's own IdP is the authorization server, and
    # the JWT is verified by the same OIDC backend a browser session uses,
    # so private-collection scoping and the audit actor follow for free.
    #
    # With IDENTITY_PROVIDER=oidc nothing else is required - OIDC_ISSUER /
    # OIDC_AUDIENCE are advertised and enforced on /mcp as they are
    # everywhere. The MCP_OAUTH_* values below override them for /mcp only,
    # which is how a trusted-proxy deployment (whose browser identity is not a
    # bearer JWT) names an IdP for its MCP clients.
    #
    # MCP_PUBLIC_URL is the canonical URL clients reach the endpoint at,
    # e.g. https://clio.agency.gov/mcp. It is the RFC 9728 `resource`,
    # and a token whose audience is exactly that URL is accepted on /mcp
    # (RFC 8707 resource indicators). Empty = derived from ALLOWED_HOSTS,
    # else from the request; set it explicitly for anything but localhost.
    mcp_public_url: str = ""
    mcp_oauth_issuer: str = ""        # empty = OIDC_ISSUER when IDENTITY_PROVIDER=oidc
    mcp_oauth_audience: str = ""      # comma-separated; required with MCP_OAUTH_ISSUER
    mcp_oauth_jwks_url: str = ""
    # A scope the token must carry (space-separated `scope` claim, or `scp`)
    # to be accepted on /mcp, advertised as scopes_supported and in the 401
    # challenge. Empty = any token valid for the app is valid for /mcp.
    mcp_oauth_scope: str = ""

    # OCR configuration — deliberately minimal: an on/off switch and an engine.
    # Scanned pages either go through a vision-capable LLM (best quality) or the
    # free local engine (Docling/Tesseract) when no provider is set. Rendering
    # and image-prep details are fixed at sensible defaults in the extractor.
    enable_ocr: bool = False  # OCR scanned PDFs during indexing. The full image's entrypoint sets it on.
    ocr_max_pages: int = 25  # Cost guard: skip OCR for PDFs with more pages (0 = no limit; env-only)
    ocr_max_file_mb: int = 50  # Cost guard: skip OCR for files larger than this in MB (0 = no limit; env-only)

    # "auto" = zero-config: auto-pick a vision model from the local Ollama
    # install (no API key, no model selection needed). "none" = local OCR.
    vision_ocr_provider: str = "none"  # "auto" | "anthropic" | "openai" | "ollama" | "none"
    vision_ocr_model: str = ""  # Leave empty with "auto"/"ollama" to auto-detect the Ollama model
    vision_ocr_api_key: str = ""  # Stored locally so background indexing can use it

    # Figures: pictures embedded in PDFs, DOCX, PPTX and saved HTML are pulled
    # out at index time and shown under the results that cite their page
    # (services/figure_extractor.py). They count toward the collection's
    # storage cap. EXTRACT_FIGURES=false indexes text only. When a vision OCR
    # provider is configured, each figure is also described by it and the
    # description indexed, so charts are findable by what they show; that
    # multiplies vision calls, so it is off whenever VISION_OCR_PROVIDER is.
    extract_figures: bool = True

    # Local Ollama context window (num_ctx). Ollama defaults to a small context
    # (~2048 tokens) and SILENTLY truncates anything longer — which drops most of
    # the retrieved documents in a RAG prompt. We set num_ctx explicitly on every
    # Ollama call so local models actually see the context. Raise this for big
    # documents (bounded by the model's trained max and your VRAM).
    ollama_num_ctx: int = 8192

    # LLM-assisted column role inference (P0.5)
    # When enabled, columns that can't be mapped by vendor profiles or regex
    # heuristics are sent (with column names and sample values) to an LLM
    # for role assignment. Read only by column-role plugins (the fintech
    # branch); on its own this build has no reader for either setting.
    enable_llm_schema_inference: bool = False
    llm_schema_inference_threshold: float = 0.5  # Trigger when ≥ this fraction of columns are unmapped

    # UI feature flags
    enable_chat_tab: bool = True  # Show/hide the Chat tab in the frontend

    # Vocabulary the interface uses for the technology: "ai" (artificial
    # intelligence, the default) or "si" (superintelligence, the spelling
    # United States federal work moved to by executive order in 2025-11).
    # Display only: API field names and HTTP headers keep the AI spelling.
    ai_terminology: Literal["ai", "si"] = "ai"

    # v3.0: CSV indexing configuration
    csv_row_level_indexing: bool = True  # Index CSV rows individually

    # Bulk ingest tuning (upload/index jobs over many small files). Chunks are
    # accumulated across files until bulk_flush_chunks, then embedded together
    # (so EMBED_BATCH_SIZE batches actually fill) and persisted in one
    # SQLite/BM25/FAISS pass. Extraction runs in a small worker pool so it
    # overlaps embedding; embedding itself stays serialized on the encode lock.
    bulk_flush_chunks: int = 256
    bulk_extract_workers: int = 4

    # Parser limits: uploaded files are read by parsers that trust them, so
    # each limit stops one kind of hostile or broken file from taking the
    # server down (0 turns a limit off).
    # One uploaded file, in MB. A request whose declared body is larger is
    # answered 413 before it is read, so a multi-file request fits under it too.
    max_upload_file_mb: int = 512
    # Zip containers (DOCX, PPTX, XLSX, ODF, EPUB) are checked before any
    # parser opens them: total unpacked size, number of parts, compression
    # ratio of any part over 1 MB, and XML elements in the formats parsed into
    # a tree. A 125 KB DOCX used to unpack to minutes and gigabytes. Decks
    # with large embedded videos may need the size raised.
    archive_max_uncompressed_mb: int = 200
    archive_max_members: int = 10000
    archive_max_compression_ratio: int = 100
    archive_max_xml_elements: int = 5_000_000
    # Collection bundles (.clio.zip) are checked before the import preview or
    # the import reads anything from them: number of entries (counted from
    # the zip's end record, before its directory is parsed), total unpacked
    # size, the compression ratio of any entry over 1 MB
    # (archive_max_compression_ratio above), and the size of manifest.json,
    # the one entry read into memory. A bundle with its originals can run to
    # gigabytes, so these sit above the document limits.
    bundle_max_members: int = 100_000
    bundle_max_uncompressed_mb: int = 51_200
    bundle_max_manifest_mb: int = 64
    # PRA models (docs/PRA.md): a niche, so off unless someone turns it on.
    # Off, nobody sees them: a SAPHIRE or Open-PSA file indexes as the plain
    # text it is (a zip export is refused), no model is built, /api/pra
    # answers 404, the pra_* MCP tools are not listed and the app shows no
    # model viewer. A file added while it was off is read as a model only
    # after it is turned on and the file is indexed again.
    enable_pra: bool = False
    # Deterministic financial analysis tools (docs/FINANCE.md): portfolio rollups,
    # IPS drift, wash-sale-aware TLH, corporate ratios, and variance bridges over
    # indexed CSV/XLSX tables. Off by default; toggleable live in Settings.
    enable_finance: bool = False
    # Safe UTF-8 plain-text fallback for unrecognized file extensions (e.g.,
    # engineering input decks .inp/.dat/.cfg/.log). Off by default; executables,
    # secret/key files (.env/.pem/.key), archives, and binary files are always refused.
    index_unknown_text_files: bool = False
    # PRA models (Open-PSA MEF, SAPHIRE MAR-D; docs/PRA.md): the most one
    # model may hold, as file size in MB (a zip export: its files unpacked,
    # together) and as elements (XML elements of an MEF file, lines of the
    # MAR-D files). G-PWR, a full generic PWR model, is 22 MB and 311k lines.
    pra_max_file_mb: int = 64
    pra_max_elements: int = 2_000_000
    # DOCX, PPTX, spreadsheets, ODF, EPUB and PDF text layers are parsed in a
    # helper process (services/extract_sandbox.py), so a file that hangs,
    # balloons or crashes a native parser fails on its own and the server
    # carries on. The helper is stopped after EXTRACT_TIMEOUT_SECONDS for one
    # file and, on Linux, may use EXTRACT_MEMORY_LIMIT_MB of address space
    # beyond what it starts with. false parses inside the server process.
    extract_isolation: bool = True
    extract_timeout_seconds: int = 300
    extract_memory_limit_mb: int = 2048
    # Local OCR (Docling, Tesseract) and Whisper transcription run in helpers
    # of their own kind with longer limits: a long scan or a recording takes
    # minutes where a parse takes seconds.
    ocr_timeout_seconds: int = 1800
    ocr_memory_limit_mb: int = 4096
    transcribe_timeout_seconds: int = 7200
    transcribe_memory_limit_mb: int = 4096

    # Git repositories as sources (services/git_source.py). Local checkouts are
    # read with `git ls-files`, so .gitignore is honoured. Remote repositories
    # are shallow-cloned under DATA_DIR/repos. GIT_ALLOWED_HOSTS (comma
    # separated, "*.corp.example" allowed) is the allowlist: when set, only
    # those hosts may be cloned, private addresses included, which is how an
    # on-prem git server is reached. When empty, public hosts only, and
    # OFFLINE_MODE refuses remote clones entirely. Credentials never go in the
    # address: GIT_HTTP_TOKEN (sent over https only, and only to a host in
    # GIT_ALLOWED_HOSTS, since anyone who can add a source can type an
    # address) or an ssh key / credential helper on the server.
    git_allowed_hosts: str = ""
    git_http_user: str = "x-access-token"
    git_http_token: str = ""
    git_timeout_seconds: int = 300
    # Folders on this server that may be read as sources (comma separated
    # absolute paths). When set, only paths inside them can be added or synced,
    # and the Sources panel gets a field for typing one, which is how a
    # repository mounted into a container becomes a source. When empty, a writer
    # may name any path the server can read, and the panel offers no such field.
    local_source_roots: str = ""

    # Change alerts. A watched source (Sources panel, "Watch") is re-synced on
    # its own and every real change is recorded in the Updates feed. A remote
    # repository nobody watches is still asked for its tip (`git ls-remote`,
    # nothing downloaded) on the default interval, so the Sources panel can
    # say it is behind. When ALERT_WEBHOOK_URL is set each change is also
    # POSTed there as JSON (Slack/Teams/ntfy/any internal endpoint);
    # ALERT_WEBHOOK_SECRET signs the body (HMAC-SHA256 in X-Clio-Signature).
    # Set by the operator, never by an API caller, so it may point at an
    # internal host. 0 disables the loop, probes included.
    source_watch_tick_seconds: int = 60
    source_watch_default_minutes: int = 15
    alert_webhook_url: str = ""
    alert_webhook_secret: str = ""

    # Link indexing: "Add link" fetches the page or file behind a URL into
    # the collection's documents directory and indexes the saved copy like
    # an upload. The server makes the request, so by default it refuses
    # hosts that resolve to private, loopback, or link-local addresses
    # (a shared appliance must not become a proxy into its own network);
    # LINK_ALLOW_PRIVATE_NETWORKS=1 relaxes that for intranet wikis.
    # OFFLINE_MODE disables the feature outright.
    link_indexing_enabled: bool = True
    link_allow_private_networks: bool = False
    link_max_bytes: int = 25 * 1024 * 1024
    link_fetch_timeout_seconds: float = 30.0
    # Overrides the User-Agent sent when fetching links (empty = built-in,
    # which carries the project URL as Wikimedia requires).
    link_user_agent: str = ""

    # Library (services/research). Paper metadata and reference
    # resolution consult scholarly registries — OpenAlex, Crossref and the
    # arXiv API — by an identifier printed in the paper, so a field is
    # either read from the paper or from the registry record, never written
    # by a model. RESEARCH_LOOKUP_ENABLED=false keeps it to the paper's own
    # text; OFFLINE_MODE disables lookups outright. RESEARCH_CONTACT_EMAIL is
    # sent as OpenAlex/Crossref ask ("polite pool"); empty sends none.
    research_lookup_enabled: bool = True
    research_contact_email: str = ""
    research_lookup_timeout_seconds: float = 15.0
    # How many papers one background Library job (analysis, screening,
    # reviews) may cover, and how many such jobs run at once across the
    # process (each holds a model connection). RESEARCH_MAX_JOB_DOCUMENTS and
    # RESEARCH_MAX_CONCURRENT_JOBS are the pre-R9 names and are still read.
    library_max_job_documents: int = Field(
        200, validation_alias=AliasChoices("LIBRARY_MAX_JOB_DOCUMENTS", "RESEARCH_MAX_JOB_DOCUMENTS")
    )
    library_max_concurrent_jobs: int = Field(
        1, validation_alias=AliasChoices("LIBRARY_MAX_CONCURRENT_JOBS", "RESEARCH_MAX_CONCURRENT_JOBS")
    )
    # Read each new paper's record (title, authors, references) as soon as
    # it is indexed, as a Library job of its own after the index job (no
    # model involved). LIBRARY_AUTO_ANALYZE=false leaves it to the Analyze
    # button, for a deployment that ingests thousands of PDFs at once.
    library_auto_analyze: bool = True

    # Audio transcription (meeting recordings via local Whisper)
    # The full image includes the "base" model. Any other model is read from
    # HF_HOME or DATA_DIR/models/whisper, or else downloaded to the latter on
    # the first recording. WHISPER_MODEL can also be a folder holding a model.
    # Model size: tiny | base | small | medium | large-v3
    #   tiny   ~39MB   fastest, lowest accuracy
    #   base   ~142MB  good default for CPU
    #   small  ~466MB  better accuracy, ~2x slower than base
    #   medium ~1.5GB  much better, GPU recommended
    # ENABLE_TRANSCRIPTION=false refuses recordings outright, for a site that
    # does not want audio or video indexed at all.
    enable_transcription: bool = True
    whisper_model: str = "base"
    # auto: an NVIDIA GPU when CTranslate2 sees one and COMPUTE_DEVICE allows
    # it, else the CPU. cpu or cuda to choose. With auto, the compute type is
    # int8 on the CPU and the best the GPU can do there (float16 on a GPU
    # from 2017 on, int8 on older ones).
    whisper_device: str = "auto"         # "auto" | "cpu" | "cuda"
    whisper_compute_type: str = "auto"   # "auto" | "int8" | "float16" | "int8_float16" | "float32"
    whisper_language: str = ""           # "" = auto-detect, else ISO code like "en"

    # What a video recording shows on screen (slides, a shared window) read as
    # well as what is said (services/video_frames.py). Off unless turned on:
    # it adds a pass over the picture and one OCR or vision-model call for
    # each distinct picture, 120 at most for one recording. Needs the audio
    # extras (PyAV) and either a local OCR engine or a vision model; with
    # neither, recordings are transcribed as before and nothing else changes.
    enable_screen_text: bool = False

    # The env file is overridable so the test suite can run against the
    # shipped defaults instead of whatever .env sits next to the checkout
    # (a developer's real deployment posture). Not a documented knob.
    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # What the environment (or the env file) set, before any profile default
    # is filled in: services/settings_sources.py lists it in Settings and
    # warns when a value saved there overrides one of these (E4, roadmap U10).
    _from_environment: frozenset = PrivateAttr(default_factory=frozenset)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._from_environment = frozenset(self.model_fields_set)
        if self.clio_profile == "secure":
            for name, value in SECURE_PROFILE_DEFAULTS.items():
                if name not in self.model_fields_set:
                    setattr(self, name, value)
        elif self.clio_profile == "public":
            for name, value in PUBLIC_PROFILE_DEFAULTS.items():
                if name not in self.model_fields_set:
                    setattr(self, name, value)
        # Fail at startup, not on the first upload, when EMBEDDING_PROVIDER
        # names something the catalog doesn't know.
        from services.embedding_providers import PROVIDER_IDS
        if self.embedding_provider not in PROVIDER_IDS:
            raise ValueError(
                f"EMBEDDING_PROVIDER={self.embedding_provider!r} is not one of "
                f"{', '.join(PROVIDER_IDS)}"
            )
        # Out-of-range numbers fail here, by name, not at first use (E5).
        problems = setting_problems({name: getattr(self, name) for name in
                                     (*SETTING_RANGES, "log_level", "db_backend", "postgres_url")})
        if problems:
            raise ValueError("Settings out of range:\n  - " + "\n  - ".join(problems))
        # Ensure data directories exist
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "documents").mkdir(exist_ok=True)
        (self.data_dir / "indexes").mkdir(exist_ok=True)
        (self.data_dir / "backups").mkdir(exist_ok=True)  # v3.0: Backup directory

        # Air-gap enforcement must happen before huggingface_hub/transformers
        # are imported anywhere (they read these at import time). config is the
        # first app module imported by main.py, so this is early enough.
        if self.clio_airgap_mode:
            self.offline_mode = True
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
            os.environ["ANONYMIZED_TELEMETRY"] = "false"
            os.environ["DO_NOT_TRACK"] = "1"
        if self.offline_mode:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")
            os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        # Same timing for a mirror: huggingface_hub fixes its endpoint at import.
        # The setting reaches the environment only when the environment has no
        # HF_ENDPOINT of its own (from .env under `python main.py`, say).
        if self.hf_endpoint.strip():
            os.environ.setdefault("HF_ENDPOINT", self.hf_endpoint.strip().rstrip("/"))
        # B10: with a mirror, every model byte must come through the mirror.
        # huggingface_hub's Xet transfer client talks to Hugging Face's own
        # storage servers when a response carries Xet headers, which a mirror
        # that passes the hub's headers through would send, so it is turned
        # off. Plain downloads then go to HF_ENDPOINT only. An operator who
        # set HF_HUB_DISABLE_XET themselves keeps their value.
        if os.environ.get("HF_ENDPOINT", "").strip():
            os.environ.setdefault("HF_HUB_DISABLE_XET", "1")


# Global settings instance
settings = Settings()
