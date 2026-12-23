"""PRA-to-Evidence traceability linking: lookup, hybrid candidate discovery, and verified trace recording.

Implements the domain logic shared by the Workbench REST API (``api/workbench.py``)
and the expanded MCP engineering contract (``clio.lookup_pra_entity_basis``,
``clio.propose_basis_citations``, ``clio.record_verified_trace``).
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any, Dict, List, Optional, Sequence
from urllib.parse import quote

from adapters.pra_saphire.registry_sync import (
    FAILURE_MODE_EXPANSIONS,
    canonical_pra_entity_id,
    get_pra_entity,
    parse_event_tags,
)
from services import audit

logger = logging.getLogger(__name__)

_SCI_NUMBER_RE = re.compile(r"\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b")


def _extract_floats(text: str) -> List[float]:
    out: List[float] = []
    for m in _SCI_NUMBER_RE.finditer(text or ""):
        try:
            val = float(m.group(0))
            if math.isfinite(val):
                out.append(val)
        except ValueError:
            continue
    return out


def _numeric_consistency(
    entity_metadata: Dict[str, Any],
    excerpt_text: str,
) -> Dict[str, Any]:
    """Check whether the excerpt contains numbers close to the entity's mean probability or mission time."""
    nums = _extract_floats(excerpt_text)
    checks: Dict[str, Any] = {"matched": [], "status": "unchecked"}
    prob = entity_metadata.get("mean_probability")
    if prob is None:
        prob = entity_metadata.get("probability")
    mission = entity_metadata.get("mission_time_hr")
    if mission is None:
        mission = entity_metadata.get("mission_time")

    targets = []
    if prob is not None:
        try:
            targets.append(("mean_probability", float(prob), 0.15))
        except (TypeError, ValueError):
            pass
    if mission is not None:
        try:
            targets.append(("mission_time_hr", float(mission), 0.05))
        except (TypeError, ValueError):
            pass

    if not targets:
        return checks

    for label, target, rel_tol in targets:
        if target == 0:
            continue
        for val in nums:
            if math.isclose(val, target, rel_tol=rel_tol, abs_tol=1e-12):
                checks["matched"].append({"field": label, "entity_value": target, "excerpt_value": val})
                break

    checks["status"] = "numeric_match" if checks["matched"] else "no_numeric_match"
    return checks


def _build_candidate_query(entity_metadata: Dict[str, Any]) -> str:
    """Build a high-recall lexical+semantic query from PRA entity metadata."""
    parts: List[str] = []
    native_id = str(entity_metadata.get("native_id") or entity_metadata.get("entity_id") or "").strip()
    desc = str(entity_metadata.get("description") or "").strip()
    sys_tag = entity_metadata.get("system_tag")
    comp_tag = entity_metadata.get("component_tag")
    fm = entity_metadata.get("failure_mode")

    if not (sys_tag and comp_tag and fm) and native_id:
        p_sys, p_comp, p_fm = parse_event_tags(native_id, desc)
        sys_tag = sys_tag or p_sys
        comp_tag = comp_tag or p_comp
        fm = fm or p_fm

    if comp_tag:
        parts.append(str(comp_tag))
    if desc:
        parts.append(desc)
    elif native_id:
        parts.append(native_id)
    if fm:
        expansion = FAILURE_MODE_EXPANSIONS.get(str(fm).upper())
        if expansion and expansion.lower() not in desc.lower():
            parts.append(expansion)
    if entity_metadata.get("mission_time_hr") or entity_metadata.get("mission_time"):
        parts.append("mission time")
    if entity_metadata.get("mean_probability") or entity_metadata.get("probability"):
        parts.append("failure probability rate distribution")
    return " ".join(p for p in parts if p).strip() or native_id or "reliability data"


def _infer_relation_type(entity_metadata: Dict[str, Any], excerpt_text: str) -> str:
    low = (excerpt_text or "").lower()
    if entity_metadata.get("hep_method") or "human error" in low or "spar-h" in low or "operator action" in low:
        return "HRA_BASIS"
    if entity_metadata.get("ccf_group_id") or "common cause" in low or "alpha factor" in low:
        return "CCF_BASIS"
    if "mission time" in low or "24-hour" in low or "24 hour" in low:
        return "MISSION_TIME_BASIS"
    if "10 cfr" in low or "technical specification" in low or "ufsar" in low:
        return "LICENSING_COMMITMENT"
    return "PARAMETER_BASIS"


