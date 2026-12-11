"""Opt-in deterministic financial analysis engine (ENABLE_FINANCE).

Computes portfolio analytics, IPS allocation drift, wash-sale-aware tax-loss
harvesting, corporate financial-statement ratios, and period/budget variance
bridges directly over Clio's indexed StructuredStore SQLite tables.

Zero LLM in the math path, zero external network calls (OFFLINE_MODE safe),
and shared by both api/finance.py and the fin_* MCP tools.
"""

from services.financial.queries import (
    NOTICE,
    FinanceQueryError,
    ips_drift,
    list_financial_tables,
    portfolio_summary,
    statement_ratios,
    tlh_candidates,
    variance_analysis,
)
from services.financial.roles import classify_financial_table, detect_financial_role

__all__ = [
    "NOTICE",
    "FinanceQueryError",
    "classify_financial_table",
    "detect_financial_role",
    "ips_drift",
    "list_financial_tables",
    "portfolio_summary",
    "statement_ratios",
    "tlh_candidates",
    "variance_analysis",
]
