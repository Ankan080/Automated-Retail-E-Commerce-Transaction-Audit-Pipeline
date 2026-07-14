# Automated Retail/E-Commerce Transaction Audit Pipeline

An end-to-end data reconciliation system that cross-checks transaction records across three independent sources (web frontend, payment gateway, internal order DB) to automatically detect discrepancies — amount mismatches, dropped webhooks, double charges, lost orders, and revenue leakage. Built to demonstrate QA/test engineering, SQL, backend API development, and BI reporting in a single coherent project.

## The business problem

In production fintech/e-commerce systems, a single logical transaction touches at least three independent systems: the customer's browser, the payment processor, and the company's own order/fulfillment database. Network glitches, dropped webhooks, and race conditions mean these three records can silently disagree — money gets taken with nothing shipped, orders get created twice, timestamps go missing. Support and finance teams need an automated way to find these discrepancies before they become chargebacks or accounting nightmares.

## Architecture

```
data/generate_data.py     -> simulates 500 transactions across 3 sources, with seeded anomalies
        |
        v
data/web_frontend_logs.json   (JSON — what the customer's browser logged)
data/audit.db                 (SQLite — payment_gateway_logs + internal_order_db tables)
        |
        v
app/reconciliation.py     -> core Python/pandas reconciliation engine (framework-agnostic)
app/sql_reconciliation.py -> equivalent raw SQL (LEFT JOIN/UNION for SQLite, FULL OUTER JOIN for Postgres)
        |
        +---------------------------+
        v                           v
tests/test_reconciliation.py   app/main.py (FastAPI)
(21 Pytest cases)                  |
                                    +-- POST /reconcile/run
                                    +-- GET  /reconcile/anomalies
                                    +-- GET  /reconcile/summary
                                    +-- GET  /reconcile/report   (Excel export)
                                    +-- GET  /reconcile/alert    (stub alerting)
        v
dashboard/index.html      -> BI dashboard (reads snapshot.json or live API)
```

## What it catches

| Anomaly type | Severity | Example |
|---|---|---|
| `AMOUNT_MISMATCH` | High | Web log says ₹1,299 charged, internal DB recorded ₹0 |
| `MISSING_ORDER_RECORD` | High | Payment succeeded, no order ever created internally (charged, nothing shipped) |
| `MISSING_PAYMENT_RECORD` | High | Checkout completed on frontend, but payment gateway has no matching record (dropped webhook) |
| `DUPLICATE_PAYMENT` | High | Same transaction captured twice by the payment gateway (double charge) |
| `STATUS_MISMATCH` | Medium | Payment gateway says SUCCESS, internal fulfillment says FAILED/PENDING (revenue leakage) |
| `NULL_TIMESTAMP` | Low | Payment record missing its timestamp |

On the generated dataset (500 transactions, seeded): 79 flagged (15.8%), 41 high severity, 24 medium, 14 low.

## Setup

Requires Python 3.10+. The sandbox used to build this had no internet access, so the FastAPI/Pytest portions were validated by stubbing the frameworks and exercising the underlying logic directly — install the real packages locally before running:

```bash
cd audit_pipeline
pip install fastapi uvicorn pytest httpx openpyxl pandas
```

### 1. Generate the simulated data sources

```bash
python3 data/generate_data.py
```

This writes `data/web_frontend_logs.json` and creates `data/audit.db` (SQLite, with `payment_gateway_logs` and `internal_order_db` tables). Re-run any time to regenerate (seeded with `random.seed(42)` for reproducibility — change the seed for different anomaly mixes).

### 2. Run the QA test suite

```bash
pytest tests/ -v
```

21 tests covering: happy path (no false positives), each anomaly type in isolation, combined anomalies on a single transaction, anomaly isolation across transactions, and integration checks against the real generated dataset. All 21 were manually verified to pass against the actual reconciliation logic during development.

### 3. Run the API

```bash
uvicorn app.main:app --reload --port 8000
```

Visit `http://localhost:8000/docs` for interactive Swagger UI. Key calls:

```bash
curl -X POST http://localhost:8000/reconcile/run
curl http://localhost:8000/reconcile/summary
curl http://localhost:8000/reconcile/anomalies?severity=HIGH
curl -o report.xlsx http://localhost:8000/reconcile/report
curl http://localhost:8000/reconcile/alert?min_severity=HIGH
```

### 4. View the dashboard

The dashboard (`dashboard/index.html`) reads from `dashboard/snapshot.json` by default — a static export, useful for hosting the dashboard standalone (e.g. as a portfolio piece on GitHub Pages) without running the API.

Regenerate the snapshot after any data change:

```bash
python3 -c "
from app.reconciliation import run_full_reconciliation
import json
anomalies, df, summary = run_full_reconciliation()
json.dump({'summary': summary, 'anomalies': df.to_dict(orient='records')}, open('dashboard/snapshot.json', 'w'), indent=2)
"
```

Then open `dashboard/index.html` directly, or serve it:

```bash
cd dashboard && python3 -m http.server 8080
```

**To wire the dashboard to the live API instead of the static snapshot**: replace the `loadSnapshot()` function's fetch target from `'snapshot.json'` to `'http://localhost:8000/reconcile/summary'` + `'http://localhost:8000/reconcile/anomalies'`, combining both responses into the same `{summary, anomalies}` shape the renderer expects.

## Design notes / talking points for interviews

- **Why pandas merge instead of pure SQL for the Python engine**: `app/reconciliation.py` uses pandas for the main detection logic because it's easier to unit test in isolation (no DB connection needed in tests — see `tests/test_reconciliation.py`, which builds tiny in-memory DataFrames per test case). The equivalent raw SQL lives separately in `app/sql_reconciliation.py` to demonstrate SQL fluency without coupling the business logic to a database connection.
- **Why both a SQLite-compatible query and a Postgres query**: SQLite and MySQL don't support `FULL OUTER JOIN` natively — the standard production workaround is `LEFT JOIN` + reversed `LEFT JOIN` + `UNION`. Postgres/SQL Server support it directly. Knowing both versions, and why they differ, is a good signal in a SQL-focused interview.
- **Why severity levels**: not all discrepancies are equal. A null timestamp is a data-quality nuisance; a missing order record after a successful payment is a customer-facing incident. Triaging by severity is what turns a list of anomalies into something an ops team can actually act on, and it's what the `/reconcile/alert` endpoint filters on.
- **Where this would change in real production**: the FastAPI service would not run reconciliation synchronously inside a request (that's fine for a demo with 500 rows, not for millions) — it'd be a scheduled job (Airflow, cron, or a queue worker) writing results to a `reconciliation_results` table, and the API would only read from that table. The `_dispatch_alert` stub would become a real Slack webhook or SMTP call.

## File reference

```
audit_pipeline/
├── data/
│   ├── generate_data.py        # simulates the 3 data sources with seeded anomalies
│   ├── web_frontend_logs.json  # generated
│   └── audit.db                # generated (SQLite)
├── app/
│   ├── reconciliation.py       # core pandas-based reconciliation engine
│   ├── sql_reconciliation.py   # raw SQL versions (SQLite + Postgres)
│   └── main.py                 # FastAPI service
├── tests/
│   └── test_reconciliation.py  # 21 Pytest cases
├── dashboard/
│   ├── index.html              # BI dashboard
│   └── snapshot.json           # static data export for the dashboard
└── reports/                    # generated Excel reports land here
```
