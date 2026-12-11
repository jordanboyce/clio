"""Deterministic financial analysis queries over Clio's StructuredStore tables.

Shared by api/finance.py and services/mcp_server.py (single choke point).
Every calculation runs in pure Python/SQLite with zero LLM calls and zero
external network requests, preserving OFFLINE_MODE and CLIO_PROFILE=secure.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from services.financial.roles import classify_financial_table, map_table_roles
from services.sqlite_utils import sqlite_connect

NOTICE = (
    "Computed deterministically from the indexed table. Verify figures against "
    "primary filings, brokerage statements, or tax records before acting."
)

MAX_SCAN_ROWS = 50_000
MIN_COVERAGE_PCT = 90.0

_UNCLASSIFIED_LABELS = frozenset({"unclassified", "unknown", "n/a", "na", "none", "other", ""})

# Conservative asset-class aliases for IPS drift matching.
_ASSET_CLASS_ALIASES: Dict[str, str] = {
    "equity": "equities",
    "equities": "equities",
    "stock": "equities",
    "stocks": "equities",
    "us equity": "us equities",
    "us equities": "us equities",
    "domestic equity": "us equities",
    "domestic equities": "us equities",
    "international equity": "international equities",
    "international equities": "international equities",
    "intl equity": "international equities",
    "fixed income": "fixed income",
    "bond": "fixed income",
    "bonds": "fixed income",
    "cash": "cash",
    "cash & equivalents": "cash",
    "cash and equivalents": "cash",
    "money market": "cash",
    "real estate": "real estate",
    "reit": "real estate",
    "reits": "real estate",
    "alternatives": "alternatives",
    "alt": "alternatives",
    "commodities": "commodities",
}

_TAX_DEFERRED_KEYWORDS = (
    "ira", "roth", "401k", "401(k)", "403b", "403(b)", "sep-ira", "sep ira",
    "simple ira", "hsa", "529", "pension", "annuity", "tsa", "tda",
    "inherited ira", "beneficiary ira", "rollover ira", "sarsep",
)

_NUM_CLEAN = re.compile(r"[,$\s€£¥%]")


class FinanceQueryError(ValueError):
    """Domain error with an HTTP status code for api/finance.py."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _to_float(value: Any) -> Optional[float]:
    """Parse numeric or accounting-formatted cells ('(1,234.50)', '$4.20', '12.5%')."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return None if (math.isnan(value) or math.isinf(value)) else float(value)
    raw = str(value).strip()
    if not raw or raw.lower() in ("n/a", "na", "null", "none", "-", "--"):
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    if negative:
        raw = raw[1:-1].strip()
    cleaned = _NUM_CLEAN.sub("", raw)
    try:
        parsed = float(cleaned)
    except ValueError:
        return None
    if math.isnan(parsed) or math.isinf(parsed):
        return None
    return -abs(parsed) if negative else parsed


def _r2(val: Optional[float]) -> Optional[float]:
    return None if val is None else round(val, 2)


def _r4(val: Optional[float]) -> Optional[float]:
    return None if val is None else round(val, 4)


def _canonical_asset_class(label: str) -> tuple[str, str]:
    cleaned = re.sub(r"\s+", " ", (label or "").strip().lower())
    if cleaned in _ASSET_CLASS_ALIASES:
        return _ASSET_CLASS_ALIASES[cleaned], "alias" if _ASSET_CLASS_ALIASES[cleaned] != cleaned else "exact"
    return cleaned, "exact"


def _is_tax_deferred_account(account_name: str) -> bool:
    low = (account_name or "").strip().lower()
    if not low:
        return False
    return any(kw in low for kw in _TAX_DEFERRED_KEYWORDS)


def _visible_tables(indexer, visible_doc_ids: Optional[Set[str]] = None) -> List[Dict[str, Any]]:
    tables = indexer.structured_store.list_tables()
    if visible_doc_ids is None:
        return tables
    return [t for t in tables if t.get("document_id") in visible_doc_ids]


def _resolve_table(indexer, table_identifier: str, visible_doc_ids: Optional[Set[str]] = None) -> Dict[str, Any]:
    target = (table_identifier or "").strip()
    if not target:
        raise FinanceQueryError("table is required", status_code=422)
    tables = _visible_tables(indexer, visible_doc_ids)
    for t in tables:
        if target in (t["table_name"], t["filename"], t["document_id"]):
            return t
    raise FinanceQueryError(f"Table '{target}' not found in collection", status_code=404)


def _load_rows(indexer, table_info: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], bool]:
    table_name = table_info["table_name"]
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", table_name):
        raise FinanceQueryError(f"Unsafe table identifier: {table_name!r}", status_code=400)
    with sqlite_connect(indexer.structured_store.db_path) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.execute(f'SELECT * FROM "{table_name}" LIMIT ?', (MAX_SCAN_ROWS + 1,))
        rows = [dict(r) for r in cursor.fetchall()]
    truncated = len(rows) > MAX_SCAN_ROWS
    return (rows[:MAX_SCAN_ROWS] if truncated else rows), truncated


def _provenance(table_info: Dict[str, Any], matched_columns: Dict[str, str], truncated: bool = False) -> Dict[str, Any]:
    out = {
        "table_name": table_info["table_name"],
        "document_id": table_info["document_id"],
        "filename": table_info["filename"],
        "sheet_name": table_info.get("sheet_name"),
        "row_count": table_info.get("row_count", 0),
        "matched_columns": matched_columns,
    }
    if truncated:
        out["truncated_at_rows"] = MAX_SCAN_ROWS
    return out


def list_financial_tables(indexer, visible_doc_ids: Optional[Set[str]] = None) -> Dict[str, Any]:
    """List structured tables in a collection with detected financial roles and supported analyses."""
    out = []
    for t in _visible_tables(indexer, visible_doc_ids):
        role_map = map_table_roles(t.get("columns") or [], t.get("financial_roles"))
        numeric_cols = [
            c["sql_name"] for c in (t.get("columns") or [])
            if str(c.get("type") or "").upper() in ("REAL", "INTEGER", "NUMERIC", "FLOAT", "INT")
        ]
        kind, supported = classify_financial_table(role_map, numeric_cols)
        out.append({
            "table_name": t["table_name"],
            "document_id": t["document_id"],
            "filename": t["filename"],
            "sheet_name": t.get("sheet_name"),
            "row_count": t.get("row_count", 0),
            "kind": kind,
            "supported_analyses": supported,
            "detected_roles": role_map,
            "columns": [c["sql_name"] for c in (t.get("columns") or [])],
        })
    return {"tables": out, "count": len(out), "notice": NOTICE}


def portfolio_summary(
    indexer,
    table: str,
    top_n: int = 10,
    visible_doc_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Deterministic portfolio rollup: totals, concentration, top/bottom holdings, and breakdowns."""
    table_info = _resolve_table(indexer, table, visible_doc_ids)
    role_map = map_table_roles(table_info.get("columns") or [], table_info.get("financial_roles"))
    mv_col = role_map.get("market_value")
    cb_col = role_map.get("cost_basis")
    pnl_col = role_map.get("pnl")
    if not mv_col and not cb_col and not pnl_col:
        raise FinanceQueryError(
            f"Table '{table_info['table_name']}' has no recognized market_value, cost_basis, or pnl column.",
            status_code=422,
        )

    rows, truncated = _load_rows(indexer, table_info)
    label_col = role_map.get("ticker") or role_map.get("name") or role_map.get("cusip")
    name_col = role_map.get("name")
    ret_col = role_map.get("return")

    total_mv = 0.0
    total_cb = 0.0
    total_pnl = 0.0
    mv_seen = False
    cb_seen = False
    pnl_seen = False
    weighted_ret_num = 0.0
    weighted_ret_den = 0.0

    holdings: List[Dict[str, Any]] = []
    breakdowns: Dict[str, Dict[str, float]] = {
        dim: defaultdict(float)
        for dim in ("asset_class", "sector", "region", "currency", "account")
        if dim in role_map
    }

    for idx, row in enumerate(rows):
        mv = _to_float(row.get(mv_col)) if mv_col else None
        cb = _to_float(row.get(cb_col)) if cb_col else None
        pnl = _to_float(row.get(pnl_col)) if pnl_col else None
        if pnl is None and mv is not None and cb is not None:
            pnl = mv - cb
        if mv is not None:
            total_mv += mv
            mv_seen = True
        if cb is not None:
            total_cb += cb
            cb_seen = True
        if pnl is not None:
            total_pnl += pnl
            pnl_seen = True
        if mv is not None and ret_col:
            ret = _to_float(row.get(ret_col))
            if ret is not None:
                weighted_ret_num += mv * ret
                weighted_ret_den += mv

        for dim, buckets in breakdowns.items():
            if mv is None:
                continue
            raw_dim = str(row.get(role_map[dim]) or "").strip() or "Unclassified"
            buckets[raw_dim] += mv

        holdings.append({
            "label": str(row.get(label_col) or f"Row {idx + 1}").strip() if label_col else f"Row {idx + 1}",
            "name": str(row.get(name_col) or "").strip() if name_col else None,
            "market_value": _r2(mv),
            "cost_basis": _r2(cb),
            "pnl": _r2(pnl),
        })

    # Concentration & rankings
    ranked = sorted([h for h in holdings if h["market_value"] is not None], key=lambda h: h["market_value"], reverse=True)
    limit = max(1, min(int(top_n), 50))
    top_holdings = []
    for h in ranked[:limit]:
        wt = (h["market_value"] / total_mv * 100.0) if (mv_seen and total_mv > 0) else None
        top_holdings.append({**h, "weight_pct": _r2(wt)})

    top_5_pct = _r2(sum(h["market_value"] for h in ranked[:5]) / total_mv * 100.0) if (mv_seen and total_mv > 0) else None
    top_10_pct = _r2(sum(h["market_value"] for h in ranked[:10]) / total_mv * 100.0) if (mv_seen and total_mv > 0) else None
    hhi = _r2(sum(((h["market_value"] / total_mv) * 100.0) ** 2 for h in ranked)) if (mv_seen and total_mv > 0) else None

    formatted_breakdowns: Dict[str, List[Dict[str, Any]]] = {}
    coverage: Dict[str, Any] = {}
    for dim, buckets in breakdowns.items():
        items = sorted(buckets.items(), key=lambda kv: kv[1], reverse=True)
        formatted_breakdowns[dim] = [
            {
                "bucket": k,
                "market_value": _r2(v),
                "weight_pct": _r2((v / total_mv * 100.0) if total_mv > 0 else 0.0),
            }
            for k, v in items
        ]
        if dim == "asset_class" and total_mv > 0:
            unclassified_val = sum(v for k, v in items if k.strip().lower() in _UNCLASSIFIED_LABELS)
            classified_pct = (1.0 - unclassified_val / total_mv) * 100.0
            coverage = {
                "classified_pct": _r2(classified_pct),
                "unclassified_value": _r2(unclassified_val),
                "authoritative": classified_pct >= MIN_COVERAGE_PCT,
            }

    return {
        "provenance": _provenance(table_info, role_map, truncated),
        "positions_count": len(rows),
        "totals": {
            "market_value": _r2(total_mv) if mv_seen else None,
            "cost_basis": _r2(total_cb) if cb_seen else None,
            "pnl": _r2(total_pnl) if pnl_seen else None,
            "pnl_pct": _r2((total_pnl / total_cb) * 100.0) if (pnl_seen and cb_seen and total_cb != 0) else None,
            "weighted_return": _r4(weighted_ret_num / weighted_ret_den) if weighted_ret_den > 0 else None,
        },
        "concentration": {
            "top_5_pct": top_5_pct,
            "top_10_pct": top_10_pct,
            "hhi": hhi,
        },
        "top_holdings": top_holdings,
        "breakdowns": formatted_breakdowns,
        "coverage": coverage,
        "notice": NOTICE,
    }


