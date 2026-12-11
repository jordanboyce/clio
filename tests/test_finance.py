"""ENABLE_FINANCE: opt-in deterministic financial analysis tools and endpoints."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import config
import services.mcp_server as mcp
from services.financial import queries
from services.structured_store import StructuredStore


class _FakeIndexer:
    def __init__(self, store: StructuredStore):
        self.structured_store = store


def _make_store(tmp_path: Path) -> StructuredStore:
    store = StructuredStore(tmp_path / "metadata.db")
    with sqlite3.connect(store.db_path) as conn:
        # 1. Portfolio holdings table (with taxable + Roth IRA for wash-sale test)
        conn.execute(
            """CREATE TABLE tbl_holdings (
                ticker TEXT, security_name TEXT, account TEXT, asset_class TEXT,
                sector TEXT, market_value REAL, cost_basis REAL, pnl REAL, term TEXT
            )"""
        )
        conn.executemany(
            "INSERT INTO tbl_holdings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                ("VTI", "Vanguard Total Stock", "Taxable Brokerage", "Stocks", "Broad Market", 60000.0, 50000.0, 10000.0, "Long"),
                ("BND", "Vanguard Total Bond", "Taxable Brokerage", "Bonds", "Fixed Income", 25000.0, 28000.0, -3000.0, "Short"),
                ("VXUS", "Vanguard Intl Stock", "Taxable Brokerage", "International Equities", "Intl", 10000.0, 12500.0, -2500.0, "Long"),
                ("VMFXX", "Vanguard Money Market", "Taxable Brokerage", "Cash", "Cash", 5000.0, 5000.0, 0.0, "Short"),
                ("BND", "Vanguard Total Bond", "Roth IRA", "Bonds", "Fixed Income", 20000.0, 24000.0, -4000.0, "Long"),
            ],
        )
        holdings_schema = {
            "columns": [
                {"name": "Ticker", "sql_name": "ticker", "type": "TEXT"},
                {"name": "Security Name", "sql_name": "security_name", "type": "TEXT"},
                {"name": "Account", "sql_name": "account", "type": "TEXT"},
                {"name": "Asset Class", "sql_name": "asset_class", "type": "TEXT"},
                {"name": "Sector", "sql_name": "sector", "type": "TEXT"},
                {"name": "Market Value", "sql_name": "market_value", "type": "REAL"},
                {"name": "Cost Basis", "sql_name": "cost_basis", "type": "REAL"},
                {"name": "PnL", "sql_name": "pnl", "type": "REAL"},
                {"name": "Term", "sql_name": "term", "type": "TEXT"},
            ]
        }
        conn.execute(
            f"""INSERT INTO {store.SCHEMA_REGISTRY}
                (document_id, sheet_name, filename, table_name, row_count, column_count, schema_json, financial_roles)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ("doc-hold", "Positions", "holdings.xlsx", "tbl_holdings", 5, 9, json.dumps(holdings_schema), "{}"),
        )

        # 2. Corporate financial statements table
        conn.execute(
            """CREATE TABLE tbl_financials (
                fiscal_year TEXT, revenue REAL, cogs REAL, ebitda REAL, ebit REAL,
                net_income REAL, cash REAL, current_assets REAL, current_liabilities REAL,
                total_assets REAL, total_debt REAL, equity REAL,
                operating_cash_flow REAL, capex REAL
            )"""
        )
        conn.execute(
            "INSERT INTO tbl_financials VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("FY2025", 1000.0, 400.0, 300.0, 250.0, 150.0, 200.0, 500.0, 250.0, 2000.0, 500.0, 1000.0, 280.0, -80.0),
        )
        fin_schema = {
            "columns": [
                {"name": "Fiscal Year", "sql_name": "fiscal_year", "type": "TEXT"},
                {"name": "Revenue", "sql_name": "revenue", "type": "REAL"},
                {"name": "COGS", "sql_name": "cogs", "type": "REAL"},
                {"name": "EBITDA", "sql_name": "ebitda", "type": "REAL"},
                {"name": "EBIT", "sql_name": "ebit", "type": "REAL"},
                {"name": "Net Income", "sql_name": "net_income", "type": "REAL"},
                {"name": "Cash", "sql_name": "cash", "type": "REAL"},
                {"name": "Current Assets", "sql_name": "current_assets", "type": "REAL"},
                {"name": "Current Liabilities", "sql_name": "current_liabilities", "type": "REAL"},
                {"name": "Total Assets", "sql_name": "total_assets", "type": "REAL"},
                {"name": "Total Debt", "sql_name": "total_debt", "type": "REAL"},
                {"name": "Equity", "sql_name": "equity", "type": "REAL"},
                {"name": "Operating Cash Flow", "sql_name": "operating_cash_flow", "type": "REAL"},
                {"name": "CapEx", "sql_name": "capex", "type": "REAL"},
            ]
        }
        conn.execute(
            f"""INSERT INTO {store.SCHEMA_REGISTRY}
                (document_id, sheet_name, filename, table_name, row_count, column_count, schema_json, financial_roles)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ("doc-fin", "IS_BS", "acme_10k.xlsx", "tbl_financials", 1, 14, json.dumps(fin_schema), "{}"),
        )

        # 3. Budget vs Actual table
        conn.execute("CREATE TABLE tbl_budget (line_item TEXT, budget REAL, actual REAL)")
        conn.executemany(
            "INSERT INTO tbl_budget VALUES (?, ?, ?)",
            [
                ("Cloud Infra", 100000.0, 130000.0),
                ("Salaries", 500000.0, 490000.0),
                ("Marketing", 80000.0, 120000.0),
            ],
        )
        budget_schema = {
            "columns": [
                {"name": "Line Item", "sql_name": "line_item", "type": "TEXT"},
                {"name": "Budget", "sql_name": "budget", "type": "REAL"},
                {"name": "Actual", "sql_name": "actual", "type": "REAL"},
            ]
        }
        conn.execute(
            f"""INSERT INTO {store.SCHEMA_REGISTRY}
                (document_id, sheet_name, filename, table_name, row_count, column_count, schema_json, financial_roles)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ("doc-bva", "Q4", "budget_q4.csv", "tbl_budget", 3, 3, json.dumps(budget_schema), "{}"),
        )
    return store


