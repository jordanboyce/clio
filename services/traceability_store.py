"""Core v4.0 traceability store: revisions, citation spans, evidence links, and NQA-1 audit ledger.

Domain-agnostic persistence helpers operating on a collection's ``metadata.db``
SQLite database. Every table here belongs to **Clio Core**:
  - ``document_revisions``: formal revision lineage, effective dates, SHA-256,
    and 4-tier classification lattice (PUBLIC .. SAFEGUARDS).
  - ``citation_spans``: deterministic content-addressed passage/table/formula
    coordinates (``char_start``, ``char_end``, PDF ``bbox_json``, ``section_path``).
  - ``entity_evidence_links``: traceability edges binding any ``entity_registry``
    entry to an exact ``citation_spans`` record with an explicit verification
    lifecycle state machine.
  - ``audit_verifications``: append-only, trigger-protected, SHA-256 hash-chained
    verification ledger.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from services.clock import utcnow
from services.sqlite_utils import sqlite_connect

CLASSIFICATION_RANKS: Dict[str, int] = {
    "PUBLIC": 0,
    "PROPRIETARY": 1,
    "EXPORT_CONTROLLED_810": 2,
    "SAFEGUARDS": 3,
}

# Map Clio's existing lowercase marking IDs cleanly onto the 4-tier lattice.
_LEGACY_CLASSIFICATION_MAP: Dict[str, str] = {
    "public": "PUBLIC",
    "proprietary": "PROPRIETARY",
    "nda": "PROPRIETARY",
    "ouo": "PROPRIETARY",
    "cui": "EXPORT_CONTROLLED_810",
    "export_controlled": "EXPORT_CONTROLLED_810",
    "export_controlled_810": "EXPORT_CONTROLLED_810",
    "safeguards": "SAFEGUARDS",
    "sgi": "SAFEGUARDS",
}

VALID_BLOCK_TYPES = frozenset({
    "paragraph", "heading", "table", "table_row",
    "formula", "callout", "figure_caption", "pra_record",
})

VALID_RELATION_TYPES = frozenset({
    "PARAMETER_BASIS",
    "MISSION_TIME_BASIS",
    "LOGIC_ASSUMPTION",
    "LICENSING_COMMITMENT",
    "CCF_BASIS",
    "HRA_BASIS",
    "CHANGE_IMPACT",
})

VALID_LIFECYCLE_STATES = frozenset({
    "DRAFT_AI_PROPOSED",
    "UNDER_REVIEW",
    "ENGINEER_VERIFIED",
    "REJECTED",
    "SUPERSEDED_BY_DOC_UPDATE",
})

_REV_LABEL_RE = re.compile(
    r"(?:^|[\s_.-])(?:rev(?:ision)?|amdt|amendment|ver(?:sion)?|v)[\s_.-]*([0-9]+(?:\.[0-9]+)?|[A-Z])(?=$|[\s_.-])",
    re.IGNORECASE,
)


def normalize_classification_tier(raw: Optional[str]) -> Tuple[str, int]:
    """Normalize a classification string into ``(tier, rank)``, failing closed on unknown values."""
    if not raw or not str(raw).strip():
        return "PUBLIC", 0
    cleaned = str(raw).strip()
    upper = cleaned.upper()
    if upper in CLASSIFICATION_RANKS:
        return upper, CLASSIFICATION_RANKS[upper]
    mapped = _LEGACY_CLASSIFICATION_MAP.get(cleaned.lower())
    if mapped:
        return mapped, CLASSIFICATION_RANKS[mapped]
    # Fail closed: unknown markings default to EXPORT_CONTROLLED_810 rather than PUBLIC.
    return "EXPORT_CONTROLLED_810", CLASSIFICATION_RANKS["EXPORT_CONTROLLED_810"]


def derive_doc_family_and_revision(filename: str) -> Tuple[str, str, int]:
    """Derive a sensible default ``(doc_family_id, revision_label, revision_ordinal)`` from a filename."""
    stem = re.sub(r"\.[^.]+$", "", str(filename or "document").strip())
    match = _REV_LABEL_RE.search(stem)
    if match:
        rev_token = match.group(1)
        rev_label = f"Rev {rev_token}"
        digits = re.match(r"^\d+", rev_token)
        ordinal = int(digits.group(0)) if digits else 1
        family_raw = (stem[:match.start()] + " " + stem[match.end():]).strip()
    else:
        rev_label = "Rev 1"
        ordinal = 1
        family_raw = stem
    family = re.sub(r"[^a-z0-9]+", "-", family_raw.lower()).strip("-") or "document"
    return family[:96], rev_label, max(1, ordinal)


def make_citation_id(doc_sha256: str, page_number: int, char_start: int, char_end: int) -> str:
    """Deterministic content-addressed citation identifier."""
    raw = f"{doc_sha256}:{int(page_number)}:{int(char_start)}:{int(char_end)}".encode("utf-8")
    return f"cit_{hashlib.sha256(raw).hexdigest()[:16]}"


def excerpt_sha256(text: str) -> str:
    """SHA-256 of normalized whitespace excerpt."""
    norm = " ".join((text or "").split()).encode("utf-8")
    return hashlib.sha256(norm).hexdigest()


def ensure_v4_core_tables(conn: sqlite3.Connection) -> None:
    """Create all Clio Core v4.0 traceability tables, indexes, and append-only triggers."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS document_revisions (
            document_id         TEXT PRIMARY KEY,
            doc_family_id       TEXT NOT NULL,
            doc_type            TEXT NOT NULL DEFAULT 'general',
            revision_label      TEXT NOT NULL,
            revision_ordinal    INTEGER NOT NULL DEFAULT 1,
            effective_date      TEXT DEFAULT NULL,
            supersedes_doc_id   TEXT DEFAULT NULL,
            content_sha256      TEXT NOT NULL,
            is_active           INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
            classification_tier TEXT NOT NULL DEFAULT 'PUBLIC'
                                CHECK (classification_tier IN (
                                    'PUBLIC', 'PROPRIETARY', 'EXPORT_CONTROLLED_810', 'SAFEGUARDS'
                                )),
            classification_rank INTEGER NOT NULL DEFAULT 0 CHECK (classification_rank BETWEEN 0 AND 3),
            ingested_by         TEXT DEFAULT NULL,
            ingested_at         TEXT NOT NULL,
            metadata_json       TEXT NOT NULL DEFAULT '{}'
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_doc_rev_family_active
        ON document_revisions(doc_family_id, is_active, revision_ordinal DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_doc_rev_supersedes
        ON document_revisions(supersedes_doc_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_doc_rev_type_tier
        ON document_revisions(doc_type, classification_rank, is_active)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_doc_rev_sha256
        ON document_revisions(content_sha256)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS citation_spans (
            citation_id         TEXT PRIMARY KEY,
            document_id         TEXT NOT NULL,
            chunk_id            TEXT NOT NULL,
            doc_sha256          TEXT NOT NULL,
            page_number         INTEGER NOT NULL,
            section_path        TEXT DEFAULT NULL,
            block_type          TEXT NOT NULL DEFAULT 'paragraph'
                                CHECK (block_type IN (
                                    'paragraph', 'heading', 'table', 'table_row',
                                    'formula', 'callout', 'figure_caption', 'pra_record'
                                )),
            char_start          INTEGER NOT NULL CHECK (char_start >= 0),
            char_end            INTEGER NOT NULL CHECK (char_end >= char_start),
            bbox_json           TEXT DEFAULT NULL,
            extracted_tags_json TEXT NOT NULL DEFAULT '[]',
            excerpt_text        TEXT NOT NULL,
            excerpt_sha256      TEXT NOT NULL,
            created_at          TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_citation_spans_doc_page
        ON citation_spans(document_id, page_number, char_start)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_citation_spans_chunk
        ON citation_spans(chunk_id)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_citation_spans_section
        ON citation_spans(section_path)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS entity_evidence_links (
            link_id              TEXT PRIMARY KEY,
            entity_id            TEXT NOT NULL,
            citation_id          TEXT NOT NULL,
            source_document_id   TEXT NOT NULL,
            source_doc_sha256    TEXT NOT NULL,
            relation_type        TEXT NOT NULL
                                 CHECK (relation_type IN (
                                     'PARAMETER_BASIS',
                                     'MISSION_TIME_BASIS',
                                     'LOGIC_ASSUMPTION',
                                     'LICENSING_COMMITMENT',
                                     'CCF_BASIS',
                                     'HRA_BASIS',
                                     'CHANGE_IMPACT'
                                 )),
            lifecycle_state      TEXT NOT NULL DEFAULT 'DRAFT_AI_PROPOSED'
                                 CHECK (lifecycle_state IN (
                                     'DRAFT_AI_PROPOSED',
                                     'UNDER_REVIEW',
                                     'ENGINEER_VERIFIED',
                                     'REJECTED',
                                     'SUPERSEDED_BY_DOC_UPDATE'
                                 )),
            confidence_score     REAL DEFAULT NULL,
            rationale            TEXT NOT NULL DEFAULT '',
            created_by           TEXT NOT NULL,
            created_at           TEXT NOT NULL,
            verified_by          TEXT DEFAULT NULL,
            verified_at          TEXT DEFAULT NULL,
            stale_since          TEXT DEFAULT NULL,
            superseded_by_doc_id TEXT DEFAULT NULL,
            UNIQUE (entity_id, citation_id, relation_type)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_eel_entity_state
        ON entity_evidence_links(entity_id, lifecycle_state)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_eel_source_doc
        ON entity_evidence_links(source_document_id, lifecycle_state)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_eel_stale
        ON entity_evidence_links(lifecycle_state, stale_since)
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_verifications (
            verification_id    TEXT PRIMARY KEY,
            sequence_num       INTEGER NOT NULL UNIQUE,
            target_kind        TEXT NOT NULL
                               CHECK (target_kind IN (
                                   'entity_evidence_link', 'qa_answer',
                                   'change_impact_screening', 'verification_bundle'
                               )),
            target_id          TEXT NOT NULL,
            entity_id          TEXT DEFAULT NULL,
            citation_id        TEXT DEFAULT NULL,
            prior_state        TEXT DEFAULT NULL,
            new_state          TEXT NOT NULL,
            reviewer_id        TEXT NOT NULL,
            reviewer_role      TEXT DEFAULT NULL,
            rationale          TEXT NOT NULL DEFAULT '',
            doc_sha256         TEXT DEFAULT NULL,
            prompt_model_meta  TEXT DEFAULT NULL,
            evidence_digest    TEXT NOT NULL,
            prev_record_sha256 TEXT NOT NULL,
            record_sha256      TEXT NOT NULL UNIQUE,
            recorded_at        TEXT NOT NULL
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_ver_target
        ON audit_verifications(target_kind, target_id, sequence_num DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS idx_audit_ver_entity
        ON audit_verifications(entity_id, recorded_at DESC)
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_audit_verifications_no_update
        BEFORE UPDATE ON audit_verifications
        BEGIN
            SELECT RAISE(ABORT, 'audit_verifications is append-only');
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_audit_verifications_no_delete
        BEFORE DELETE ON audit_verifications
        BEGIN
            SELECT RAISE(ABORT, 'audit_verifications is append-only');
        END
    """)


def backfill_document_revisions(conn: sqlite3.Connection) -> int:
    """Populate initial ``document_revisions`` rows for pre-v4.0 documents."""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(documents)").fetchall()}
    if not cols:
        return 0
    has_hash = "content_hash" in cols
    has_sup = "superseded_by" in cols
    has_cls = "classification" in cols
    has_up = "uploaded_by" in cols

    rows = conn.execute(
        f"""
        SELECT document_id, filename, upload_timestamp, source_format,
               {'content_hash' if has_hash else 'NULL'},
               {'superseded_by' if has_sup else 'NULL'},
               {'classification' if has_cls else 'NULL'},
               {'uploaded_by' if has_up else 'NULL'}
        FROM documents
        WHERE document_id NOT IN (SELECT document_id FROM document_revisions)
        """
    ).fetchall()
    inserted = 0
    for doc_id, filename, ts, src_fmt, content_hash, sup_by, cls, up_by in rows:
        family, rev_label, rev_ord = derive_doc_family_and_revision(filename)
        tier, rank = normalize_classification_tier(cls)
        doc_type = "pra_model" if (src_fmt or "").startswith("pra") else "general"
        sha = content_hash or hashlib.sha256(f"{doc_id}:{filename}".encode("utf-8")).hexdigest()
        conn.execute(
            """
            INSERT OR IGNORE INTO document_revisions (
                document_id, doc_family_id, doc_type, revision_label, revision_ordinal,
                effective_date, supersedes_doc_id, content_sha256, is_active,
                classification_tier, classification_rank, ingested_by, ingested_at, metadata_json
            ) VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, '{}')
            """,
            (
                doc_id, family, doc_type, rev_label, rev_ord,
                sha, 0 if sup_by else 1, tier, rank, up_by, ts or utcnow().isoformat(),
            ),
        )
        inserted += 1
    return inserted


def delete_traceability_for_documents(conn: sqlite3.Connection, document_ids: Sequence[str]) -> None:
    """Delete mutable traceability rows (revisions, spans, links) for removed documents.

    ``audit_verifications`` is intentionally NEVER deleted (append-only NQA-1 ledger).
    """
    if not document_ids:
        return
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    batch_size = 900
    for i in range(0, len(document_ids), batch_size):
        batch = list(document_ids[i:i + batch_size])
        marks = ",".join("?" for _ in batch)
        if "entity_evidence_links" in tables:
            conn.execute(f"DELETE FROM entity_evidence_links WHERE source_document_id IN ({marks})", batch)
            conn.execute(
                f"UPDATE entity_evidence_links SET superseded_by_doc_id = NULL "
                f"WHERE superseded_by_doc_id IN ({marks})",
                batch,
            )
        if "citation_spans" in tables:
            conn.execute(f"DELETE FROM citation_spans WHERE document_id IN ({marks})", batch)
        if "document_revisions" in tables:
            conn.execute(
                f"UPDATE document_revisions SET supersedes_doc_id = NULL "
                f"WHERE supersedes_doc_id IN ({marks})",
                batch,
            )
            conn.execute(f"DELETE FROM document_revisions WHERE document_id IN ({marks})", batch)


def compute_verification_record_sha256(
    *,
    sequence_num: int,
    target_id: str,
    new_state: str,
    reviewer_id: str,
    evidence_digest: str,
    prev_record_sha256: str,
    recorded_at: str,
) -> str:
    """Deterministic SHA-256 chain hash for an ``audit_verifications`` record."""
    canonical = (
        f"{sequence_num}|{target_id}|{new_state}|{reviewer_id}|"
        f"{evidence_digest}|{prev_record_sha256}|{recorded_at}"
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class TraceabilityStore:
    """High-level Core API over v4.0 traceability tables in a collection's ``metadata.db``."""

    def __init__(self, db_path):
        self.db_path = db_path

    # ── Document Revisions ───────────────────────────────────────────────

    def upsert_document_revision(
        self,
        *,
        document_id: str,
        filename: str,
        content_sha256: str,
        doc_family_id: Optional[str] = None,
        doc_type: Optional[str] = None,
        revision_label: Optional[str] = None,
        revision_ordinal: Optional[int] = None,
        effective_date: Optional[str] = None,
        supersedes_doc_id: Optional[str] = None,
        is_active: bool = True,
        classification: Optional[str] = None,
        ingested_by: Optional[str] = None,
        ingested_at: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        default_family, default_rev, default_ord = derive_doc_family_and_revision(filename)
        family = (doc_family_id or default_family).strip()
        rev_label = (revision_label or default_rev).strip()
        rev_ord = int(revision_ordinal) if revision_ordinal is not None else default_ord
        tier, rank = normalize_classification_tier(classification)
        ts = ingested_at or utcnow().isoformat()
        meta_json = json.dumps(metadata or {}, sort_keys=True)
        sha = content_sha256 or hashlib.sha256(f"{document_id}:{filename}".encode("utf-8")).hexdigest()
        dtype = (doc_type or "general").strip().lower() or "general"

        with sqlite_connect(self.db_path) as conn:
            ensure_v4_core_tables(conn)
            conn.execute(
                """
                INSERT INTO document_revisions (
                    document_id, doc_family_id, doc_type, revision_label, revision_ordinal,
                    effective_date, supersedes_doc_id, content_sha256, is_active,
                    classification_tier, classification_rank, ingested_by, ingested_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(document_id) DO UPDATE SET
                    doc_family_id = excluded.doc_family_id,
                    doc_type = excluded.doc_type,
                    revision_label = excluded.revision_label,
                    revision_ordinal = excluded.revision_ordinal,
                    effective_date = COALESCE(excluded.effective_date, document_revisions.effective_date),
                    supersedes_doc_id = COALESCE(excluded.supersedes_doc_id, document_revisions.supersedes_doc_id),
                    content_sha256 = excluded.content_sha256,
                    is_active = excluded.is_active,
                    classification_tier = excluded.classification_tier,
                    classification_rank = excluded.classification_rank,
                    ingested_by = COALESCE(excluded.ingested_by, document_revisions.ingested_by),
                    metadata_json = excluded.metadata_json
                """,
                (
                    document_id, family, dtype, rev_label, rev_ord,
                    effective_date, supersedes_doc_id, sha, 1 if is_active else 0,
                    tier, rank, ingested_by, ts, meta_json,
                ),
            )
            conn.commit()
        return self.get_document_revision(document_id) or {}

    def get_document_revision(self, document_id: str) -> Optional[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM document_revisions WHERE document_id = ?",
                (document_id,),
            ).fetchone()
            if not row:
                return None
            out = dict(row)
            out["is_active"] = bool(out["is_active"])
            out["metadata"] = json.loads(out.pop("metadata_json", "{}") or "{}")
            return out

    def mark_revision_superseded(self, old_doc_id: str, new_doc_id: str) -> None:
        with sqlite_connect(self.db_path) as conn:
            ensure_v4_core_tables(conn)
            conn.execute(
                "UPDATE document_revisions SET is_active = 0 WHERE document_id = ?",
                (old_doc_id,),
            )
            conn.execute(
                "UPDATE document_revisions SET supersedes_doc_id = ?, is_active = 1 WHERE document_id = ?",
                (old_doc_id, new_doc_id),
            )
            conn.commit()

    def clear_revision_superseded(self, document_id: str) -> None:
        with sqlite_connect(self.db_path) as conn:
            ensure_v4_core_tables(conn)
            conn.execute(
                "UPDATE document_revisions SET is_active = 1 WHERE document_id = ?",
                (document_id,),
            )
            conn.execute(
                "UPDATE document_revisions SET supersedes_doc_id = NULL WHERE supersedes_doc_id = ?",
                (document_id,),
            )
            conn.commit()

    def list_family_revisions(self, doc_family_id: str) -> List[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT dr.*, d.filename
                FROM document_revisions dr
                LEFT JOIN documents d ON d.document_id = dr.document_id
                WHERE dr.doc_family_id = ?
                ORDER BY dr.revision_ordinal DESC, dr.ingested_at DESC
                """,
                (doc_family_id,),
            ).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["is_active"] = bool(d["is_active"])
                d["metadata"] = json.loads(d.pop("metadata_json", "{}") or "{}")
                result.append(d)
            return result

    # ── Citation Spans ───────────────────────────────────────────────────

    def upsert_citation_spans(self, spans: Sequence[Dict[str, Any]]) -> List[str]:
        if not spans:
            return []
        now = utcnow().isoformat()
        ids: List[str] = []
        rows = []
        for sp in spans:
            doc_sha = str(sp.get("doc_sha256") or "")
            page_num = int(sp.get("page_number") or 1)
            char_start = max(0, int(sp.get("char_start") or 0))
            excerpt = str(sp.get("excerpt_text") or "")
            char_end = max(char_start, int(sp.get("char_end") or (char_start + len(excerpt))))
            cid = sp.get("citation_id") or make_citation_id(doc_sha, page_num, char_start, char_end)
            block_type = str(sp.get("block_type") or "paragraph")
            if block_type not in VALID_BLOCK_TYPES:
                block_type = "paragraph"
            bbox = sp.get("bbox")
            bbox_json = json.dumps(bbox) if bbox is not None else sp.get("bbox_json")
            tags = sp.get("extracted_tags")
            tags_json = json.dumps(list(tags)) if tags is not None else (sp.get("extracted_tags_json") or "[]")
            ex_sha = sp.get("excerpt_sha256") or excerpt_sha256(excerpt)
            rows.append((
                cid,
                str(sp["document_id"]),
                str(sp["chunk_id"]),
                doc_sha,
                page_num,
                sp.get("section_path"),
                block_type,
                char_start,
                char_end,
                bbox_json,
                tags_json,
                excerpt,
                ex_sha,
                sp.get("created_at") or now,
            ))
            ids.append(cid)

        with sqlite_connect(self.db_path) as conn:
            ensure_v4_core_tables(conn)
            conn.executemany(
                """
                INSERT OR REPLACE INTO citation_spans (
                    citation_id, document_id, chunk_id, doc_sha256, page_number,
                    section_path, block_type, char_start, char_end, bbox_json,
                    extracted_tags_json, excerpt_text, excerpt_sha256, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            conn.commit()
        return ids

    @staticmethod
    def _hydrate_span(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        bbox_raw = d.pop("bbox_json", None)
        tags_raw = d.pop("extracted_tags_json", "[]")
        d["bbox"] = json.loads(bbox_raw) if bbox_raw else None
        d["extracted_tags"] = json.loads(tags_raw) if tags_raw else []
        if "is_active" in d and d["is_active"] is not None:
            d["is_active_revision"] = bool(d.pop("is_active"))
        return d

    def get_citation_span(self, citation_id: str) -> Optional[Dict[str, Any]]:
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                """
                SELECT cs.*,
                       d.filename, d.source_format, d.superseded_by,
                       dr.doc_family_id, dr.doc_type, dr.revision_label,
                       dr.effective_date, dr.is_active, dr.classification_tier, dr.classification_rank
                FROM citation_spans cs
                LEFT JOIN documents d ON d.document_id = cs.document_id
                LEFT JOIN document_revisions dr ON dr.document_id = cs.document_id
                WHERE cs.citation_id = ?
                """,
                (citation_id,),
            ).fetchone()
            return self._hydrate_span(row) if row else None

    def get_spans_by_chunk_ids(self, chunk_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
        if not chunk_ids:
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            for i in range(0, len(chunk_ids), 900):
                batch = list(chunk_ids[i:i + 900])
                marks = ",".join("?" for _ in batch)
                rows = conn.execute(
                    f"""
                    SELECT cs.*,
                           d.filename, d.source_format, d.superseded_by,
                           dr.doc_family_id, dr.doc_type, dr.revision_label,
                           dr.effective_date, dr.is_active, dr.classification_tier, dr.classification_rank
                    FROM citation_spans cs
                    LEFT JOIN documents d ON d.document_id = cs.document_id
                    LEFT JOIN document_revisions dr ON dr.document_id = cs.document_id
                    WHERE cs.chunk_id IN ({marks})
                    """,
                    batch,
                ).fetchall()
                for row in rows:
                    span = self._hydrate_span(row)
                    out[span["chunk_id"]] = span
        return out

    def list_spans_for_document(self, document_id: str) -> List[Dict[str, Any]]:
        """Return all citation spans for a single document ordered by page and char offset."""
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                """
                SELECT cs.*,
                       d.filename, d.source_format, d.superseded_by,
                       dr.doc_family_id, dr.doc_type, dr.revision_label,
                       dr.effective_date, dr.is_active, dr.classification_tier, dr.classification_rank
                FROM citation_spans cs
                LEFT JOIN documents d ON d.document_id = cs.document_id
                LEFT JOIN document_revisions dr ON dr.document_id = cs.document_id
                WHERE cs.document_id = ?
                ORDER BY cs.page_number ASC, cs.char_start ASC, cs.citation_id ASC
                """,
                (document_id,),
            ).fetchall()
            return [self._hydrate_span(row) for row in rows]

    def filter_chunk_ids(
        self,
        *,
        active_revision_only: bool = True,
        classification_ceiling: str = "SAFEGUARDS",
        doc_types: Optional[Sequence[str]] = None,
    ) -> set[str]:
        """Return chunk_ids satisfying revision, classification ceiling, and doc_type filters."""
        _, max_rank = normalize_classification_tier(classification_ceiling)
        clauses = ["COALESCE(dr.classification_rank, 0) <= ?"]
        params: List[Any] = [max_rank]
        if active_revision_only:
            clauses.append("COALESCE(dr.is_active, 1) = 1")
            clauses.append("d.superseded_by IS NULL")
        if doc_types:
            norm_types = [str(t).strip().lower() for t in doc_types if str(t).strip()]
            if norm_types:
                marks = ",".join("?" for _ in norm_types)
                clauses.append(f"COALESCE(dr.doc_type, 'general') IN ({marks})")
                params.extend(norm_types)
        where_sql = " AND ".join(clauses)
        with sqlite_connect(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT c.chunk_id
                FROM chunks c
                JOIN documents d ON d.document_id = c.document_id
                LEFT JOIN document_revisions dr ON dr.document_id = c.document_id
                WHERE {where_sql}
                """,
                params,
            ).fetchall()
            return {r[0] for r in rows}

    # ── Entity-Evidence Links & NQA-1 Hash-Chained Verifications ─────────

    def append_verification_record(
        self,
        conn: sqlite3.Connection,
        *,
        target_kind: str,
        target_id: str,
        new_state: str,
        reviewer_id: str,
        evidence_snapshot: Dict[str, Any],
        entity_id: Optional[str] = None,
        citation_id: Optional[str] = None,
        prior_state: Optional[str] = None,
        reviewer_role: Optional[str] = None,
        rationale: str = "",
        doc_sha256: Optional[str] = None,
        prompt_model_meta: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Append one immutable, hash-chained record into ``audit_verifications``."""
        ensure_v4_core_tables(conn)
        prev = conn.execute(
            "SELECT sequence_num, record_sha256 FROM audit_verifications ORDER BY sequence_num DESC LIMIT 1"
        ).fetchone()
        seq = (int(prev[0]) + 1) if prev else 1
        prev_hash = str(prev[1]) if prev else "GENESIS"
        recorded_at = utcnow().isoformat()
        ver_id = f"ver_{uuid.uuid4().hex[:16]}"
        canonical_snapshot = json.dumps(evidence_snapshot, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ev_digest = hashlib.sha256(canonical_snapshot).hexdigest()
        rec_hash = compute_verification_record_sha256(
            sequence_num=seq,
            target_id=target_id,
            new_state=new_state,
            reviewer_id=reviewer_id,
            evidence_digest=ev_digest,
            prev_record_sha256=prev_hash,
            recorded_at=recorded_at,
        )
        conn.execute(
            """
            INSERT INTO audit_verifications (
                verification_id, sequence_num, target_kind, target_id,
                entity_id, citation_id, prior_state, new_state,
                reviewer_id, reviewer_role, rationale, doc_sha256,
                prompt_model_meta, evidence_digest, prev_record_sha256,
                record_sha256, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ver_id, seq, target_kind, target_id,
                entity_id, citation_id, prior_state, new_state,
                reviewer_id, reviewer_role, rationale, doc_sha256,
                json.dumps(prompt_model_meta, sort_keys=True) if prompt_model_meta else None,
                ev_digest, prev_hash, rec_hash, recorded_at,
            ),
        )
        return {
            "verification_id": ver_id,
            "sequence_num": seq,
            "target_kind": target_kind,
            "target_id": target_id,
            "entity_id": entity_id,
            "citation_id": citation_id,
            "prior_state": prior_state,
            "new_state": new_state,
            "reviewer_id": reviewer_id,
            "reviewer_role": reviewer_role,
            "rationale": rationale,
            "doc_sha256": doc_sha256,
            "evidence_digest": ev_digest,
            "prev_record_sha256": prev_hash,
            "record_sha256": rec_hash,
            "recorded_at": recorded_at,
        }

    def upsert_evidence_link(
        self,
        *,
        entity_id: str,
        citation_id: str,
        relation_type: str = "PARAMETER_BASIS",
        lifecycle_state: str = "DRAFT_AI_PROPOSED",
        actor: str = "system",
        rationale: str = "",
        confidence_score: Optional[float] = None,
        reviewer_role: Optional[str] = None,
        allow_stale_verification: bool = False,
    ) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
        """Create or update an ``entity_evidence_links`` edge and append an audit record on transitions."""
        if relation_type not in VALID_RELATION_TYPES:
            raise ValueError(f"Unsupported relation_type {relation_type!r}")
        if lifecycle_state not in VALID_LIFECYCLE_STATES:
            raise ValueError(f"Unsupported lifecycle_state {lifecycle_state!r}")

        span = self.get_citation_span(citation_id)
        if not span:
            raise KeyError(f"Citation span {citation_id!r} not found")

        is_active = span.get("is_active_revision", True) and not span.get("superseded_by")
        if lifecycle_state == "ENGINEER_VERIFIED" and not is_active and not allow_stale_verification:
            raise ValueError(
                f"Cannot verify entity {entity_id!r} against superseded document revision "
                f"{span.get('document_id')!r}; cite the active revision instead."
            )

        now = utcnow().isoformat()
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            ensure_v4_core_tables(conn)
            existing = conn.execute(
                """
                SELECT * FROM entity_evidence_links
                WHERE entity_id = ? AND citation_id = ? AND relation_type = ?
                """,
                (entity_id, citation_id, relation_type),
            ).fetchone()

            prior_state = existing["lifecycle_state"] if existing else None
            link_id = existing["link_id"] if existing else f"lnk_{uuid.uuid4().hex[:16]}"
            verified_by = actor if lifecycle_state == "ENGINEER_VERIFIED" else (
                existing["verified_by"] if existing else None
            )
            verified_at = now if lifecycle_state == "ENGINEER_VERIFIED" else (
                existing["verified_at"] if existing else None
            )
            stale_since = None if lifecycle_state in ("ENGINEER_VERIFIED", "UNDER_REVIEW") else (
                existing["stale_since"] if existing else None
            )
            sup_doc = None if lifecycle_state in ("ENGINEER_VERIFIED", "UNDER_REVIEW") else (
                existing["superseded_by_doc_id"] if existing else None
            )

            if existing:
                conn.execute(
                    """
                    UPDATE entity_evidence_links
                    SET lifecycle_state = ?,
                        confidence_score = COALESCE(?, confidence_score),
                        rationale = CASE WHEN ? != '' THEN ? ELSE rationale END,
                        verified_by = ?,
                        verified_at = ?,
                        stale_since = ?,
                        superseded_by_doc_id = ?
                    WHERE link_id = ?
                    """,
                    (
                        lifecycle_state,
                        confidence_score,
                        rationale,
                        rationale,
                        verified_by,
                        verified_at,
                        stale_since,
                        sup_doc,
                        link_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO entity_evidence_links (
                        link_id, entity_id, citation_id, source_document_id, source_doc_sha256,
                        relation_type, lifecycle_state, confidence_score, rationale,
                        created_by, created_at, verified_by, verified_at,
                        stale_since, superseded_by_doc_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        link_id, entity_id, citation_id, span["document_id"], span["doc_sha256"],
                        relation_type, lifecycle_state, confidence_score, rationale,
                        actor, now, verified_by, verified_at, stale_since, sup_doc,
                    ),
                )

            ver_rec = None
            if lifecycle_state != prior_state or lifecycle_state == "ENGINEER_VERIFIED":
                ver_rec = self.append_verification_record(
                    conn,
                    target_kind="entity_evidence_link",
                    target_id=link_id,
                    entity_id=entity_id,
                    citation_id=citation_id,
                    prior_state=prior_state,
                    new_state=lifecycle_state,
                    reviewer_id=actor,
                    reviewer_role=reviewer_role,
                    rationale=rationale,
                    doc_sha256=span["doc_sha256"],
                    evidence_snapshot={
                        "link_id": link_id,
                        "entity_id": entity_id,
                        "citation_id": citation_id,
                        "document_id": span["document_id"],
                        "doc_sha256": span["doc_sha256"],
                        "excerpt_sha256": span["excerpt_sha256"],
                        "relation_type": relation_type,
                        "lifecycle_state": lifecycle_state,
                    },
                )
            conn.commit()
            link_row = conn.execute(
                "SELECT * FROM entity_evidence_links WHERE link_id = ?",
                (link_id,),
            ).fetchone()
            return dict(link_row), ver_rec

    def list_links_for_entity(
        self,
        entity_id: str,
        *,
        include_candidates: bool = True,
        classification_ceiling: str = "SAFEGUARDS",
    ) -> List[Dict[str, Any]]:
        _, max_rank = normalize_classification_tier(classification_ceiling)
        states_clause = "" if include_candidates else "AND l.lifecycle_state != 'DRAFT_AI_PROPOSED'"
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"""
                SELECT l.*,
                       cs.document_id AS span_document_id, cs.chunk_id, cs.doc_sha256,
                       cs.page_number, cs.section_path, cs.block_type,
                       cs.char_start, cs.char_end, cs.bbox_json,
                       cs.extracted_tags_json, cs.excerpt_text, cs.excerpt_sha256,
                       d.filename, d.source_format, d.superseded_by,
                       dr.doc_family_id, dr.doc_type, dr.revision_label,
                       dr.effective_date, dr.is_active, dr.classification_tier, dr.classification_rank,
                       sup_d.filename AS superseding_filename,
                       sup_dr.revision_label AS superseding_revision
                FROM entity_evidence_links l
                JOIN citation_spans cs ON cs.citation_id = l.citation_id
                LEFT JOIN documents d ON d.document_id = cs.document_id
                LEFT JOIN document_revisions dr ON dr.document_id = cs.document_id
                LEFT JOIN documents sup_d ON sup_d.document_id = l.superseded_by_doc_id
                LEFT JOIN document_revisions sup_dr ON sup_dr.document_id = l.superseded_by_doc_id
                WHERE l.entity_id = ?
                  AND COALESCE(dr.classification_rank, 0) <= ?
                  {states_clause}
                ORDER BY
                    CASE l.lifecycle_state
                        WHEN 'SUPERSEDED_BY_DOC_UPDATE' THEN 0
                        WHEN 'ENGINEER_VERIFIED' THEN 1
                        WHEN 'UNDER_REVIEW' THEN 2
                        WHEN 'DRAFT_AI_PROPOSED' THEN 3
                        ELSE 4
                    END,
                    COALESCE(l.confidence_score, 0.0) DESC,
                    l.created_at DESC
                """,
                (entity_id, max_rank),
            ).fetchall()

            out: List[Dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                citation = {
                    "citation_id": d["citation_id"],
                    "document_id": d["span_document_id"],
                    "chunk_id": d["chunk_id"],
                    "filename": d["filename"],
                    "source_format": d["source_format"],
                    "doc_family_id": d["doc_family_id"],
                    "doc_type": d["doc_type"],
                    "revision_label": d["revision_label"],
                    "effective_date": d["effective_date"],
                    "is_active_revision": bool(d["is_active"]) if d["is_active"] is not None else True,
                    "doc_sha256": d["doc_sha256"],
                    "classification_tier": d["classification_tier"] or "PUBLIC",
                    "page_number": d["page_number"],
                    "section_path": d["section_path"],
                    "block_type": d["block_type"],
                    "char_start": d["char_start"],
                    "char_end": d["char_end"],
                    "bbox": json.loads(d["bbox_json"]) if d["bbox_json"] else None,
                    "extracted_tags": json.loads(d["extracted_tags_json"]) if d["extracted_tags_json"] else [],
                    "excerpt": d["excerpt_text"],
                    "excerpt_sha256": d["excerpt_sha256"],
                }
                stale_warning = None
                if d["lifecycle_state"] == "SUPERSEDED_BY_DOC_UPDATE" or d["stale_since"]:
                    stale_warning = {
                        "stale_since": d["stale_since"],
                        "cited_document_id": d["source_document_id"],
                        "cited_revision": d["revision_label"],
                        "superseding_doc_id": d["superseded_by_doc_id"] or d["superseded_by"],
                        "superseding_filename": d["superseding_filename"],
                        "superseding_revision": d["superseding_revision"],
                    }
                out.append({
                    "link_id": d["link_id"],
                    "entity_id": d["entity_id"],
                    "relation_type": d["relation_type"],
                    "lifecycle_state": d["lifecycle_state"],
                    "confidence_score": d["confidence_score"],
                    "rationale": d["rationale"],
                    "created_by": d["created_by"],
                    "created_at": d["created_at"],
                    "verified_by": d["verified_by"],
                    "verified_at": d["verified_at"],
                    "stale_warning": stale_warning,
                    "citation": citation,
                })
            return out

    def propagate_document_supersession(
        self,
        old_doc_id: str,
        new_doc_id: str,
        *,
        actor: str = "system:drift_detector",
    ) -> List[Dict[str, Any]]:
        """Flag all verified/under-review links citing ``old_doc_id`` as ``SUPERSEDED_BY_DOC_UPDATE``."""
        now = utcnow().isoformat()
        flagged: List[Dict[str, Any]] = []
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            ensure_v4_core_tables(conn)
            rows = conn.execute(
                """
                SELECT * FROM entity_evidence_links
                WHERE source_document_id = ?
                  AND lifecycle_state IN ('ENGINEER_VERIFIED', 'UNDER_REVIEW', 'DRAFT_AI_PROPOSED')
                """,
                (old_doc_id,),
            ).fetchall()
            for row in rows:
                prior = row["lifecycle_state"]
                link_id = row["link_id"]
                conn.execute(
                    """
                    UPDATE entity_evidence_links
                    SET lifecycle_state = 'SUPERSEDED_BY_DOC_UPDATE',
                        stale_since = ?,
                        superseded_by_doc_id = ?
                    WHERE link_id = ?
                    """,
                    (now, new_doc_id, link_id),
                )
                ver = self.append_verification_record(
                    conn,
                    target_kind="entity_evidence_link",
                    target_id=link_id,
                    entity_id=row["entity_id"],
                    citation_id=row["citation_id"],
                    prior_state=prior,
                    new_state="SUPERSEDED_BY_DOC_UPDATE",
                    reviewer_id=actor or "system:drift_detector",
                    reviewer_role="SYSTEM",
                    rationale=f"Source document {old_doc_id} was superseded by {new_doc_id}",
                    doc_sha256=row["source_doc_sha256"],
                    evidence_snapshot={
                        "link_id": link_id,
                        "entity_id": row["entity_id"],
                        "citation_id": row["citation_id"],
                        "old_doc_id": old_doc_id,
                        "new_doc_id": new_doc_id,
                        "prior_state": prior,
                    },
                )
                flagged.append({
                    "link_id": link_id,
                    "entity_id": row["entity_id"],
                    "citation_id": row["citation_id"],
                    "prior_state": prior,
                    "verification_id": ver["verification_id"],
                })
            conn.commit()
        return flagged

    def list_verifications(
        self,
        *,
        entity_id: Optional[str] = None,
        target_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if entity_id:
            clauses.append("entity_id = ?")
            params.append(entity_id)
        if target_id:
            clauses.append("target_id = ?")
            params.append(target_id)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(int(limit), 1000)))
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                f"SELECT * FROM audit_verifications {where} ORDER BY sequence_num DESC LIMIT ?",
                params,
            ).fetchall()
            return [dict(r) for r in rows]

    def verify_audit_chain(self) -> Dict[str, Any]:
        """Recompute and verify every SHA-256 link in ``audit_verifications``."""
        with sqlite_connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM audit_verifications ORDER BY sequence_num ASC"
            ).fetchall()
        expected_prev = "GENESIS"
        expected_seq = 1
        for row in rows:
            if row["sequence_num"] != expected_seq:
                return {
                    "valid": False,
                    "count": len(rows),
                    "reason": f"Sequence gap at {row['sequence_num']} (expected {expected_seq})",
                }
            if row["prev_record_sha256"] != expected_prev:
                return {
                    "valid": False,
                    "count": len(rows),
                    "reason": f"Broken prev_record_sha256 at sequence {expected_seq}",
                }
            recomputed = compute_verification_record_sha256(
                sequence_num=row["sequence_num"],
                target_id=row["target_id"],
                new_state=row["new_state"],
                reviewer_id=row["reviewer_id"],
                evidence_digest=row["evidence_digest"],
                prev_record_sha256=row["prev_record_sha256"],
                recorded_at=row["recorded_at"],
            )
            if recomputed != row["record_sha256"]:
                return {
                    "valid": False,
                    "count": len(rows),
                    "reason": f"Hash mismatch at sequence {expected_seq}",
                }
            expected_prev = row["record_sha256"]
            expected_seq += 1
        return {
            "valid": True,
            "count": len(rows),
            "head_sha256": expected_prev if rows else None,
        }
