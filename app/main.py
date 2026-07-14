"""
main.py
FastAPI service that wraps the reconciliation engine.

Endpoints:
  GET  /                     -> health check
  POST /reconcile/run        -> runs full reconciliation, returns summary JSON
  GET  /reconcile/anomalies  -> returns the flagged anomalies as JSON (for the dashboard)
  GET  /reconcile/report     -> generates and returns a downloadable Excel report
  GET  /reconcile/alert      -> simulates sending an alert (prints / logs; swap in
                                 smtplib or a Slack webhook for production)

Run with:
    uvicorn app.main:app --reload --port 8000

Then visit http://localhost:8000/docs for interactive Swagger UI.
"""

import os
import smtplib
from datetime import datetime
from email.mime.text import MIMEText

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.reconciliation import run_full_reconciliation, anomalies_to_dataframe

app = FastAPI(
    title="E-Commerce Transaction Audit Pipeline",
    description="Cross-checks web frontend logs, payment gateway records, and internal order DB "
                "to automatically detect transaction discrepancies (revenue leakage, dropped webhooks, "
                "double charges, lost orders).",
    version="1.0.0",
)

# Allow the dashboard (served separately, e.g. from a different port/file) to call this API
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

REPORTS_DIR = "reports"
os.makedirs(REPORTS_DIR, exist_ok=True)

# In-memory cache of the last run so /anomalies and /report don't re-run reconciliation
# every call. In a real production system this would be a scheduled job (e.g. Airflow/cron)
# writing to a results table, and the API would just read from it.
_last_run_cache = {"anomalies": None, "df": None, "summary": None, "ran_at": None}


@app.get("/")
def health_check():
    return {"status": "ok", "service": "transaction-audit-pipeline"}


@app.post("/reconcile/run")
def trigger_reconciliation():
    """
    Runs the full reconciliation pipeline against the current data sources
    (web_frontend_logs.json + payment_gateway_logs + internal_order_db) and
    caches the results for subsequent calls.
    """
    try:
        anomalies, df, summary = run_full_reconciliation()
    except FileNotFoundError as e:
        raise HTTPException(status_code=404, detail=f"Data source not found: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Reconciliation failed: {e}")

    _last_run_cache["anomalies"] = anomalies
    _last_run_cache["df"] = df
    _last_run_cache["summary"] = summary
    _last_run_cache["ran_at"] = datetime.utcnow().isoformat() + "Z"

    return {"ran_at": _last_run_cache["ran_at"], "summary": summary}


def _ensure_run():
    if _last_run_cache["summary"] is None:
        anomalies, df, summary = run_full_reconciliation()
        _last_run_cache.update(anomalies=anomalies, df=df, summary=summary,
                                ran_at=datetime.utcnow().isoformat() + "Z")


@app.get("/reconcile/anomalies")
def get_anomalies(severity: str | None = None, anomaly_type: str | None = None):
    """
    Returns flagged anomalies as JSON, optionally filtered by severity
    (HIGH/MEDIUM/LOW) or anomaly_type. Powers the BI dashboard table.
    """
    _ensure_run()
    df = _last_run_cache["df"]
    if df is None or df.empty:
        return {"count": 0, "anomalies": []}

    filtered = df.copy()
    if severity:
        filtered = filtered[filtered["severity"] == severity.upper()]
    if anomaly_type:
        filtered = filtered[filtered["anomaly_type"] == anomaly_type.upper()]

    return {"count": len(filtered), "anomalies": filtered.to_dict(orient="records")}


@app.get("/reconcile/summary")
def get_summary():
    """Returns the high-level summary stats (for dashboard KPI cards)."""
    _ensure_run()
    return {"ran_at": _last_run_cache["ran_at"], "summary": _last_run_cache["summary"]}


@app.get("/reconcile/report")
def download_report():
    """
    Generates a clean Excel report of all flagged transactions
    (using Pandas, as specified) and returns it as a downloadable file.
    """
    _ensure_run()
    df = _last_run_cache["df"]
    if df is None or df.empty:
        raise HTTPException(status_code=404, detail="No anomalies to report — run /reconcile/run first.")

    timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    filepath = os.path.join(REPORTS_DIR, f"audit_failures_{timestamp}.xlsx")

    with __import__("pandas").ExcelWriter(filepath, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="Anomalies", index=False)
        summary_df = __import__("pandas").DataFrame(
            list(_last_run_cache["summary"]["by_type"].items()),
            columns=["anomaly_type", "count"],
        )
        summary_df.to_excel(writer, sheet_name="Summary", index=False)

    return FileResponse(
        filepath,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=os.path.basename(filepath),
    )


@app.get("/reconcile/alert")
def send_alert(min_severity: str = "HIGH"):
    """
    Simulates alerting the support team about HIGH severity anomalies.
    This stub prints/logs the alert. In production, swap the body of
    `_dispatch_alert` for a real smtplib SMTP call or a Slack/Teams webhook POST.
    """
    _ensure_run()
    df = _last_run_cache["df"]
    if df is None or df.empty:
        return {"alert_sent": False, "reason": "No anomalies found."}

    severity_order = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}
    threshold = severity_order.get(min_severity.upper(), 3)
    to_alert = df[df["severity"].map(severity_order) >= threshold]

    if to_alert.empty:
        return {"alert_sent": False, "reason": f"No anomalies at or above {min_severity} severity."}

    message = (
        f"[AUDIT ALERT] {len(to_alert)} transaction anomalies at {min_severity}+ severity detected.\n"
        f"Top issues:\n" + "\n".join(
            f"  - {row.transaction_id}: {row.anomaly_type} ({row.severity}) — {row.detail}"
            for row in to_alert.head(5).itertuples()
        )
    )
    _dispatch_alert(message)
    return {"alert_sent": True, "count_alerted": len(to_alert), "preview": message}


def _dispatch_alert(message: str):
    """
    Stub alert dispatcher. Replace with a real integration, e.g.:

        with smtplib.SMTP("smtp.yourcompany.com") as server:
            msg = MIMEText(message)
            msg["Subject"] = "Transaction Audit Alert"
            msg["From"] = "audit-bot@yourcompany.com"
            msg["To"] = "support-team@yourcompany.com"
            server.send_message(msg)

    or a Slack webhook:

        import requests
        requests.post(SLACK_WEBHOOK_URL, json={"text": message})
    """
    print("=" * 60)
    print("ALERT DISPATCHED (stub — see _dispatch_alert docstring for real integration)")
    print(message)
    print("=" * 60)
