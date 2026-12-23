"""Clean-room SAPHIRE / Open-PSA / OpenPRA Domain Adapter for Clio.

Wraps the existing ``services.pra`` readers & MOCUS quantification engine behind
Clio Core's ``ClioAdapter`` boundary and adds:
  - Canonical ``pra_entities`` registry synchronization (``registry_sync.py``)
  - Bidirectional ``ModelEntity <-> CitationSpan`` linking (``basis_linker.py``)
  - Automatic stale-assumption drift propagation (``drift.py``)
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from adapters.pra_saphire import drift, registry_sync
from services.adapters import BaseClioAdapter

_PRA_EVENT_ID_RE = re.compile(
    r"\b(?:IE|AFW|EDG|LPI|HPI|CCW|SW|RCP|RHR|SI|MOV|AOV|MDP|TDP|SBO|LOCA|LOOP)[-_][A-Z0-9]+(?:[-_][A-Z0-9]+){1,4}\b"
)


class PraSaphireAdapter(BaseClioAdapter):
    name = "pra_saphire"
    version = "1.0"

    def ensure_schema(self, conn: sqlite3.Connection) -> None:
        registry_sync.ensure_pra_entities_schema(conn)

    def extract_tags(self, text: str) -> List[str]:
        if not text:
            return []
        seen: set[str] = set()
        out: List[str] = []
        for match in _PRA_EVENT_ID_RE.finditer(text):
            tok = match.group(0)
            if tok.lower() not in seen:
                seen.add(tok.lower())
                out.append(tok)
        return out

    def infer_doc_type(self, filename: str, sample_text: str = "") -> Optional[str]:
        fn = (filename or "").lower()
        if any(fn.endswith(ext) for ext in (
            ".ftl", ".bei", ".bed", ".ftd", ".gtd", ".etl", ".etd", ".esd",
            ".end", ".sqc", ".ftc", ".esc", ".csd", ".opsa", ".mef", ".opsa-mef",
        )):
            return "pra_model"
        return None

    def on_document_deleted(self, conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
        registry_sync.delete_pra_entities_for_documents(conn, document_ids)

    def on_document_superseded(
        self,
        collection_id: str,
        store: Any,
        old_doc_id: str,
        new_doc_id: str,
        *,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        return drift.propagate_staleness(
            collection_id, store, old_doc_id, new_doc_id, actor=actor
        )


def create_adapter() -> PraSaphireAdapter:
    return PraSaphireAdapter()
