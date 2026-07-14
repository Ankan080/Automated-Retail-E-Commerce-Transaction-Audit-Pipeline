"""
reconciliation.py
Core business logic: cross-checks the three data sources and flags anomalies.

Sources:
  - web_frontend_logs.json  (what the customer's browser logged)
  - payment_gateway_logs    (SQL table: what the payment processor recorded)
  - internal_order_db       (SQL table: what fulfillment/warehouse recorded)

This module is intentionally framework-agnostic (no FastAPI/Pytest imports)
so it can be:
  1. Unit tested directly by Pytest
  2. Called by the FastAPI endpoint
  3. Run standalone from the CLI
"""

import json
import sqlite3
from dataclasses import dataclass, field
from typing import Optional
import pandas as pd

DB_PATH = "data/audit.db"
JSON_PATH = "data/web_frontend_logs.json"

AMOUNT_TOLERANCE = 0.01  # allow sub-paisa floating point drift, nothing more


@dataclass
class Anomaly:
    transaction_id: str
    order_id: Optional[str]
    anomaly_type: str
    severity: str  # "HIGH", "MEDIUM", "LOW"
    detail: str


def load_sources(db_path: str = DB_PATH, json_path: str = JSON_PATH):
    """Load all three sources into pandas DataFrames."""
    with open(json_path) as f:
        web_logs = pd.DataFrame(json.load(f))

    conn = sqlite3.connect(db_path)
    payments = pd.read_sql_query("SELECT * FROM payment_gateway_logs", conn)
    orders = pd.read_sql_query("SELECT * FROM internal_order_db", conn)
    conn.close()

    return web_logs, payments, orders


def reconcile(web_logs: pd.DataFrame, payments: pd.DataFrame, orders: pd.DataFrame) -> list[Anomaly]:
    """
    Full outer join across all three sources on transaction_id / order_id,
    then apply business rules to flag anomalies.

    Returns a list of Anomaly objects (one per row / issue found).
    """
    anomalies: list[Anomaly] = []

    # --- 1. Duplicate payment captures (double charge) ---
    dup_counts = payments.groupby("transaction_id").size()
    duplicated_txns = dup_counts[dup_counts > 1]
    for txn_id, count in duplicated_txns.items():
        order_id = payments.loc[payments.transaction_id == txn_id, "order_id"].iloc[0]
        anomalies.append(Anomaly(
            transaction_id=txn_id,
            order_id=order_id,
            anomaly_type="DUPLICATE_PAYMENT",
            severity="HIGH",
            detail=f"Transaction captured {count} times by payment gateway (possible double charge).",
        ))

    # De-dupe payments for the join below (keep first capture) so 1 logical txn = 1 row
    payments_dedup = payments.drop_duplicates(subset="transaction_id", keep="first")

    # --- 2. Full outer join: web logs <-> payments <-> orders ---
    merged = web_logs.merge(
        payments_dedup, on="transaction_id", how="left", suffixes=("_web", "_pay")
    ).merge(
        orders, on="transaction_id", how="left", suffixes=("", "_ord")
    )

    for _, row in merged.iterrows():
        txn_id = row["transaction_id"]
        order_id = row.get("order_id_web") or row.get("order_id") or row.get("order_id_ord")

        payment_status = row.get("payment_status")
        fulfillment_status = row.get("fulfillment_status")
        web_amount = row.get("amount_charged")
        payment_amount = row.get("payment_amount")
        order_amount = row.get("order_amount")
        payment_ts = row.get("payment_timestamp")

        # --- Missing payment record (web log exists, payment gateway never recorded it) ---
        if pd.isna(payment_status):
            anomalies.append(Anomaly(
                transaction_id=txn_id, order_id=order_id,
                anomaly_type="MISSING_PAYMENT_RECORD", severity="HIGH",
                detail="Order checkout logged on frontend but no matching payment gateway record found (possible dropped webhook).",
            ))

        # --- Missing order record (payment succeeded, but never created in internal DB) ---
        if pd.isna(fulfillment_status):
            anomalies.append(Anomaly(
                transaction_id=txn_id, order_id=order_id,
                anomaly_type="MISSING_ORDER_RECORD", severity="HIGH",
                detail="Payment/checkout exists but no internal order record found (customer may have been charged with nothing shipped).",
            ))

        # --- Null / missing timestamp ---
        if payment_status is not None and not pd.isna(payment_status) and (payment_ts is None or pd.isna(payment_ts)):
            anomalies.append(Anomaly(
                transaction_id=txn_id, order_id=order_id,
                anomaly_type="NULL_TIMESTAMP", severity="LOW",
                detail="Payment record has a null/missing timestamp.",
            ))

        # --- Amount mismatches (compare whichever pairs are available) ---
        amounts = {"web": web_amount, "payment": payment_amount, "order": order_amount}
        present = {k: v for k, v in amounts.items() if v is not None and not pd.isna(v)}
        if len(present) >= 2:
            values = list(present.values())
            if max(values) - min(values) > AMOUNT_TOLERANCE:
                detail_parts = ", ".join(f"{k}=₹{v:.2f}" for k, v in present.items())
                anomalies.append(Anomaly(
                    transaction_id=txn_id, order_id=order_id,
                    anomaly_type="AMOUNT_MISMATCH", severity="HIGH",
                    detail=f"Amount mismatch across sources: {detail_parts}",
                ))

        # --- Status mismatch: payment succeeded but fulfillment failed/pending/cancelled ---
        if payment_status == "SUCCESS" and fulfillment_status in ("FAILED", "PENDING", "CANCELLED"):
            anomalies.append(Anomaly(
                transaction_id=txn_id, order_id=order_id,
                anomaly_type="STATUS_MISMATCH", severity="MEDIUM",
                detail=f"Payment succeeded but fulfillment status is '{fulfillment_status}' (revenue leakage risk).",
            ))

    return anomalies


def anomalies_to_dataframe(anomalies: list[Anomaly]) -> pd.DataFrame:
    return pd.DataFrame([a.__dict__ for a in anomalies])


def run_full_reconciliation(db_path: str = DB_PATH, json_path: str = JSON_PATH):
    """Convenience entrypoint: load + reconcile + return summary stats."""
    web_logs, payments, orders = load_sources(db_path, json_path)
    anomalies = reconcile(web_logs, payments, orders)
    df = anomalies_to_dataframe(anomalies)

    total_txns = len(web_logs)
    clean_txns = total_txns - df["transaction_id"].nunique() if not df.empty else total_txns

    summary = {
        "total_transactions": total_txns,
        "clean_transactions": clean_txns,
        "flagged_transactions": df["transaction_id"].nunique() if not df.empty else 0,
        "total_anomalies": len(anomalies),
        "by_type": df["anomaly_type"].value_counts().to_dict() if not df.empty else {},
        "by_severity": df["severity"].value_counts().to_dict() if not df.empty else {},
    }
    return anomalies, df, summary


if __name__ == "__main__":
    anomalies, df, summary = run_full_reconciliation()
    print(json.dumps(summary, indent=2))
