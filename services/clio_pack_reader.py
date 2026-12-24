"""Zero-reindex read-only query engine over a mounted ``.clio-pack`` v2 bundle.

Used both for verification inside Clio and as the reference Python implementation
for downstream consumers (such as the Research Showcase Portal and Read-Only
Pathway MCP Server). Opens ``bundle.db`` strictly read-only (``?mode=ro&immutable=1``)
with zero re-indexing on deploy and provides:
  - Hybrid search (FTS5 weighted BM25 + Float32 dense cosine similarity + RRF/weighted fusion)
  - Deterministic retrieval-coverage & Research Gap scoring (``services.epistemic``)
  - Exact ``citation_span_id`` + PDF bounding-box evidence lookup
  - Zero-LLM Transformation Navigator matrix & persona-brief reads
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

from services.bm25_service import BM25Index
from services.clio_pack import verify_pack_attestation
from services.epistemic import score_retrieval_coverage
from services.vector_store import fuse_scores


class ClioPackReader:
    """Read-only mounted reader over an unpacked ``.clio-pack`` directory or zip archive."""

    def __init__(
        self,
        pack_path: Path,
        *,
        verify_attestation: bool = True,
        signing_key: Optional[str] = None,
        require_signed: bool = False,
    ):
        self.source_path = Path(pack_path)
        self._tmpdir: Optional[tempfile.TemporaryDirectory] = None

        if verify_attestation:
            check = verify_pack_attestation(
                self.source_path, signing_key=signing_key, require_signed=require_signed
            )
            if not check.get("valid"):
                raise ValueError(f"ClioPack attestation failed: {check.get('reason')}")
            self.attestation_check = check
        else:
            self.attestation_check = None

        if self.source_path.is_dir():
            self.root = self.source_path
        elif zipfile.is_zipfile(self.source_path):
            self._tmpdir = tempfile.TemporaryDirectory(prefix="clio-pack-mount-")
            self.root = Path(self._tmpdir.name)
            with zipfile.ZipFile(self.source_path, "r") as zf:
                zf.extractall(self.root)
        else:
            raise ValueError(f"Unsupported .clio-pack path: {self.source_path}")

        self.db_path = self.root / "bundle.db"
        self.manifest = json.loads((self.root / "manifest.json").read_text(encoding="utf-8"))
        self.attestation = json.loads((self.root / "security_attestation.json").read_text(encoding="utf-8"))
        self._conn = sqlite3.connect(
            self.db_path.resolve().as_uri() + "?mode=ro&immutable=1",
            uri=True,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._vectors_matrix: Optional[np.ndarray] = None
        self._vector_chunk_ids: List[str] = []

    def close(self) -> None:
        try:
            self._conn.close()
        finally:
            if self._tmpdir is not None:
                self._tmpdir.cleanup()
                self._tmpdir = None

    def __enter__(self) -> "ClioPackReader":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _ensure_vectors_loaded(self) -> Tuple[List[str], Optional[np.ndarray]]:
        if self._vectors_matrix is not None or self._vector_chunk_ids:
            return self._vector_chunk_ids, self._vectors_matrix
        rows = self._conn.execute(
            "SELECT chunk_id, dim, vector FROM chunk_vectors ORDER BY chunk_rowid"
        ).fetchall()
        if not rows:
            return [], None
        dim = int(rows[0]["dim"])
        cids = [r["chunk_id"] for r in rows]
        mat = np.vstack([
            np.frombuffer(r["vector"], dtype="<f4", count=dim) for r in rows
        ]).astype(np.float32, copy=False)
        self._vector_chunk_ids = cids
        self._vectors_matrix = mat
        return cids, mat

    def fts_search(self, query: str, *, limit: int = 20) -> Dict[str, float]:
        """Run weighted FTS5 BM25 search matching Clio's v4 multi-column weights."""
        tokens = BM25Index._index_terms(query or "")
        if not tokens:
            return {}
        fts_query = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in tokens[:24])
        rows = self._conn.execute(
            """
            SELECT c.chunk_id, bm25(chunks_fts, 1.0, 2.0, 3.0) AS rank_score
            FROM chunks_fts
            JOIN chunks c ON c.id = chunks_fts.rowid
            WHERE chunks_fts MATCH ?
            ORDER BY rank_score ASC
            LIMIT ?
            """,
            (fts_query, int(limit)),
        ).fetchall()
        if not rows:
            return {}
        # SQLite bm25() returns negative scores (more negative = better match).
        pos = {r["chunk_id"]: max(0.0, -float(r["rank_score"])) for r in rows}
        best = max(pos.values()) or 1.0
        return {cid: score / best for cid, score in pos.items()}

    def dense_search(self, query_vector: Sequence[float], *, limit: int = 20) -> Dict[str, float]:
        """Exact cosine similarity search over portable float32 blobs (zero FAISS needed)."""
        cids, mat = self._ensure_vectors_loaded()
        if mat is None or not cids:
            return {}
        q = np.asarray(query_vector, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(q))
        if norm > 0.0:
            q = q / norm
        if q.shape[0] != mat.shape[1]:
            raise ValueError(f"Query vector dim {q.shape[0]} != bundle dim {mat.shape[1]}")
        sims = mat @ q
        top_k = min(int(limit), len(cids))
        idx = np.argpartition(-sims, top_k - 1)[:top_k]
        idx = idx[np.argsort(-sims[idx])]
        return {cids[int(i)]: float(max(0.0, sims[int(i)])) for i in idx}

    def hybrid_search(
        self,
        query: str,
        *,
        query_vector: Optional[Sequence[float]] = None,
        top_k: int = 10,
        semantic_weight: float = 0.6,
        fusion: str = "sum",
    ) -> Dict[str, Any]:
        """Zero-reindex hybrid FTS5 + dense vector search with deterministic coverage/gap scoring."""
        kw_scores = self.fts_search(query, limit=max(top_k * 3, 30))
        sem_scores = self.dense_search(query_vector, limit=max(top_k * 3, 30)) if query_vector is not None else {}

        all_ids = list(dict.fromkeys([*sem_scores.keys(), *kw_scores.keys()]))
        if not all_ids:
            coverage = score_retrieval_coverage(query, [], ceiling=self.manifest.get("ceiling") or "PUBLIC_RELEASED")
            return {"query": query, "results": [], "coverage": coverage}

        eff_weight = semantic_weight if sem_scores else 0.0
        fused = fuse_scores(sem_scores, kw_scores, all_ids, semantic_weight=eff_weight, fusion=fusion)
        ranked_ids = sorted(fused, key=lambda cid: (-fused[cid], cid))[:top_k]

        marks = ",".join("?" for _ in ranked_ids)
        rows = self._conn.execute(
            f"""
            SELECT c.chunk_id, c.document_id, c.filename, c.page_number, c.chunk_index,
                   c.text, c.access_tier, c.citation_span_id, c.section_path, c.block_type,
                   c.char_start, c.char_end, c.bbox_json,
                   d.title, d.superseded_by, d.asset_relpath, d.content_sha256
            FROM chunks c
            JOIN documents d ON d.document_id = c.document_id
            WHERE c.chunk_id IN ({marks})
            """,
            ranked_ids,
        ).fetchall()
        by_cid = {r["chunk_id"]: dict(r) for r in rows}

        results: List[Dict[str, Any]] = []
        for cid in ranked_ids:
            row = by_cid.get(cid)
            if not row:
                continue
            results.append({
                **row,
                "bbox": json.loads(row["bbox_json"]) if row.get("bbox_json") else None,
                "score": round(float(fused[cid]), 4),
                "semantic_score": round(float(sem_scores.get(cid, 0.0)), 4),
                "keyword_score": round(float(kw_scores.get(cid, 0.0)), 4),
            })

        coverage = score_retrieval_coverage(
            query,
            results,
            ceiling=self.manifest.get("ceiling") or "PUBLIC_RELEASED",
        )
        return {
            "query": query,
            "ceiling": self.manifest.get("ceiling"),
            "results": results,
            "coverage": coverage,
        }

    def get_evidence_span(self, citation_span_id: str) -> Optional[Dict[str, Any]]:
        """Lookup a single ``citation_span`` with document asset & PDF bbox coordinates."""
        row = self._conn.execute(
            """
            SELECT s.*, d.filename, d.title, d.asset_relpath, d.preview_pages_json,
                   d.superseded_by, d.access_tier
            FROM citation_spans s
            JOIN documents d ON d.document_id = s.document_id
            WHERE s.citation_id = ?
            """,
            (citation_span_id,),
        ).fetchone()
        if not row:
            return None
        d = dict(row)
        d["bbox"] = json.loads(d["bbox_json"]) if d.get("bbox_json") else None
        d["extracted_tags"] = json.loads(d.get("extracted_tags_json") or "[]")
        d["preview_pages"] = json.loads(d.get("preview_pages_json") or "[]")
        return d

    def list_navigator_milestones(
        self,
        *,
        plant_function: Optional[str] = None,
        research_pillar: Optional[str] = None,
        transformation_horizon: Optional[str] = None,
        persona: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Instant Zero-LLM Transformation Navigator query joining persona briefs & value metrics."""
        clauses: List[str] = []
        params: List[Any] = []
        if plant_function:
            clauses.append("plant_function = ?")
            params.append(plant_function)
        if research_pillar:
            clauses.append("research_pillar = ?")
            params.append(research_pillar)
        if transformation_horizon:
            clauses.append("transformation_horizon = ?")
            params.append(transformation_horizon)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM research_milestones {where} ORDER BY COALESCE(fiscal_year, 0) DESC, title ASC",
            params,
        ).fetchall()

        out: List[Dict[str, Any]] = []
        for r in rows:
            ms = dict(r)
            mid = ms["milestone_id"]
            metrics = [
                dict(m)
                for m in self._conn.execute(
                    "SELECT * FROM milestone_value_metrics WHERE milestone_id = ? ORDER BY metric_category, label",
                    (mid,),
                ).fetchall()
            ]
            brief_sql = "SELECT * FROM milestone_persona_briefs WHERE milestone_id = ?"
            brief_params: List[Any] = [mid]
            if persona:
                brief_sql += " AND persona = ?"
                brief_params.append(persona.upper())
            briefs = []
            for b in self._conn.execute(brief_sql, brief_params).fetchall():
                bd = dict(b)
                bd["claims"] = json.loads(bd.pop("claims_json") or "[]")
                briefs.append(bd)

            out.append({
                "milestone_id": mid,
                "title": ms["title"],
                "report_number": ms["report_number"],
                "fiscal_year": ms["fiscal_year"],
                "status": ms["status"],
                "transformation_horizon": ms["transformation_horizon"],
                "research_pillar": ms["research_pillar"],
                "plant_function": ms["plant_function"],
                "trl_level": ms["trl_level"],
                "utility_partners": json.loads(ms["utility_partners_json"] or "[]"),
                "pi_authors": json.loads(ms["pi_authors_json"] or "[]"),
                "access_tier": ms["access_tier"],
                "public_summary": ms["public_summary"],
                "public_evidence_links": json.loads(ms["public_evidence_links_json"] or "[]"),
                "has_internal_backing": bool(ms["has_internal_backing"]),
                "consortium_available": bool(ms["consortium_available"]),
                "value_metrics": metrics,
                "persona_briefs": briefs,
            })
        return out
