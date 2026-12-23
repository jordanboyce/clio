"""Deterministic, classification- and revision-bounded evidence search (Clio Core).

Powers the ``search_evidence`` MCP tool and ``evaluate_change_impact`` cross-reference
queries. Enforces the 4-tier classification lattice (``PUBLIC`` < ``PROPRIETARY`` <
``EXPORT_CONTROLLED_810`` < ``SAFEGUARDS``) and active-revision filtering strictly at
the SQL pre-filter layer before dense or lexical retrieval ever executes.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Sequence

from services.traceability_store import normalize_classification_tier

logger = logging.getLogger(__name__)


def search_evidence(
    indexer: Any,
    *,
    query: str,
    collection_id: str = "default",
    doc_types: Optional[Sequence[str]] = None,
    active_revision_only: bool = True,
    classification_ceiling: str = "PUBLIC",
    top_k: int = 10,
) -> Dict[str, Any]:
    """Return ranked passages hydrated with exact doc SHA-256, section path, revision, and citation_id."""
    eff_tier, _ = normalize_classification_tier(classification_ceiling)
    meta_store = indexer.vector_store.metadata_store
    trace = meta_store.traceability
    k = max(1, min(int(top_k), 50))

    allowed = trace.filter_chunk_ids(
        active_revision_only=bool(active_revision_only),
        classification_ceiling=eff_tier,
        doc_types=doc_types,
    )
    if not allowed:
        return {
            "collection_id": collection_id,
            "query": query,
            "effective_classification_ceiling": eff_tier,
            "active_revision_only": bool(active_revision_only),
            "total_returned": 0,
            "results": [],
        }

    vs = indexer.vector_store
    fetch_k = min(max(k * 2, 16), len(allowed))
    raw_hits: List[Any] = []
    try:
        if vs.index is not None and vs.index.ntotal > 0 and indexer.embedding_service is not None:
            q_emb = indexer.embedding_service.embed_query(query)
            raw_hits = vs.search_hybrid(
                query=query,
                query_embedding=q_emb,
                top_k=fetch_k,
                allowed_chunk_ids=allowed,
            )
    except Exception as exc:  # noqa: BLE001 - fall back to weighted BM25 v4
        logger.debug("search_evidence fell back to BM25: %s", exc)

    if not raw_hits:
        bm25_hits = vs.bm25_index.search(query, top_k=fetch_k, allowed_chunk_ids=allowed)
        chunk_map = meta_store.get_chunks_by_chunk_ids([cid for cid, _ in bm25_hits])
        for cid, score in bm25_hits:
            chunk = chunk_map.get(cid)
            if chunk:
                raw_hits.append(
                    type("_Hit", (), {
                        "chunk_id": cid,
                        "document_id": chunk["document_id"],
                        "similarity_score": float(score),
                        "text": chunk["text"],
                        "page_number": chunk["page_number"],
                        "filename": chunk["filename"],
                    })()
                )

    reranker_scores: Dict[str, float] = {}
    try:
        from services.reranker import get_reranker

        reranker = get_reranker()
        if reranker and len(raw_hits) > 1:
            pairs = [(query, getattr(r, "text", "") or "") for r in raw_hits]
            r_scores = reranker.predict(pairs)
            for r, sc in zip(raw_hits, r_scores):
                reranker_scores[r.chunk_id] = float(sc)
            raw_hits = sorted(
                raw_hits,
                key=lambda r: reranker_scores.get(r.chunk_id, float(getattr(r, "similarity_score", 0.0))),
                reverse=True,
            )
    except Exception:  # noqa: BLE001 - reranker optional
        pass

    top_hits = raw_hits[:k]
    spans_by_chunk = trace.get_spans_by_chunk_ids([h.chunk_id for h in top_hits])

    results: List[Dict[str, Any]] = []
    for hit in top_hits:
        span = spans_by_chunk.get(hit.chunk_id)
        if not span:
            continue
        hybrid_score = round(float(getattr(hit, "similarity_score", 0.0) or 0.0), 4)
        rr_score = reranker_scores.get(hit.chunk_id)
        results.append({
            "citation_id": span["citation_id"],
            "document_id": span["document_id"],
            "chunk_id": span["chunk_id"],
            "filename": span.get("filename"),
            "doc_family_id": span.get("doc_family_id"),
            "doc_type": span.get("doc_type") or "general",
            "revision_label": span.get("revision_label"),
            "effective_date": span.get("effective_date"),
            "is_active_revision": span.get("is_active_revision", True),
            "superseded_by_doc_id": span.get("superseded_by"),
            "doc_sha256": span["doc_sha256"],
            "classification_tier": span.get("classification_tier") or "PUBLIC",
            "page_number": span["page_number"],
            "section_path": span.get("section_path"),
            "block_type": span.get("block_type") or "paragraph",
            "char_start": span["char_start"],
            "char_end": span["char_end"],
            "bbox": span.get("bbox"),
            "extracted_tags": span.get("extracted_tags") or [],
            "excerpt": span["excerpt_text"],
            "excerpt_sha256": span["excerpt_sha256"],
            "scores": {
                "hybrid": hybrid_score,
                "reranker": round(rr_score, 4) if rr_score is not None else None,
            },
        })

    return {
        "collection_id": collection_id,
        "query": query,
        "effective_classification_ceiling": eff_tier,
        "active_revision_only": bool(active_revision_only),
        "total_returned": len(results),
        "results": results,
    }
