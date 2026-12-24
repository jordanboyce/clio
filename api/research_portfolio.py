"""REST endpoints for ``adapters/research_portfolio/`` and ceiling-gated ``.clio-pack`` v2 exports.

Routes live under ``/api/portfolio/{collection_id}/...`` and enforce Clio's
standard collection read/write/owner access controls plus audit logging.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from adapters.research_portfolio.store import ResearchPortfolioStore
from adapters.research_portfolio.synthesis import (
    build_capability_matrix,
    build_evolution_graph,
    generate_persona_briefs,
)
from adapters.research_portfolio.taxonomy import load_preset_taxonomy
from api.deps import require_collection_access
from middleware.user_context import get_current_user_id
from services import audit
from services.clio_pack import LeakageCheckFailedError, PackExportError, export_clio_pack
from services.collection_service import collection_service

router = APIRouter(prefix="/api/portfolio", tags=["research_portfolio"])


def _store(collection_id: str) -> ResearchPortfolioStore:
    col = collection_service.get_collection(collection_id)
    if not col:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Collection '{collection_id}' not found")
    db_path = collection_service.get_indexes_path(collection_id) / "metadata.db"
    if not db_path.is_file():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Collection is not initialized yet")
    return ResearchPortfolioStore(db_path)


class TaxonomyPresetRequest(BaseModel):
    preset: Optional[str] = None
    config: Optional[Dict[str, Any]] = None


class MilestoneUpsertRequest(BaseModel):
    milestone_id: Optional[str] = None
    title: str = Field(..., min_length=1)
    report_number: Optional[str] = None
    fiscal_year: Optional[int] = None
    status: str = "PLANNED"
    transformation_horizon: Optional[str] = None
    research_pillar: Optional[str] = None
    plant_function: Optional[str] = None
    trl_level: Optional[int] = Field(None, ge=1, le=9)
    utility_partners: List[str] = Field(default_factory=list)
    pi_authors: List[str] = Field(default_factory=list)
    access_tier: str = "LAB_INTERNAL"
    internal_notes: str = ""
    internal_document_ids: List[str] = Field(default_factory=list)
    public_summary: str = ""
    public_evidence_links: List[Any] = Field(default_factory=list)
    consortium_available: bool = False
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ApprovePublicSummaryRequest(BaseModel):
    public_summary: Optional[str] = None
    public_evidence_links: Optional[List[Any]] = None
    consortium_available: Optional[bool] = None
    approved_by: Optional[str] = None


class DeliverableRequest(BaseModel):
    deliverable_id: Optional[str] = None
    title: str = Field(..., min_length=1)
    document_id: Optional[str] = None
    report_number: Optional[str] = None
    deliverable_type: str = "technical_report"
    fiscal_year: Optional[int] = None
    status: str = "PUBLISHED"
    access_tier: str = "LAB_INTERNAL"
    public_url: Optional[str] = None


class ValueMetricRequest(BaseModel):
    metric_id: Optional[str] = None
    metric_category: str = "OM_COST_REDUCTION"
    label: str = Field(..., min_length=1)
    value_numeric: Optional[float] = None
    unit: Optional[str] = None
    value_display: str = Field(..., min_length=1)
    baseline_context: str = ""
    citation_span_id: str = Field(..., min_length=1)
    access_tier: Optional[str] = None
    verification_status: str = "DRAFT_AI_PROPOSED"


class VerifyBriefRequest(BaseModel):
    target_state: str = "ENGINEER_VERIFIED"
    reviewer_id: Optional[str] = None


class PackExportRequest(BaseModel):
    ceiling: str = Field(..., description="REQUIRED access ceiling: PUBLIC_RELEASED .. EXPORT_CONTROLLED")
    bundle_version: str = "2.0.0"
    include_sources: bool = True
    render_previews: bool = True
    strict_citations: bool = True
    require_verified_briefs: bool = False


class AccessTierUpdateRequest(BaseModel):
    access_tier: Optional[str] = Field(
        None,
        description="5-tier access ceiling label (PUBLIC_RELEASED .. EXPORT_CONTROLLED) or null to inherit.",
    )


@router.get("/{collection_id}/overview", summary="Full Research Portfolio workbench payload for UI")
def get_portfolio_overview(
    collection_id: str,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    import sqlite3

    from services.access_tiers import ACCESS_TIERS, ACCESS_TIER_LABELS, effective_document_tier, ensure_access_tier_columns

    require_collection_access(collection_id, user_id, write=False)
    col = collection_service.get_collection(collection_id)
    store = _store(collection_id)
    taxonomy = store.get_active_taxonomy()
    milestones = store.list_milestones()
    deliverables = store.list_deliverables()
    metrics = store.list_value_metrics()
    briefs = store.list_persona_briefs()
    edges = store.list_graph_edges()
    cap_entries = store.list_capability_matrix()

    del_by_ms: Dict[str, List[Dict[str, Any]]] = {}
    for d in deliverables:
        del_by_ms.setdefault(d["milestone_id"], []).append(d)
    met_by_ms: Dict[str, List[Dict[str, Any]]] = {}
    for m in metrics:
        met_by_ms.setdefault(m["milestone_id"], []).append(m)
    brf_by_ms: Dict[str, List[Dict[str, Any]]] = {}
    for b in briefs:
        brf_by_ms.setdefault(b["milestone_id"], []).append(b)

    enriched_milestones = [
        {
            **ms,
            "deliverables": del_by_ms.get(ms["milestone_id"], []),
            "value_metrics": met_by_ms.get(ms["milestone_id"], []),
            "persona_briefs": brf_by_ms.get(ms["milestone_id"], []),
        }
        for ms in milestones
    ]

    docs: List[Dict[str, Any]] = []
    spans: List[Dict[str, Any]] = []
    with sqlite3.connect(store.db_path) as conn:
        conn.row_factory = sqlite3.Row
        ensure_access_tier_columns(conn)
        for r in conn.execute(
            "SELECT document_id, filename, num_pages, num_chunks, source_format, sensitivity, "
            "classification, access_tier, superseded_by, policy_status FROM documents ORDER BY filename"
        ).fetchall():
            d = dict(r)
            d["effective_access_tier"] = effective_document_tier(col, d)
            docs.append(d)
        has_spans = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='citation_spans'"
        ).fetchone()
        if has_spans:
            for r in conn.execute(
                "SELECT citation_id, document_id, page_number, section_path, substr(excerpt_text, 1, 180) AS snippet "
                "FROM citation_spans ORDER BY document_id, page_number, char_start LIMIT 500"
            ).fetchall():
                spans.append(dict(r))

    return {
        "collection_id": collection_id,
        "taxonomy": taxonomy,
        "access_tiers": [{"id": t, "label": ACCESS_TIER_LABELS[t]} for t in ACCESS_TIERS],
        "milestones": enriched_milestones,
        "graph_edges": edges,
        "capability_matrix": cap_entries,
        "documents": docs,
        "citation_spans": spans,
    }


@router.patch(
    "/{collection_id}/documents/{document_id}/access-tier",
    summary="Assign or clear a document's 5-tier access_tier label",
)
def set_document_access_tier_endpoint(
    collection_id: str,
    document_id: str,
    body: AccessTierUpdateRequest,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    from services.metadata_store import MetadataStore

    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    ms = MetadataStore(store.db_path)
    try:
        updated = ms.set_document_access_tier(document_id, body.access_tier)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Document '{document_id}' not found")
    audit.record(
        "document.access_tier",
        actor=user_id,
        collection_id=collection_id,
        document_id=document_id,
        detail={"access_tier": body.access_tier},
    )
    return {"document_id": document_id, "access_tier": body.access_tier}


@router.get(
    "/{collection_id}/export/pack/preview",
    summary="Dry-run preview of a ceiling-gated .clio-pack v2 export",
)
def preview_pack_endpoint(
    collection_id: str,
    ceiling: str = Query("PUBLIC_RELEASED", description="Access ceiling to preview"),
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    from services.clio_pack import preview_clio_pack

    require_collection_access(collection_id, user_id, owner=True)
    try:
        return preview_clio_pack(collection_id, ceiling=ceiling)
    except PackExportError as exc:
        code = status.HTTP_404_NOT_FOUND if exc.code == "not_found" else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.get("/{collection_id}/taxonomy", summary="Get active research portfolio taxonomy")
def get_taxonomy(collection_id: str, user_id: str = Depends(get_current_user_id)) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=False)
    store = _store(collection_id)
    return {"collection_id": collection_id, "taxonomy": store.get_active_taxonomy()}


@router.put("/{collection_id}/taxonomy", summary="Configure research portfolio taxonomy from preset or JSON")
def set_taxonomy(
    collection_id: str,
    body: TaxonomyPresetRequest,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    try:
        cfg = body.config if body.config is not None else load_preset_taxonomy(body.preset or "lwrs_plant_optimization")
        saved = store.set_taxonomy(cfg)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"collection_id": collection_id, "taxonomy": saved}


@router.get("/{collection_id}/milestones", summary="List research milestones with optional matrix filters")
def list_milestones(
    collection_id: str,
    research_pillar: Optional[str] = Query(None),
    plant_function: Optional[str] = Query(None),
    transformation_horizon: Optional[str] = Query(None),
    status_filter: Optional[str] = Query(None, alias="status"),
    fiscal_year: Optional[int] = Query(None),
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=False)
    store = _store(collection_id)
    items = store.list_milestones(
        research_pillar=research_pillar,
        plant_function=plant_function,
        transformation_horizon=transformation_horizon,
        status=status_filter,
        fiscal_year=fiscal_year,
    )
    return {"collection_id": collection_id, "count": len(items), "milestones": items}


@router.post("/{collection_id}/milestones", status_code=201, summary="Create or update a dual-tier ResearchMilestone")
def upsert_milestone(
    collection_id: str,
    body: MilestoneUpsertRequest,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    try:
        saved = store.upsert_milestone(**body.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return saved


@router.post(
    "/{collection_id}/milestones/{milestone_id}/approve-public",
    summary="Approve a milestone's public_summary & public_evidence_links for PUBLIC_RELEASED export",
)
def approve_milestone_public(
    collection_id: str,
    milestone_id: str,
    body: ApprovePublicSummaryRequest,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    reviewer = str(user_id or body.approved_by or "local-reviewer")
    try:
        return store.approve_public_summary(
            milestone_id,
            approved_by=reviewer,
            public_summary=body.public_summary,
            public_evidence_links=body.public_evidence_links,
            consortium_available=body.consortium_available,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/{collection_id}/milestones/{milestone_id}/deliverables", status_code=201)
def add_deliverable(
    collection_id: str,
    milestone_id: str,
    body: DeliverableRequest,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    try:
        return store.add_deliverable(milestone_id=milestone_id, **body.model_dump())
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/{collection_id}/milestones/{milestone_id}/metrics", status_code=201)
def add_value_metric(
    collection_id: str,
    milestone_id: str,
    body: ValueMetricRequest,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    try:
        return store.add_value_metric(
            milestone_id=milestone_id,
            verified_by=str(user_id or "local-reviewer") if body.verification_status == "ENGINEER_VERIFIED" else None,
            **body.model_dump(),
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/{collection_id}/milestones/{milestone_id}/briefs/synthesize")
def synthesize_persona_briefs(
    collection_id: str,
    milestone_id: str,
    target_access_tier: Optional[str] = Query(None),
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    col = collection_service.get_collection(collection_id)
    try:
        briefs = generate_persona_briefs(
            store.db_path,
            milestone_id,
            collection=col,
            target_access_tier=target_access_tier,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return {"milestone_id": milestone_id, "briefs": briefs}


@router.post("/{collection_id}/briefs/{brief_id}/verify")
def verify_persona_brief(
    collection_id: str,
    brief_id: str,
    body: VerifyBriefRequest,
    user_id: str = Depends(get_current_user_id),
) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    reviewer = str(user_id or body.reviewer_id or "local-reviewer")
    try:
        return store.verify_persona_brief(brief_id, reviewer_id=reviewer, target_state=body.target_state)
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post("/{collection_id}/graph/build")
def build_graph(collection_id: str, user_id: str = Depends(get_current_user_id)) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    col = collection_service.get_collection(collection_id)
    edges = build_evolution_graph(store.db_path, collection=col)
    return {"collection_id": collection_id, "count": len(edges), "edges": edges}


@router.post("/{collection_id}/capability-matrix/build")
def build_matrix(collection_id: str, user_id: str = Depends(get_current_user_id)) -> Dict[str, Any]:
    require_collection_access(collection_id, user_id, write=True)
    store = _store(collection_id)
    col = collection_service.get_collection(collection_id)
    entries = build_capability_matrix(store.db_path, collection=col)
    return {"collection_id": collection_id, "count": len(entries), "entries": entries}


@router.post("/{collection_id}/export/pack", summary="Compile and download a ceiling-gated .clio-pack v2 bundle")
def export_pack_endpoint(
    collection_id: str,
    body: PackExportRequest,
    background_tasks: BackgroundTasks,
    user_id: str = Depends(get_current_user_id),
):
    require_collection_access(collection_id, user_id, owner=True)
    try:
        res = export_clio_pack(
            collection_id,
            ceiling=body.ceiling,
            bundle_version=body.bundle_version,
            exported_by=str(user_id or "api"),
            include_sources=body.include_sources,
            render_previews=body.render_previews,
            strict_citations=body.strict_citations,
            require_verified_briefs=body.require_verified_briefs,
        )
    except LeakageCheckFailedError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": str(exc), "findings": exc.findings},
        )
    except PackExportError as exc:
        code = status.HTTP_404_NOT_FOUND if exc.code == "not_found" else status.HTTP_400_BAD_REQUEST
        raise HTTPException(status_code=code, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    pack_path = res["pack_path"]
    audit.record(
        "collection.clio_pack_export",
        actor=user_id,
        collection_id=collection_id,
        detail={
            "ceiling": body.ceiling,
            "bundle_version": body.bundle_version,
            "counts": res["manifest"]["counts"],
            "attestation_digest": res["attestation"]["signature"]["canonical_digest_sha256"],
        },
    )
    background_tasks.add_task(lambda p: os.path.exists(p) and os.unlink(p), str(pack_path))
    return FileResponse(
        path=str(pack_path),
        media_type="application/octet-stream",
        filename=res["filename"],
    )
