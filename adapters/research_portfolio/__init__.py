"""Clean-room Research Portfolio & Milestone Intelligence Adapter for Clio.

Keeps Clio Core strictly domain-agnostic while adding first-class modeling for
R&D pathways (such as DOE's LWRS Plant Optimization pathway via configuration):
  - Configurable taxonomies (``taxonomy.py``, ``presets/*.json``)
  - Dual-tier ``ResearchMilestone``, ``Deliverable``, and citation-locked
    ``ValueMetric`` persistence (``store.py``)
  - Pre-export synthesis pipelines for persona briefs, evolution graphs, and
    capability matrices (``synthesis.py``)
  - Report-number lexical tag extraction (``INL/RPT-XX-XXXXX``, ``INL/EXT-*``,
    ``ORNL/TM-*``, ``EPRI-*``, ``PNNL-*``, ``ANL-*``)
"""

from __future__ import annotations

import re
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from adapters.research_portfolio import store as portfolio_store
from services.adapters import BaseClioAdapter
from services.sqlite_utils import sqlite_connect

_REPORT_NUMBER_RE = re.compile(
    r"\b(?:INL/(?:RPT|EXT|CON|MIS|LTD)-\d{2}-\d{4,6}|"
    r"(?:ORNL|PNNL|ANL|SNL|NREL)/(?:TM|RPT|SPR|CR)-\d{2,4}[-/]\d{2,6}|"
    r"EPRI[- ]\d{8,10}|"
    r"DOE/NE-\d{4,6})\b",
    re.IGNORECASE,
)


class ResearchPortfolioAdapter(BaseClioAdapter):
    name = "research_portfolio"
    version = "1.0"

    def ensure_schema(self, conn: sqlite3.Connection) -> None:
        portfolio_store.ensure_research_portfolio_schema(conn)

    def extract_tags(self, text: str) -> List[str]:
        if not text:
            return []
        seen: set[str] = set()
        out: List[str] = []
        for match in _REPORT_NUMBER_RE.finditer(text):
            tok = match.group(0).upper()
            if tok not in seen:
                seen.add(tok)
                out.append(tok)
        return out

    def infer_doc_type(self, filename: str, sample_text: str = "") -> Optional[str]:
        hay = f"{filename or ''}\n{(sample_text or '')[:1500]}"
        if _REPORT_NUMBER_RE.search(hay):
            return "research_report"
        return None

    def on_document_deleted(self, conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
        portfolio_store.delete_portfolio_rows_for_documents(conn, document_ids)

    def on_document_superseded(
        self,
        collection_id: str,
        store: Any,
        old_doc_id: str,
        new_doc_id: str,
        *,
        actor: Optional[str] = None,
    ) -> Dict[str, Any]:
        with sqlite_connect(store.db_path) as conn:
            res = portfolio_store.mark_portfolio_stale_for_superseded_document(
                conn, old_doc_id, new_doc_id
            )
            conn.commit()
        return res


def create_adapter() -> ResearchPortfolioAdapter:
    return ResearchPortfolioAdapter()
