"""Financial analysis endpoints (ENABLE_FINANCE): portfolio rollups, IPS drift,
tax-loss harvesting, corporate statement ratios, and period/budget variance
bridges over indexed StructuredStore tables.

With financial analysis off (ENABLE_FINANCE=false, default) every route returns
404, mirroring api/pra.py. Collection access runs through get_indexer() and
quarantined/held documents are excluded via governance.visible_documents().
"""

from __future__ import annotations

from typing import Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from api.deps import get_indexer
from services import governance
from services.financial import queries


def _finance_on() -> None:
    """With financial analysis off (ENABLE_FINANCE) these routes are not there."""
    from config import settings

    if not settings.enable_finance:
        raise HTTPException(status_code=404, detail="Not Found")


router = APIRouter(prefix="/api/finance", tags=["finance"], dependencies=[Depends(_finance_on)])


def _indexer_and_visible(collection_id: str):
    try:
        indexer = get_indexer(collection_id)
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))
    docs = governance.visible_documents(indexer.vector_store.metadata_store.list_documents())
    visible_ids = {d["document_id"] for d in docs if d.get("document_id")}
    return indexer, visible_ids


def _http(e: queries.FinanceQueryError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=str(e))


class IpsDriftRequest(BaseModel):
    targets: Dict[str, float] = Field(..., min_length=1, description="Target allocation percentages by asset class")
    max_single_position_pct: Optional[float] = Field(None, ge=0.1, le=100.0)
    prohibited_tickers: Optional[List[str]] = Field(None, max_length=500)


@router.get("/tables", summary="Financial tables in a collection")
def list_tables(collection_id: str = "default"):
    """Structured tables with detected financial column roles and supported analyses."""
    indexer, visible_ids = _indexer_and_visible(collection_id)
    return {"collection_id": collection_id, **queries.list_financial_tables(indexer, visible_ids)}


@router.get("/tables/{table}/portfolio", summary="Deterministic portfolio rollup")
def get_portfolio(
    table: str,
    collection_id: str = "default",
    top_n: int = Query(10, ge=1, le=50),
):
    indexer, visible_ids = _indexer_and_visible(collection_id)
    try:
        return {"collection_id": collection_id, **queries.portfolio_summary(indexer, table, top_n=top_n, visible_doc_ids=visible_ids)}
    except queries.FinanceQueryError as e:
        raise _http(e)


@router.post("/tables/{table}/ips-drift", summary="IPS target allocation drift & breach check")
def post_ips_drift(
    table: str,
    body: IpsDriftRequest,
    collection_id: str = "default",
):
    indexer, visible_ids = _indexer_and_visible(collection_id)
    try:
        return {
            "collection_id": collection_id,
            **queries.ips_drift(
                indexer,
                table,
                targets=body.targets,
                max_single_position_pct=body.max_single_position_pct,
                prohibited_tickers=body.prohibited_tickers,
                visible_doc_ids=visible_ids,
            ),
        }
    except queries.FinanceQueryError as e:
        raise _http(e)


@router.get("/tables/{table}/tlh", summary="Tax-loss harvesting & wash-sale scan")
def get_tlh(
    table: str,
    collection_id: str = "default",
    min_loss: float = Query(100.0, ge=0.0),
):
    indexer, visible_ids = _indexer_and_visible(collection_id)
    try:
        return {"collection_id": collection_id, **queries.tlh_candidates(indexer, table, min_loss=min_loss, visible_doc_ids=visible_ids)}
    except queries.FinanceQueryError as e:
        raise _http(e)


@router.get("/tables/{table}/ratios", summary="Corporate financial-statement ratios")
def get_ratios(table: str, collection_id: str = "default"):
    indexer, visible_ids = _indexer_and_visible(collection_id)
    try:
        return {"collection_id": collection_id, **queries.statement_ratios(indexer, table, visible_doc_ids=visible_ids)}
    except queries.FinanceQueryError as e:
        raise _http(e)


@router.get("/tables/{table}/variance", summary="Period or budget-vs-actual variance bridge")
def get_variance(
    table: str,
    base_col: str = Query(..., min_length=1),
    compare_col: str = Query(..., min_length=1),
    label_col: Optional[str] = Query(None, min_length=1),
    top_n: int = Query(20, ge=1, le=100),
    collection_id: str = "default",
):
    indexer, visible_ids = _indexer_and_visible(collection_id)
    try:
        return {
            "collection_id": collection_id,
            **queries.variance_analysis(
                indexer,
                table,
                base_col=base_col,
                compare_col=compare_col,
                label_col=label_col,
                top_n=top_n,
                visible_doc_ids=visible_ids,
            ),
        }
    except queries.FinanceQueryError as e:
        raise _http(e)