def ips_drift(
    indexer,
    table: str,
    targets: Dict[str, float],
    max_single_position_pct: Optional[float] = None,
    prohibited_tickers: Optional[Iterable[str]] = None,
    visible_doc_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Compare live portfolio weights against stated IPS targets, surfacing unmatched gaps explicitly."""
    if not targets:
        raise FinanceQueryError("targets must specify at least one asset class weight", status_code=422)
    table_info = _resolve_table(indexer, table, visible_doc_ids)
    role_map = map_table_roles(table_info.get("columns") or [], table_info.get("financial_roles"))
    mv_col = role_map.get("market_value")
    ac_col = role_map.get("asset_class")
    if not mv_col or not ac_col:
        raise FinanceQueryError(
            f"Table '{table_info['table_name']}' needs both market_value and asset_class columns for IPS drift.",
            status_code=422,
        )

    rows, truncated = _load_rows(indexer, table_info)
    ticker_col = role_map.get("ticker")
    name_col = role_map.get("name")
    prohibited = {t.strip().upper() for t in (prohibited_tickers or ()) if t and t.strip()}

    total_mv = 0.0
    unclassified_mv = 0.0
    actual_by_canon: Dict[str, float] = defaultdict(float)
    actual_raw_labels: Dict[str, Set[str]] = defaultdict(set)
    position_values: Dict[str, float] = defaultdict(float)
    prohibited_hits: List[Dict[str, Any]] = []

    for row in rows:
        mv = _to_float(row.get(mv_col))
        if mv is None:
            continue
        total_mv += mv
        raw_ac = str(row.get(ac_col) or "").strip()
        if raw_ac.lower() in _UNCLASSIFIED_LABELS:
            unclassified_mv += mv
        else:
            canon, _ = _canonical_asset_class(raw_ac)
            actual_by_canon[canon] += mv
            actual_raw_labels[canon].add(raw_ac)

        tkr = str(row.get(ticker_col) or "").strip().upper() if ticker_col else ""
        lbl = tkr or (str(row.get(name_col) or "").strip() if name_col else "")
        if lbl:
            position_values[lbl] += mv
        if tkr and tkr in prohibited:
            prohibited_hits.append({"ticker": tkr, "market_value": _r2(mv)})

    if total_mv <= 0:
        raise FinanceQueryError("Portfolio total market_value must be positive for IPS drift.", status_code=422)

    classified_pct = (1.0 - unclassified_mv / total_mv) * 100.0
    authoritative = classified_pct >= MIN_COVERAGE_PCT

    drift_rows = []
    matched_actual_keys: Set[str] = set()
    unmatched_targets: List[str] = []

    for target_label, target_pct in targets.items():
        canon, matched_by = _canonical_asset_class(target_label)
        if canon in actual_by_canon:
            matched_actual_keys.add(canon)
            actual_pct = (actual_by_canon[canon] / total_mv) * 100.0
            drift_pct = actual_pct - float(target_pct)
            drift_rows.append({
                "target_label": target_label,
                "matched_buckets": sorted(actual_raw_labels[canon]),
                "matched_by": matched_by,
                "target_pct": _r2(float(target_pct)),
                "actual_pct": _r2(actual_pct),
                "drift_pct": _r2(drift_pct),
                "rebalance_dollars": _r2(((float(target_pct) - actual_pct) / 100.0) * total_mv),
            })
        else:
            unmatched_targets.append(target_label)
            drift_rows.append({
                "target_label": target_label,
                "matched_buckets": [],
                "matched_by": "unmatched",
                "target_pct": _r2(float(target_pct)),
                "actual_pct": 0.0,
                "drift_pct": _r2(-float(target_pct)),
                "rebalance_dollars": _r2((float(target_pct) / 100.0) * total_mv),
            })

    unexpected_buckets = [
        {
            "bucket": ", ".join(sorted(actual_raw_labels[k])),
            "market_value": _r2(v),
            "actual_pct": _r2((v / total_mv) * 100.0),
        }
        for k, v in sorted(actual_by_canon.items(), key=lambda kv: kv[1], reverse=True)
        if k not in matched_actual_keys
    ]

    concentration_breaches = []
    if max_single_position_pct is not None:
        cap = float(max_single_position_pct)
        for lbl, val in sorted(position_values.items(), key=lambda kv: kv[1], reverse=True):
            pct = (val / total_mv) * 100.0
            if pct > cap:
                concentration_breaches.append({
                    "position": lbl,
                    "actual_pct": _r2(pct),
                    "limit_pct": _r2(cap),
                    "excess_pct": _r2(pct - cap),
                })

    return {
        "provenance": _provenance(table_info, role_map, truncated),
        "total_market_value": _r2(total_mv),
        "coverage": {
            "classified_pct": _r2(classified_pct),
            "unclassified_value": _r2(unclassified_mv),
            "authoritative": authoritative,
        },
        "drift": drift_rows,
        "gaps": {
            "unmatched_targets": unmatched_targets,
            "unexpected_buckets": unexpected_buckets,
        },
        "concentration_breaches": concentration_breaches,
        "prohibited_holdings": prohibited_hits,
        "notice": NOTICE,
    }


def tlh_candidates(
    indexer,
    table: str,
    min_loss: float = 100.0,
    visible_doc_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Scan taxable positions for unrealized tax-loss harvesting candidates with cross-account wash-sale flags."""
    table_info = _resolve_table(indexer, table, visible_doc_ids)
    role_map = map_table_roles(table_info.get("columns") or [], table_info.get("financial_roles"))
    mv_col = role_map.get("market_value")
    cb_col = role_map.get("cost_basis")
    pnl_col = role_map.get("pnl")
    if not pnl_col and not (mv_col and cb_col):
        raise FinanceQueryError(
            f"Table '{table_info['table_name']}' needs either pnl or both market_value and cost_basis for TLH scan.",
            status_code=422,
        )

    rows, truncated = _load_rows(indexer, table_info)
    ticker_col = role_map.get("ticker")
    name_col = role_map.get("name")
    acct_col = role_map.get("account")
    term_col = role_map.get("holding_period")

    # Track tickers held in tax-deferred accounts to flag cross-account wash-sale risks.
    tax_deferred_tickers: Dict[str, Set[str]] = defaultdict(set)
    for row in rows:
        acct = str(row.get(acct_col) or "").strip() if acct_col else ""
        tkr = str(row.get(ticker_col) or "").strip().upper() if ticker_col else ""
        if tkr and _is_tax_deferred_account(acct):
            tax_deferred_tickers[tkr].add(acct)

    threshold = abs(float(min_loss))
    candidates: List[Dict[str, Any]] = []
    skipped_tax_deferred = 0

    for idx, row in enumerate(rows):
        acct = str(row.get(acct_col) or "").strip() if acct_col else ""
        if _is_tax_deferred_account(acct):
            skipped_tax_deferred += 1
            continue
        mv = _to_float(row.get(mv_col)) if mv_col else None
        cb = _to_float(row.get(cb_col)) if cb_col else None
        pnl = _to_float(row.get(pnl_col)) if pnl_col else None
        if pnl is None and mv is not None and cb is not None:
            pnl = mv - cb
        if pnl is None or pnl >= -threshold:
            continue

        tkr = str(row.get(ticker_col) or "").strip().upper() if ticker_col else ""
        term = str(row.get(term_col) or "").strip().lower() if term_col else ""
        is_short_term = "short" in term or term == "st"
        wash_accounts = sorted(tax_deferred_tickers.get(tkr, ()))

        candidates.append({
            "ticker": tkr or None,
            "name": str(row.get(name_col) or f"Row {idx + 1}").strip() if name_col else (tkr or f"Row {idx + 1}"),
            "account": acct or "Unspecified (assumed taxable)",
            "market_value": _r2(mv),
            "cost_basis": _r2(cb),
            "unrealized_loss": _r2(pnl),
            "loss_pct": _r2((pnl / cb) * 100.0) if (cb is not None and cb > 0) else None,
            "holding_period": term or "unknown",
            "short_term_priority": is_short_term,
            "wash_sale_risk": bool(wash_accounts),
            "wash_sale_accounts": wash_accounts,
        })

    # Short-term losses first (higher ordinary-income offset), then largest dollar loss.
    candidates.sort(key=lambda c: (not c["short_term_priority"], c["unrealized_loss"]))
    total_harvestable = sum(c["unrealized_loss"] for c in candidates)

    return {
        "provenance": _provenance(table_info, role_map, truncated),
        "min_loss_threshold": _r2(threshold),
        "candidate_count": len(candidates),
        "total_harvestable_loss": _r2(total_harvestable),
        "skipped_tax_deferred_positions": skipped_tax_deferred,
        "candidates": candidates,
        "notice": NOTICE,
    }


def statement_ratios(
    indexer,
    table: str,
    visible_doc_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Compute deterministic corporate financial-statement margins, leverage, liquidity, and FCF ratios."""
    table_info = _resolve_table(indexer, table, visible_doc_ids)
    role_map = map_table_roles(table_info.get("columns") or [], table_info.get("financial_roles"))
    rows, truncated = _load_rows(indexer, table_info)

    period_col = role_map.get("period") or role_map.get("date") or role_map.get("name")

    def _val(row: Dict[str, Any], role: str) -> Optional[float]:
        col = role_map.get(role)
        return _to_float(row.get(col)) if col else None

    results: List[Dict[str, Any]] = []
    for idx, row in enumerate(rows):
        rev = _val(row, "revenue")
        cogs = _val(row, "cogs")
        gp = _val(row, "gross_profit")
        if gp is None and rev is not None and cogs is not None:
            gp = rev - abs(cogs)
        ebitda = _val(row, "ebitda")
        ebit = _val(row, "ebit")
        ni = _val(row, "net_income")
        cash = _val(row, "cash")
        ca = _val(row, "current_assets")
        cl = _val(row, "current_liabilities")
        assets = _val(row, "total_assets")
        debt = _val(row, "total_debt")
        equity = _val(row, "equity")
        ocf = _val(row, "operating_cash_flow")
        capex = _val(row, "capex")
        fcf = (ocf - abs(capex)) if (ocf is not None and capex is not None) else None
        net_debt = (debt - cash) if (debt is not None and cash is not None) else None

        ratios = {
            "gross_margin_pct": _r2((gp / rev) * 100.0) if (gp is not None and rev) else None,
            "ebitda_margin_pct": _r2((ebitda / rev) * 100.0) if (ebitda is not None and rev) else None,
            "operating_margin_pct": _r2((ebit / rev) * 100.0) if (ebit is not None and rev) else None,
            "net_margin_pct": _r2((ni / rev) * 100.0) if (ni is not None and rev) else None,
            "free_cash_flow": _r2(fcf),
            "fcf_margin_pct": _r2((fcf / rev) * 100.0) if (fcf is not None and rev) else None,
            "current_ratio": _r2(ca / cl) if (ca is not None and cl) else None,
            "debt_to_equity": _r2(debt / equity) if (debt is not None and equity) else None,
            "net_debt": _r2(net_debt),
            "net_debt_to_ebitda": _r2(net_debt / ebitda) if (net_debt is not None and ebitda) else None,
            "roa_pct": _r2((ni / assets) * 100.0) if (ni is not None and assets) else None,
            "roe_pct": _r2((ni / equity) * 100.0) if (ni is not None and equity) else None,
        }
        computed = {k: v for k, v in ratios.items() if v is not None}
        if not computed:
            continue
        results.append({
            "period": str(row.get(period_col) or f"Row {idx + 1}").strip() if period_col else f"Row {idx + 1}",
            "ratios": computed,
        })

    if not results:
        raise FinanceQueryError(
            f"Table '{table_info['table_name']}' did not yield any computable financial ratios from its columns.",
            status_code=422,
        )

    return {
        "provenance": _provenance(table_info, role_map, truncated),
        "periods": results,
        "notice": NOTICE,
    }


def variance_analysis(
    indexer,
    table: str,
    base_col: str,
    compare_col: str,
    label_col: Optional[str] = None,
    top_n: int = 20,
    visible_doc_ids: Optional[Set[str]] = None,
) -> Dict[str, Any]:
    """Compute a deterministic YoY/QoQ or Budget-vs-Actual variance bridge between two numeric columns."""
    table_info = _resolve_table(indexer, table, visible_doc_ids)
    cols = {c["sql_name"]: c["sql_name"] for c in (table_info.get("columns") or [])}
    # Allow lookup by original display name too.
    for c in table_info.get("columns") or []:
        cols[c["name"]] = c["sql_name"]

    b_sql = cols.get(base_col)
    c_sql = cols.get(compare_col)
    if not b_sql or not c_sql:
        available = [c["sql_name"] for c in (table_info.get("columns") or [])]
        raise FinanceQueryError(
            f"Column not found in '{table_info['table_name']}'. Available columns: {available}",
            status_code=422,
        )

    role_map = map_table_roles(table_info.get("columns") or [], table_info.get("financial_roles"))
    l_sql = cols.get(label_col) if label_col else (
        role_map.get("line_item") or role_map.get("name") or role_map.get("ticker") or role_map.get("period")
    )
    if not l_sql:
        first_text = next(
            (c["sql_name"] for c in (table_info.get("columns") or []) if c["sql_name"] not in (b_sql, c_sql)),
            None,
        )
        l_sql = first_text

    rows, truncated = _load_rows(indexer, table_info)
    total_base = 0.0
    total_compare = 0.0
    drivers: List[Dict[str, Any]] = []

    for idx, row in enumerate(rows):
        b = _to_float(row.get(b_sql))
        c = _to_float(row.get(c_sql))
        if b is None or c is None:
            continue
        delta = c - b
        pct = (delta / abs(b) * 100.0) if b != 0 else None
        total_base += b
        total_compare += c
        drivers.append({
            "label": str(row.get(l_sql) or f"Row {idx + 1}").strip() if l_sql else f"Row {idx + 1}",
            "base": _r2(b),
            "compare": _r2(c),
            "delta": _r2(delta),
            "pct_change": _r2(pct),
        })

    drivers.sort(key=lambda d: abs(d["delta"]), reverse=True)
    limit = max(1, min(int(top_n), 100))
    total_delta = total_compare - total_base

    return {
        "provenance": _provenance(table_info, {"base": b_sql, "compare": c_sql, **({"label": l_sql} if l_sql else {})}, truncated),
        "totals": {
            "base_total": _r2(total_base),
            "compare_total": _r2(total_compare),
            "total_delta": _r2(total_delta),
            "total_pct_change": _r2((total_delta / abs(total_base)) * 100.0) if total_base != 0 else None,
        },
        "rows_compared": len(drivers),
        "top_drivers": drivers[:limit],
        "notice": NOTICE,
    }
