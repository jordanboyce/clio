"""Configuration management service for dynamic settings updates.

Handles runtime configuration changes including:
- Embedding model selection
- Chunking parameters
- Other indexing settings

Configuration is stored in SQLite database for persistence across restarts.
"""

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Dict, Optional
from config import ALL_AI_PROVIDERS, ENV_FILE, SETTING_RANGES, setting_problems, settings
from services.app_database import app_db
from services.secret_box import SECRET_CONFIG_FIELDS

logger = logging.getLogger(__name__)

# Every field the Settings tab may persist to the config DB. Also consumed by
# IndexerManager._apply_db_config, which re-applies these on startup: the .env
# write-back below is best-effort persistence only (in containers it lands on
# an ephemeral filesystem), so the DB must be able to restore every field.
VALID_CONFIG_FIELDS = {
    "embedding_model", "embedding_provider", "ollama_base_url", "remote_embedding_model",
    "embedding_base_url", "embedding_api_key", "ollama_cloud_api_key",
    # Deployment default LLM (on-prem private endpoints). Persisted here as
    # well as in .env so a container recreated without its env file keeps
    # pointing at the operator's model instead of falling back to nothing.
    "ai_provider", "ai_base_url", "ai_model", "ai_api_key", "ai_provider_label",
    "chunk_size", "chunk_overlap",
    "default_top_k", "max_top_k",
    "enable_ocr",
    "vision_ocr_provider", "vision_ocr_model", "vision_ocr_api_key",
    "enable_mcp", "mcp_server_id", "mcp_default_collection",
    "mcp_top_k", "mcp_mode", "mcp_semantic_weight",
    "mcp_include_sources", "mcp_max_source_length",
    "mcp_ollama_model",
    "enable_llm_schema_inference", "llm_schema_inference_threshold",
    "enable_chat_tab",
    "ollama_num_ctx",
    # Content governance (Admin tab → Policy)
    "trust_no_one", "content_policy_action", "injection_scan_action", "content_policy_llm_review",
    "content_policy_llm_provider", "content_policy_llm_model",
    "content_policy_llm_sample_pages",
    "pii_scan_action", "pii_flag_threshold", "pii_entities", "pii_redact_outputs",
    "aup_required", "aup_version", "aup_text",
    # The rest of what the footer reports (Settings → Features), so every
    # feature shown there can be changed without editing the environment.
    "enable_reranker", "extract_figures", "enable_transcription", "whisper_model", "enable_pra", "enable_finance",
    "index_unknown_text_files", "enable_screen_text",
    "research_lookup_enabled", "research_contact_email",
    "link_indexing_enabled", "git_allowed_hosts", "source_watch_default_minutes",
    # Compute device & managed local llama.cpp runtime
    "compute_device",
    "llamacpp_base_url", "llamacpp_port", "llamacpp_active_model",
    "llamacpp_ctx_size", "llamacpp_gpu_layers", "llamacpp_idle_unload_minutes",
    # Classification markings (Admin → Policy)
    "data_classifications", "controlled_data_hosts",
    "export_deny_terms", "export_require_two_person_review",
}

# Kept in the database only. The catalogue is JSON and the acceptable-use
# text runs over several lines, which .env cannot hold safely; the database
# restores both on start.
DATABASE_ONLY_FIELDS = {"data_classifications", "aup_text", "export_deny_terms"}

# Checked before saving: a value of the wrong type here would be written to
# .env and stop the next start.
BOOLEAN_CONFIG_FIELDS = {
    "extract_figures", "enable_transcription", "research_lookup_enabled", "link_indexing_enabled",
    "enable_pra", "enable_finance", "index_unknown_text_files", "enable_screen_text",
    "export_require_two_person_review",
}
# Whisper models by name. WHISPER_MODEL may also be a folder, but only from the
# environment: a path typed in a browser would probe the server's disk.
WHISPER_MODELS = ("tiny", "base", "small", "medium", "large-v3")
_GIT_HOST = re.compile(r"^(\*\.)?[a-z0-9]([a-z0-9.-]{0,251}[a-z0-9])?$")

