"""Clean-room domain adapter protocol and registry for Clio Core.

Clio Core remains strictly domain-agnostic: generic evidence indexing, span
addressing, revision lineage, entity-to-citation linking, and NQA-1 audit
verification live in ``services/``. Domain intelligence (such as SAPHIRE PRA
models or NRC regulatory tag/structure extraction) plugs in exclusively
through adapters registered here.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Protocol, Sequence, runtime_checkable

logger = logging.getLogger(__name__)


@runtime_checkable
class ClioAdapter(Protocol):
    """Contract implemented by every clean-room domain adapter under ``adapters/``."""

    name: str
    version: str

    def ensure_schema(self, conn: sqlite3.Connection) -> None:
        """Create adapter-owned tables/indexes inside a collection's metadata.db."""
        ...

    def extract_tags(self, text: str) -> List[str]:
        """Return normalized domain identifiers found in ``text`` for lexical boosting."""
        ...

    def infer_section_path(self, text: str, current_path: Optional[str] = None) -> Optional[str]:
        """Infer or refine a canonical hierarchical section path from ``text``."""
        ...

    def infer_doc_type(self, filename: str, sample_text: str = "") -> Optional[str]:
        """Classify a document's domain type (e.g. 'nureg', 'ufsar', 'tech_spec', 'pra_model')."""
        ...

    def on_document_deleted(self, conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
        """Clean up adapter-owned rows when documents are removed from a collection."""
        ...

    def on_document_superseded(
        self,
        collection_id: str,
        store: Any,
        old_doc_id: str,
        new_doc_id: str,
        *,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        """React to a document supersession event (e.g. propagate stale-assumption drift)."""
        ...


class BaseClioAdapter:
    """No-op defaults so adapters only override the hooks they provide."""

    name: str = "base"
    version: str = "1.0"

    def ensure_schema(self, conn: sqlite3.Connection) -> None:
        return None

    def extract_tags(self, text: str) -> List[str]:
        return []

    def infer_section_path(self, text: str, current_path: Optional[str] = None) -> Optional[str]:
        return current_path

    def infer_doc_type(self, filename: str, sample_text: str = "") -> Optional[str]:
        return None

    def on_document_deleted(self, conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
        return None

    def on_document_superseded(
        self,
        collection_id: str,
        store: Any,
        old_doc_id: str,
        new_doc_id: str,
        *,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        return {}


class AdapterRegistry:
    """Thread-safe registry of active clean-room domain adapters."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._adapters: Dict[str, BaseClioAdapter] = {}
        self._defaults_loaded = False

    def register(self, adapter: BaseClioAdapter) -> None:
        with self._lock:
            self._adapters[adapter.name] = adapter

    def unregister(self, name: str) -> None:
        with self._lock:
            self._adapters.pop(name, None)

    def get(self, name: str) -> Optional[BaseClioAdapter]:
        self.ensure_default_adapters_loaded()
        with self._lock:
            return self._adapters.get(name)

    def list_adapters(self) -> List[BaseClioAdapter]:
        self.ensure_default_adapters_loaded()
        with self._lock:
            return list(self._adapters.values())

    def ensure_default_adapters_loaded(self) -> None:
        if self._defaults_loaded:
            return
        with self._lock:
            if self._defaults_loaded:
                return
            self._defaults_loaded = True
            for module_path in (
                "adapters.regulatory_nrc",
                "adapters.pra_saphire",
                "adapters.research_portfolio",
            ):
                try:
                    mod = __import__(module_path, fromlist=["create_adapter"])
                    factory = getattr(mod, "create_adapter", None)
                    if callable(factory):
                        adapter = factory()
                        self._adapters.setdefault(adapter.name, adapter)
                except Exception as exc:  # noqa: BLE001 - optional adapter must not break Core
                    logger.debug("Optional adapter %s not loaded: %s", module_path, exc)

    def ensure_all_schemas(self, conn: sqlite3.Connection) -> None:
        for adapter in self.list_adapters():
            try:
                adapter.ensure_schema(conn)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Adapter %s schema initialization failed: %s", adapter.name, exc)

    def extract_all_tags(self, text: str) -> List[str]:
        seen: set[str] = set()
        out: List[str] = []
        for adapter in self.list_adapters():
            try:
                for tag in adapter.extract_tags(text):
                    key = tag.lower()
                    if key not in seen:
                        seen.add(key)
                        out.append(tag)
            except Exception as exc:  # noqa: BLE001
                logger.debug("Adapter %s tag extraction skipped: %s", adapter.name, exc)
        return out

    def infer_section_path(self, text: str, current_path: Optional[str] = None) -> Optional[str]:
        resolved = current_path
        for adapter in self.list_adapters():
            try:
                candidate = adapter.infer_section_path(text, resolved)
                if candidate:
                    resolved = candidate
            except Exception as exc:  # noqa: BLE001
                logger.debug("Adapter %s section inference skipped: %s", adapter.name, exc)
        return resolved

    def infer_doc_type(self, filename: str, sample_text: str = "") -> str:
        for adapter in self.list_adapters():
            try:
                candidate = adapter.infer_doc_type(filename, sample_text)
                if candidate:
                    return candidate
            except Exception as exc:  # noqa: BLE001
                logger.debug("Adapter %s doc_type inference skipped: %s", adapter.name, exc)
        return "general"

    def notify_document_deleted(self, conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
        if not document_ids:
            return
        for adapter in self.list_adapters():
            try:
                adapter.on_document_deleted(conn, document_ids)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Adapter %s delete cleanup failed: %s", adapter.name, exc)

    def notify_document_superseded(
        self,
        collection_id: str,
        store: Any,
        old_doc_id: str,
        new_doc_id: str,
        *,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        results: Dict[str, Any] = {}
        for adapter in self.list_adapters():
            try:
                res = adapter.on_document_superseded(
                    collection_id, store, old_doc_id, new_doc_id, actor=actor
                )
                if res:
                    results[adapter.name] = res
            except Exception as exc:  # noqa: BLE001
                logger.warning("Adapter %s supersession hook failed: %s", adapter.name, exc)
        return results


adapter_registry = AdapterRegistry()
