"""Deterministic financial column-role detection and table classification.

Recognizes both wealth/portfolio export columns (ticker, market_value,
cost_basis, pnl, asset_class, sector, account, ...) and corporate financial
statement / FP&A columns (revenue, cogs, gross_profit, ebitda, net_income,
total_debt, equity, operating_cash_flow, capex, budget, actual, ...).
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Sequence

_ROLE_PATTERNS: List[tuple[str, str]] = [
    # Portfolio / holdings roles
    ("ticker", r"^(ticker|symbol|sym|security_?(id|code|symbol))$"),
    ("cusip", r"^(cusip)$"),
    ("isin", r"^(isin)$"),
    ("name", r"^(name|security_?name|description|desc|holding|instrument|issuer|company|entity)$"),
    ("quantity", r"^(qty|quantity|shares|units|contracts|position|balance_units)$"),
    ("price", r"^(price|px|last|close|mark|nav|unit_?price|last_?price)$"),
    (
        "cost_basis",
        r"^(cost|cost_?basis|book|book_?value|purchase_?price|avg_?cost|acquisition_?cost"
        r"|unit_?cost|original_?total_?cost|current_?total_?cost|total_?cost)$",
    ),
    (
        "market_value",
        r"^(market_?value|mv|value|notional|exposure|balance|position_?value|market_?val|ending_?value)$",
    ),
    (
        "pnl",
        r"^(pnl|p_?l|gain|gain_?loss|unrealized|unrealized_?gain_?loss|unrealized_?pnl"
        r"|realized|profit|total_?return_?dollar)$",
    ),
    ("weight", r"^(weight|wt|alloc|allocation|pct|percent_?of_?portfolio|port_?weight)$"),
    ("asset_class", r"^(asset_?class|class|instrument_?type|category|security_?type)$"),
    ("sector", r"^(sector|industry|gics|sub_?sector|industry_?group)$"),
    ("region", r"^(region|country|geo|geography|domicile)$"),
    ("currency", r"^(ccy|currency|fx|curr)$"),
    ("date", r"^(date|as_?of|trade_?date|settle_?date|report_?date|valuation_?date)$"),
    (
        "return",
        r"^(return|ret|yield|perf|performance|ytd|mtd|qtd|total_?return|rtn|current_?yield|gain_?loss_?pct)$",
    ),
    ("account", r"^(account|acct|account_?name|account_?type|portfolio|fund|strategy|sleeve)$"),
    ("holding_period", r"^(term|holding_?period|tax_?term|gain_?term|short_?long)$"),
    ("maturity", r"^(maturity|maturity_?date|expiry|expiration)$"),
    ("coupon", r"^(coupon|coupon_?rate|projected_?annual_?income)$"),
    ("rating", r"^(rating|credit_?rating|moody|s_?p_?rating)$"),
    # Corporate financial statement / FP&A roles
    ("period", r"^(period|fiscal_?year|fy|quarter|fq|year|month)$"),
    ("line_item", r"^(line_?item|metric|account_?line|kpi|gl_?account|item)$"),
    ("revenue", r"^(revenue|revenues|total_?revenue|net_?revenue|sales|net_?sales|top_?line)$"),
    ("cogs", r"^(cogs|cost_?of_?goods_?sold|cost_?of_?revenue|cost_?of_?sales)$"),
    ("gross_profit", r"^(gross_?profit|gross_?margin_?dollars)$"),
    ("ebitda", r"^(ebitda|adj_?ebitda|adjusted_?ebitda)$"),
    ("ebit", r"^(ebit|operating_?income|operating_?profit)$"),
    ("net_income", r"^(net_?income|net_?profit|net_?earnings|bottom_?line)$"),
    ("cash", r"^(cash|cash_?and_?equivalents|cash_?equivalents|ending_?cash)$"),
    ("current_assets", r"^(current_?assets|total_?current_?assets)$"),
    ("current_liabilities", r"^(current_?liabilities|total_?current_?liabilities)$"),
    ("total_assets", r"^(total_?assets|assets)$"),
    ("total_liabilities", r"^(total_?liabilities|liabilities)$"),
    ("total_debt", r"^(total_?debt|debt|long_?term_?debt|gross_?debt)$"),
    ("equity", r"^(equity|total_?equity|shareholders_?equity|stockholders_?equity|book_?equity)$"),
    ("operating_cash_flow", r"^(operating_?cash_?flow|ocf|cfo|cash_?from_?operations)$"),
    ("capex", r"^(capex|capital_?expenditures?|pp_?e_?additions)$"),
    ("budget", r"^(budget|plan|forecast|target|budgeted)$"),
    ("actual", r"^(actual|actuals|realized_?amount)$"),
]

_COMPILED_ROLES = [(role, re.compile(pattern)) for role, pattern in _ROLE_PATTERNS]

_PORTFOLIO_ROLES = frozenset({"ticker", "cusip", "isin", "market_value", "cost_basis", "pnl", "asset_class", "quantity"})
_STATEMENT_ROLES = frozenset({
    "revenue", "cogs", "gross_profit", "ebitda", "ebit", "net_income",
    "total_assets", "total_liabilities", "total_debt", "equity",
    "current_assets", "current_liabilities", "operating_cash_flow", "capex",
})
_VARIANCE_ROLES = frozenset({"budget", "actual"})


def detect_financial_role(col_name: str, col_type: str = "") -> Optional[str]:
    """Map a column header to a canonical financial role, or None."""
    normalized = re.sub(r"[^a-z0-9]+", "_", (col_name or "").lower()).strip("_")
    if not normalized:
        return None
    for role, pattern in _COMPILED_ROLES:
        if pattern.match(normalized):
            return role
    return None


def map_table_roles(columns: Sequence[Dict[str, Any]], stored_roles: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Return ``{role: sql_name}`` for a table's columns (first match wins)."""
    role_to_col: Dict[str, str] = {}
    stored = stored_roles or {}
    for col in columns:
        sql_name = col.get("sql_name") or col.get("name") or ""
        if not sql_name:
            continue
        role = col.get("role") or stored.get(sql_name) or detect_financial_role(col.get("name") or sql_name, col.get("type") or "")
        if role and role not in role_to_col:
            role_to_col[role] = sql_name
    return role_to_col


def classify_financial_table(role_map: Dict[str, str], numeric_cols: Sequence[str] = ()) -> tuple[str, List[str]]:
    """Classify a table and list which deterministic fin_* analyses it supports."""
    roles = set(role_map.keys())
    supported: List[str] = []

    is_portfolio = bool(roles & {"market_value", "cost_basis", "pnl"}) and bool(roles & {"ticker", "name", "asset_class", "account", "cusip", "isin"})
    is_statement = len(roles & _STATEMENT_ROLES) >= 2
    is_budget = len(roles & _VARIANCE_ROLES) == 2

    if is_portfolio:
        supported.append("portfolio")
        if "asset_class" in roles and "market_value" in roles:
            supported.append("ips_drift")
        if "pnl" in roles or ("market_value" in roles and "cost_basis" in roles):
            supported.append("tlh")
    if is_statement:
        supported.append("ratios")
    if is_budget or len(numeric_cols) >= 2:
        supported.append("variance")

    if is_portfolio:
        return "portfolio_holdings", supported
    if is_statement:
        return "financial_statement", supported
    if is_budget:
        return "budget_actual", supported
    if roles & (_PORTFOLIO_ROLES | _STATEMENT_ROLES | _VARIANCE_ROLES):
        return "financial_table", supported
    return "general_table", supported