def test_list_financial_tables_classifies_all_three_kinds(tmp_path):
    indexer = _FakeIndexer(_make_store(tmp_path))
    out = queries.list_financial_tables(indexer)
    by_name = {t["table_name"]: t for t in out["tables"]}
    assert by_name["tbl_holdings"]["kind"] == "portfolio_holdings"
    assert set(by_name["tbl_holdings"]["supported_analyses"]) >= {"portfolio", "ips_drift", "tlh"}
    assert by_name["tbl_financials"]["kind"] == "financial_statement"
    assert "ratios" in by_name["tbl_financials"]["supported_analyses"]
    assert by_name["tbl_budget"]["kind"] == "budget_actual"
    assert "variance" in by_name["tbl_budget"]["supported_analyses"]


def test_portfolio_summary_computes_exact_totals_and_concentration(tmp_path):
    indexer = _FakeIndexer(_make_store(tmp_path))
    out = queries.portfolio_summary(indexer, "tbl_holdings")
    assert out["totals"]["market_value"] == 120000.0
    assert out["totals"]["cost_basis"] == 119500.0
    assert out["totals"]["pnl"] == 500.0
    assert out["coverage"]["authoritative"] is True
    assert out["top_holdings"][0]["label"] == "VTI"
    assert out["top_holdings"][0]["weight_pct"] == 50.0


def test_ips_drift_aliases_labels_and_surfaces_gaps_and_breaches(tmp_path):
    indexer = _FakeIndexer(_make_store(tmp_path))
    out = queries.ips_drift(
        indexer,
        "tbl_holdings",
        targets={"Equities": 50.0, "Fixed Income": 35.0, "Cash": 5.0, "Real Estate": 10.0},
        max_single_position_pct=40.0,
        prohibited_tickers=["VTI"],
    )
    assert out["coverage"]["authoritative"] is True
    by_target = {d["target_label"]: d for d in out["drift"]}
    assert by_target["Equities"]["actual_pct"] == 50.0 and by_target["Equities"]["drift_pct"] == 0.0
    assert by_target["Fixed Income"]["actual_pct"] == 37.5 and by_target["Fixed Income"]["drift_pct"] == 2.5
    assert out["gaps"]["unmatched_targets"] == ["Real Estate"]
    assert [u["bucket"] for u in out["gaps"]["unexpected_buckets"]] == ["International Equities"]
    assert out["concentration_breaches"][0]["position"] == "VTI"
    assert out["prohibited_holdings"] == [{"ticker": "VTI", "market_value": 60000.0}]


