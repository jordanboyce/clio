# Financial analysis tools (`ENABLE_FINANCE`)

Clio includes an opt-in, deterministic financial analysis module — built on the same zero-bloat pattern as PRA models (`ENABLE_PRA`).

When off (the default), spreadsheets still index as typed read-only SQL tables, and no extra routes or MCP tools are exposed. When turned on, Clio activates six deterministic financial endpoints under `/api/finance` and six matching MCP tools (`fin_*`) with no server restart required.

## Enabling it

- **In the browser:** open **Settings → Features** and switch on **Financial analysis**.
- **In `.env` or Docker:** set `ENABLE_FINANCE=true`.

Toggling it on or off updates the MCP tool list live (`sync_finance_tools()`), so AI clients see the `fin_*` tools only when you want them.

## Design principles

- **Computed, never guessed:** Every total, allocation weight, IPS drift, wash-sale flag, financial ratio, and variance bridge is computed in deterministic Python/SQL over Clio's indexed `StructuredStore` tables — never LLM mental math.
- **Explicit gaps over silent assumptions:** If a portfolio has `< 90%` of market value classified into asset classes, IPS drift flags `authoritative: false` and lists both `unmatched_targets` and `unexpected_buckets` instead of silently folding them into "Other".
- **Air-gap and `OFFLINE_MODE` safe:** Zero external market-data API calls; everything runs locally on the files you own.
- **Full provenance:** Every response returns `provenance` (`table_name`, `document_id`, `filename`, `sheet_name`, `matched_columns`) and a `notice` reminding reviewers to verify against primary filings or brokerage statements.

## Tools & API endpoints

| MCP Tool | HTTP Endpoint | What it computes |
|---|---|---|
| `fin_tables` | `GET /api/finance/tables` | Lists indexed CSV/XLSX tables, auto-detects financial column roles (`ticker`, `market_value`, `cost_basis`, `pnl`, `asset_class`, `revenue`, `ebitda`, `budget`, `actual`, etc.), classifies each table (`portfolio_holdings`, `financial_statement`, `budget_actual`), and reports supported analyses. |
| `fin_portfolio` | `GET /api/finance/tables/{table}/portfolio` | Total market value, cost basis, unrealized P&L, return %, top-N holdings, concentration (`top_5_pct`, `top_10_pct`, HHI), and breakdowns by asset class, sector, region, currency, and account. |
| `fin_ips_drift` | `POST /api/finance/tables/{table}/ips-drift` | Compares live portfolio weights against IPS target weights (`{"Equities": 60, "Fixed Income": 35, "Cash": 5}`), returning per-class drift, rebalance dollars, unmatched targets, unexpected buckets, single-position concentration breaches, and prohibited-ticker hits. |
| `fin_tlh` | `GET /api/finance/tables/{table}/tlh` | Scans taxable accounts for unrealized losses above `min_loss` (excluding IRA, Roth, 401(k), HSA, 529, and other tax-deferred accounts), prioritizes short-term losses first, and flags cross-account wash-sale risks when the same ticker is held in a tax-deferred account. |
| `fin_ratios` | `GET /api/finance/tables/{table}/ratios` | Computes corporate financial-statement ratios per period: gross/EBITDA/operating/net margins, free cash flow (`OCF - |CapEx|`), FCF margin, current ratio, debt-to-equity, net debt, net debt / EBITDA, ROA, and ROE. |
| `fin_variance` | `GET /api/finance/tables/{table}/variance` | Computes a reconciled YoY/QoQ or Budget-vs-Actual variance bridge between any two numeric columns (`base_col` → `compare_col`), returning reconciled totals and ranked top positive/negative drivers. |

## Typical workflows

- **Portfolio & wealth reviews:** Upload brokerage holdings CSV/XLSX exports alongside client IPS memos. Ask Clio (or connect Claude/Cursor via `/mcp`) to run `fin_portfolio`, `fin_ips_drift`, and `fin_tlh` while citing the client's written IPS document.
- **Corporate & FP&A diligence:** Upload 10-K/10-Q PDFs, earnings transcripts, and historical financial statements or budget-vs-actual Excel workbooks. Combine `fin_ratios` and `fin_variance` with Clio's cited `Ask` / `deep_search` and deterministic `answer_check.py` (which verifies dollar figures, scale multipliers like `$1.5 million` ↔ `$1,500,000`, negations, and bound inversions).
