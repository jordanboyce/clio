"""Engineering Workbench REST endpoints: PRA entity traceability, candidate discovery,
immutable verification records, and deterministic citation-span inspection.

Routes live under ``/api/workbench`` and enforce the same collection read/write
access controls and ``ENABLE_PRA`` toggle as ``api/pra.py``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Dict, List, Literal, Optional, Set
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, Field

from api.deps import get_indexer, require_collection_access
from middleware.user_context import get_request_identity, get_request_user
from adapters.pra_saphire import basis_linker, registry_sync

logger = logging.getLogger(__name__)


def _pra_on() -> None:
    from config import settings

    if not settings.enable_pra:
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(prefix="/api/workbench", tags=["workbench"])


def _indexer(collection_id: str):
    try:
        return get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


def _require_write(collection_id: str) -> None:
    from config import settings

    if settings.private_collections:
        require_collection_access(collection_id, get_request_user(), write=True)


def _current_reviewer(explicit: Optional[str]) -> str:
    verified = get_request_identity() or get_request_user()
    if verified:
        return str(verified)
    if explicit and explicit.strip():
        return explicit.strip()
    return "local-engineer"


class ProposeCitationsRequest(BaseModel):
    collection_id: str = "default"
    doc_types: Optional[List[str]] = None
    classification_ceiling: str = "SAFEGUARDS"
    persist_drafts: bool = True
    top_k: int = Field(8, ge=1, le=25)


class VerifyTraceRequest(BaseModel):
    collection_id: str = "default"
    entity_id: str = Field(..., min_length=1)
    citation_id: str = Field(..., min_length=1)
    relation_type: str = "PARAMETER_BASIS"
    target_state: Literal["UNDER_REVIEW", "ENGINEER_VERIFIED", "REJECTED"] = "ENGINEER_VERIFIED"
    rationale: str = ""
    reviewer_id: Optional[str] = None
    reviewer_role: str = "PRA_ENGINEER"


@router.get("/pra/projects", dependencies=[Depends(_pra_on)], summary="List PRA projects with basis counts")
def list_pra_projects(collection_id: str = "default") -> Dict[str, Any]:
    indexer = _indexer(collection_id)
    projects = registry_sync.list_pra_projects(indexer.vector_store.metadata_store.db_path)
    return {"collection_id": collection_id, "projects": projects}


@router.get(
    "/pra/{project_id}/entities",
    dependencies=[Depends(_pra_on)],
    summary="List PRA entities for the workbench tree browser",
)
def list_pra_entities(
    project_id: str,
    collection_id: str = "default",
    status_filter: Optional[Literal["all", "missing", "stale", "verified", "under_review"]] = Query(
        None, alias="status"
    ),
    entity_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    limit: int = Query(500, ge=1, le=2000),
) -> Dict[str, Any]:
    indexer = _indexer(collection_id)
    types = [t.strip() for t in entity_type.split(",") if t.strip()] if entity_type else None
    sf = None if (not status_filter or status_filter == "all") else status_filter
    entities = registry_sync.list_pra_entities(
        indexer.vector_store.metadata_store.db_path,
        project_id=project_id,
        entity_types=types,
        status_filter=sf,
        query=q,
        limit=limit,
    )
    return {
        "collection_id": collection_id,
        "project_id": project_id,
        "count": len(entities),
        "entities": entities,
    }


@router.get(
    "/pra/{project_id}/entities/{native_id:path}/basis",
    dependencies=[Depends(_pra_on)],
    summary="Get full entity basis, evidence links, and stale-revision warnings",
)
def get_pra_entity_basis(
    project_id: str,
    native_id: str,
    collection_id: str = "default",
    entity_type: Optional[str] = Query(None),
    include_candidates: bool = Query(True),
    classification_ceiling: str = Query("SAFEGUARDS"),
) -> Dict[str, Any]:
    indexer = _indexer(collection_id)
    try:
        return basis_linker.lookup_pra_entity_basis(
            indexer,
            project_id=project_id,
            entity_type=entity_type,
            entity_id=native_id,
            collection_id=collection_id,
            include_candidates=include_candidates,
            classification_ceiling=classification_ceiling,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


@router.get(
    "/pra/{project_id}/entities/{native_id:path}/bundle",
    dependencies=[Depends(_pra_on)],
    summary="Export an immutable SHA-256-sealed verification bundle (JSON, Markdown, or offline PDF)",
)
def export_pra_entity_bundle(
    project_id: str,
    native_id: str,
    collection_id: str = "default",
    fmt: Literal["json", "md", "pdf"] = Query("json", alias="format"),
    entity_type: Optional[str] = Query(None),
    include_candidates: bool = Query(True),
    classification_ceiling: str = Query("SAFEGUARDS"),
) -> Response:
    import json as _json
    from config import settings
    from services.evidence_packet import (
        build_verification_bundle,
        render_bundle_markdown,
        render_bundle_pdf,
    )

    indexer = _indexer(collection_id)
    try:
        basis = basis_linker.lookup_pra_entity_basis(
            indexer,
            project_id=project_id,
            entity_type=entity_type,
            entity_id=native_id,
            collection_id=collection_id,
            include_candidates=include_candidates,
            classification_ceiling=classification_ceiling,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))

    chain = indexer.vector_store.metadata_store.traceability.verify_audit_chain()
    bundle = build_verification_bundle(
        bundle_kind="pra_entity_basis",
        collection=collection_id,
        entity=basis.get("entity"),
        basis_summary=basis.get("basis_summary"),
        links=basis.get("links"),
        verifications=basis.get("verifications"),
        audit_chain=chain,
        prompt_model_meta={
            "embedding_model": getattr(settings, "embedding_model", ""),
            "reranker_model": getattr(settings, "reranker_model", ""),
        },
        deployment_profile=getattr(settings, "deployment_profile", ""),
        exported_by=_current_reviewer(None),
    )

    safe_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{project_id}-{native_id}-verification").strip("_") or "verification"
    if fmt == "pdf":
        pdf_bytes = render_bundle_pdf(bundle)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{safe_stem}.pdf"'},
        )
    if fmt == "md":
        md_text = render_bundle_markdown(bundle)
        return Response(
            content=md_text.encode("utf-8"),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{safe_stem}.md"'},
        )
    json_bytes = _json.dumps(bundle, indent=2, ensure_ascii=False).encode("utf-8")
    return Response(
        content=json_bytes,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{safe_stem}.json"'},
    )


@router.post(
    "/pra/{project_id}/entities/{native_id:path}/propose",
    dependencies=[Depends(_pra_on)],
    summary="Discover candidate documentary basis citations for a PRA entity",
)
def propose_entity_basis(
    project_id: str,
    native_id: str,
    body: ProposeCitationsRequest,
    entity_type: Optional[str] = Query(None),
) -> Dict[str, Any]:
    indexer = _indexer(body.collection_id)
    if body.persist_drafts:
        _require_write(body.collection_id)
    entity = registry_sync.get_pra_entity(
        indexer.vector_store.metadata_store.db_path,
        project_id=project_id,
        native_id=native_id,
        entity_type=entity_type,
    )
    if not entity:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"PRA entity {project_id}/{native_id} not found",
        )
    result = basis_linker.propose_basis_citations(
        indexer,
        entity_metadata={
            "canonical_entity_id": entity["entity_id"],
            "project_id": entity["project_id"],
            "entity_type": entity["entity_type"],
            "native_id": entity["native_id"],
            "description": entity["description"],
            "system_tag": entity["system_tag"],
            "component_tag": entity["component_tag"],
            "failure_mode": entity["failure_mode"],
            "mean_probability": entity["mean_probability"],
            "mission_time_hr": entity["mission_time_hr"],
            "ccf_group_id": entity["ccf_group_id"],
            "hep_method": entity["hep_method"],
        },
        collection_id=body.collection_id,
        doc_types=body.doc_types,
        classification_ceiling=body.classification_ceiling,
        persist_drafts=body.persist_drafts,
        top_k=body.top_k,
    )
    return {
        "collection_id": body.collection_id,
        "project_id": project_id,
        "entity_id": entity["entity_id"],
        "native_id": entity["native_id"],
        **result,
    }


@router.post("/traces/verify", summary="Record an immutable human-in-the-loop verification trace")
def verify_trace(body: VerifyTraceRequest) -> Dict[str, Any]:
    _require_write(body.collection_id)
    indexer = _indexer(body.collection_id)
    reviewer = _current_reviewer(body.reviewer_id)
    try:
        return basis_linker.record_verified_trace(
            indexer,
            entity_id=body.entity_id,
            citation_id=body.citation_id,
            reviewer_id=reviewer,
            rationale=body.rationale,
            relation_type=body.relation_type,
            target_state=body.target_state,
            reviewer_role=body.reviewer_role,
            collection_id=body.collection_id,
        )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))


@router.get("/citations/{citation_id}", summary="Inspect a deterministic citation span with PDF coordinates")
def get_citation_span(citation_id: str, collection_id: str = "default") -> Dict[str, Any]:
    indexer = _indexer(collection_id)
    span = indexer.vector_store.metadata_store.traceability.get_citation_span(citation_id)
    if not span:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Citation span {citation_id!r} not found",
        )
    return {"collection_id": collection_id, "citation": span}


@router.get("/audit/verify-chain", summary="Verify the SHA-256 hash chain of audit_verifications")
def verify_audit_chain(collection_id: str = "default") -> Dict[str, Any]:
    indexer = _indexer(collection_id)
    result = indexer.vector_store.metadata_store.traceability.verify_audit_chain()
    return {"collection_id": collection_id, **result}


class ChangeImpactRequest(BaseModel):
    collection_id: str = "default"
    proposed_change_text: str = Field(..., min_length=1)
    target_system_tags: List[str] = Field(default_factory=list)
    pra_project_id: Optional[str] = None
    classification_ceiling: str = "SAFEGUARDS"
    top_k: int = Field(8, ge=1, le=20)


@router.post(
    "/change-impact",
    dependencies=[Depends(_pra_on)],
    summary="Cross-reference a proposed change against Tech Specs, UFSAR, and PRA entities",
)
def post_change_impact(body: ChangeImpactRequest) -> Dict[str, Any]:
    from adapters.regulatory_nrc.change_impact import evaluate_change_impact

    indexer = _indexer(body.collection_id)
    return evaluate_change_impact(
        indexer,
        proposed_change_text=body.proposed_change_text,
        target_system_tags=body.target_system_tags,
        collection_id=body.collection_id,
        pra_project_id=body.pra_project_id,
        classification_ceiling=body.classification_ceiling,
        top_k=body.top_k,
    )


@router.get(
    "/revisions/diff",
    summary="Section-aligned cross-revision diff with quantitative deltas",
)
def get_revision_diff(
    collection_id: str = "default",
    from_doc_id: Optional[str] = Query(None),
    to_doc_id: Optional[str] = Query(None),
    doc_family_id: Optional[str] = Query(None),
    from_rev: Optional[str] = Query(None),
    to_rev: Optional[str] = Query(None),
    classification_ceiling: str = Query("SAFEGUARDS"),
    include_unchanged: bool = Query(False),
) -> Dict[str, Any]:
    from adapters.regulatory_nrc.revision_diff import diff_document_revisions, diff_family_revisions

    indexer = _indexer(collection_id)
    store = indexer.vector_store.metadata_store
    try:
        if from_doc_id and to_doc_id:
            res = diff_document_revisions(
                store,
                from_doc_id,
                to_doc_id,
                classification_ceiling=classification_ceiling,
                include_unchanged=include_unchanged,
            )
        elif doc_family_id:
            res = diff_family_revisions(
                store,
                doc_family_id,
                from_rev=from_rev,
                to_rev=to_rev,
                classification_ceiling=classification_ceiling,
                include_unchanged=include_unchanged,
            )
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Provide either (from_doc_id and to_doc_id) or doc_family_id.",
            )
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    return {"collection_id": collection_id, **res}


@router.get(
    "/airgap/status",
    summary="Report CLIO_AIRGAP_MODE egress guard and local model readiness",
)
def get_airgap_status() -> Dict[str, Any]:
    from services import airgap

    return airgap.verify_airgap_readiness()


class _WorkbenchBridgeHub:
    """In-process WebSocket hub pushing SAPHIRE desktop focus events to open Workbench tabs."""

    def __init__(self) -> None:
        self._clients: Dict[str, Set[WebSocket]] = {}
        self._lock = asyncio.Lock()

    async def register(self, collection_id: str, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.setdefault(collection_id, set()).add(ws)

    async def unregister(self, collection_id: str, ws: WebSocket) -> None:
        async with self._lock:
            peers = self._clients.get(collection_id)
            if peers:
                peers.discard(ws)
                if not peers:
                    self._clients.pop(collection_id, None)

    async def broadcast_focus(self, collection_id: str, payload: Dict[str, Any]) -> int:
        async with self._lock:
            targets = list(self._clients.get(collection_id, ()))
        delivered = 0
        dead: List[WebSocket] = []
        for ws in targets:
            try:
                await ws.send_json(payload)
                delivered += 1
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.unregister(collection_id, ws)
        return delivered


bridge_hub = _WorkbenchBridgeHub()


class BridgeFocusRequest(BaseModel):
    collection_id: str = "default"
    project_id: str = Field(..., min_length=1)
    native_id: str = Field(..., min_length=1)
    entity_type: str = "BasicEvent"
    citation_id: Optional[str] = None


@router.websocket("/ws")
async def workbench_ws(websocket: WebSocket, collection_id: str = "default"):
    """Live focus-sync channel for SAPHIRE desktop clio:// deep links."""
    await websocket.accept()
    await bridge_hub.register(collection_id, websocket)
    try:
        await websocket.send_json({"type": "connected", "collection_id": collection_id})
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "ping":
                await websocket.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        await bridge_hub.unregister(collection_id, websocket)


@router.post(
    "/bridge/focus",
    dependencies=[Depends(_pra_on)],
    summary="Push a SAPHIRE entity focus command to open Engineering Workbench tabs",
)
async def push_bridge_focus(body: BridgeFocusRequest) -> Dict[str, Any]:
    segment = "ft" if body.entity_type.lower() in ("faulttree", "fault_tree", "ft") else "event"
    deep_link = (
        f"/workbench/pra/{quote(body.project_id, safe='')}/{segment}/"
        f"{quote(body.native_id, safe='')}?c={quote(body.collection_id, safe='')}"
    )
    if body.citation_id:
        deep_link += f"&citation={quote(body.citation_id, safe='')}"

    event = {
        "type": "focus_entity",
        "collection_id": body.collection_id,
        "project_id": body.project_id,
        "entity_type": body.entity_type,
        "native_id": body.native_id,
        "citation_id": body.citation_id,
        "deep_link": deep_link,
    }
    delivered = await bridge_hub.broadcast_focus(body.collection_id, event)
    return {"delivered": delivered, "deep_link": deep_link, "event": event}