def test_tlh_excludes_tax_deferred_and_flags_wash_sale_risk(tmp_path):
    indexer = _FakeIndexer(_make_store(tmp_path))
    out = queries.tlh_candidates(indexer, "tbl_holdings", min_loss=100.0)
    assert out["skipped_tax_deferred_positions"] == 1
    assert out["candidate_count"] == 2
    assert out["total_harvestable_loss"] == -5500.0
    # Short-term BND comes first, and flags cross-account wash-sale risk in Roth IRA.
    first = out["candidates"][0]
    assert first["ticker"] == "BND"
    assert first["short_term_priority"] is True
    assert first["wash_sale_risk"] is True
    assert first["wash_sale_accounts"] == ["Roth IRA"]
    # VXUS has no tax-deferred holding -> no wash-sale risk.
    assert out["candidates"][1]["ticker"] == "VXUS"
    assert out["candidates"][1]["wash_sale_risk"] is False


def test_statement_ratios_computes_exact_margins_leverage_and_fcf(tmp_path):
    indexer = _FakeIndexer(_make_store(tmp_path))
    out = queries.statement_ratios(indexer, "tbl_financials")
    r = out["periods"][0]["ratios"]
    assert r["gross_margin_pct"] == 60.0
    assert r["ebitda_margin_pct"] == 30.0
    assert r["operating_margin_pct"] == 25.0
    assert r["net_margin_pct"] == 15.0
    assert r["free_cash_flow"] == 200.0
    assert r["fcf_margin_pct"] == 20.0
    assert r["current_ratio"] == 2.0
    assert r["debt_to_equity"] == 0.5
    assert r["net_debt"] == 300.0
    assert r["net_debt_to_ebitda"] == 1.0
    assert r["roa_pct"] == 7.5
    assert r["roe_pct"] == 15.0


def test_variance_analysis_reconciles_totals_and_ranks_drivers(tmp_path):
    indexer = _FakeIndexer(_make_store(tmp_path))
    out = queries.variance_analysis(indexer, "tbl_budget", base_col="budget", compare_col="actual")
    assert out["totals"] == {
        "base_total": 680000.0,
        "compare_total": 740000.0,
        "total_delta": 60000.0,
        "total_pct_change": 8.82,
    }
    assert out["top_drivers"][0]["label"] == "Marketing"
    assert out["top_drivers"][0]["delta"] == 40000.0


def test_enable_finance_gates_api_and_mcp_tools_live(monkeypatch, tmp_path):
    import api.finance as finance_api
    import main

    store = _make_store(tmp_path)

    class _FakeMeta:
        def list_documents(self):
            return [
                {"document_id": "doc-hold", "filename": "holdings.xlsx"},
                {"document_id": "doc-fin", "filename": "acme_10k.xlsx"},
                {"document_id": "doc-bva", "filename": "budget_q4.csv"},
            ]

    class _FakeVectorStore:
        metadata_store = _FakeMeta()

    class _FullFakeIndexer:
        structured_store = store
        vector_store = _FakeVectorStore()

    monkeypatch.setattr(finance_api, "get_indexer", lambda cid: _FullFakeIndexer())
    client = TestClient(main.app)
    monkeypatch.setattr(config.settings, "enable_finance", False)
    mcp.sync_finance_tools()

    # Off by default: routes return 404 and fin_* tools are hidden.
    assert client.get("/api/finance/tables").status_code == 404
    names_off = {t.name for t in asyncio.run(mcp._clio_mcp.list_tools())}
    assert not any(n.startswith("fin_") for n in names_off)

    # Turning on exposes all 6 fin_* MCP tools and /api/finance/tables live.
    monkeypatch.setattr(config.settings, "enable_finance", True)
    mcp.sync_finance_tools()
    try:
        names_on = {t.name for t in asyncio.run(mcp._clio_mcp.list_tools())}
        assert set(mcp.FINANCE_TOOLS) <= names_on
        assert "fin_tables" in (mcp._clio_mcp._mcp_server.instructions or "")
        resp = client.get("/api/finance/tables")
        assert resp.status_code == 200
        assert resp.json()["count"] == 3
    finally:
        monkeypatch.setattr(config.settings, "enable_finance", False)
        mcp.sync_finance_tools()