def workbench_url_for_entity(
    project_id: str,
    native_id: str,
    *,
    collection_id: str = "default",
    citation_id: Optional[str] = None,
) -> str:
    base = f"/workbench/pra/{quote(project_id, safe='')}/event/{quote(native_id, safe='')}"
    params = [f"c={quote(collection_id, safe='')}"]
    if citation_id:
        params.append(f"citation={quote(citation_id, safe='')}")
    return f"{base}?{'&'.join(params)}"


def lookup_pra_entity_basis(
    indexer: Any,
    *,
    project_id: str,
    entity_type: Optional[str],
    entity_id: str,
    collection_id: str = "default",
    include_candidates: bool = True,
    classification_ceiling: str = "SAFEGUARDS",
) -> Dict[str, Any]:
    """Return a PRA entity's facts, linked documentary evidence spans, and stale-revision warnings."""
    meta_store = indexer.vector_store.metadata_store
    entity = get_pra_entity(
        meta_store.db_path,
        project_id=project_id,
        native_id=entity_id,
        entity_type=entity_type,
    )
    if not entity:
        raise KeyError(f"PRA entity {project_id}/{entity_id} not found in collection {collection_id!r}")

    links = meta_store.traceability.list_links_for_entity(
        entity["entity_id"],
        include_candidates=include_candidates,
        classification_ceiling=classification_ceiling,
    )
    verified_count = sum(1 for l in links if l["lifecycle_state"] == "ENGINEER_VERIFIED")
    under_review_count = sum(1 for l in links if l["lifecycle_state"] == "UNDER_REVIEW")
    candidate_count = sum(1 for l in links if l["lifecycle_state"] == "DRAFT_AI_PROPOSED")
    stale_count = sum(1 for l in links if l["lifecycle_state"] == "SUPERSEDED_BY_DOC_UPDATE")

    if stale_count > 0:
        status_code = "STALE_BASIS_WARNING"
    elif verified_count > 0:
        status_code = "VERIFIED"
    elif under_review_count > 0:
        status_code = "UNDER_REVIEW"
    elif candidate_count > 0:
        status_code = "CANDIDATE_ONLY"
    else:
        status_code = "MISSING_BASIS"

    verifications = meta_store.traceability.list_verifications(entity_id=entity["entity_id"], limit=25)

    return {
        "collection_id": collection_id,
        "entity": {
            "canonical_entity_id": entity["entity_id"],
            "project_id": entity["project_id"],
            "source_document_id": entity["source_document_id"],
            "model_format": entity["model_format"],
            "entity_type": entity["entity_type"],
            "native_id": entity["native_id"],
            "description": entity["description"],
            "system_tag": entity["system_tag"],
            "component_tag": entity["component_tag"],
            "failure_mode": entity["failure_mode"],
            "calc_type": entity["calc_type"],
            "mean_probability": entity["mean_probability"],
            "failure_rate": entity["failure_rate"],
            "mission_time_hr": entity["mission_time_hr"],
            "distribution_type": entity["distribution_type"],
            "distribution_params": entity["distribution_params"],
            "ccf_group_id": entity["ccf_group_id"],
            "hep_method": entity["hep_method"],
            "importance": entity["importance"],
            "attributes": entity["attributes"],
        },
        "basis_summary": {
            "verified_count": verified_count,
            "under_review_count": under_review_count,
            "candidate_count": candidate_count,
            "stale_count": stale_count,
            "status": status_code,
        },
        "links": links,
        "verifications": verifications,
        "workbench_url": workbench_url_for_entity(
            entity["project_id"],
            entity["native_id"],
            collection_id=collection_id,
        ),
    }


