"""Compiled, ceiling-gated, zero-reindex ``.clio-pack`` v2 exporter & validator.

Transforms a Clio collection (potentially containing mixed ``PUBLIC_RELEASED``,
``LAB_INTERNAL``, ``UTILITY_PARTNER_PROPRIETARY``, ``OUO_CUI``, and
``EXPORT_CONTROLLED`` sources) into a self-contained, portable, read-only
Knowledge Bundle (``*.clio-pack``):

    manifest.json                         Semantic version, ceiling, model fingerprint, diff
    security_attestation.json             Signed Leakage Pre-Flight Check & SHA-256 file inventory
    bundle.db                             Pre-indexed read-only SQLite (FTS5 + float32 vectors +
                                          citation_spans + revisions + ResearchPortfolio tables)
    assets/sha256/<ab>/<sha256>.<ext>     Content-addressed permitted source files
    previews/sha256/<doc_sha>/page_N.png  Pre-rendered PDF page previews (permitted docs only)
    figures/sha256/<ab>/<sha256>.<ext>    Content-addressed extracted figures (permitted docs only)

Security invariants (fail closed):
1. ``ceiling`` is REQUIRED; there is no default ceiling.
2. Any document, chunk, vector, FTS5 row, citation span, milestone, deliverable,
   metric, persona brief, graph edge, or capability matrix row above ``ceiling``
   is physically omitted from ``bundle.db`` and the archive.
3. ``run_leakage_preflight`` inspects the final staged ``bundle.db`` (including
   FTS5 shadow tables), ``manifest.json``, and asset list BEFORE writing the
   final archive. Any violation aborts the export with ``LeakageCheckFailedError``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import shutil
import sqlite3
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

import numpy as np

from services import governance
from services.access_tiers import (
    ACCESS_TIERS,
    effective_chunk_tier,
    effective_document_tier,
    ensure_access_tier_columns,
    is_permitted,
    normalize_access_tier,
    partition_documents_by_ceiling,
    validate_ceiling,
)
from services.bm25_service import BM25Index, TOKENIZER_VERSION
from services.collection_bundle import _clio_version, describe_model
from services.epistemic import verify_claim_citations
from services.static_export import spill_check

logger = logging.getLogger(__name__)

PACK_FORMAT = "clio-pack/2"
PACK_SCHEMA_VERSION = "2.0"
ATTESTATION_SCHEMA = "clio.pack-attestation.v2"

_MANIFEST_FILE = "manifest.json"
_ATTESTATION_FILE = "security_attestation.json"
_BUNDLE_DB_FILE = "bundle.db"


class PackExportError(ValueError):
    """Raised when a ``.clio-pack`` export cannot be produced."""

    def __init__(self, message: str, code: str = "invalid"):
        super().__init__(message)
        self.code = code


class LeakageCheckFailedError(PackExportError):
    """Raised when the automated Leakage Pre-Flight Check detects restricted data."""

    def __init__(self, message: str, findings: List[Dict[str, Any]]):
        super().__init__(message, code="leakage_preflight_failed")
        self.findings = findings


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fp:
        for block in iter(lambda: fp.read(65536), b""):
            h.update(block)
    return h.hexdigest()


def _canonical_json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _pretty_json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode("utf-8")


def _safe_ext(path: Path, fallback: str = ".bin") -> str:
    ext = (path.suffix or fallback).lower()
    if not re.match(r"^\.[a-z0-9]{1,8}$", ext):
        return fallback
    return ext


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
    )


def _create_bundle_schema(conn: sqlite3.Connection) -> None:
    """Create the complete read-only-optimized ``bundle.db`` schema for ``.clio-pack`` v2."""
    conn.execute("PRAGMA journal_mode = DELETE")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA foreign_keys = OFF")

    conn.execute("""
        CREATE TABLE pack_meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE documents (
            document_id        TEXT PRIMARY KEY,
            filename           TEXT NOT NULL,
            title              TEXT DEFAULT NULL,
            source_format      TEXT DEFAULT NULL,
            num_pages          INTEGER NOT NULL DEFAULT 0,
            num_chunks         INTEGER NOT NULL DEFAULT 0,
            content_sha256     TEXT NOT NULL,
            access_tier        TEXT NOT NULL,
            doc_family_id      TEXT DEFAULT NULL,
            doc_type           TEXT NOT NULL DEFAULT 'general',
            revision_label     TEXT DEFAULT NULL,
            revision_ordinal   INTEGER NOT NULL DEFAULT 1,
            supersedes_doc_id  TEXT DEFAULT NULL,
            superseded_by      TEXT DEFAULT NULL,
            is_active          INTEGER NOT NULL DEFAULT 1,
            public_url         TEXT DEFAULT NULL,
            asset_sha256       TEXT DEFAULT NULL,
            asset_relpath      TEXT DEFAULT NULL,
            preview_pages_json TEXT NOT NULL DEFAULT '[]',
            upload_timestamp   TEXT DEFAULT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_docs_tier ON documents(access_tier)")
    conn.execute("CREATE INDEX idx_pack_docs_family ON documents(doc_family_id, is_active)")
    conn.execute("CREATE INDEX idx_pack_docs_sha ON documents(content_sha256)")

    conn.execute("""
        CREATE TABLE document_revisions (
            document_id       TEXT PRIMARY KEY,
            doc_family_id     TEXT NOT NULL,
            doc_type          TEXT NOT NULL DEFAULT 'general',
            revision_label    TEXT NOT NULL,
            revision_ordinal  INTEGER NOT NULL DEFAULT 1,
            effective_date    TEXT DEFAULT NULL,
            supersedes_doc_id TEXT DEFAULT NULL,
            content_sha256    TEXT NOT NULL,
            is_active         INTEGER NOT NULL DEFAULT 1,
            access_tier       TEXT NOT NULL,
            metadata_json     TEXT NOT NULL DEFAULT '{}'
        )
    """)
    conn.execute("CREATE INDEX idx_pack_rev_supersedes ON document_revisions(supersedes_doc_id)")

    conn.execute("""
        CREATE TABLE chunks (
            id                  INTEGER PRIMARY KEY,
            chunk_id            TEXT UNIQUE NOT NULL,
            document_id         TEXT NOT NULL,
            filename            TEXT NOT NULL,
            page_number         INTEGER NOT NULL,
            chunk_index         INTEGER NOT NULL,
            text                TEXT NOT NULL,
            access_tier         TEXT NOT NULL,
            source_format       TEXT DEFAULT NULL,
            citation_span_id    TEXT DEFAULT NULL,
            section_path        TEXT DEFAULT NULL,
            block_type          TEXT NOT NULL DEFAULT 'paragraph',
            char_start          INTEGER DEFAULT NULL,
            char_end            INTEGER DEFAULT NULL,
            bbox_json           TEXT DEFAULT NULL,
            extracted_tags_json TEXT NOT NULL DEFAULT '[]'
        )
    """)
    conn.execute("CREATE INDEX idx_pack_chunks_doc ON chunks(document_id, page_number, chunk_index)")
    conn.execute("CREATE INDEX idx_pack_chunks_span ON chunks(citation_span_id)")

    # Multi-column FTS5 matching Clio's v4 lexical weighting (text=1.0, section=2.0, identifiers=3.0).
    conn.execute("""
        CREATE VIRTUAL TABLE chunks_fts
        USING fts5(text, section_tokens, identifier_tokens, tokenize='unicode61')
    """)

    # Portable binary float32 vector blobs (L2-normalized, little-endian IEEE 754).
    conn.execute("""
        CREATE TABLE chunk_vectors (
            chunk_id    TEXT PRIMARY KEY,
            chunk_rowid INTEGER UNIQUE NOT NULL,
            dim         INTEGER NOT NULL,
            dtype       TEXT NOT NULL DEFAULT 'float32',
            norm        REAL NOT NULL DEFAULT 1.0,
            vector      BLOB NOT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_vec_rowid ON chunk_vectors(chunk_rowid)")

    conn.execute("""
        CREATE TABLE citation_spans (
            citation_id         TEXT PRIMARY KEY,
            document_id         TEXT NOT NULL,
            chunk_id            TEXT NOT NULL,
            doc_sha256          TEXT NOT NULL,
            page_number         INTEGER NOT NULL,
            section_path        TEXT DEFAULT NULL,
            block_type          TEXT NOT NULL DEFAULT 'paragraph',
            char_start          INTEGER NOT NULL,
            char_end            INTEGER NOT NULL,
            bbox_json           TEXT DEFAULT NULL,
            extracted_tags_json TEXT NOT NULL DEFAULT '[]',
            excerpt_text        TEXT NOT NULL,
            excerpt_sha256      TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_spans_doc_page ON citation_spans(document_id, page_number, char_start)")
    conn.execute("CREATE INDEX idx_pack_spans_chunk ON citation_spans(chunk_id)")

    conn.execute("""
        CREATE TABLE bundle_assets (
            sha256      TEXT NOT NULL,
            relpath     TEXT PRIMARY KEY,
            kind        TEXT NOT NULL,
            document_id TEXT NOT NULL,
            page_number INTEGER DEFAULT NULL,
            mime_type   TEXT NOT NULL,
            byte_size   INTEGER NOT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_assets_doc ON bundle_assets(document_id, kind)")
    conn.execute("CREATE INDEX idx_pack_assets_sha ON bundle_assets(sha256)")

    # Modular Research Portfolio & Cross-Report Synthesis Graph tables.
    conn.execute("""
        CREATE TABLE portfolio_taxonomies (
            taxonomy_id TEXT PRIMARY KEY,
            name        TEXT NOT NULL,
            version     TEXT NOT NULL,
            is_active   INTEGER NOT NULL DEFAULT 1,
            config_json TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE research_milestones (
            milestone_id               TEXT PRIMARY KEY,
            title                      TEXT NOT NULL,
            report_number              TEXT DEFAULT NULL,
            fiscal_year                INTEGER DEFAULT NULL,
            status                     TEXT NOT NULL,
            transformation_horizon     TEXT DEFAULT NULL,
            research_pillar            TEXT DEFAULT NULL,
            plant_function             TEXT DEFAULT NULL,
            trl_level                  INTEGER DEFAULT NULL,
            utility_partners_json      TEXT NOT NULL DEFAULT '[]',
            pi_authors_json            TEXT NOT NULL DEFAULT '[]',
            access_tier                TEXT NOT NULL,
            internal_notes             TEXT NOT NULL DEFAULT '',
            internal_document_ids_json TEXT NOT NULL DEFAULT '[]',
            public_summary             TEXT NOT NULL DEFAULT '',
            public_summary_approved    INTEGER NOT NULL DEFAULT 0,
            public_summary_approved_by TEXT DEFAULT NULL,
            public_summary_approved_at TEXT DEFAULT NULL,
            public_evidence_links_json TEXT NOT NULL DEFAULT '[]',
            has_internal_backing       INTEGER NOT NULL DEFAULT 0,
            consortium_available       INTEGER NOT NULL DEFAULT 0,
            metadata_json              TEXT NOT NULL DEFAULT '{}',
            created_at                 TEXT NOT NULL,
            updated_at                 TEXT NOT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_ms_matrix ON research_milestones(plant_function, research_pillar, transformation_horizon)")
    conn.execute("CREATE INDEX idx_pack_ms_status ON research_milestones(status, fiscal_year DESC)")

    conn.execute("""
        CREATE TABLE milestone_deliverables (
            deliverable_id   TEXT PRIMARY KEY,
            milestone_id     TEXT NOT NULL,
            document_id      TEXT DEFAULT NULL,
            report_number    TEXT DEFAULT NULL,
            title            TEXT NOT NULL,
            deliverable_type TEXT NOT NULL,
            fiscal_year      INTEGER DEFAULT NULL,
            status           TEXT NOT NULL,
            access_tier      TEXT NOT NULL,
            public_url       TEXT DEFAULT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_del_ms ON milestone_deliverables(milestone_id)")

    conn.execute("""
        CREATE TABLE milestone_value_metrics (
            metric_id           TEXT PRIMARY KEY,
            milestone_id        TEXT NOT NULL,
            metric_category     TEXT NOT NULL,
            label               TEXT NOT NULL,
            value_numeric       REAL DEFAULT NULL,
            unit                TEXT DEFAULT NULL,
            value_display       TEXT NOT NULL,
            baseline_context    TEXT NOT NULL DEFAULT '',
            citation_span_id    TEXT NOT NULL,
            document_id         TEXT NOT NULL,
            access_tier         TEXT NOT NULL,
            verification_status TEXT NOT NULL,
            verified_by         TEXT DEFAULT NULL,
            verified_at         TEXT DEFAULT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_met_ms ON milestone_value_metrics(milestone_id)")

    conn.execute("""
        CREATE TABLE milestone_persona_briefs (
            brief_id            TEXT PRIMARY KEY,
            milestone_id        TEXT NOT NULL,
            persona             TEXT NOT NULL,
            headline            TEXT NOT NULL,
            summary_markdown    TEXT NOT NULL,
            claims_json         TEXT NOT NULL DEFAULT '[]',
            access_tier         TEXT NOT NULL,
            verification_status TEXT NOT NULL,
            verified_by         TEXT DEFAULT NULL,
            verified_at         TEXT DEFAULT NULL,
            model_fingerprint   TEXT DEFAULT NULL,
            UNIQUE (milestone_id, persona)
        )
    """)
    conn.execute("CREATE INDEX idx_pack_brf_ms ON milestone_persona_briefs(milestone_id, persona)")

    conn.execute("""
        CREATE TABLE milestone_graph_edges (
            edge_id                TEXT PRIMARY KEY,
            source_milestone_id    TEXT NOT NULL,
            target_milestone_id    TEXT NOT NULL,
            edge_type              TEXT NOT NULL,
            rationale              TEXT NOT NULL DEFAULT '',
            citation_span_ids_json TEXT NOT NULL DEFAULT '[]',
            access_tier            TEXT NOT NULL,
            verification_status    TEXT NOT NULL,
            verified_by            TEXT DEFAULT NULL,
            verified_at            TEXT DEFAULT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_edg_src ON milestone_graph_edges(source_milestone_id)")
    conn.execute("CREATE INDEX idx_pack_edg_tgt ON milestone_graph_edges(target_milestone_id)")

    conn.execute("""
        CREATE TABLE capability_matrix_entries (
            entry_id               TEXT PRIMARY KEY,
            plant_problem          TEXT NOT NULL,
            plant_function         TEXT DEFAULT NULL,
            research_pillar        TEXT DEFAULT NULL,
            milestone_id           TEXT DEFAULT NULL,
            pilot_sites_json       TEXT NOT NULL DEFAULT '[]',
            maturity_stage         TEXT NOT NULL,
            trl_level              INTEGER DEFAULT NULL,
            open_gaps_json         TEXT NOT NULL DEFAULT '[]',
            citation_span_ids_json TEXT NOT NULL DEFAULT '[]',
            access_tier            TEXT NOT NULL,
            verification_status    TEXT NOT NULL,
            verified_by            TEXT DEFAULT NULL,
            verified_at            TEXT DEFAULT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_pack_cap_fn ON capability_matrix_entries(plant_function, research_pillar)")


def _load_faiss_vectors_by_rowid(faiss_path: Path) -> Tuple[Dict[int, np.ndarray], int]:
    """Read L2-normalized float32 vectors keyed by source ``chunks.id`` rowid."""
    if not faiss_path.is_file():
        return {}, 0
    import faiss

    index = faiss.read_index(str(faiss_path))
    idmap = faiss.downcast_index(index)
    if not isinstance(idmap, faiss.IndexIDMap2):
        raise PackExportError(
            "Collection FAISS index uses a legacy layout without stable IDs. Open the collection in Clio first.",
            code="vectors",
        )
    ids = faiss.vector_to_array(idmap.id_map)
    flat = faiss.downcast_index(idmap.index)
    dim = int(flat.d)
    if flat.ntotal == 0:
        return {}, dim
    matrix = np.asarray(flat.reconstruct_n(0, flat.ntotal), dtype=np.float32)
    out: Dict[int, np.ndarray] = {}
    for pos, row_id in enumerate(ids):
        vec = matrix[pos]
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec = (vec / norm).astype(np.float32, copy=False)
        out[int(row_id)] = np.ascontiguousarray(vec, dtype="<f4")
    return out, dim


def _load_previous_snapshot(previous: Optional[Any]) -> Optional[Dict[str, Any]]:
    """Load a previous export's manifest (from path to ``.clio-pack``, ``manifest.json``, or dict)."""
    if previous is None:
        return None
    if isinstance(previous, dict):
        return previous
    path = Path(previous)
    if not path.exists():
        return None
    if path.is_dir():
        mpath = path / _MANIFEST_FILE
        return json.loads(mpath.read_text(encoding="utf-8")) if mpath.is_file() else None
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as zf:
            if _MANIFEST_FILE in zf.namelist():
                return json.loads(zf.read(_MANIFEST_FILE).decode("utf-8"))
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _compute_manifest_diff(
    previous: Optional[Dict[str, Any]],
    *,
    current_docs: List[Dict[str, Any]],
    current_milestones: List[Dict[str, Any]],
    current_citation_ids: Set[str],
    current_superseded_docs: Set[str],
) -> Optional[Dict[str, Any]]:
    """Compute a human-readable & machine-readable diff against the previous export."""
    if not previous or not isinstance(previous, dict):
        return None

    prev_docs = {
        d["document_id"]: d
        for d in (previous.get("documents") or [])
        if isinstance(d, dict) and d.get("document_id")
    }
    cur_docs = {d["document_id"]: d for d in current_docs}

    added_docs = sorted(
        [{"document_id": did, "filename": cur_docs[did]["filename"]} for did in cur_docs if did not in prev_docs],
        key=lambda x: x["document_id"],
    )
    removed_docs = sorted(
        [{"document_id": did, "filename": prev_docs[did].get("filename")} for did in prev_docs if did not in cur_docs],
        key=lambda x: x["document_id"],
    )
    newly_superseded = sorted(
        [
            {
                "document_id": did,
                "filename": cur_docs[did]["filename"],
                "superseded_by": cur_docs[did].get("superseded_by"),
            }
            for did in cur_docs
            if cur_docs[did].get("superseded_by")
            and not (prev_docs.get(did) or {}).get("superseded_by")
        ],
        key=lambda x: x["document_id"],
    )

    prev_ms = {
        m["milestone_id"]: m
        for m in (previous.get("milestones_index") or [])
        if isinstance(m, dict) and m.get("milestone_id")
    }
    cur_ms = {m["milestone_id"]: m for m in current_milestones}

    added_milestones = sorted(
        [
            {"milestone_id": mid, "title": cur_ms[mid]["title"], "report_number": cur_ms[mid].get("report_number")}
            for mid in cur_ms
            if mid not in prev_ms
        ],
        key=lambda x: x["milestone_id"],
    )
    removed_milestones = sorted(
        [
            {"milestone_id": mid, "title": prev_ms[mid].get("title"), "report_number": prev_ms[mid].get("report_number")}
            for mid in prev_ms
            if mid not in cur_ms
        ],
        key=lambda x: x["milestone_id"],
    )
    updated_milestones = sorted(
        [
            {
                "milestone_id": mid,
                "title": cur_ms[mid]["title"],
                "previous_status": prev_ms[mid].get("status"),
                "current_status": cur_ms[mid].get("status"),
                "previous_trl": prev_ms[mid].get("trl_level"),
                "current_trl": cur_ms[mid].get("trl_level"),
            }
            for mid in cur_ms
            if mid in prev_ms and prev_ms[mid].get("fingerprint") != cur_ms[mid].get("fingerprint")
        ],
        key=lambda x: x["milestone_id"],
    )

    prev_citations = previous.get("citation_index") or {}
    invalidated_citations: List[Dict[str, Any]] = []
    if isinstance(prev_citations, dict):
        for cid, meta in sorted(prev_citations.items()):
            doc_id = meta.get("document_id") if isinstance(meta, dict) else None
            if cid not in current_citation_ids:
                invalidated_citations.append({
                    "citation_id": cid,
                    "document_id": doc_id,
                    "reason": "removed_or_rechunked",
                })
            elif doc_id and doc_id in current_superseded_docs:
                invalidated_citations.append({
                    "citation_id": cid,
                    "document_id": doc_id,
                    "reason": "source_document_superseded",
                })

    summary_parts = []
    if added_milestones:
        summary_parts.append(f"+{len(added_milestones)} milestone(s) added")
    if updated_milestones:
        summary_parts.append(f"{len(updated_milestones)} milestone(s) updated")
    if removed_milestones:
        summary_parts.append(f"-{len(removed_milestones)} milestone(s) removed")
    if added_docs:
        summary_parts.append(f"+{len(added_docs)} report(s) added")
    if removed_docs:
        summary_parts.append(f"-{len(removed_docs)} report(s) removed")
    if newly_superseded:
        summary_parts.append(f"{len(newly_superseded)} report(s) newly superseded")
    if invalidated_citations:
        summary_parts.append(f"{len(invalidated_citations)} citation(s) invalidated")
    human_summary = "; ".join(summary_parts) if summary_parts else "No changes since previous export."

    return {
        "previous_bundle_version": previous.get("bundle_version"),
        "previous_exported_at": previous.get("exported_at"),
        "human_summary": human_summary,
        "documents": {
            "added": added_docs,
            "removed": removed_docs,
            "newly_superseded": newly_superseded,
        },
        "milestones": {
            "added": added_milestones,
            "removed": removed_milestones,
            "updated": updated_milestones,
        },
        "invalidated_citations": invalidated_citations,
    }


def _scan_table_text_values(conn: sqlite3.Connection) -> List[Tuple[str, str]]:
    """Return ``(where_label, text_value)`` across every text column in every table of ``bundle.db``."""
    out: List[Tuple[str, str]] = []
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall()
    ]
    for tbl in tables:
        if tbl.startswith("sqlite_"):
            continue
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{tbl}")').fetchall()]
        if not cols:
            continue
        try:
            rows = conn.execute(f'SELECT * FROM "{tbl}"').fetchall()
        except sqlite3.DatabaseError:
            continue
        for row_idx, row in enumerate(rows):
            for col_idx, val in enumerate(row):
                if isinstance(val, str) and val:
                    out.append((f"{tbl}.{cols[col_idx]}[row {row_idx}]", val))
    return out


def run_leakage_preflight(
    bundle_db_path: Path,
    manifest: Dict[str, Any],
    staged_relpaths: Sequence[str],
    *,
    ceiling: str,
    restricted_doc_ids: Set[str],
    restricted_chunk_ids: Set[str],
    restricted_citation_ids: Set[str],
    restricted_filenames: Sequence[str],
    restricted_internal_notes: Sequence[str],
    partially_redacted_doc_ids: Optional[Set[str]] = None,
    check_banners_on_public: bool = True,
) -> Dict[str, Any]:
    """Automated Leakage Pre-Flight Check over the compiled ``bundle.db``, ``manifest.json``,
    and staged archive file list.

    Raises ``LeakageCheckFailedError`` if ANY restricted identifier, filename,
    internal note, tier violation, orphan vector, or forbidden control banner
    is detected.
    """
    valid_ceiling = validate_ceiling(ceiling)
    findings: List[Dict[str, Any]] = []

    def add_finding(rule: str, where: str, detail: str) -> None:
        if len(findings) < 100:
            findings.append({"rule": rule, "where": where, "detail": detail})

    # 1. Inspect archive member names for restricted document IDs or filenames.
    filename_stems = spill_check._filename_stems(restricted_filenames)
    for rel in staged_relpaths:
        for rdid in restricted_doc_ids:
            if rdid and rdid in rel:
                add_finding("restricted_doc_in_archive_path", rel, f"Archive path references restricted document_id {rdid}")
        for orig, stem in filename_stems:
            if stem.casefold() in rel.casefold():
                add_finding("restricted_filename_in_archive_path", rel, f"Archive path references restricted filename {orig}")

    # 2. Open the compiled bundle.db fresh and inspect EVERY table & shadow table.
    conn = sqlite3.connect(bundle_db_path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        # 2a. Explicit tier ceiling verification on every tier-bearing table.
        for tbl in (
            "documents",
            "document_revisions",
            "chunks",
            "research_milestones",
            "milestone_deliverables",
            "milestone_value_metrics",
            "milestone_persona_briefs",
            "milestone_graph_edges",
            "capability_matrix_entries",
        ):
            if not _table_exists(conn, tbl):
                continue
            for row in conn.execute(f'SELECT access_tier FROM "{tbl}"').fetchall():
                tier = row["access_tier"]
                if not is_permitted(tier, valid_ceiling):
                    add_finding(
                        "tier_exceeds_ceiling",
                        tbl,
                        f"Row in {tbl} has access_tier={tier} which exceeds ceiling={valid_ceiling}",
                    )

        # 2b. Verify zero restricted IDs in core indexed tables.
        present_docs = {r[0] for r in conn.execute("SELECT document_id FROM documents").fetchall()}
        leaked_docs = present_docs & restricted_doc_ids
        for d in sorted(leaked_docs):
            add_finding("restricted_document_present", "documents", f"Restricted document_id {d} present in bundle.db")

        present_chunks = {r[0] for r in conn.execute("SELECT chunk_id FROM chunks").fetchall()}
        leaked_chunks = present_chunks & restricted_chunk_ids
        for c in sorted(leaked_chunks):
            add_finding("restricted_chunk_present", "chunks", f"Restricted chunk_id {c} present in bundle.db")

        present_spans = {r[0] for r in conn.execute("SELECT citation_id FROM citation_spans").fetchall()}
        leaked_spans = present_spans & restricted_citation_ids
        for s in sorted(leaked_spans):
            add_finding("restricted_citation_present", "citation_spans", f"Restricted citation_id {s} present in bundle.db")

        # 2c. Vector parity & zero orphan vectors.
        vec_chunk_ids = {r[0] for r in conn.execute("SELECT chunk_id FROM chunk_vectors").fetchall()}
        orphan_vecs = vec_chunk_ids - present_chunks
        if orphan_vecs:
            add_finding(
                "orphan_vectors",
                "chunk_vectors",
                f"{len(orphan_vecs)} vector(s) reference chunks not present in permitted chunks table",
            )
        fts_count = conn.execute("SELECT COUNT(*) FROM chunks_fts").fetchone()[0]
        if fts_count != len(present_chunks):
            add_finding(
                "fts_count_mismatch",
                "chunks_fts",
                f"chunks_fts has {fts_count} rows for {len(present_chunks)} permitted chunks",
            )

        if partially_redacted_doc_ids and _table_exists(conn, "bundle_assets"):
            for row in conn.execute(
                "SELECT document_id, relpath FROM bundle_assets WHERE kind = 'source_document'"
            ).fetchall():
                if row["document_id"] in partially_redacted_doc_ids:
                    add_finding(
                        "unredacted_source_for_partial_doc",
                        row["relpath"],
                        f"Unredacted source_document bundled for partially chunk-redacted doc {row['document_id']}",
                    )

        # 2d. PUBLIC_RELEASED strict internal-field checks on research_milestones.
        if valid_ceiling == "PUBLIC_RELEASED":
            for row in conn.execute(
                "SELECT milestone_id, internal_notes, internal_document_ids_json FROM research_milestones"
            ).fetchall():
                if (row["internal_notes"] or "").strip():
                    add_finding(
                        "internal_notes_present",
                        f"research_milestones[{row['milestone_id']}]",
                        "Non-empty internal_notes found in PUBLIC_RELEASED export",
                    )
                if (row["internal_document_ids_json"] or "[]").strip() != "[]":
                    add_finding(
                        "internal_doc_ids_present",
                        f"research_milestones[{row['milestone_id']}]",
                        "Non-empty internal_document_ids_json found in PUBLIC_RELEASED export",
                    )

        # 2e. Deep full-corpus text scan across EVERY table in bundle.db + manifest.json.
        text_items = _scan_table_text_values(conn)
    finally:
        conn.close()

    text_items.append(("manifest.json", json.dumps(manifest, sort_keys=True, ensure_ascii=False)))

    # Prepare non-trivial internal notes snippets (>= 12 chars) for leak matching on PUBLIC_RELEASED.
    note_needles = [
        " ".join(str(n).split()).strip()
        for n in restricted_internal_notes
        if len(" ".join(str(n).split()).strip()) >= 12
    ]

    for where, text in text_items:
        if len(findings) >= 100:
            break
        # Check restricted document IDs & chunk IDs & citation IDs in serialized JSON/text.
        for rdid in restricted_doc_ids:
            if len(rdid) >= 6 and rdid in text:
                add_finding("restricted_doc_id_leak", where, f"Restricted document_id '{rdid}' found in {where}")
        for rcid in restricted_chunk_ids:
            if len(rcid) >= 8 and rcid in text:
                add_finding("restricted_chunk_id_leak", where, f"Restricted chunk_id '{rcid}' found in {where}")
        for rsid in restricted_citation_ids:
            if len(rsid) >= 8 and rsid in text:
                add_finding("restricted_citation_id_leak", where, f"Restricted citation_id '{rsid}' found in {where}")

        # Check withheld filenames and control banners via Clio's spill_check engine.
        is_public = valid_ceiling == "PUBLIC_RELEASED"
        # Do not run banner regex against pack_meta / manifest ceiling metadata keys.
        run_banners = is_public and check_banners_on_public and not where.startswith("pack_meta.") and where != "manifest.json"
        if restricted_filenames or run_banners:
            scan_hits = spill_check.scan_text(
                text,
                where=where,
                withheld_filenames=restricted_filenames,
                check_banners=run_banners,
                check_pii=False,
                limit=5,
            )
            for hit in scan_hits:
                add_finding(hit["rule_id"], where, hit["message"])

        # Check internal notes text never bled into PUBLIC_RELEASED summaries/briefs/chunks.
        if is_public and note_needles:
            norm_text = " ".join(text.split()).casefold()
            for needle in note_needles:
                if needle.casefold() in norm_text:
                    add_finding(
                        "internal_note_text_leak",
                        where,
                        f"Internal milestone note substring leaked into {where}",
                    )

    if findings:
        first = findings[0]
        raise LeakageCheckFailedError(
            f"Leakage Pre-Flight Check FAILED ({len(findings)} violation(s)): "
            f"[{first['rule']}] {first['where']}: {first['detail']}",
            findings=findings,
        )

    return {
        "status": "PASSED",
        "ceiling": valid_ceiling,
        "checks": {
            "restricted_documents_verified_absent": len(restricted_doc_ids),
            "restricted_chunks_verified_absent": len(restricted_chunk_ids),
            "restricted_citations_verified_absent": len(restricted_citation_ids),
            "restricted_filenames_scanned": len(restricted_filenames),
            "internal_notes_scanned": len(note_needles),
            "control_banner_scan_enforced": bool(valid_ceiling == "PUBLIC_RELEASED" and check_banners_on_public),
            "vector_and_fts_parity_verified": True,
            "tier_ceiling_verified_on_all_tables": True,
        },
        "violations_count": 0,
    }


def build_security_attestation(
    *,
    bundle_version: str,
    collection_id: str,
    ceiling: str,
    exported_at: str,
    exported_by: Optional[str],
    preflight_report: Dict[str, Any],
    bundle_files: Dict[str, Dict[str, Any]],
    signing_key: Optional[str] = None,
    key_id: str = "default",
) -> Dict[str, Any]:
    """Build a canonical, tamper-evident (and optionally HMAC-SHA256 signed) ``security_attestation.json``."""
    payload = {
        "schema": ATTESTATION_SCHEMA,
        "format": PACK_FORMAT,
        "bundle_version": bundle_version,
        "collection_id": collection_id,
        "ceiling": ceiling,
        "exported_at": exported_at,
        "exported_by": exported_by or "clio",
        "preflight": preflight_report,
        "files": {k: bundle_files[k] for k in sorted(bundle_files)},
    }
    canonical = _canonical_json_bytes(payload)
    digest = _sha256_bytes(canonical)

    effective_key = signing_key if signing_key is not None else os.environ.get("CLIO_PACK_SIGNING_KEY")
    if effective_key:
        sig_value = hmac.new(
            effective_key.encode("utf-8"),
            canonical,
            hashlib.sha256,
        ).hexdigest()
        signature = {
            "signed": True,
            "algorithm": "hmac-sha256",
            "key_id": key_id,
            "canonical_digest_sha256": digest,
            "value": sig_value,
        }
    else:
        signature = {
            "signed": False,
            "algorithm": "sha256-seal",
            "key_id": None,
            "canonical_digest_sha256": digest,
            "value": digest,
        }

    return {
        "schema": ATTESTATION_SCHEMA,
        "signature": signature,
        "payload": payload,
    }


def verify_pack_attestation(
    pack_path: Path,
    *,
    signing_key: Optional[str] = None,
    require_signed: bool = False,
) -> Dict[str, Any]:
    """Verify the integrity & signature of a ``.clio-pack`` zip archive or unpacked directory."""
    pack = Path(pack_path)
    if not pack.exists():
        return {"valid": False, "reason": f"Pack path does not exist: {pack}"}

    def read_member(rel: str) -> bytes:
        if pack.is_dir():
            return (pack / rel).read_bytes()
        with zipfile.ZipFile(pack, "r") as zf:
            return zf.read(rel)

    def list_members() -> Set[str]:
        if pack.is_dir():
            return {
                p.relative_to(pack).as_posix()
                for p in pack.rglob("*")
                if p.is_file()
            }
        with zipfile.ZipFile(pack, "r") as zf:
            return {info.filename for info in zf.infolist() if not info.is_dir()}

    members = list_members()
    if _ATTESTATION_FILE not in members:
        return {"valid": False, "reason": "Missing security_attestation.json"}

    try:
        att = json.loads(read_member(_ATTESTATION_FILE).decode("utf-8"))
    except Exception as exc:
        return {"valid": False, "reason": f"Malformed security_attestation.json: {exc}"}

    payload = att.get("payload")
    sig = att.get("signature")
    if not isinstance(payload, dict) or not isinstance(sig, dict):
        return {"valid": False, "reason": "Attestation missing payload or signature block"}

    canonical = _canonical_json_bytes(payload)
    actual_digest = _sha256_bytes(canonical)
    if sig.get("canonical_digest_sha256") != actual_digest:
        return {"valid": False, "reason": "Attestation canonical digest mismatch (tampered)"}

    if sig.get("signed"):
        key = signing_key if signing_key is not None else os.environ.get("CLIO_PACK_SIGNING_KEY")
        if not key:
            return {"valid": False, "reason": "Attestation is HMAC-signed but no signing_key was provided"}
        expected_sig = hmac.new(key.encode("utf-8"), canonical, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, str(sig.get("value") or "")):
            return {"valid": False, "reason": "HMAC-SHA256 signature mismatch"}
    elif require_signed:
        return {"valid": False, "reason": "Signed attestation required, but pack only carries sha256-seal"}

    # Verify every file recorded in attestation matches actual bytes, and no unexpected files were injected.
    expected_files: Dict[str, Any] = payload.get("files") or {}
    actual_non_att = members - {_ATTESTATION_FILE}
    if set(expected_files.keys()) != actual_non_att:
        extra = sorted(actual_non_att - set(expected_files.keys()))
        missing = sorted(set(expected_files.keys()) - actual_non_att)
        return {
            "valid": False,
            "reason": f"File inventory mismatch (missing={missing}, extra={extra})",
        }

    for rel, meta in expected_files.items():
        data = read_member(rel)
        if len(data) != int(meta.get("bytes", -1)) or _sha256_bytes(data) != meta.get("sha256"):
            return {"valid": False, "reason": f"SHA-256 mismatch for {rel}"}

    return {
        "valid": True,
        "schema": att.get("schema"),
        "bundle_version": payload.get("bundle_version"),
        "ceiling": payload.get("ceiling"),
        "signed": bool(sig.get("signed")),
        "algorithm": sig.get("algorithm"),
        "canonical_digest_sha256": actual_digest,
        "files_verified": len(expected_files),
    }


def _render_pdf_previews(
    pdf_path: Path,
    doc_sha256: str,
    page_numbers: Sequence[int],
    previews_root: Path,
    *,
    width: int = 480,
) -> List[Tuple[int, Path]]:
    """Pre-render PDF page previews for permitted PDFs (best-effort if pypdfium2 is available)."""
    from services import page_preview

    rendered: List[Tuple[int, Path]] = []
    out_dir = previews_root / doc_sha256
    for page_num in sorted(set(int(p) for p in page_numbers if p and int(p) > 0)):
        try:
            png_bytes = page_preview._render_pdf_page(pdf_path, page_num, width)
        except Exception as exc:
            logger.debug("Skipping preview render for %s p.%d: %s", pdf_path.name, page_num, exc)
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / f"page_{page_num}.png"
        out_file.write_bytes(png_bytes)
        rendered.append((page_num, out_file))
    return rendered


def export_clio_pack(
    collection_id: str,
    *,
    ceiling: str,
    out_path: Optional[Path] = None,
    bundle_version: str = "2.0.0",
    exported_by: Optional[str] = None,
    include_sources: bool = True,
    render_previews: bool = True,
    preview_width: int = 480,
    previous: Optional[Any] = None,
    strict_citations: bool = True,
    require_verified_briefs: bool = False,
    signing_key: Optional[str] = None,
    signing_key_id: str = "default",
    check_banners_on_public: bool = True,
) -> Dict[str, Any]:
    """Compile a ceiling-gated, zero-reindex ``.clio-pack`` v2 archive.

    Returns a dictionary containing ``pack_path``, ``filename``, ``manifest``,
    and ``attestation``. Raises ``PackExportError`` or ``LeakageCheckFailedError``
    on any failure (leaving ``out_path`` untouched).
    """
    from config import settings
    from services import figures
    from services.collection_bundle import _refuse_while_reindexing
    from services.collection_service import collection_service
    from services.indexer_manager import indexer_manager

    valid_ceiling = validate_ceiling(ceiling)
    collection = collection_service.get_collection(collection_id)
    if not collection:
        raise PackExportError(f"Collection '{collection_id}' not found", code="not_found")
    _refuse_while_reindexing(collection_id)

    indexes_dir = collection_service.get_indexes_path(collection_id)
    documents_dir = collection_service.get_documents_path(collection_id)
    figures_root = collection_service.get_figures_path(collection_id)
    src_db = indexes_dir / "metadata.db"
    if not src_db.is_file():
        raise PackExportError("This collection has nothing indexed to export yet.", code="empty")

    # Flush in-memory FAISS vectors if collection is currently open.
    cached = indexer_manager._indexers.get(collection_id)
    if cached is not None:
        try:
            cached.vector_store.save()
        except Exception as exc:
            logger.warning("Pack export: could not flush open vector store for %s: %s", collection_id, exc)

    work_root = Path(settings.data_dir) / "tmp" / f"clio-pack-{uuid.uuid4().hex}"
    work_root.mkdir(parents=True, exist_ok=True)
    exported_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    try:
        # Take a consistent online SQLite snapshot before reading.
        snapshot_db = work_root / "source_snapshot.db"
        src_conn = sqlite3.connect(src_db)
        dst_conn = sqlite3.connect(snapshot_db)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        snap = sqlite3.connect(snapshot_db)
        snap.row_factory = sqlite3.Row
        ensure_access_tier_columns(snap)

        try:
            all_docs = [dict(r) for r in snap.execute("SELECT * FROM documents ORDER BY filename, document_id").fetchall()]
            rev_by_doc: Dict[str, Dict[str, Any]] = {}
            if _table_exists(snap, "document_revisions"):
                for r in snap.execute("SELECT * FROM document_revisions").fetchall():
                    rev_by_doc[r["document_id"]] = dict(r)
            for d in all_docs:
                rev = rev_by_doc.get(d["document_id"])
                if rev and rev.get("classification_tier"):
                    d["classification_tier"] = rev["classification_tier"]

            permitted_docs, excluded_docs = partition_documents_by_ceiling(collection, all_docs, valid_ceiling)
            permitted_doc_map = {d["document_id"]: d for d in permitted_docs}
            restricted_doc_ids = {d["document_id"] for d in excluded_docs}
            restricted_filenames = [str(d.get("filename") or "") for d in excluded_docs if d.get("filename")]

            # Load research titles if available.
            paper_titles: Dict[str, str] = {}
            if _table_exists(snap, "research_papers"):
                for r in snap.execute("SELECT document_id, title FROM research_papers").fetchall():
                    if r["title"]:
                        paper_titles[r["document_id"]] = str(r["title"])

            # Load index_info for embedding fingerprint.
            info: Dict[str, Any] = {}
            if _table_exists(snap, "index_info"):
                for k, v in snap.execute("SELECT key, value FROM index_info").fetchall():
                    try:
                        info[k] = json.loads(v)
                    except ValueError:
                        info[k] = v

            # Load all chunks and enforce chunk-level ceiling (strictest of doc_tier and chunk.access_tier).
            all_chunks = [
                dict(r)
                for r in snap.execute(
                    "SELECT * FROM chunks ORDER BY document_id, page_number, chunk_index, chunk_id"
                ).fetchall()
            ]
            permitted_chunks: List[Dict[str, Any]] = []
            restricted_chunk_ids: Set[str] = set()
            docs_with_restricted_chunks: Set[str] = set()
            restricted_pages_by_doc: Dict[str, Set[int]] = {}
            for ch in all_chunks:
                did = ch["document_id"]
                if did not in permitted_doc_map:
                    restricted_chunk_ids.add(ch["chunk_id"])
                    continue
                doc_tier = permitted_doc_map[did]["effective_access_tier"]
                ch_tier = effective_chunk_tier(doc_tier, ch.get("access_tier"))
                if not is_permitted(ch_tier, valid_ceiling):
                    restricted_chunk_ids.add(ch["chunk_id"])
                    docs_with_restricted_chunks.add(did)
                    if ch.get("page_number"):
                        restricted_pages_by_doc.setdefault(did, set()).add(int(ch["page_number"]))
                    continue
                ch["effective_access_tier"] = ch_tier
                permitted_chunks.append(ch)
            permitted_chunk_ids = {c["chunk_id"] for c in permitted_chunks}

            # Load citation_spans and restrict to permitted chunks/documents.
            all_spans: List[Dict[str, Any]] = []
            if _table_exists(snap, "citation_spans"):
                all_spans = [
                    dict(r)
                    for r in snap.execute(
                        "SELECT * FROM citation_spans ORDER BY document_id, page_number, char_start, citation_id"
                    ).fetchall()
                ]
            permitted_spans: Dict[str, Dict[str, Any]] = {}
            span_by_chunk: Dict[str, Dict[str, Any]] = {}
            restricted_citation_ids: Set[str] = set()
            for sp in all_spans:
                if sp["document_id"] in permitted_doc_map and sp["chunk_id"] in permitted_chunk_ids:
                    permitted_spans[sp["citation_id"]] = sp
                    span_by_chunk.setdefault(sp["chunk_id"], sp)
                else:
                    restricted_citation_ids.add(sp["citation_id"])

            # Load FAISS vectors keyed by source chunk rowid.
            faiss_vectors, faiss_dim = _load_faiss_vectors_by_rowid(indexes_dir / "faiss.index")

            # Stage bundle assets (source docs, page previews, extracted figures) content-addressed by SHA-256.
            stage_dir = work_root / "staged"
            stage_dir.mkdir()
            bundle_assets_rows: List[Tuple[Any, ...]] = []
            doc_asset_info: Dict[str, Tuple[Optional[str], Optional[str], List[Dict[str, Any]]]] = {}

            for doc in permitted_docs:
                did = doc["document_id"]
                src_path = governance.document_file(documents_dir, doc)
                asset_sha = doc.get("content_hash")
                asset_rel: Optional[str] = None
                preview_pages: List[Dict[str, Any]] = []
                # Fail closed: if ANY chunk of this document was withheld by ceiling,
                # never ship the unredacted raw source file (it would contain the restricted chunk).
                partially_redacted = did in docs_with_restricted_chunks
                withheld_pages = restricted_pages_by_doc.get(did, set())

                if src_path.is_file():
                    file_sha = asset_sha or _sha256_file(src_path)
                    asset_sha = file_sha
                    if include_sources and not partially_redacted:
                        ext = _safe_ext(src_path, ".pdf" if (doc.get("source_format") == "pdf") else ".bin")
                        rel = f"assets/sha256/{file_sha[:2]}/{file_sha}{ext}"
                        dest = stage_dir / rel
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if not dest.exists():
                            shutil.copy2(src_path, dest)
                        asset_rel = rel
                        mime = mimetypes.guess_type(src_path.name)[0] or "application/octet-stream"
                        bundle_assets_rows.append((
                            file_sha, rel, "source_document", did, None, mime, dest.stat().st_size,
                        ))

                    if render_previews and (doc.get("source_format") == "pdf" or src_path.suffix.lower() == ".pdf"):
                        pages_for_doc = sorted({
                            int(c["page_number"])
                            for c in permitted_chunks
                            if c["document_id"] == did and c.get("page_number")
                            and int(c["page_number"]) not in withheld_pages
                        })
                        rendered = _render_pdf_previews(
                            src_path, file_sha, pages_for_doc, stage_dir / "previews" / "sha256",
                            width=preview_width,
                        )
                        for pnum, pfile in rendered:
                            prel = pfile.relative_to(stage_dir).as_posix()
                            psha = _sha256_file(pfile)
                            preview_pages.append({"page": pnum, "relpath": prel, "sha256": psha})
                            bundle_assets_rows.append((
                                psha, prel, "page_preview", did, pnum, "image/png", pfile.stat().st_size,
                            ))
                else:
                    asset_sha = asset_sha or _sha256_bytes(f"{did}:{doc['filename']}".encode("utf-8"))

                doc_asset_info[did] = (asset_sha, asset_rel, preview_pages)

            # Copy permitted figures (content-addressed, excluding restricted pages).
            if _table_exists(snap, "document_figures"):
                for fig in snap.execute(
                    "SELECT document_id, figure_number, page_number, path FROM document_figures "
                    "ORDER BY document_id, figure_number"
                ).fetchall():
                    if fig["document_id"] not in permitted_doc_map:
                        continue
                    if fig["page_number"] and int(fig["page_number"]) in restricted_pages_by_doc.get(fig["document_id"], set()):
                        continue
                    fpath = figures.resolve_figure_file(figures_root, dict(fig))
                    if fpath and fpath.is_file():
                        fsha = _sha256_file(fpath)
                        fext = _safe_ext(fpath, ".png")
                        frel = f"figures/sha256/{fsha[:2]}/{fsha}{fext}"
                        fdest = stage_dir / frel
                        fdest.parent.mkdir(parents=True, exist_ok=True)
                        if not fdest.exists():
                            shutil.copy2(fpath, fdest)
                        fmime = mimetypes.guess_type(fpath.name)[0] or "image/png"
                        bundle_assets_rows.append((
                            fsha, frel, "figure", fig["document_id"], fig["page_number"], fmime, fdest.stat().st_size,
                        ))

            # Build the read-only bundle.db!
            bundle_db_path = stage_dir / _BUNDLE_DB_FILE
            bconn = sqlite3.connect(bundle_db_path)
            _create_bundle_schema(bconn)

            # Populate documents & document_revisions.
            superseded_doc_ids: Set[str] = set()
            for doc in permitted_docs:
                did = doc["document_id"]
                rev = rev_by_doc.get(did) or {}
                asset_sha, asset_rel, preview_pages = doc_asset_info[did]
                # Never expose a superseded_by / supersedes_doc_id pointing at an excluded doc!
                sup_by = doc.get("superseded_by")
                if sup_by and sup_by not in permitted_doc_map:
                    sup_by = None
                if sup_by:
                    superseded_doc_ids.add(did)
                sup_old = rev.get("supersedes_doc_id")
                if sup_old and sup_old not in permitted_doc_map:
                    sup_old = None
                doc_chunk_count = sum(1 for c in permitted_chunks if c["document_id"] == did)
                bconn.execute(
                    """
                    INSERT INTO documents (
                        document_id, filename, title, source_format, num_pages, num_chunks,
                        content_sha256, access_tier, doc_family_id, doc_type,
                        revision_label, revision_ordinal, supersedes_doc_id, superseded_by,
                        is_active, public_url, asset_sha256, asset_relpath,
                        preview_pages_json, upload_timestamp
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        did,
                        doc["filename"],
                        paper_titles.get(did) or doc["filename"],
                        doc.get("source_format"),
                        int(doc.get("num_pages") or 0),
                        doc_chunk_count,
                        asset_sha,
                        doc["effective_access_tier"],
                        rev.get("doc_family_id"),
                        rev.get("doc_type") or "general",
                        rev.get("revision_label") or "Rev 1",
                        int(rev.get("revision_ordinal") or 1),
                        sup_old,
                        sup_by,
                        0 if sup_by else int(rev.get("is_active", 1)),
                        doc.get("public_url"),
                        asset_sha if asset_rel else None,
                        asset_rel,
                        json.dumps(preview_pages),
                        doc.get("upload_timestamp"),
                    ),
                )
                bconn.execute(
                    """
                    INSERT INTO document_revisions (
                        document_id, doc_family_id, doc_type, revision_label, revision_ordinal,
                        effective_date, supersedes_doc_id, content_sha256, is_active,
                        access_tier, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        did,
                        rev.get("doc_family_id") or did,
                        rev.get("doc_type") or "general",
                        rev.get("revision_label") or "Rev 1",
                        int(rev.get("revision_ordinal") or 1),
                        rev.get("effective_date"),
                        sup_old,
                        asset_sha,
                        0 if sup_by else int(rev.get("is_active", 1)),
                        doc["effective_access_tier"],
                        rev.get("metadata_json") or "{}",
                    ),
                )

            # Populate citation_spans.
            for sp in permitted_spans.values():
                bconn.execute(
                    """
                    INSERT INTO citation_spans (
                        citation_id, document_id, chunk_id, doc_sha256, page_number,
                        section_path, block_type, char_start, char_end, bbox_json,
                        extracted_tags_json, excerpt_text, excerpt_sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sp["citation_id"], sp["document_id"], sp["chunk_id"], sp["doc_sha256"],
                        int(sp["page_number"]), sp.get("section_path"), sp.get("block_type") or "paragraph",
                        int(sp["char_start"]), int(sp["char_end"]), sp.get("bbox_json"),
                        sp.get("extracted_tags_json") or "[]", sp["excerpt_text"], sp["excerpt_sha256"],
                    ),
                )

            # Populate chunks, chunks_fts (exact Clio FTS5 v4 tokenization), and chunk_vectors.
            vector_count = 0
            vector_dim = int(info.get("dimension") or faiss_dim or 0)
            for new_rowid, ch in enumerate(permitted_chunks, start=1):
                sp = span_by_chunk.get(ch["chunk_id"])
                tags = []
                if sp and sp.get("extracted_tags_json"):
                    try:
                        tags = json.loads(sp["extracted_tags_json"])
                    except ValueError:
                        tags = []
                bconn.execute(
                    """
                    INSERT INTO chunks (
                        id, chunk_id, document_id, filename, page_number, chunk_index,
                        text, access_tier, source_format, citation_span_id, section_path,
                        block_type, char_start, char_end, bbox_json, extracted_tags_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_rowid,
                        ch["chunk_id"],
                        ch["document_id"],
                        ch["filename"],
                        int(ch["page_number"]),
                        int(ch["chunk_index"]),
                        ch["text"],
                        ch["effective_access_tier"],
                        ch.get("source_format"),
                        sp["citation_id"] if sp else None,
                        sp.get("section_path") if sp else None,
                        (sp.get("block_type") if sp else None) or "paragraph",
                        sp.get("char_start") if sp else None,
                        sp.get("char_end") if sp else None,
                        sp.get("bbox_json") if sp else None,
                        json.dumps(tags),
                    ),
                )
                section_path = sp.get("section_path") if sp else None
                bconn.execute(
                    "INSERT INTO chunks_fts(rowid, text, section_tokens, identifier_tokens) VALUES (?, ?, ?, ?)",
                    (
                        new_rowid,
                        " ".join(BM25Index._index_terms(ch["text"] or "")),
                        " ".join(BM25Index._index_terms(section_path)) if section_path else "",
                        " ".join(BM25Index._index_terms(" ".join(str(t) for t in tags))) if tags else "",
                    ),
                )
                src_rowid = int(ch["id"])
                if src_rowid in faiss_vectors:
                    vec = faiss_vectors[src_rowid]
                    vector_dim = vector_dim or int(vec.shape[0])
                    bconn.execute(
                        """
                        INSERT INTO chunk_vectors (chunk_id, chunk_rowid, dim, dtype, norm, vector)
                        VALUES (?, ?, ?, 'float32', 1.0, ?)
                        """,
                        (ch["chunk_id"], new_rowid, int(vec.shape[0]), vec.tobytes()),
                    )
                    vector_count += 1

            # Populate bundle_assets (deduplicated by relpath).
            seen_relpaths: Set[str] = set()
            for row in bundle_assets_rows:
                if row[1] in seen_relpaths:
                    continue
                seen_relpaths.add(row[1])
                bconn.execute(
                    """
                    INSERT INTO bundle_assets (sha256, relpath, kind, document_id, page_number, mime_type, byte_size)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    row,
                )

            # ── Research Portfolio tables (ceiling-filtered + dual-tier gated) ──
            restricted_internal_notes: List[str] = []
            exported_milestones_meta: List[Dict[str, Any]] = []
            permitted_milestone_ids: Set[str] = set()
            restricted_milestones_count = 0

            if _table_exists(snap, "portfolio_taxonomies"):
                for r in snap.execute("SELECT * FROM portfolio_taxonomies").fetchall():
                    bconn.execute(
                        """
                        INSERT INTO portfolio_taxonomies (taxonomy_id, name, version, is_active, config_json, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (r["taxonomy_id"], r["name"], r["version"], r["is_active"], r["config_json"], r["updated_at"]),
                    )

            ms_src_table = (
                "portfolio_milestones"
                if _table_exists(snap, "portfolio_milestones")
                else ("research_milestones" if _table_exists(snap, "research_milestones") else None)
            )
            if ms_src_table:
                for r in snap.execute(f"SELECT * FROM {ms_src_table} ORDER BY milestone_id").fetchall():
                    ms = dict(r)
                    if (ms.get("internal_notes") or "").strip():
                        restricted_internal_notes.append(str(ms["internal_notes"]))
                    ms_tier = normalize_access_tier(ms.get("access_tier"), fail_closed=True)
                    if not is_permitted(ms_tier, valid_ceiling):
                        restricted_milestones_count += 1
                        continue

                    raw_int_docs = json.loads(ms.get("internal_document_ids_json") or "[]")
                    has_internal_backing = bool(raw_int_docs)
                    raw_pub_links = json.loads(ms.get("public_evidence_links_json") or "[]")

                    # Filter public_evidence_links to permitted spans/docs only.
                    filtered_pub_links: List[Any] = []
                    for lnk in raw_pub_links:
                        if isinstance(lnk, dict):
                            sid = lnk.get("citation_span_id")
                            did = lnk.get("document_id")
                            if sid and sid not in permitted_spans:
                                continue
                            if did and did not in permitted_doc_map:
                                continue
                            filtered_pub_links.append(lnk)
                        elif isinstance(lnk, str):
                            if lnk.startswith("cit_") and lnk in permitted_spans:
                                filtered_pub_links.append(lnk)
                            elif lnk in permitted_doc_map:
                                filtered_pub_links.append(lnk)

                    if valid_ceiling == "PUBLIC_RELEASED":
                        # Dual-tier gate: physically strip internal_notes & internal_document_ids!
                        internal_notes_out = ""
                        internal_docs_out: List[str] = []
                        pub_approved = bool(ms.get("public_summary_approved"))
                        # Fail closed: unapproved public_summary is never exported to PUBLIC_RELEASED.
                        pub_summary_out = str(ms.get("public_summary") or "") if pub_approved else ""
                        if has_internal_backing and not pub_approved:
                            restricted_milestones_count += 1
                            continue
                    else:
                        internal_notes_out = str(ms.get("internal_notes") or "")
                        internal_docs_out = [d for d in raw_int_docs if d in permitted_doc_map]
                        pub_summary_out = str(ms.get("public_summary") or "")

                    permitted_milestone_ids.add(ms["milestone_id"])
                    bconn.execute(
                        """
                        INSERT INTO research_milestones (
                            milestone_id, title, report_number, fiscal_year, status,
                            transformation_horizon, research_pillar, plant_function, trl_level,
                            utility_partners_json, pi_authors_json, access_tier,
                            internal_notes, internal_document_ids_json,
                            public_summary, public_summary_approved, public_summary_approved_by,
                            public_summary_approved_at, public_evidence_links_json,
                            has_internal_backing, consortium_available, metadata_json,
                            created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            ms["milestone_id"], ms["title"], ms["report_number"], ms["fiscal_year"],
                            ms["status"], ms["transformation_horizon"], ms["research_pillar"],
                            ms["plant_function"], ms["trl_level"], ms["utility_partners_json"],
                            ms["pi_authors_json"], ms_tier, internal_notes_out,
                            json.dumps(internal_docs_out), pub_summary_out,
                            int(ms.get("public_summary_approved") or 0),
                            ms.get("public_summary_approved_by"),
                            ms.get("public_summary_approved_at"),
                            json.dumps(filtered_pub_links),
                            1 if has_internal_backing else 0,
                            int(ms.get("consortium_available") or 0),
                            ms.get("metadata_json") or "{}",
                            ms["created_at"], ms["updated_at"],
                        ),
                    )
                    fp = _sha256_bytes(
                        _canonical_json_bytes({
                            "title": ms["title"],
                            "status": ms["status"],
                            "trl_level": ms["trl_level"],
                            "horizon": ms["transformation_horizon"],
                            "public_summary": pub_summary_out,
                        })
                    )[:16]
                    exported_milestones_meta.append({
                        "milestone_id": ms["milestone_id"],
                        "title": ms["title"],
                        "report_number": ms["report_number"],
                        "status": ms["status"],
                        "trl_level": ms["trl_level"],
                        "fingerprint": fp,
                    })

            if _table_exists(snap, "milestone_deliverables"):
                for r in snap.execute("SELECT * FROM milestone_deliverables ORDER BY deliverable_id").fetchall():
                    row = dict(r)
                    tier = normalize_access_tier(row.get("access_tier"), fail_closed=True)
                    if not is_permitted(tier, valid_ceiling):
                        continue
                    if row["milestone_id"] not in permitted_milestone_ids:
                        continue
                    if row.get("document_id") and row["document_id"] not in permitted_doc_map:
                        continue
                    bconn.execute(
                        """
                        INSERT INTO milestone_deliverables (
                            deliverable_id, milestone_id, document_id, report_number, title,
                            deliverable_type, fiscal_year, status, access_tier, public_url
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["deliverable_id"], row["milestone_id"], row.get("document_id"),
                            row.get("report_number"), row["title"], row["deliverable_type"],
                            row.get("fiscal_year"), row["status"], tier, row.get("public_url"),
                        ),
                    )

            if _table_exists(snap, "milestone_value_metrics"):
                for r in snap.execute("SELECT * FROM milestone_value_metrics ORDER BY metric_id").fetchall():
                    row = dict(r)
                    tier = normalize_access_tier(row.get("access_tier"), fail_closed=True)
                    if not is_permitted(tier, valid_ceiling):
                        continue
                    if row["milestone_id"] not in permitted_milestone_ids:
                        continue
                    if row["citation_span_id"] not in permitted_spans or row["document_id"] not in permitted_doc_map:
                        continue
                    bconn.execute(
                        """
                        INSERT INTO milestone_value_metrics (
                            metric_id, milestone_id, metric_category, label, value_numeric,
                            unit, value_display, baseline_context, citation_span_id, document_id,
                            access_tier, verification_status, verified_by, verified_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["metric_id"], row["milestone_id"], row["metric_category"],
                            row["label"], row.get("value_numeric"), row.get("unit"),
                            row["value_display"], row.get("baseline_context") or "",
                            row["citation_span_id"], row["document_id"], tier,
                            row["verification_status"], row.get("verified_by"), row.get("verified_at"),
                        ),
                    )

            if _table_exists(snap, "milestone_persona_briefs"):
                for r in snap.execute("SELECT * FROM milestone_persona_briefs ORDER BY brief_id").fetchall():
                    row = dict(r)
                    tier = normalize_access_tier(row.get("access_tier"), fail_closed=True)
                    if not is_permitted(tier, valid_ceiling):
                        continue
                    if row["milestone_id"] not in permitted_milestone_ids:
                        continue
                    claims = json.loads(row.get("claims_json") or "[]")
                    # Drop any brief whose claims cite withheld spans (never partially rewrite unreviewed prose).
                    all_claim_spans = {
                        str(sid) for c in claims if isinstance(c, dict) for sid in (c.get("citation_span_ids") or [])
                    }
                    if not all_claim_spans.issubset(permitted_spans.keys()):
                        continue
                    if require_verified_briefs and row.get("verification_status") != "ENGINEER_VERIFIED":
                        continue
                    if claims:
                        checked = verify_claim_citations(
                            claims,
                            permitted_spans,
                            strict=strict_citations,
                            allowed_document_ids=set(permitted_doc_map.keys()),
                            superseded_document_ids=superseded_doc_ids,
                            require_human_verified=require_verified_briefs,
                        )
                        claims = checked["claims"]
                    bconn.execute(
                        """
                        INSERT INTO milestone_persona_briefs (
                            brief_id, milestone_id, persona, headline, summary_markdown,
                            claims_json, access_tier, verification_status, verified_by,
                            verified_at, model_fingerprint
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["brief_id"], row["milestone_id"], row["persona"],
                            row["headline"], row["summary_markdown"], json.dumps(claims),
                            tier, row["verification_status"], row.get("verified_by"),
                            row.get("verified_at"), row.get("model_fingerprint"),
                        ),
                    )

            if _table_exists(snap, "milestone_graph_edges"):
                for r in snap.execute("SELECT * FROM milestone_graph_edges ORDER BY edge_id").fetchall():
                    row = dict(r)
                    tier = normalize_access_tier(row.get("access_tier"), fail_closed=True)
                    if not is_permitted(tier, valid_ceiling):
                        continue
                    if (
                        row["source_milestone_id"] not in permitted_milestone_ids
                        or row["target_milestone_id"] not in permitted_milestone_ids
                    ):
                        continue
                    span_ids = [
                        s for s in json.loads(row.get("citation_span_ids_json") or "[]")
                        if s in permitted_spans
                    ]
                    bconn.execute(
                        """
                        INSERT INTO milestone_graph_edges (
                            edge_id, source_milestone_id, target_milestone_id, edge_type,
                            rationale, citation_span_ids_json, access_tier,
                            verification_status, verified_by, verified_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["edge_id"], row["source_milestone_id"], row["target_milestone_id"],
                            row["edge_type"], row.get("rationale") or "", json.dumps(span_ids),
                            tier, row["verification_status"], row.get("verified_by"), row.get("verified_at"),
                        ),
                    )

            if _table_exists(snap, "capability_matrix_entries"):
                for r in snap.execute("SELECT * FROM capability_matrix_entries ORDER BY entry_id").fetchall():
                    row = dict(r)
                    tier = normalize_access_tier(row.get("access_tier"), fail_closed=True)
                    if not is_permitted(tier, valid_ceiling):
                        continue
                    if row.get("milestone_id") and row["milestone_id"] not in permitted_milestone_ids:
                        continue
                    span_ids = [
                        s for s in json.loads(row.get("citation_span_ids_json") or "[]")
                        if s in permitted_spans
                    ]
                    bconn.execute(
                        """
                        INSERT INTO capability_matrix_entries (
                            entry_id, plant_problem, plant_function, research_pillar, milestone_id,
                            pilot_sites_json, maturity_stage, trl_level, open_gaps_json,
                            citation_span_ids_json, access_tier, verification_status,
                            verified_by, verified_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            row["entry_id"], row["plant_problem"], row.get("plant_function"),
                            row.get("research_pillar"), row.get("milestone_id"),
                            row.get("pilot_sites_json") or "[]", row["maturity_stage"],
                            row.get("trl_level"), row.get("open_gaps_json") or "[]",
                            json.dumps(span_ids), tier, row["verification_status"],
                            row.get("verified_by"), row.get("verified_at"),
                        ),
                    )

            # Write pack_meta inside bundle.db.
            model_desc = describe_model(info, permitted_docs)
            embedding_fingerprint = {
                "model": model_desc.get("model"),
                "provider": model_desc.get("provider"),
                "signature": model_desc.get("signature"),
                "dimension": vector_dim or model_desc.get("dimension"),
                "normalization": "l2",
                "metric": "inner_product",
                "vector_dtype": "float32",
                "fts_tokenizer_version": TOKENIZER_VERSION,
                "fts_weights": {"text": 1.0, "section_tokens": 2.0, "identifier_tokens": 3.0},
            }
            for k, v in (
                ("format", PACK_FORMAT),
                ("schema_version", PACK_SCHEMA_VERSION),
                ("bundle_version", bundle_version),
                ("collection_id", collection_id),
                ("collection_name", collection.get("name") or collection_id),
                ("ceiling", valid_ceiling),
                ("exported_at", exported_at),
                ("embedding_fingerprint", json.dumps(embedding_fingerprint, sort_keys=True)),
            ):
                bconn.execute("INSERT INTO pack_meta (key, value) VALUES (?, ?)", (k, str(v)))

            bconn.commit()
            bconn.execute("ANALYZE")
            bconn.execute("VACUUM")
            bconn.close()
        finally:
            snap.close()

        # Build versioned manifest.json + semantic diff against previous export.
        prev_manifest = _load_previous_snapshot(previous)
        manifest_docs = [
            {
                "document_id": d["document_id"],
                "filename": d["filename"],
                "title": paper_titles.get(d["document_id"]) or d["filename"],
                "content_sha256": doc_asset_info[d["document_id"]][0],
                "access_tier": d["effective_access_tier"],
                "superseded_by": d.get("superseded_by") if d.get("superseded_by") in permitted_doc_map else None,
                "asset_relpath": doc_asset_info[d["document_id"]][1],
                "preview_pages": len(doc_asset_info[d["document_id"]][2]),
            }
            for d in permitted_docs
        ]
        citation_index = {
            cid: {"document_id": sp["document_id"], "page_number": sp["page_number"]}
            for cid, sp in sorted(permitted_spans.items())
        }
        diff_block = _compute_manifest_diff(
            prev_manifest,
            current_docs=manifest_docs,
            current_milestones=exported_milestones_meta,
            current_citation_ids=set(permitted_spans.keys()),
            current_superseded_docs=superseded_doc_ids,
        )

        manifest: Dict[str, Any] = {
            "format": PACK_FORMAT,
            "schema_version": PACK_SCHEMA_VERSION,
            "bundle_version": bundle_version,
            "exported_at": exported_at,
            "exported_by": exported_by or "clio",
            "clio_version": _clio_version(),
            "ceiling": valid_ceiling,
            "collection": {
                "id": collection_id,
                "name": collection.get("name"),
                "description": collection.get("description") or "",
            },
            "embedding": embedding_fingerprint,
            "counts": {
                "documents": len(permitted_docs),
                "excluded_documents": len(excluded_docs),
                "chunks": len(permitted_chunks),
                "excluded_chunks": len(restricted_chunk_ids),
                "vectors": vector_count,
                "citation_spans": len(permitted_spans),
                "milestones": len(exported_milestones_meta),
                "excluded_milestones": restricted_milestones_count,
                "assets": len(seen_relpaths),
            },
            "documents": manifest_docs,
            "milestones_index": exported_milestones_meta,
            "citation_index": citation_index,
            "diff_from_previous": diff_block,
        }

        manifest_path = stage_dir / _MANIFEST_FILE
        manifest_path.write_bytes(_pretty_json_bytes(manifest))

        # Collect all staged files BEFORE attestation & pre-flight check.
        staged_files = sorted(
            p.relative_to(stage_dir).as_posix()
            for p in stage_dir.rglob("*")
            if p.is_file()
        )

        # HARD LEAKAGE PRE-FLIGHT GATE — aborts export if ANY violation is found!
        preflight_report = run_leakage_preflight(
            bundle_db_path,
            manifest,
            staged_files,
            ceiling=valid_ceiling,
            restricted_doc_ids=restricted_doc_ids,
            restricted_chunk_ids=restricted_chunk_ids,
            restricted_citation_ids=restricted_citation_ids,
            restricted_filenames=restricted_filenames,
            restricted_internal_notes=restricted_internal_notes,
            partially_redacted_doc_ids=docs_with_restricted_chunks,
            check_banners_on_public=check_banners_on_public,
        )

        # Compute SHA-256 inventory of every file and sign security_attestation.json.
        file_inventory: Dict[str, Dict[str, Any]] = {}
        for rel in staged_files:
            fp = stage_dir / rel
            file_inventory[rel] = {
                "sha256": _sha256_file(fp),
                "bytes": fp.stat().st_size,
            }

        attestation = build_security_attestation(
            bundle_version=bundle_version,
            collection_id=collection_id,
            ceiling=valid_ceiling,
            exported_at=exported_at,
            exported_by=exported_by,
            preflight_report=preflight_report,
            bundle_files=file_inventory,
            signing_key=signing_key,
            key_id=signing_key_id,
        )
        att_path = stage_dir / _ATTESTATION_FILE
        att_path.write_bytes(_pretty_json_bytes(attestation))

        # Write final .clio-pack archive atomically via temp file + rename.
        slug = re.sub(r"[^A-Za-z0-9_-]+", "-", (collection.get("name") or collection_id)).strip("-") or collection_id
        filename = f"{slug}-{valid_ceiling.lower()}-v{bundle_version}.clio-pack"
        if out_path is not None:
            target = Path(out_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_zip = target.parent / f".{target.name}.{uuid.uuid4().hex}.tmp"
        else:
            dest_dir = Path(settings.data_dir) / "tmp"
            dest_dir.mkdir(parents=True, exist_ok=True)
            target = dest_dir / f"pack-{uuid.uuid4().hex}.clio-pack"
            tmp_zip = dest_dir / f".pack-{uuid.uuid4().hex}.tmp"

        all_archive_files = sorted(
            p.relative_to(stage_dir).as_posix()
            for p in stage_dir.rglob("*")
            if p.is_file()
        )
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel in all_archive_files:
                src = stage_dir / rel
                # Already-compressed assets/previews/figures use ZIP_STORED for speed.
                comp = zipfile.ZIP_STORED if rel.startswith(("assets/", "previews/", "figures/")) else zipfile.ZIP_DEFLATED
                zf.write(src, rel, compress_type=comp)
        tmp_zip.replace(target)

        return {
            "pack_path": target,
            "filename": filename,
            "manifest": manifest,
            "attestation": attestation,
        }
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def preview_clio_pack(collection_id: str, *, ceiling: str) -> Dict[str, Any]:
    """Read-only dry-run survey of what a ``.clio-pack`` v2 compile would include and exclude."""
    from services.collection_bundle import _refuse_while_reindexing
    from services.collection_service import collection_service

    valid_ceiling = validate_ceiling(ceiling)
    collection = collection_service.get_collection(collection_id)
    if not collection:
        raise PackExportError(f"Collection '{collection_id}' not found", code="not_found")
    _refuse_while_reindexing(collection_id)

    indexes_dir = collection_service.get_indexes_path(collection_id)
    src_db = indexes_dir / "metadata.db"
    if not src_db.is_file():
        raise PackExportError("This collection has nothing indexed to export yet.", code="empty")

    conn = sqlite3.connect(src_db.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        all_docs = [dict(r) for r in conn.execute("SELECT * FROM documents ORDER BY filename, document_id").fetchall()]
        rev_by_doc: Dict[str, Dict[str, Any]] = {}
        if _table_exists(conn, "document_revisions"):
            for r in conn.execute("SELECT * FROM document_revisions").fetchall():
                rev_by_doc[r["document_id"]] = dict(r)
        for d in all_docs:
            rev = rev_by_doc.get(d["document_id"])
            if rev and rev.get("classification_tier"):
                d["classification_tier"] = rev["classification_tier"]

        permitted_docs, excluded_docs = partition_documents_by_ceiling(collection, all_docs, valid_ceiling)
        permitted_doc_map = {d["document_id"]: d for d in permitted_docs}

        tier_breakdown: Dict[str, int] = {t: 0 for t in ACCESS_TIERS}
        for d in (*permitted_docs, *excluded_docs):
            t = d.get("effective_access_tier") or "LAB_INTERNAL"
            tier_breakdown[t] = tier_breakdown.get(t, 0) + 1

        chunk_cols = {r[1] for r in conn.execute("PRAGMA table_info(chunks)").fetchall()}
        has_chunk_tier = "access_tier" in chunk_cols
        chunk_rows = conn.execute(
            f"SELECT chunk_id, document_id, {'access_tier' if has_chunk_tier else 'NULL AS access_tier'} FROM chunks"
        ).fetchall()

        chunks_included = 0
        chunks_excluded = 0
        partial_docs: Set[str] = set()
        for ch in chunk_rows:
            did = ch["document_id"]
            if did not in permitted_doc_map:
                chunks_excluded += 1
                continue
            ch_tier = effective_chunk_tier(permitted_doc_map[did]["effective_access_tier"], ch["access_tier"])
            if is_permitted(ch_tier, valid_ceiling):
                chunks_included += 1
            else:
                chunks_excluded += 1
                partial_docs.add(did)

        info: Dict[str, Any] = {}
        if _table_exists(conn, "index_info"):
            for k, v in conn.execute("SELECT key, value FROM index_info").fetchall():
                try:
                    info[k] = json.loads(v)
                except ValueError:
                    info[k] = v

        ms_included = 0
        ms_excluded = 0
        unapproved_dual_tier = 0
        ms_table = (
            "portfolio_milestones"
            if _table_exists(conn, "portfolio_milestones")
            else ("research_milestones" if _table_exists(conn, "research_milestones") else None)
        )
        if ms_table:
            for r in conn.execute(f"SELECT * FROM {ms_table}").fetchall():
                ms = dict(r)
                ms_tier = normalize_access_tier(ms.get("access_tier"), fail_closed=True)
                if not is_permitted(ms_tier, valid_ceiling):
                    ms_excluded += 1
                    continue
                has_internal = bool(json.loads(ms.get("internal_document_ids_json") or "[]"))
                if valid_ceiling == "PUBLIC_RELEASED" and has_internal and not ms.get("public_summary_approved"):
                    ms_excluded += 1
                    unapproved_dual_tier += 1
                    continue
                ms_included += 1

        verified_briefs = 0
        draft_briefs = 0
        if _table_exists(conn, "milestone_persona_briefs"):
            for r in conn.execute("SELECT access_tier, verification_status FROM milestone_persona_briefs").fetchall():
                if not is_permitted(normalize_access_tier(r["access_tier"], fail_closed=True), valid_ceiling):
                    continue
                if r["verification_status"] == "ENGINEER_VERIFIED":
                    verified_briefs += 1
                else:
                    draft_briefs += 1

        warnings: List[str] = []
        if partial_docs:
            warnings.append(
                f"{len(partial_docs)} permitted document(s) contain chunk-level restrictions above {valid_ceiling}; "
                "their raw source files will be withheld while permitted passages remain indexed."
            )
        if unapproved_dual_tier:
            warnings.append(
                f"{unapproved_dual_tier} dual-tier milestone(s) backed by internal working docs lack an approved "
                "public summary and will be excluded from PUBLIC_RELEASED."
            )
        if not permitted_docs and ms_included == 0:
            warnings.append(f"No documents or milestones are permitted at ceiling {valid_ceiling}.")

        return {
            "collection_id": collection_id,
            "collection_name": collection.get("name"),
            "ceiling": valid_ceiling,
            "access_tiers": list(ACCESS_TIERS),
            "documents_included": len(permitted_docs),
            "documents_excluded": len(excluded_docs),
            "chunks_included": chunks_included,
            "chunks_excluded": chunks_excluded,
            "partially_redacted_documents": len(partial_docs),
            "milestones_included": ms_included,
            "milestones_excluded": ms_excluded,
            "verified_briefs": verified_briefs,
            "draft_briefs": draft_briefs,
            "tier_breakdown": tier_breakdown,
            "embedding": describe_model(info, permitted_docs),
            "vectors_available": (indexes_dir / "faiss.index").is_file(),
            "sources_bytes": sum(
                int(d.get("file_size") or 0)
                for d in permitted_docs
                if d["document_id"] not in partial_docs
            ),
            "warnings": warnings,
        }
    finally:
        conn.close()

