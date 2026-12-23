"""10 CFR 50.59 / 50.69 Change Impact Cross-Reference Engine (``adapters/regulatory_nrc``).

Cross-references a proposed plant modification or procedure change against:
  1. Indexed Technical Specifications (``doc_type='tech_spec'``)
  2. Indexed UFSAR / Licensing Basis commitments (``doc_type IN ('ufsar', 'cfr', 'nureg', 'calc_note')``)
  3. Linked & tag-matched PRA entities in ``pra_entities`` (with importance metrics & workbench links)

Produces a strictly grounded, deterministic screening draft (``DRAFT_AI_PROPOSED``)
mapped to the 8 criteria of 10 CFR 50.59(c)(2) for human engineer review.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from adapters.pra_saphire.basis_linker import workbench_url_for_entity
from adapters.pra_saphire.registry_sync import ensure_pra_entities_schema
from services.evidence_search import search_evidence
from services.sqlite_utils import sqlite_connect
from services.traceability_store import normalize_classification_tier

CRITERIA_5059: List[Dict[str, str]] = [
    {"id": "50.59(c)(2)(i)", "prompt": "More than a minimal increase in frequency of occurrence of an accident previously evaluated in the UFSAR"},
    {"id": "50.59(c)(2)(ii)", "prompt": "More than a minimal increase in likelihood of occurrence of a malfunction of an SSC important to safety"},
    {"id": "50.59(c)(2)(iii)", "prompt": "More than a minimal increase in consequences of an accident previously evaluated in the UFSAR"},
    {"id": "50.59(c)(2)(iv)", "prompt": "More than a minimal increase in consequences of a malfunction of an SSC important to safety"},
    {"id": "50.59(c)(2)(v)", "prompt": "Possibility for an accident of a different type than any previously evaluated in the UFSAR"},
    {"id": "50.59(c)(2)(vi)", "prompt": "Possibility for a malfunction of an SSC important to safety with a different result"},
    {"id": "50.59(c)(2)(vii)", "prompt": "Result in a design basis limit for a fission product barrier (DBLFPB) being exceeded or altered"},
    {"id": "50.59(c)(2)(viii)", "prompt": "Result in a departure from a method of evaluation described in the UFSAR"},
]


def _find_impacted_pra_entities(
    db_path,
    *,
    target_system_tags: Sequence[str],
    impacted_doc_ids: Sequence[str],
    pra_project_id: Optional[str] = None,
    collection_id: str = "default",
) -> List[Dict[str, Any]]:
    import json

    clean_tags = [str(t).strip().upper() for t in target_system_tags if str(t).strip()]
    doc_ids = [str(d).strip() for d in impacted_doc_ids if str(d).strip()]
    if not clean_tags and not doc_ids:
        return []

    found: Dict[str, Dict[str, Any]] = {}
    with sqlite_connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        ensure_pra_entities_schema(conn)

        # 1. Direct tag / component / native_id match in pra_entities
        for tag in clean_tags:
            like = f"%{tag.lower()}%"
            proj_clause = "AND LOWER(project_id) = LOWER(?)" if pra_project_id else ""
            params: List[Any] = [tag, tag, like, like]
            if pra_project_id:
                params.append(pra_project_id)
            rows = conn.execute(
                f"""
                SELECT * FROM pra_entities
                WHERE (
                    UPPER(COALESCE(system_tag, '')) = ?
                    OR UPPER(COALESCE(component_tag, '')) = ?
                    OR LOWER(native_id) LIKE ?
                    OR LOWER(description) LIKE ?
                ) {proj_clause}
                LIMIT 100
                """,
                params,
            ).fetchall()
            for r in rows:
                d = dict(r)
                entry = found.setdefault(d["entity_id"], _format_pra_hit(d, collection_id))
                if f"tag:{tag}" not in entry["match_reasons"]:
                    entry["match_reasons"].append(f"tag:{tag}")

        # 2. Graph match via entity_evidence_links citing any impacted licensing/tech-spec document
        if doc_ids:
            marks = ",".join("?" for _ in doc_ids)
            proj_clause = "AND LOWER(pe.project_id) = LOWER(?)" if pra_project_id else ""
            params2: List[Any] = list(doc_ids)
            if pra_project_id:
                params2.append(pra_project_id)
            rows2 = conn.execute(
                f"""
                SELECT pe.*, l.citation_id, l.relation_type, l.lifecycle_state
                FROM pra_entities pe
                JOIN entity_evidence_links l ON l.entity_id = pe.entity_id
                WHERE l.source_document_id IN ({marks})
                  AND l.lifecycle_state != 'REJECTED'
                  {proj_clause}
                LIMIT 100
                """,
                params2,
            ).fetchall()
            for r in rows2:
                d = dict(r)
                entry = found.setdefault(d["entity_id"], _format_pra_hit(d, collection_id))
                reason = f"linked_citation:{d['citation_id']} ({d['lifecycle_state']})"
                if reason not in entry["match_reasons"]:
                    entry["match_reasons"].append(reason)

    items = list(found.values())
    items.sort(
        key=lambda e: (
            -(float((e.get("importance") or {}).get("fv") or 0.0)),
            -(float(e.get("mean_probability") or 0.0)),
            e["native_id"],
        )
    )
    return items


def _format_pra_hit(row: Dict[str, Any], collection_id: str) -> Dict[str, Any]:
    import json

    imp = json.loads(row["importance_json"]) if row.get("importance_json") else None
    return {
        "canonical_entity_id": row["entity_id"],
        "project_id": row["project_id"],
        "entity_type": row["entity_type"],
        "native_id": row["native_id"],
        "description": row.get("description") or "",
        "system_tag": row.get("system_tag"),
        "component_tag": row.get("component_tag"),
        "failure_mode": row.get("failure_mode"),
        "mean_probability": row.get("mean_probability"),
        "mission_time_hr": row.get("mission_time_hr"),
        "importance": imp,
        "match_reasons": [],
        "workbench_url": workbench_url_for_entity(row["project_id"], row["native_id"], collection_id=collection_id),
    }


def evaluate_change_impact(
    indexer: Any,
    *,
    proposed_change_text: str,
    target_system_tags: Sequence[str],
    collection_id: str = "default",
    pra_project_id: Optional[str] = None,
    classification_ceiling: str = "PUBLIC",
    top_k: int = 8,
) -> Dict[str, Any]:
    """Cross-reference a proposed change against Tech Specs, UFSAR/licensing docs, and PRA entities."""
    eff_tier, _ = normalize_classification_tier(classification_ceiling)
    tag_str = " ".join(str(t).strip() for t in target_system_tags if str(t).strip())
    combined_query = f"{tag_str} {proposed_change_text}".strip()

    ts_hits = search_evidence(
        indexer,
        query=combined_query,
        collection_id=collection_id,
        doc_types=["tech_spec"],
        active_revision_only=True,
        classification_ceiling=eff_tier,
        top_k=top_k,
    )["results"]

    ufsar_hits = search_evidence(
        indexer,
        query=combined_query,
        collection_id=collection_id,
        doc_types=["ufsar", "cfr", "nureg", "calc_note", "procedure", "general"],
        active_revision_only=True,
        classification_ceiling=eff_tier,
        top_k=top_k,
    )["results"]

    impacted_doc_ids = sorted({h["document_id"] for h in (*ts_hits, *ufsar_hits) if h.get("document_id")})
    pra_hits = _find_impacted_pra_entities(
        indexer.vector_store.metadata_store.db_path,
        target_system_tags=target_system_tags,
        impacted_doc_ids=impacted_doc_ids,
        pra_project_id=pra_project_id,
        collection_id=collection_id,
    )

    all_cits = [h["citation_id"] for h in (*ts_hits[:3], *ufsar_hits[:3])]
    pra_ids = [p["native_id"] for p in pra_hits[:5]]
    checklist = []
    for crit in CRITERIA_5059:
        relevant_pra = pra_ids if crit["id"] in ("50.59(c)(2)(i)", "50.59(c)(2)(ii)", "50.59(c)(2)(vi)") else []
        checklist.append({
            "criterion": crit["id"],
            "description": crit["prompt"],
            "lifecycle_state": "DRAFT_AI_PROPOSED",
            "requires_engineer_review": True,
            "supporting_citation_ids": all_cits,
            "related_pra_entities": relevant_pra,
        })

    return {
        "collection_id": collection_id,
        "effective_classification_ceiling": eff_tier,
        "lifecycle_state": "DRAFT_AI_PROPOSED",
        "notice": (
            "Preliminary automated cross-reference only (DRAFT_AI_PROPOSED). "
            "Qualified licensing and PRA engineers must independently verify all 10 CFR 50.59 / 50.69 determinations."
        ),
        "proposed_change_text": proposed_change_text,
        "target_system_tags": list(target_system_tags),
        "affected_tech_specs": ts_hits,
        "affected_ufsar_commitments": ufsar_hits,
        "affected_pra_entities": pra_hits,
        "screening_checklist_5059": checklist,
    }