def propose_basis_citations(
    indexer: Any,
    *,
    entity_metadata: Dict[str, Any],
    collection_id: str = "default",
    doc_types: Optional[Sequence[str]] = None,
    classification_ceiling: str = "SAFEGUARDS",
    persist_drafts: bool = False,
    top_k: int = 8,
    actor: str = "system:propose_basis_citations",
) -> Dict[str, Any]:
    """Run hybrid lexical+semantic+reranked search over active non-PRA evidence to propose candidate citations."""
    meta_store = indexer.vector_store.metadata_store
    trace = meta_store.traceability
    query_text = _build_candidate_query(entity_metadata)

    # Filter to active revisions within classification ceiling, excluding PRA model files themselves
    allowed = trace.filter_chunk_ids(
        active_revision_only=True,
        classification_ceiling=classification_ceiling,
        doc_types=doc_types,
    )
    # Exclude chunks from pra_model documents so we link PRA entities to documentary evidence
    pra_doc_ids = {
        d["document_id"]
        for d in meta_store.list_documents()
        if (d.get("source_format") or "").startswith("pra")
    }
    if pra_doc_ids and allowed:
        _, pra_chunk_ids = meta_store.get_chunk_refs_for_documents(list(pra_doc_ids))
        allowed = allowed - set(pra_chunk_ids)

    if not allowed:
        return {
            "query": query_text,
            "candidates": [],
            "persisted_count": 0,
        }

    # Execute hybrid (or keyword fallback when embeddings unavailable) search
    search_k = max(top_k * 2, 16)
    vs = indexer.vector_store
    raw_results = []
    try:
        if vs.index is not None and vs.index.ntotal > 0 and indexer.embedding_service is not None:
            q_emb = indexer.embedding_service.embed_query(query_text)
            raw_results = vs.search_hybrid(
                query=query_text,
                query_embedding=q_emb,
                top_k=search_k,
                allowed_chunk_ids=allowed,
            )
    except Exception as exc:  # noqa: BLE001 - fall back to BM25 keyword search
        logger.debug("Hybrid search fell back to BM25 for propose_basis_citations: %s", exc)

    if not raw_results:
        bm25_hits = vs.bm25_index.search(query_text, top_k=search_k, allowed_chunk_ids=allowed)
        chunk_map = meta_store.get_chunks_by_chunk_ids([cid for cid, _ in bm25_hits])
        for cid, score in bm25_hits:
            chunk = chunk_map.get(cid)
            if chunk:
                raw_results.append(
                    type("_Hit", (), {
                        "chunk_id": cid,
                        "document_id": chunk["document_id"],
                        "similarity_score": float(score),
                        "text": chunk["text"],
                        "page_number": chunk["page_number"],
                        "filename": chunk["filename"],
                    })()
                )

    # Optional local cross-encoder reranker if available
    reranker_scores: Dict[str, float] = {}
    try:
        from services.reranker import get_reranker
        reranker = get_reranker()
        if reranker and raw_results and len(raw_results) > 1:
            pairs = [(query_text, getattr(r, "text", "") or "") for r in raw_results]
            r_scores = reranker.predict(pairs)
            for r, sc in zip(raw_results, r_scores):
                reranker_scores[r.chunk_id] = float(sc)
            raw_results = sorted(
                raw_results,
                key=lambda r: reranker_scores.get(r.chunk_id, float(getattr(r, "similarity_score", 0.0))),
                reverse=True,
            )
    except Exception:  # noqa: BLE001 - reranker optional
        pass

    chunk_ids = [r.chunk_id for r in raw_results[:top_k]]
    spans_by_chunk = trace.get_spans_by_chunk_ids(chunk_ids)

    canonical_eid = entity_metadata.get("canonical_entity_id") or entity_metadata.get("entity_id")
    if canonical_eid and not str(canonical_eid).startswith("pra:") and entity_metadata.get("project_id"):
        canonical_eid = canonical_pra_entity_id(
            str(entity_metadata["project_id"]),
            str(entity_metadata.get("entity_type") or "BasicEvent"),
            str(entity_metadata.get("native_id") or canonical_eid),
        )

    candidates: List[Dict[str, Any]] = []
    persisted = 0
    for hit in raw_results[:top_k]:
        span = spans_by_chunk.get(hit.chunk_id)
        if not span:
            continue
        base_score = float(getattr(hit, "similarity_score", 0.0) or 0.0)
        rr_score = reranker_scores.get(hit.chunk_id)
        confidence = max(0.0, min(1.0, rr_score if rr_score is not None else base_score))
        num_check = _numeric_consistency(entity_metadata, span.get("excerpt_text") or "")
        if num_check["status"] == "numeric_match":
            confidence = min(1.0, confidence + 0.12)
        rel_type = _infer_relation_type(entity_metadata, span.get("excerpt_text") or "")

        link_id = None
        if persist_drafts and canonical_eid:
            try:
                link_row, _ = trace.upsert_evidence_link(
                    entity_id=str(canonical_eid),
                    citation_id=span["citation_id"],
                    relation_type=rel_type,
                    lifecycle_state="DRAFT_AI_PROPOSED",
                    actor=actor,
                    rationale=f"Proposed by Clio hybrid search for query: {query_text[:180]}",
                    confidence_score=round(confidence, 4),
                    reviewer_role="SYSTEM",
                )
                link_id = link_row["link_id"]
                persisted += 1
            except Exception as exc:  # noqa: BLE001
                logger.debug("Could not persist draft link for %s: %s", canonical_eid, exc)

        candidates.append({
            "link_id": link_id,
            "proposed_relation_type": rel_type,
            "confidence_score": round(confidence, 4),
            "numeric_check": num_check,
            "citation": {
                "citation_id": span["citation_id"],
                "document_id": span["document_id"],
                "chunk_id": span["chunk_id"],
                "filename": span.get("filename"),
                "source_format": span.get("source_format"),
                "doc_family_id": span.get("doc_family_id"),
                "doc_type": span.get("doc_type"),
                "revision_label": span.get("revision_label"),
                "effective_date": span.get("effective_date"),
                "is_active_revision": span.get("is_active_revision", True),
                "doc_sha256": span["doc_sha256"],
                "classification_tier": span.get("classification_tier") or "PUBLIC",
                "page_number": span["page_number"],
                "section_path": span.get("section_path"),
                "block_type": span.get("block_type"),
                "char_start": span["char_start"],
                "char_end": span["char_end"],
                "bbox": span.get("bbox"),
                "extracted_tags": span.get("extracted_tags") or [],
                "excerpt": span["excerpt_text"],
                "excerpt_sha256": span["excerpt_sha256"],
            },
        })

    # Sort numeric matches higher when scores are close
    candidates.sort(key=lambda c: c["confidence_score"], reverse=True)
    return {
        "query": query_text,
        "candidates": candidates,
        "persisted_count": persisted,
    }