# For the fields in SECRET_CONFIG_FIELDS, GET /api/config returns MASKED_SECRET
# in place of the stored value, and an update carrying MASKED_SECRET back is
# treated as "leave unchanged" — so a client can round-trip the config without
# either seeing the secret or wiping it.
MASKED_SECRET = "********"

# Field names that older builds persisted; read and written as their current
# name so a deployment upgraded in place keeps its embedding choice.
LEGACY_CONFIG_ALIASES = {"ollama_embedding_model": "remote_embedding_model"}


def normalize_config_keys(values: Dict[str, Any]) -> Dict[str, Any]:
    """Map legacy field names onto current ones (current name wins on clash)."""
    out: Dict[str, Any] = {}
    for key, value in values.items():
        target = LEGACY_CONFIG_ALIASES.get(key, key)
        if target in out and key != target:
            continue
        out[target] = value
    return out


class ConfigManager:
    """Manages dynamic configuration updates with database persistence."""

    def __init__(self, env_file: Optional[Path] = None):
        # The file Settings was read from (config.ENV_FILE), never whatever
        # .env sits in the current working directory.
        self.env_file = Path(env_file) if env_file is not None else ENV_FILE
        self._unwritable_logged = False

    def get_current_config(self) -> Dict[str, Any]:
        """Get current configuration values.

        Merges database overrides with .env defaults.
        Database values take precedence.
        """
        # Start with current settings from .env
        config = {
            "embedding_model": settings.embedding_model,
            "embedding_provider": settings.embedding_provider,
            "ollama_base_url": settings.ollama_base_url,
            "remote_embedding_model": settings.remote_embedding_model,
            "embedding_base_url": settings.embedding_base_url,
            "embedding_api_key": settings.embedding_api_key,
            "ollama_cloud_api_key": settings.ollama_cloud_api_key,
            # Deployment default LLM
            "ai_provider": settings.ai_provider,
            "ai_base_url": settings.ai_base_url,
            "ai_model": settings.ai_model,
            "ai_api_key": settings.ai_api_key,
            "ai_provider_label": settings.ai_provider_label,
            "chunk_size": settings.chunk_size,
            "chunk_overlap": settings.chunk_overlap,
            "default_top_k": settings.default_top_k,
            "max_top_k": settings.max_top_k,
            "data_dir": str(settings.data_dir),
            "host": settings.host,
            "port": settings.port,
            # OCR settings
            "enable_ocr": settings.enable_ocr,
            "vision_ocr_provider": settings.vision_ocr_provider,
            "vision_ocr_model": settings.vision_ocr_model,
            "vision_ocr_api_key": settings.vision_ocr_api_key,
            "ollama_num_ctx": settings.ollama_num_ctx,
            # MCP settings
            "enable_mcp": settings.enable_mcp,
            "mcp_server_id": settings.mcp_server_id,
            "mcp_default_collection": settings.mcp_default_collection,
            "mcp_top_k": settings.mcp_top_k,
            "mcp_mode": settings.mcp_mode,
            "mcp_semantic_weight": settings.mcp_semantic_weight,
            "mcp_include_sources": settings.mcp_include_sources,
            "mcp_max_source_length": settings.mcp_max_source_length,
            "mcp_ollama_model": settings.mcp_ollama_model,
            # LLM schema inference (P0.5)
            "enable_llm_schema_inference": settings.enable_llm_schema_inference,
            "llm_schema_inference_threshold": settings.llm_schema_inference_threshold,
            # UI feature flags
            "enable_chat_tab": settings.enable_chat_tab,
            "enable_pra": settings.enable_pra,
            "enable_finance": settings.enable_finance,
            "index_unknown_text_files": settings.index_unknown_text_files,
            # Content governance
            "trust_no_one": settings.trust_no_one,
            "content_policy_action": settings.content_policy_action,
            "injection_scan_action": settings.injection_scan_action,
            "content_policy_llm_review": settings.content_policy_llm_review,
            "content_policy_llm_provider": settings.content_policy_llm_provider,
            "content_policy_llm_model": settings.content_policy_llm_model,
            "content_policy_llm_sample_pages": settings.content_policy_llm_sample_pages,
            "pii_scan_action": settings.pii_scan_action,
            "pii_flag_threshold": settings.pii_flag_threshold,
            "pii_entities": settings.pii_entities,
            "pii_redact_outputs": settings.pii_redact_outputs,
            "aup_required": settings.aup_required,
            "aup_version": settings.aup_version,
            "aup_text": settings.aup_text,
            # Features (null enable_reranker = automatic)
            "enable_reranker": settings.enable_reranker,
            "extract_figures": settings.extract_figures,
            "enable_transcription": settings.enable_transcription,
            "enable_screen_text": settings.enable_screen_text,
            # WHISPER_MODEL may be a folder, and this is readable by anyone signed in.
            "whisper_model": Path(settings.whisper_model).name,
            "research_lookup_enabled": settings.research_lookup_enabled,
            "research_contact_email": settings.research_contact_email,
            "link_indexing_enabled": settings.link_indexing_enabled,
            "git_allowed_hosts": settings.git_allowed_hosts,
            "source_watch_default_minutes": settings.source_watch_default_minutes,
            "controlled_data_hosts": settings.controlled_data_hosts,
            "compute_device": settings.compute_device,
            "llamacpp_base_url": settings.llamacpp_base_url,
            "llamacpp_port": settings.llamacpp_port,
            "llamacpp_active_model": settings.llamacpp_active_model,
            "llamacpp_ctx_size": settings.llamacpp_ctx_size,
            "llamacpp_gpu_layers": settings.llamacpp_gpu_layers,
            "llamacpp_idle_unload_minutes": settings.llamacpp_idle_unload_minutes,
            "export_deny_terms": settings.export_deny_terms,
            "export_require_two_person_review": settings.export_require_two_person_review,
        }

        # Override with database values if present
        db_config = app_db.get_all_config()
        db_config = normalize_config_keys(db_config)
        for key in config.keys():
            if key in db_config:
                config[key] = db_config[key]

        # Always the list in force, whether it came from the environment, the
        # database or the built-in default.
        from services import data_controls
        config["data_classifications"] = data_controls.catalog()
        config["data_classifications_locked"] = data_controls.catalog_locked()

        # Never hand a stored credential back out. Callers get a mask plus a
        # boolean so the UI can show "a key is configured" without holding it.
        for key in SECRET_CONFIG_FIELDS:
            if key in config:
                config[f"{key}_set"] = bool(config[key])
                config[key] = MASKED_SECRET if config[key] else ""

        return config

    def update_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        """Update configuration values.

        Args:
            updates: Dictionary of config key-value pairs to update

        Returns:
            Dictionary with:
                - success (bool): Whether update succeeded
                - requires_restart (bool): Whether server restart is needed
                - requires_reindex (bool): Whether re-indexing is needed
                - updated_fields (list): List of fields that were updated
                - changed_fields (list): Those whose value actually changed
                  (what the audit trail records)
                - errors (list): List of error messages if any
        """
        result = {
            "success": True,
            "requires_restart": False,
            "requires_reindex": False,
            "updated_fields": [],
            "changed_fields": [],
            "errors": [],
        }

        # Fields that require restart
        restart_fields = {"host", "port"}
        # Fields that require re-indexing
        reindex_fields = {"embedding_model", "embedding_provider", "remote_embedding_model",
                          "embedding_base_url", "chunk_size", "chunk_overlap"}
        # Embedding fields apply live: the indexer manager drops its cached
        # embedding services so the next collection touched (and every
        # re-index) uses the new provider, while collections already open
        # keep searching their existing index until they are re-indexed.
        embedding_fields = {"embedding_model", "embedding_provider", "remote_embedding_model",
                            "embedding_base_url", "embedding_api_key", "ollama_cloud_api_key",
                            "ollama_base_url"}
        # OCR fields that can be applied at runtime (no restart needed)
        ocr_fields = {
            "enable_ocr",
            "vision_ocr_provider", "vision_ocr_model", "vision_ocr_api_key",
        }
        mcp_fields = {"enable_mcp", "mcp_server_id", "mcp_default_collection", "mcp_top_k",
                      "mcp_mode", "mcp_semantic_weight", "mcp_include_sources",
                      "mcp_max_source_length", "mcp_ollama_model"}
        inference_fields = {"enable_llm_schema_inference", "llm_schema_inference_threshold"}
        ui_fields = {"enable_chat_tab"}

        # A masked secret coming back means the client never saw the real one —
        # drop it so a plain save doesn't overwrite the stored key with "****".
        updates = {
            k: v for k, v in normalize_config_keys(updates).items()
            if not (k in SECRET_CONFIG_FIELDS and v == MASKED_SECRET)
        }

        if "embedding_provider" in updates:
            from services.embedding_providers import PROVIDER_IDS
            if updates["embedding_provider"] not in PROVIDER_IDS:
                result["errors"].append(
                    f"Unknown embedding provider: {updates['embedding_provider']}"
                )
                result["success"] = False
                return result

        if "ai_provider" in updates:
            candidate = (updates["ai_provider"] or "").strip()
            if candidate and candidate not in ALL_AI_PROVIDERS:
                result["errors"].append(
                    f"Unknown AI provider: {candidate}. Use one of "
                    f"{', '.join(ALL_AI_PROVIDERS)}."
                )
                result["success"] = False
                return result
            # openai_compatible is defined by its endpoint; without one the
            # provider cannot be built at all, and the failure would surface
            # later as a broken chat rather than here as a rejected save.
            if candidate == "openai_compatible":
                base_url = updates.get("ai_base_url", settings.ai_base_url)
                if not (base_url or "").strip():
                    result["errors"].append(
                        "ai_base_url is required when ai_provider is openai_compatible."
                    )
                    result["success"] = False
                    return result

        if "content_policy_action" in updates:
            if updates["content_policy_action"] not in ("off", "flag", "quarantine", "reject"):
                result["errors"].append(
                    "content_policy_action must be one of: off, flag, quarantine, reject"
                )
                result["success"] = False
                return result

        if "trust_no_one" in updates and not isinstance(updates["trust_no_one"], bool):
            result["errors"].append("trust_no_one must be true or false")
            result["success"] = False
            return result

        if "injection_scan_action" in updates:
            if updates["injection_scan_action"] not in ("review", "warn", "off"):
                result["errors"].append(
                    "injection_scan_action must be one of: review, warn, off"
                )
                result["success"] = False
                return result

        if "pii_scan_action" in updates:
            if updates["pii_scan_action"] not in ("off", "label", "flag", "quarantine"):
                result["errors"].append(
                    "pii_scan_action must be one of: off, label, flag, quarantine"
                )
                result["success"] = False
                return result

        if "pii_flag_threshold" in updates:
            try:
                threshold = int(updates["pii_flag_threshold"])
            except (TypeError, ValueError):
                threshold = 0
            if threshold < 1 or threshold > 1000:
                result["errors"].append("pii_flag_threshold must be between 1 and 1000")
                result["success"] = False
                return result
            updates["pii_flag_threshold"] = threshold

        # Numbers inside the range that works (config.SETTING_RANGES), judged
        # together with what is in force so an overlap larger than the
        # chunk is caught whichever of the two is being changed.
        ranged = {k: v for k, v in updates.items() if k in SETTING_RANGES}
        if ranged:
            merged = {k: getattr(settings, k) for k in ("chunk_size", "chunk_overlap", "default_top_k", "max_top_k")}
            merged.update(ranged)
            problems = setting_problems(merged, env_names=False)
            if problems:
                result["errors"].extend(problems)
                result["success"] = False
                return result

        feature_error = self._check_feature_fields(updates)
        if feature_error:
            result["errors"].append(feature_error)
            result["success"] = False
            return result

        # Validate updates
        for key in updates.keys():
            if key not in VALID_CONFIG_FIELDS:
                result["errors"].append(f"Invalid config field: {key}")
                result["success"] = False

        if not result["success"]:
            return result

        # "Re-index needed" is about what actually changed, not what the form
        # happened to post: saving the embedding panel untouched must not
        # tell everyone to rebuild every index.
        before = normalize_config_keys(app_db.get_all_config())
        current_values = self.get_current_config()

        def _changed(key: str, value: Any) -> bool:
            if key == "data_classifications":
                # The catalogue is saved as JSON text and read back as a list,
                # so their spellings never match; compare the markings
                # themselves. Saving the panel unchanged must not name
                # data_classifications in the audit trail as if it changed.
                from services import data_controls

                current = before.get(key, current_values.get(key))
                try:
                    return data_controls.clean_catalog(current) != data_controls.clean_catalog(value)
                except (ValueError, TypeError):
                    return True
            if key in before:
                return str(before[key]) != str(value)
            if key in SECRET_CONFIG_FIELDS:
                return bool(value)
            return key not in current_values or str(current_values[key]) != str(value)

        # Store in database (primary persistence)
        try:
            for key, value in updates.items():
                app_db.set_config(key, value)
        except Exception as e:
            result["errors"].append(f"Failed to update database: {e}")
            result["success"] = False
            return result

        # Also update .env file for restart compatibility. Credentials stay out
        # of it: they are encrypted in the database, which restores them on
        # start (IndexerManager._apply_db_config), and a plain copy here would
        # undo that.
        try:
            mirrored = {k: v for k, v in updates.items()
                        if k not in SECRET_CONFIG_FIELDS and k not in DATABASE_ONLY_FIELDS}
            if mirrored and self._env_file_writable():
                self._update_env_file(mirrored)
        except PermissionError:
            self._log_unwritable()
        except Exception as e:
            # Non-fatal - database is source of truth
            logger.warning(f"Failed to update .env file: {e}")

        # Update runtime settings (for non-restart fields)
        ocr_settings_changed = False
        embedding_settings_changed = False
        for key, value in updates.items():
            if key in restart_fields:
                result["requires_restart"] = True
            changed = _changed(key, value)
            if key in reindex_fields and changed:
                result["requires_reindex"] = True

            result["updated_fields"].append(key)
            if changed:
                result["changed_fields"].append(key)

            # Update runtime settings if no restart required
            if key not in restart_fields:
                try:
                    from services import settings_sources

                    settings_sources.note_save(key, getattr(settings, key, None), value, settings)
                    setattr(settings, key, value)
                    if key in ocr_fields:
                        ocr_settings_changed = True
                    if key in embedding_fields:
                        embedding_settings_changed = True
                except Exception as e:
                    result["errors"].append(f"Failed to update {key}: {e}")
                    result["success"] = False

        # Reload document extractor if any OCR settings changed
        if ocr_settings_changed:
            try:
                from services.indexer_manager import indexer_manager
                indexer_manager.reload_document_extractor()
            except Exception as e:
                logger.warning(f"Failed to reload document extractor after OCR settings change: {e}")

        if "enable_pra" in updates:
            from services.mcp_server import sync_pra_tools

            sync_pra_tools()  # the pra_* tools appear or go without a restart

        if "enable_finance" in updates:
            from services.mcp_server import sync_finance_tools

            sync_finance_tools()  # the fin_* tools appear or go without a restart

        if embedding_settings_changed or "compute_device" in updates:
            try:
                from services import compute_device
                from services.indexer_manager import indexer_manager

                if "compute_device" in updates:
                    compute_device.reset_caches()
                    compute_device.forget("embedding")
                    compute_device.forget("reranker")
                indexer_manager.reset_embedding_services()
            except Exception as e:
                logger.warning(f"Failed to reset embedding services after settings change: {e}")

        return result

    @staticmethod
    def _check_feature_fields(updates: Dict[str, Any]) -> Optional[str]:
        """Validate the Features settings in place. Returns what is wrong, or None."""
        for key in BOOLEAN_CONFIG_FIELDS & updates.keys():
            if not isinstance(updates[key], bool):
                return f"{key} must be true or false"

        if "compute_device" in updates:
            val = str(updates["compute_device"] or "auto").strip().lower()
            if val not in ("auto", "cpu", "cuda", "directml"):
                return "compute_device must be one of: auto, cpu, cuda, directml"
            updates["compute_device"] = val

        if "llamacpp_port" in updates:
            try:
                p = int(updates["llamacpp_port"])
            except (TypeError, ValueError):
                return "llamacpp_port must be a port number between 1024 and 65535"
            if p < 1024 or p > 65535:
                return "llamacpp_port must be a port number between 1024 and 65535"
            updates["llamacpp_port"] = p

        if "llamacpp_ctx_size" in updates:
            try:
                c = int(updates["llamacpp_ctx_size"])
            except (TypeError, ValueError):
                return "llamacpp_ctx_size must be 0 (auto) or at least 512"
            if c != 0 and (c < 512 or c > 262144):
                return "llamacpp_ctx_size must be 0 (auto) or between 512 and 262144"
            updates["llamacpp_ctx_size"] = c

        if "llamacpp_gpu_layers" in updates:
            try:
                g = int(updates["llamacpp_gpu_layers"])
            except (TypeError, ValueError):
                return "llamacpp_gpu_layers must be -1 (auto) or 0 or greater"
            if g < -1 or g > 999:
                return "llamacpp_gpu_layers must be between -1 (auto) and 999"
            updates["llamacpp_gpu_layers"] = g

        if "llamacpp_idle_unload_minutes" in updates:
            try:
                m = int(updates["llamacpp_idle_unload_minutes"])
            except (TypeError, ValueError):
                return "llamacpp_idle_unload_minutes must be 0 or greater"
            if m < 0 or m > 1440:
                return "llamacpp_idle_unload_minutes must be between 0 and 1440"
            updates["llamacpp_idle_unload_minutes"] = m

        if "enable_reranker" in updates:
            value = updates["enable_reranker"]
            if value in ("auto", ""):
                value = None
            if value is not None and not isinstance(value, bool):
                return "enable_reranker must be true, false, or auto"
            updates["enable_reranker"] = value

        if "whisper_model" in updates and updates["whisper_model"] not in WHISPER_MODELS:
            return f"whisper_model must be one of: {', '.join(WHISPER_MODELS)}"

        if "research_contact_email" in updates:
            email = str(updates["research_contact_email"] or "").strip()
            if email and not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+", email):
                return "research_contact_email must be one email address, or empty"
            updates["research_contact_email"] = email

        if "git_allowed_hosts" in updates:
            hosts = [h.strip().lower() for h in str(updates["git_allowed_hosts"] or "").split(",") if h.strip()]
            bad = [h for h in hosts if not _GIT_HOST.match(h)]
            if bad:
                return (f"Git servers are host names separated by commas, such as "
                        f"git.corp.example or *.corp.example. Not a host name: {bad[0]}")
            value = ", ".join(hosts)
            if value != ", ".join(h.strip().lower() for h in settings.git_allowed_hosts.split(",") if h.strip()):
                from services.admins import admin_gate_active

                # GIT_HTTP_TOKEN is sent to every host on this list. Where nobody
                # signs in as an administrator, anyone who can open the app could
                # add a host of their own and be sent the token.
                if settings.git_http_token and not (settings.private_collections or admin_gate_active()):
                    return ("This server sends its git token to every allowed host and has no administrator "
                            "sign-in, so the list can only be changed with GIT_ALLOWED_HOSTS in the environment.")
            updates["git_allowed_hosts"] = value

        if any(k in updates for k in ("data_classifications", "controlled_data_hosts", "export_deny_terms")):
            from services import data_controls

            if data_controls.catalog_locked():
                return "Classification settings are locked by deployment policy (DATA_CLASSIFICATIONS_LOCKED)."

        if "data_classifications" in updates:
            from services import data_controls

            try:
                cleaned = data_controls.clean_catalog(updates["data_classifications"])
            except ValueError as e:
                return str(e)
            # Stored as text: the setting is a string wherever it comes from.
            updates["data_classifications"] = json.dumps(cleaned)

        if "export_deny_terms" in updates:
            raw_terms = str(updates["export_deny_terms"] or "")
            if len(raw_terms) > 20000:
                return "export_deny_terms is too long (at most 20,000 characters)"
            updates["export_deny_terms"] = raw_terms.strip()

        if "controlled_data_hosts" in updates:
            hosts = [h.strip().lower() for h in str(updates["controlled_data_hosts"] or "").split(",") if h.strip()]
            bad = [h for h in hosts if not _GIT_HOST.match(h)]
            if bad:
                return (f"Servers are host names or addresses separated by commas, such as "
                        f"llm.corp.example or *.corp.example. Not a host: {bad[0]}")
            updates["controlled_data_hosts"] = ", ".join(hosts)
        return None

    def _env_file_writable(self) -> bool:
        """Whether the env file (or, while it does not exist, its folder) can
        be written. A read-only mount is normal in a container."""
        target = self.env_file if self.env_file.exists() else self.env_file.parent
        if os.access(target, os.W_OK):
            return True
        self._log_unwritable()
        return False

    def _log_unwritable(self) -> None:
        if self._unwritable_logged:
            return
        self._unwritable_logged = True
        logger.info(
            "Settings saved in the app are kept in the database only: %s is not writable, so it is "
            "not updated. The saved values are applied again at every start.", self.env_file,
        )

    def _update_env_file(self, updates: Dict[str, Any]):
        """Update .env file with new values. A value of None removes its line,
        which is how a setting goes back to automatic.

        A value with a line break is never written: its second line would be
        read as a setting of its own at the next start. Its old line is
        removed instead; the database keeps the value and restores it on
        start. The file is written to a temporary file and renamed, so a stop
        mid-write leaves the old file whole."""
        env_lines = []

        # Read existing .env file if it exists
        if self.env_file.exists():
            with open(self.env_file, "r", encoding="utf-8") as f:
                env_lines = f.readlines()

        def _one_line(v: Any) -> bool:
            return "\n" not in str(v) and "\r" not in str(v)

        # Convert updates to uppercase env var names
        env_updates = {k.upper(): str(v) for k, v in updates.items() if v is not None and _one_line(v)}
        removed = {k.upper() for k, v in updates.items() if v is None or not _one_line(v)}

        # Update or append values
        updated_keys = set()
        for i, line in enumerate(env_lines):
            line = line.strip()
            if not line or line.startswith("#"):
                continue

            if "=" in line:
                key = line.split("=", 1)[0].strip()
                if key in env_updates:
                    env_lines[i] = f"{key}={env_updates[key]}\n"
                    updated_keys.add(key)
                elif key in removed:
                    env_lines[i] = ""

        # A last line with no line break would run into the first appended one.
        if env_lines and env_lines[-1] and not env_lines[-1].endswith("\n"):
            env_lines[-1] += "\n"

        # Append new values that weren't found
        for key, value in env_updates.items():
            if key not in updated_keys:
                env_lines.append(f"{key}={value}\n")

        # Write back through a temporary file in the same folder
        tmp = self.env_file.with_name(f".{self.env_file.name}.{os.getpid()}.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.writelines(env_lines)
            os.replace(tmp, self.env_file)
        finally:
            if tmp.exists():
                tmp.unlink()


    def get_embedding_models(self) -> list:
        """Curated sentence-transformers models for the "local" provider.

        The catalog lives in services/embedding_providers.py; this keeps the
        older `name`/`description` shape for existing callers.
        """
        from services.embedding_providers import local_model_catalog
        return local_model_catalog()


# Global instance
config_manager = ConfigManager()


