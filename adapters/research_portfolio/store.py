"""SQLite persistence for ``adapters/research_portfolio/``.

All tables created here are owned by the ``research_portfolio`` adapter inside a
collection's ``metadata.db`` so Clio Core remains strictly domain-agnostic:
  - ``portfolio_taxonomies``: active configurable taxonomy JSON
  - ``portfolio_milestones``: first-class ResearchMilestone entities with
    dual-tier authoring (internal working docs + notes alongside approved
    ``public_summary`` & ``public_evidence_links``)
  - ``milestone_deliverables``: formal deliverable records linked to documents
  - ``milestone_value_metrics``: quantitative ROI / O&M / labor / risk / regulatory
    value claims strictly bound to ``citation_span_id``
  - ``milestone_persona_briefs``: pre-computed, human-verified role-tailored briefs
  - ``milestone_graph_edges``: cross-report dependency & evolution threads
  - ``capability_matrix_entries``: Industry "Who's Doing What" capability matrix
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from adapters.research_portfolio.taxonomy import (
    DEFAULT_PRESET_NAME,
    VALID_EDGE_TYPES,
    VALID_METRIC_CATEGORIES,
    load_preset_taxonomy,
    validate_milestone_against_taxonomy,
    validate_taxonomy,
)
from services.access_tiers import ACCESS_TIERS, normalize_access_tier
from services.clock import utcnow
from services.sqlite_utils import sqlite_connect

PORTFOLIO_TABLES = (
    "portfolio_taxonomies",
    "portfolio_milestones",
    "milestone_deliverables",
    "milestone_value_metrics",
    "milestone_persona_briefs",
    "milestone_graph_edges",
    "capability_matrix_entries",
)

VALID_VERIFICATION_STATES = frozenset({
    "DRAFT_AI_PROPOSED",
    "UNDER_REVIEW",
    "ENGINEER_VERIFIED",
    "REJECTED",
    "SUPERSEDED_BY_DOC_UPDATE",
})


def ensure_research_portfolio_schema(conn: sqlite3.Connection) -> None:
    """Create all ``research_portfolio`` adapter tables and indexes."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_taxonomies (
            taxonomy_id TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            version     TEXT NOT NULL DEFAULT '1.0.0',
            is_active   INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
            config_json TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_milestones (
            milestone_id                TEXT PRIMARY KEY,
            title                       TEXT NOT NULL,
            report_number               TEXT DEFAULT NULL,
            fiscal_year                 INTEGER DEFAULT NULL,
            status                      TEXT NOT NULL DEFAULT 'PLANNED',
            transformation_horizon      TEXT DEFAULT NULL,
            research_pillar             TEXT DEFAULT NULL,
            plant_function              TEXT DEFAULT NULL,
            trl_level                   INTEGER DEFAULT NULL
                                        CHECK (trl_level IS NULL OR (trl_level >= 1 AND trl_level <= 9)),
            utility_partners_json       TEXT NOT NULL DEFAULT '[]',
            pi_authors_json             TEXT NOT NULL DEFAULT '[]',
            access_tier                 TEXT NOT NULL DEFAULT 'LAB_INTERNAL',
            internal_notes              TEXT NOT NULL DEFAULT '',
            internal_document_ids_json  TEXT NOT NULL DEFAULT '[]',
            public_summary              TEXT NOT NULL DEFAULT '',
            public_summary_approved     INTEGER NOT NULL DEFAULT 0 CHECK (public_summary_approved IN (0, 1)),
            public_summary_approved_by  TEXT DEFAULT NULL,
            public_summary_approved_at  TEXT DEFAULT NULL,
            public_evidence_links_json  TEXT NOT NULL DEFAULT '[]',
            consortium_available        INTEGER NOT NULL DEFAULT 0 CHECK (consortium_available IN (0, 1)),
            metadata_json               TEXT NOT NULL DEFAULT '{}',
            created_at                  TEXT NOT NULL,
            updated_at                  TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_rm_pillar_fn_horizon
        ON portfolio_milestones(research_pillar, plant_function, transformation_horizon)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_rm_status_fy
        ON portfolio_milestones(status, fiscal_year DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_rm_report_number
        ON portfolio_milestones(report_number)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS milestone_deliverables (
            deliverable_id   TEXT PRIMARY KEY,
            milestone_id     TEXT NOT NULL,
            document_id      TEXT DEFAULT NULL,
            report_number    TEXT DEFAULT NULL,
            title            TEXT NOT NULL,
            deliverable_type TEXT NOT NULL DEFAULT 'technical_report',
            fiscal_year      INTEGER DEFAULT NULL,
            status           TEXT NOT NULL DEFAULT 'PUBLISHED',
            access_tier      TEXT NOT NULL DEFAULT 'LAB_INTERNAL',
            public_url       TEXT DEFAULT NULL,
            created_at       TEXT NOT NULL,
            updated_at       TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_md_milestone
        ON milestone_deliverables(milestone_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_md_document
        ON milestone_deliverables(document_id)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS milestone_value_metrics (
            metric_id            TEXT PRIMARY KEY,
            milestone_id         TEXT NOT NULL,
            metric_category      TEXT NOT NULL DEFAULT 'OTHER',
            label                TEXT NOT NULL,
            value_numeric        REAL DEFAULT NULL,
            unit                 TEXT DEFAULT NULL,
            value_display        TEXT NOT NULL,
            baseline_context     TEXT NOT NULL DEFAULT '',
            citation_span_id     TEXT NOT NULL,
            document_id          TEXT NOT NULL,
            access_tier          TEXT NOT NULL DEFAULT 'LAB_INTERNAL',
            verification_status  TEXT NOT NULL DEFAULT 'DRAFT_AI_PROPOSED',
            verified_by          TEXT DEFAULT NULL,
            verified_at          TEXT DEFAULT NULL,
            created_at           TEXT NOT NULL,
            updated_at           TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mvm_milestone
        ON milestone_value_metrics(milestone_id, metric_category)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mvm_span
        ON milestone_value_metrics(citation_span_id)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS milestone_persona_briefs (
            brief_id             TEXT PRIMARY KEY,
            milestone_id         TEXT NOT NULL,
            persona              TEXT NOT NULL,
            headline             TEXT NOT NULL,
            summary_markdown     TEXT NOT NULL,
            claims_json          TEXT NOT NULL DEFAULT '[]',
            access_tier          TEXT NOT NULL DEFAULT 'LAB_INTERNAL',
            verification_status  TEXT NOT NULL DEFAULT 'DRAFT_AI_PROPOSED',
            verified_by          TEXT DEFAULT NULL,
            verified_at          TEXT DEFAULT NULL,
            model_fingerprint    TEXT DEFAULT NULL,
            created_at           TEXT NOT NULL,
            updated_at           TEXT NOT NULL,
            UNIQUE (milestone_id, persona)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mpb_milestone_persona
        ON milestone_persona_briefs(milestone_id, persona)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS milestone_graph_edges (
            edge_id                TEXT PRIMARY KEY,
            source_milestone_id    TEXT NOT NULL,
            target_milestone_id    TEXT NOT NULL,
            edge_type              TEXT NOT NULL,
            rationale              TEXT NOT NULL DEFAULT '',
            citation_span_ids_json TEXT NOT NULL DEFAULT '[]',
            access_tier            TEXT NOT NULL DEFAULT 'LAB_INTERNAL',
            verification_status    TEXT NOT NULL DEFAULT 'DRAFT_AI_PROPOSED',
            verified_by            TEXT DEFAULT NULL,
            verified_at            TEXT DEFAULT NULL,
            created_at             TEXT NOT NULL,
            updated_at             TEXT NOT NULL,
            UNIQUE (source_milestone_id, target_milestone_id, edge_type)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mge_source
        ON milestone_graph_edges(source_milestone_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_mge_target
        ON milestone_graph_edges(target_milestone_id)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS capability_matrix_entries (
            entry_id               TEXT PRIMARY KEY,
            plant_problem          TEXT NOT NULL,
            plant_function         TEXT DEFAULT NULL,
            research_pillar        TEXT DEFAULT NULL,
            milestone_id           TEXT DEFAULT NULL,
            pilot_sites_json       TEXT NOT NULL DEFAULT '[]',
            maturity_stage         TEXT NOT NULL DEFAULT 'CONCEPT',
            trl_level              INTEGER DEFAULT NULL
                                   CHECK (trl_level IS NULL OR (trl_level >= 1 AND trl_level <= 9)),
            open_gaps_json         TEXT NOT NULL DEFAULT '[]',
            citation_span_ids_json TEXT NOT NULL DEFAULT '[]',
            access_tier            TEXT NOT NULL DEFAULT 'LAB_INTERNAL',
            verification_status    TEXT NOT NULL DEFAULT 'DRAFT_AI_PROPOSED',
            verified_by            TEXT DEFAULT NULL,
            verified_at            TEXT DEFAULT NULL,
            created_at             TEXT NOT NULL,
            updated_at             TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_cme_problem
        ON capability_matrix_entries(plant_problem, plant_function, research_pillar)
    """)


def delete_portfolio_rows_for_documents(conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
    """Clean up adapter-owned rows referencing deleted documents."""
    if not document_ids:
        return
    ids = set(str(d) for d in document_ids if d)
    if not ids:
        return
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    marks = ",".join("?" for _ in ids)
    id_list = sorted(ids)

    if "milestone_deliverables" in tables:
        conn.execute(f"DELETE FROM milestone_deliverables WHERE document_id IN ({marks})", id_list)
    if "milestone_value_metrics" in tables:
        conn.execute(f"DELETE FROM milestone_value_metrics WHERE document_id IN ({marks})", id_list)
    if "portfolio_milestones" in tables:
        rows = conn.execute(
            "SELECT milestone_id, internal_document_ids_json, public_evidence_links_json FROM portfolio_milestones"
        ).fetchall()
        for mid, int_json, pub_json in rows:
            int_docs = [d for d in _loads_list(int_json) if str(d) not in ids]
            pub_links = [
                lnk for lnk in _loads_list(pub_json)
                if not (isinstance(lnk, dict) and str(lnk.get("document_id") or "") in ids)
                and str(lnk) not in ids
            ]
            conn.execute(
                "UPDATE portfolio_milestones SET internal_document_ids_json = ?, "
                "public_evidence_links_json = ? WHERE milestone_id = ?",
                (json.dumps(int_docs), json.dumps(pub_links), mid),
            )


def mark_portfolio_stale_for_superseded_document(
    conn: sqlite3.Connection,
    old_doc_id: str,
    new_doc_id: str,
) -> Dict[str, Any]:
    """Propagate document supersession to metrics and persona briefs."""
    tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    ts = utcnow().isoformat()
    stale_metrics = 0
    stale_briefs = 0

    if "milestone_value_metrics" in tables:
        cur = conn.execute(
            """
            UPDATE milestone_value_metrics
            SET verification_status = 'SUPERSEDED_BY_DOC_UPDATE', updated_at = ?
            WHERE document_id = ? AND verification_status != 'REJECTED'
            """,
            (ts, old_doc_id),
        )
        stale_metrics = cur.rowcount

    if "milestone_persona_briefs" in tables and "citation_spans" in tables:
        old_spans = {
            r[0]
            for r in conn.execute(
                "SELECT citation_id FROM citation_spans WHERE document_id = ?",
                (old_doc_id,),
            ).fetchall()
        }
        if old_spans:
            rows = conn.execute(
                "SELECT brief_id, claims_json FROM milestone_persona_briefs "
                "WHERE verification_status != 'REJECTED'"
            ).fetchall()
            for brief_id, claims_raw in rows:
                claims = _loads_list(claims_raw)
                cited = {
                    str(cid)
                    for c in claims
                    if isinstance(c, dict)
                    for cid in (c.get("citation_span_ids") or [])
                }
                if cited & old_spans:
                    conn.execute(
                        "UPDATE milestone_persona_briefs "
                        "SET verification_status = 'SUPERSEDED_BY_DOC_UPDATE', updated_at = ? "
                        "WHERE brief_id = ?",
                        (ts, brief_id),
                    )
                    stale_briefs += 1

    return {
        "old_document_id": old_doc_id,
        "new_document_id": new_doc_id,
        "stale_metrics": stale_metrics,
        "stale_briefs": stale_briefs,
    }


def _loads_list(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return raw
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def _loads_dict(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


class ResearchPortfolioStore:
    """High-level CRUD and dual-tier authoring store for R&D research portfolios."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        with sqlite_connect(self.db_path) as conn:
            ensure_research_portfolio_schema(conn)
            conn.commit()

    # ── Taxonomy configuration ───────────────────────────────────────────

    def set_taxonomy(self, config: Dict[str, Any], *, activate: bool = True) -> Dict[str, Any]:
        validated = validate_taxonomy(config)
        ts = utcnow().isoformat()
        with sqlite_connect(self.db_path) as conn:
            ensure_research_portfolio_schema(conn)
            if activate:
                conn.execute("UPDATE portfolio_taxonomies SET is_active = 0")
            conn.execute(
                """
                INSERT INTO portfolio_taxonomies (
                    taxonomy_id, name, version, is_active, config_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(taxonomy_id) DO UPDATE SET
                    name = excluded.name,
                    version = excluded.version,
                    is_active = excluded.is_active,
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (
                    validated["taxonomy_id"],
                    validated["name"],
                    validated["version"],
                    1 if activate else 0,
                    json.dumps(validated, sort_keys=True),
                    ts,
                ),
            )
            conn.commit()
        return validated

    def get_active_taxonomy(self, *, fallback_preset: Optional[str] = DEFAULT_PRESET_NAME) -> Optional[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            ensure_research_portfolio_schema(conn)
            row = conn.execute(
                "SELECT config_json FROM portfolio_taxonomies WHERE is_active = 1 "
                "ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
        if row:
            return json.loads(row[0])
        if fallback_preset:
            return load_preset_taxonomy(fallback_preset)
        return None

    # ── Research Milestones (Dual-Tier Authoring) ────────────────────────

    def upsert_milestone(
        self,
        *,
        milestone_id: Optional[str] = None,
        title: str,
        report_number: Optional[str] = None,
        fiscal_year: Optional[int] = None,
        status: str = "PLANNED",
        transformation_horizon: Optional[str] = None,
        research_pillar: Optional[str] = None,
        plant_function: Optional[str] = None,
        trl_level: Optional[int] = None,
        utility_partners: Optional[Sequence[str]] = None,
        pi_authors: Optional[Sequence[str]] = None,
        access_tier: str = "LAB_INTERNAL",
        internal_notes: str = "",
        internal_document_ids: Optional[Sequence[str]] = None,
        public_summary: str = "",
        public_evidence_links: Optional[Sequence[Any]] = None,
        consortium_available: bool = False,
        metadata: Optional[Dict[str, Any]] = None,
        validate_against_active_taxonomy: bool = True,
    ) -> Dict[str, Any]:
        if not str(title or "").strip():
            raise ValueError("ResearchMilestone requires a non-empty title")
        norm_tier = normalize_access_tier(access_tier, fail_closed=False)
        norm_status = str(status or "PLANNED").strip().upper()
        payload_check = {
            "status": norm_status,
            "trl_level": trl_level,
            "research_pillar": research_pillar,
            "plant_function": plant_function,
            "transformation_horizon": transformation_horizon,
        }
        if validate_against_active_taxonomy:
            tax = self.get_active_taxonomy(fallback_preset=None)
            validate_milestone_against_taxonomy(payload_check, tax)
        else:
            validate_milestone_against_taxonomy(payload_check, None)

        mid = (milestone_id or f"ms_{uuid.uuid4().hex[:12]}").strip()
        ts = utcnow().isoformat()
        partners = [str(p).strip() for p in (utility_partners or ()) if str(p).strip()]
        authors = [str(a).strip() for a in (pi_authors or ()) if str(a).strip()]
        int_docs = list(dict.fromkeys(str(d).strip() for d in (internal_document_ids or ()) if str(d).strip()))
        pub_links = list(public_evidence_links or ())

        with sqlite_connect(self.db_path) as conn:
            ensure_research_portfolio_schema(conn)
            existing = conn.execute(
                "SELECT public_summary, public_summary_approved, public_summary_approved_by, "
                "public_summary_approved_at, created_at FROM portfolio_milestones WHERE milestone_id = ?",
                (mid,),
            ).fetchone()
            # Editing public_summary automatically resets approval so unreviewed edits cannot ship as approved.
            if existing and existing[0] == (public_summary or ""):
                pub_approved = existing[1]
                pub_by = existing[2]
                pub_at = existing[3]
                created_at = existing[4]
            else:
                pub_approved = 0
                pub_by = None
                pub_at = None
                created_at = existing[4] if existing else ts

            conn.execute(
                """
                INSERT INTO portfolio_milestones (
                    milestone_id, title, report_number, fiscal_year, status,
                    transformation_horizon, research_pillar, plant_function, trl_level,
                    utility_partners_json, pi_authors_json, access_tier,
                    internal_notes, internal_document_ids_json,
                    public_summary, public_summary_approved, public_summary_approved_by,
                    public_summary_approved_at, public_evidence_links_json,
                    consortium_available, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(milestone_id) DO UPDATE SET
                    title = excluded.title,
                    report_number = excluded.report_number,
                    fiscal_year = excluded.fiscal_year,
                    status = excluded.status,
                    transformation_horizon = excluded.transformation_horizon,
                    research_pillar = excluded.research_pillar,
                    plant_function = excluded.plant_function,
                    trl_level = excluded.trl_level,
                    utility_partners_json = excluded.utility_partners_json,
                    pi_authors_json = excluded.pi_authors_json,
                    access_tier = excluded.access_tier,
                    internal_notes = excluded.internal_notes,
                    internal_document_ids_json = excluded.internal_document_ids_json,
                    public_summary = excluded.public_summary,
                    public_summary_approved = excluded.public_summary_approved,
                    public_summary_approved_by = excluded.public_summary_approved_by,
                    public_summary_approved_at = excluded.public_summary_approved_at,
                    public_evidence_links_json = excluded.public_evidence_links_json,
                    consortium_available = excluded.consortium_available,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    mid,
                    title.strip(),
                    (report_number or "").strip() or None,
                    int(fiscal_year) if fiscal_year is not None else None,
                    norm_status,
                    (transformation_horizon or "").strip() or None,
                    (research_pillar or "").strip() or None,
                    (plant_function or "").strip() or None,
                    int(trl_level) if trl_level is not None else None,
                    json.dumps(partners),
                    json.dumps(authors),
                    norm_tier,
                    str(internal_notes or ""),
                    json.dumps(int_docs),
                    str(public_summary or ""),
                    pub_approved,
                    pub_by,
                    pub_at,
                    json.dumps(pub_links),
                    1 if consortium_available else 0,
                    json.dumps(metadata or {}, sort_keys=True),
                    created_at,
                    ts,
                ),
            )
            conn.commit()
        return self.get_milestone(mid)  # type: ignore[return-value]

    def approve_public_summary(
        self,
        milestone_id: str,
        *,
        approved_by: str,
        public_summary: Optional[str] = None,
        public_evidence_links: Optional[Sequence[Any]] = None,
        consortium_available: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Approve a milestone's public summary & evidence links for PUBLIC_RELEASED exports."""
        if not str(approved_by or "").strip():
            raise ValueError("approved_by reviewer identity is required")
        existing = self.get_milestone(milestone_id)
        if not existing:
            raise KeyError(f"Milestone '{milestone_id}' not found")
        summary_text = existing["public_summary"] if public_summary is None else str(public_summary)
        if not summary_text.strip():
            raise ValueError("Cannot approve an empty public_summary")
        ts = utcnow().isoformat()
        pub_links = existing["public_evidence_links"] if public_evidence_links is None else list(public_evidence_links)
        consortium_flag = (
            existing["consortium_available"]
            if consortium_available is None
            else bool(consortium_available)
        )
        with sqlite_connect(self.db_path) as conn:
            conn.execute(
                """
                UPDATE portfolio_milestones
                SET public_summary = ?,
                    public_summary_approved = 1,
                    public_summary_approved_by = ?,
                    public_summary_approved_at = ?,
                    public_evidence_links_json = ?,
                    consortium_available = ?,
                    updated_at = ?
                WHERE milestone_id = ?
                """,
                (
                    summary_text.strip(),
                    approved_by.strip(),
                    ts,
                    json.dumps(pub_links),
                    1 if consortium_flag else 0,
                    ts,
                    milestone_id,
                ),
            )
            conn.commit()
        return self.get_milestone(milestone_id)  # type: ignore[return-value]

    @staticmethod
    def _row_to_milestone(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        return {
            "id": d["milestone_id"],
            "milestone_id": d["milestone_id"],
            "title": d["title"],
            "report_number": d["report_number"],
            "fiscal_year": d["fiscal_year"],
            "status": d["status"],
            "transformation_horizon": d["transformation_horizon"],
            "research_pillar": d["research_pillar"],
            "plant_function": d["plant_function"],
            "trl_level": d["trl_level"],
            "utility_partners": _loads_list(d["utility_partners_json"]),
            "pi_authors": _loads_list(d["pi_authors_json"]),
            "access_tier": d["access_tier"],
            "internal_notes": d["internal_notes"],
            "internal_document_ids": _loads_list(d["internal_document_ids_json"]),
            "public_summary": d["public_summary"],
            "public_summary_approved": bool(d["public_summary_approved"]),
            "public_summary_approved_by": d["public_summary_approved_by"],
            "public_summary_approved_at": d["public_summary_approved_at"],
            "public_evidence_links": _loads_list(d["public_evidence_links_json"]),
            "consortium_available": bool(d["consortium_available"]),
            "metadata": _loads_dict(d["metadata_json"]),
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        }

    def get_milestone(self, milestone_id: str) -> Optional[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM portfolio_milestones WHERE milestone_id = ?",
                (milestone_id,),
            ).fetchone()
        return self._row_to_milestone(row) if row else None

    def list_milestones(
        self,
        *,
        research_pillar: Optional[str] = None,
        plant_function: Optional[str] = None,
        transformation_horizon: Optional[str] = None,
        status: Optional[str] = None,
        fiscal_year: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if research_pillar:
            clauses.append("research_pillar = ?")
            params.append(research_pillar)
        if plant_function:
            clauses.append("plant_function = ?")
            params.append(plant_function)
        if transformation_horizon:
            clauses.append("transformation_horizon = ?")
            params.append(transformation_horizon)
        if status:
            clauses.append("status = ?")
            params.append(status.upper())
        if fiscal_year is not None:
            clauses.append("fiscal_year = ?")
            params.append(int(fiscal_year))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM portfolio_milestones {where} "
                f"ORDER BY COALESCE(fiscal_year, 0) DESC, title ASC, milestone_id ASC",
                params,
            ).fetchall()
        return [self._row_to_milestone(r) for r in rows]

    # ── Deliverables ─────────────────────────────────────────────────────

    def add_deliverable(
        self,
        *,
        milestone_id: str,
        title: str,
        document_id: Optional[str] = None,
        report_number: Optional[str] = None,
        deliverable_type: str = "technical_report",
        fiscal_year: Optional[int] = None,
        status: str = "PUBLISHED",
        access_tier: str = "LAB_INTERNAL",
        public_url: Optional[str] = None,
        deliverable_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not self.get_milestone(milestone_id):
            raise KeyError(f"Milestone '{milestone_id}' not found")
        norm_tier = normalize_access_tier(access_tier, fail_closed=False)
        did = (deliverable_id or f"del_{uuid.uuid4().hex[:12]}").strip()
        ts = utcnow().isoformat()
        with sqlite_connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO milestone_deliverables (
                    deliverable_id, milestone_id, document_id, report_number, title,
                    deliverable_type, fiscal_year, status, access_tier, public_url,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(deliverable_id) DO UPDATE SET
                    document_id = excluded.document_id,
                    report_number = excluded.report_number,
                    title = excluded.title,
                    deliverable_type = excluded.deliverable_type,
                    fiscal_year = excluded.fiscal_year,
                    status = excluded.status,
                    access_tier = excluded.access_tier,
                    public_url = excluded.public_url,
                    updated_at = excluded.updated_at
                """,
                (
                    did, milestone_id, document_id, report_number, title.strip(),
                    deliverable_type.strip(), int(fiscal_year) if fiscal_year is not None else None,
                    status.strip().upper(), norm_tier, public_url, ts, ts,
                ),
            )
            conn.commit()
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM milestone_deliverables WHERE deliverable_id = ?", (did,)
            ).fetchone()
        return dict(row)

    def list_deliverables(self, milestone_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if milestone_id:
                rows = conn.execute(
                    "SELECT * FROM milestone_deliverables WHERE milestone_id = ? "
                    "ORDER BY COALESCE(fiscal_year, 0) DESC, title ASC",
                    (milestone_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM milestone_deliverables "
                    "ORDER BY milestone_id, COALESCE(fiscal_year, 0) DESC, title ASC"
                ).fetchall()
        return [dict(r) for r in rows]

    # ── Value Metrics (Strictly Citation-Span Bound) ─────────────────────

    def add_value_metric(
        self,
        *,
        milestone_id: str,
        metric_category: str,
        label: str,
        value_display: str,
        citation_span_id: str,
        value_numeric: Optional[float] = None,
        unit: Optional[str] = None,
        baseline_context: str = "",
        access_tier: Optional[str] = None,
        verification_status: str = "DRAFT_AI_PROPOSED",
        verified_by: Optional[str] = None,
        metric_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Add a structured ROI/value metric strictly bound to an existing ``citation_span_id``."""
        if not self.get_milestone(milestone_id):
            raise KeyError(f"Milestone '{milestone_id}' not found")
        cat = str(metric_category or "OTHER").strip().upper()
        if cat not in VALID_METRIC_CATEGORIES:
            raise ValueError(
                f"metric_category '{cat}' must be one of: {', '.join(VALID_METRIC_CATEGORIES)}"
            )
        if not str(citation_span_id or "").strip():
            raise ValueError("Every value_metric must be strictly bound to a citation_span_id")
        ver = str(verification_status or "DRAFT_AI_PROPOSED").strip().upper()
        if ver not in VALID_VERIFICATION_STATES:
            raise ValueError(f"Invalid verification_status '{ver}'")

        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            span = conn.execute(
                "SELECT citation_id, document_id FROM citation_spans WHERE citation_id = ?",
                (citation_span_id.strip(),),
            ).fetchone()
            if not span:
                raise ValueError(
                    f"citation_span_id '{citation_span_id}' does not exist in citation_spans"
                )
            doc_id = span["document_id"]
            if access_tier is None:
                doc_row = conn.execute(
                    "SELECT access_tier, sensitivity, classification FROM documents WHERE document_id = ?",
                    (doc_id,),
                ).fetchone()
                from services.access_tiers import effective_document_tier

                norm_tier = effective_document_tier(None, dict(doc_row) if doc_row else {})
            else:
                norm_tier = normalize_access_tier(access_tier, fail_closed=False)

            mid = (metric_id or f"met_{uuid.uuid4().hex[:12]}").strip()
            ts = utcnow().isoformat()
            ver_at = ts if ver == "ENGINEER_VERIFIED" else None
            conn.execute(
                """
                INSERT INTO milestone_value_metrics (
                    metric_id, milestone_id, metric_category, label, value_numeric,
                    unit, value_display, baseline_context, citation_span_id, document_id,
                    access_tier, verification_status, verified_by, verified_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(metric_id) DO UPDATE SET
                    metric_category = excluded.metric_category,
                    label = excluded.label,
                    value_numeric = excluded.value_numeric,
                    unit = excluded.unit,
                    value_display = excluded.value_display,
                    baseline_context = excluded.baseline_context,
                    citation_span_id = excluded.citation_span_id,
                    document_id = excluded.document_id,
                    access_tier = excluded.access_tier,
                    verification_status = excluded.verification_status,
                    verified_by = excluded.verified_by,
                    verified_at = excluded.verified_at,
                    updated_at = excluded.updated_at
                """,
                (
                    mid, milestone_id, cat, label.strip(), value_numeric,
                    unit, value_display.strip(), str(baseline_context or ""),
                    citation_span_id.strip(), doc_id, norm_tier,
                    ver, verified_by, ver_at, ts, ts,
                ),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM milestone_value_metrics WHERE metric_id = ?", (mid,)
            ).fetchone()
        return dict(row)

    def list_value_metrics(self, milestone_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if milestone_id:
                rows = conn.execute(
                    "SELECT * FROM milestone_value_metrics WHERE milestone_id = ? "
                    "ORDER BY metric_category, label",
                    (milestone_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM milestone_value_metrics ORDER BY milestone_id, metric_category, label"
                ).fetchall()
        return [dict(r) for r in rows]

    # ── Persona Briefs ───────────────────────────────────────────────────

    def upsert_persona_brief(
        self,
        *,
        milestone_id: str,
        persona: str,
        headline: str,
        summary_markdown: str,
        claims: Sequence[Dict[str, Any]],
        access_tier: str = "LAB_INTERNAL",
        verification_status: str = "DRAFT_AI_PROPOSED",
        verified_by: Optional[str] = None,
        model_fingerprint: Optional[str] = None,
        brief_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not self.get_milestone(milestone_id):
            raise KeyError(f"Milestone '{milestone_id}' not found")
        norm_tier = normalize_access_tier(access_tier, fail_closed=False)
        ver = str(verification_status or "DRAFT_AI_PROPOSED").strip().upper()
        if ver not in VALID_VERIFICATION_STATES:
            raise ValueError(f"Invalid verification_status '{ver}'")

        ts = utcnow().isoformat()
        ver_at = ts if ver == "ENGINEER_VERIFIED" else None
        bid = (brief_id or f"brf_{uuid.uuid4().hex[:12]}").strip()

        with sqlite_connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO milestone_persona_briefs (
                    brief_id, milestone_id, persona, headline, summary_markdown,
                    claims_json, access_tier, verification_status, verified_by,
                    verified_at, model_fingerprint, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(milestone_id, persona) DO UPDATE SET
                    headline = excluded.headline,
                    summary_markdown = excluded.summary_markdown,
                    claims_json = excluded.claims_json,
                    access_tier = excluded.access_tier,
                    verification_status = excluded.verification_status,
                    verified_by = excluded.verified_by,
                    verified_at = excluded.verified_at,
                    model_fingerprint = excluded.model_fingerprint,
                    updated_at = excluded.updated_at
                """,
                (
                    bid, milestone_id, persona.strip().upper(), headline.strip(),
                    summary_markdown.strip(), json.dumps(list(claims)),
                    norm_tier, ver, verified_by, ver_at, model_fingerprint, ts, ts,
                ),
            )
            conn.commit()
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM milestone_persona_briefs WHERE milestone_id = ? AND persona = ?",
                (milestone_id, persona.strip().upper()),
            ).fetchone()
        return self._row_to_brief(row)

    @staticmethod
    def _row_to_brief(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        return {
            **d,
            "claims": _loads_list(d.pop("claims_json")),
        }

    def list_persona_briefs(self, milestone_id: Optional[str] = None) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            if milestone_id:
                rows = conn.execute(
                    "SELECT * FROM milestone_persona_briefs WHERE milestone_id = ? ORDER BY persona",
                    (milestone_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM milestone_persona_briefs ORDER BY milestone_id, persona"
                ).fetchall()
        return [self._row_to_brief(r) for r in rows]

    def verify_persona_brief(
        self,
        brief_id: str,
        *,
        reviewer_id: str,
        target_state: str = "ENGINEER_VERIFIED",
    ) -> Dict[str, Any]:
        state = str(target_state or "ENGINEER_VERIFIED").strip().upper()
        if state not in VALID_VERIFICATION_STATES:
            raise ValueError(f"Invalid verification_status '{state}'")
        if not str(reviewer_id or "").strip():
            raise ValueError("reviewer_id is required")
        ts = utcnow().isoformat()
        with sqlite_connect(self.db_path) as conn:
            cur = conn.execute(
                """
                UPDATE milestone_persona_briefs
                SET verification_status = ?, verified_by = ?, verified_at = ?, updated_at = ?
                WHERE brief_id = ?
                """,
                (state, reviewer_id.strip(), ts, ts, brief_id),
            )
            if cur.rowcount == 0:
                raise KeyError(f"Persona brief '{brief_id}' not found")
            conn.commit()
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM milestone_persona_briefs WHERE brief_id = ?", (brief_id,)
            ).fetchone()
        return self._row_to_brief(row)

    # ── Dependency & Evolution Graph Edges ───────────────────────────────

    def upsert_graph_edge(
        self,
        *,
        source_milestone_id: str,
        target_milestone_id: str,
        edge_type: str,
        rationale: str = "",
        citation_span_ids: Optional[Sequence[str]] = None,
        access_tier: str = "LAB_INTERNAL",
        verification_status: str = "DRAFT_AI_PROPOSED",
        verified_by: Optional[str] = None,
        edge_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if source_milestone_id == target_milestone_id:
            raise ValueError("Self-referential milestone graph edges are not allowed")
        etype = str(edge_type or "").strip().upper()
        if etype not in VALID_EDGE_TYPES:
            raise ValueError(f"edge_type '{etype}' must be one of: {', '.join(VALID_EDGE_TYPES)}")
        norm_tier = normalize_access_tier(access_tier, fail_closed=False)
        ver = str(verification_status or "DRAFT_AI_PROPOSED").strip().upper()
        if ver not in VALID_VERIFICATION_STATES:
            raise ValueError(f"Invalid verification_status '{ver}'")

        eid = (edge_id or f"edg_{uuid.uuid4().hex[:12]}").strip()
        ts = utcnow().isoformat()
        ver_at = ts if ver == "ENGINEER_VERIFIED" else None
        span_ids = list(dict.fromkeys(str(s).strip() for s in (citation_span_ids or ()) if str(s).strip()))

        with sqlite_connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO milestone_graph_edges (
                    edge_id, source_milestone_id, target_milestone_id, edge_type,
                    rationale, citation_span_ids_json, access_tier,
                    verification_status, verified_by, verified_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_milestone_id, target_milestone_id, edge_type) DO UPDATE SET
                    rationale = excluded.rationale,
                    citation_span_ids_json = excluded.citation_span_ids_json,
                    access_tier = excluded.access_tier,
                    verification_status = excluded.verification_status,
                    verified_by = excluded.verified_by,
                    verified_at = excluded.verified_at,
                    updated_at = excluded.updated_at
                """,
                (
                    eid, source_milestone_id, target_milestone_id, etype,
                    str(rationale or ""), json.dumps(span_ids), norm_tier,
                    ver, verified_by, ver_at, ts, ts,
                ),
            )
            conn.commit()
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM milestone_graph_edges "
                "WHERE source_milestone_id = ? AND target_milestone_id = ? AND edge_type = ?",
                (source_milestone_id, target_milestone_id, etype),
            ).fetchone()
        return self._row_to_edge(row)

    @staticmethod
    def _row_to_edge(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        return {
            **d,
            "citation_span_ids": _loads_list(d.pop("citation_span_ids_json")),
        }

    def list_graph_edges(self) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM milestone_graph_edges ORDER BY source_milestone_id, target_milestone_id, edge_type"
            ).fetchall()
        return [self._row_to_edge(r) for r in rows]

    # ── Capability Matrix ("Who's Doing What") ───────────────────────────

    def upsert_capability_entry(
        self,
        *,
        plant_problem: str,
        plant_function: Optional[str] = None,
        research_pillar: Optional[str] = None,
        milestone_id: Optional[str] = None,
        pilot_sites: Optional[Sequence[str]] = None,
        maturity_stage: str = "CONCEPT",
        trl_level: Optional[int] = None,
        open_gaps: Optional[Sequence[str]] = None,
        citation_span_ids: Optional[Sequence[str]] = None,
        access_tier: str = "LAB_INTERNAL",
        verification_status: str = "DRAFT_AI_PROPOSED",
        verified_by: Optional[str] = None,
        entry_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        if not str(plant_problem or "").strip():
            raise ValueError("plant_problem is required")
        norm_tier = normalize_access_tier(access_tier, fail_closed=False)
        ver = str(verification_status or "DRAFT_AI_PROPOSED").strip().upper()
        if ver not in VALID_VERIFICATION_STATES:
            raise ValueError(f"Invalid verification_status '{ver}'")

        cid = (entry_id or f"cap_{uuid.uuid4().hex[:12]}").strip()
        ts = utcnow().isoformat()
        ver_at = ts if ver == "ENGINEER_VERIFIED" else None
        sites = list(dict.fromkeys(str(s).strip() for s in (pilot_sites or ()) if str(s).strip()))
        gaps = [str(g).strip() for g in (open_gaps or ()) if str(g).strip()]
        spans = list(dict.fromkeys(str(s).strip() for s in (citation_span_ids or ()) if str(s).strip()))

        with sqlite_connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT INTO capability_matrix_entries (
                    entry_id, plant_problem, plant_function, research_pillar, milestone_id,
                    pilot_sites_json, maturity_stage, trl_level, open_gaps_json,
                    citation_span_ids_json, access_tier, verification_status,
                    verified_by, verified_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET
                    plant_problem = excluded.plant_problem,
                    plant_function = excluded.plant_function,
                    research_pillar = excluded.research_pillar,
                    milestone_id = excluded.milestone_id,
                    pilot_sites_json = excluded.pilot_sites_json,
                    maturity_stage = excluded.maturity_stage,
                    trl_level = excluded.trl_level,
                    open_gaps_json = excluded.open_gaps_json,
                    citation_span_ids_json = excluded.citation_span_ids_json,
                    access_tier = excluded.access_tier,
                    verification_status = excluded.verification_status,
                    verified_by = excluded.verified_by,
                    verified_at = excluded.verified_at,
                    updated_at = excluded.updated_at
                """,
                (
                    cid, plant_problem.strip(), plant_function, research_pillar, milestone_id,
                    json.dumps(sites), maturity_stage.strip().upper(),
                    int(trl_level) if trl_level is not None else None,
                    json.dumps(gaps), json.dumps(spans), norm_tier,
                    ver, verified_by, ver_at, ts, ts,
                ),
            )
            conn.commit()
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM capability_matrix_entries WHERE entry_id = ?", (cid,)
            ).fetchone()
        return self._row_to_capability(row)

    @staticmethod
    def _row_to_capability(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        return {
            **d,
            "pilot_sites": _loads_list(d.pop("pilot_sites_json")),
            "open_gaps": _loads_list(d.pop("open_gaps_json")),
            "citation_span_ids": _loads_list(d.pop("citation_span_ids_json")),
        }

    def list_capability_matrix(self) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM capability_matrix_entries "
                "ORDER BY plant_function, research_pillar, plant_problem, entry_id"
            ).fetchall()
        return [self._row_to_capability(r) for r in rows]