def record_verified_trace(
    indexer: Any,
    *,
    entity_id: str,
    citation_id: str,
    reviewer_id: str,
    rationale: str,
    relation_type: str = "PARAMETER_BASIS",
    target_state: str = "ENGINEER_VERIFIED",
    reviewer_role: str = "PRA_ENGINEER",
    collection_id: str = "default",
) -> Dict[str, Any]:
    """Record an immutable human-in-the-loop verification transition for an entity-citation trace."""
    if not (reviewer_id or "").strip():
        raise ValueError("reviewer_id is required for verified trace records")
    if target_state == "ENGINEER_VERIFIED" and not (rationale or "").strip():
        raise ValueError("rationale is required when recording ENGINEER_VERIFIED status")

    meta_store = indexer.vector_store.metadata_store
    link_row, ver_rec = meta_store.traceability.upsert_evidence_link(
        entity_id=entity_id,
        citation_id=citation_id,
        relation_type=relation_type,
        lifecycle_state=target_state,
        actor=reviewer_id.strip(),
        rationale=rationale.strip(),
        reviewer_role=reviewer_role,
    )
    audit.record(
        "trace.verified",
        actor=reviewer_id.strip(),
        collection_id=collection_id,
        document_id=link_row["source_document_id"],
        target=entity_id,
        detail={
            "link_id": link_row["link_id"],
            "citation_id": citation_id,
            "relation_type": relation_type,
            "lifecycle_state": target_state,
            "verification_id": ver_rec["verification_id"] if ver_rec else None,
            "record_sha256": ver_rec["record_sha256"] if ver_rec else None,
        },
    )
    return {
        "link": link_row,
        "verification": ver_rec,
    }
