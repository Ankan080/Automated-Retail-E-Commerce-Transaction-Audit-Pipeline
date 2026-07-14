"""
generate_data.py
Simulates three independent data sources for the SAME e-commerce orders:
  1. web_frontend_logs.json   -> what the customer's browser/app logged
  2. payment_gateway_logs (SQL table) -> what the payment processor (e.g. Stripe/Razorpay) recorded
  3. internal_order_db (SQL table)    -> what the company's own order/fulfillment DB recorded

Intentionally injects realistic discrepancies:
  - Amount mismatches (frontend says $50, DB says $0)
  - Missing records (payment succeeded but no order row exists)
  - Status mismatches (payment Success but fulfillment Failed/Pending)
  - Null/missing timestamps
  - Duplicate transaction IDs (double-charge scenario)
  - Currency/rounding drift
"""

import json
import random
import sqlite3
import uuid
from datetime import datetime, timedelta

random.seed(42)  # reproducible "random" data — important for a portfolio demo

DB_PATH = "data/audit.db"
JSON_PATH = "data/web_frontend_logs.json"

NUM_ORDERS = 500
BASE_TIME = datetime(2026, 6, 1, 9, 0, 0)

PRODUCTS = [
    ("SKU-1001", "Wireless Mouse", 799.00),
    ("SKU-1002", "Mechanical Keyboard", 3499.00),
    ("SKU-1003", "USB-C Hub", 1299.00),
    ("SKU-1004", "Laptop Stand", 1899.00),
    ("SKU-1005", "Webcam 1080p", 2599.00),
    ("SKU-1006", "Noise Cancelling Headphones", 6999.00),
]

PAYMENT_STATUSES_HAPPY = ["SUCCESS"]
PAYMENT_STATUSES_ALL = ["SUCCESS", "FAILED", "PENDING", "REFUNDED"]
ORDER_STATUSES_ALL = ["FULFILLED", "FAILED", "PENDING", "CANCELLED"]


def make_txn_id(i):
    return f"TXN-{100000 + i}"


def main():
    web_logs = []
    payment_rows = []
    order_rows = []

    for i in range(NUM_ORDERS):
        txn_id = make_txn_id(i)
        order_id = f"ORD-{200000 + i}"
        sku, name, price = random.choice(PRODUCTS)
        qty = random.choice([1, 1, 1, 2, 3])
        amount = round(price * qty, 2)
        ts = BASE_TIME + timedelta(minutes=i * 3, seconds=random.randint(0, 59))
        ts_str = ts.strftime("%Y-%m-%d %H:%M:%S")
        customer = f"cust_{random.randint(1000, 9999)}"

        # --- Decide the "fate" of this transaction ---
        # 85% happy path, 15% spread across distinct anomaly types
        roll = random.random()

        web_amount = amount
        payment_status = "SUCCESS"
        payment_amount = amount
        order_status = "FULFILLED"
        order_amount = amount
        payment_ts = ts_str
        skip_order_row = False
        skip_payment_row = False
        duplicate_payment = False

        if roll < 0.85:
            pass  # happy path, everything matches

        elif roll < 0.89:
            # Anomaly type 1: Amount mismatch (DB recorded $0 or wrong amount)
            order_amount = 0.0

        elif roll < 0.93:
            # Anomaly type 2: Payment succeeded, but order fulfillment failed/pending
            # (money taken, but goods never shipped -> classic revenue leakage)
            order_status = random.choice(["FAILED", "PENDING"])

        elif roll < 0.96:
            # Anomaly type 3: Order exists in DB but payment gateway has no matching record
            # (e.g. webhook dropped) -> simulate by skipping the payment row
            skip_payment_row = True
            order_status = "PENDING"

        elif roll < 0.985:
            # Anomaly type 4: Payment succeeded but order was NEVER created in internal DB
            # (lost order -> customer charged, nothing shipped, support nightmare)
            skip_order_row = True

        else:
            # Anomaly type 5: Duplicate payment captured twice for the same order (double charge)
            duplicate_payment = True

        # Null timestamp anomaly (separate dimension, ~3% chance, independent of above)
        if random.random() < 0.03:
            payment_ts = None

        # --- Web frontend log (always created — customer always sees their action) ---
        web_logs.append({
            "transaction_id": txn_id,
            "order_id": order_id,
            "customer_id": customer,
            "sku": sku,
            "product_name": name,
            "quantity": qty,
            "amount_charged": web_amount,
            "currency": "INR",
            "timestamp": ts_str,
            "page": "checkout_confirmation",
        })

        # --- Payment gateway row ---
        if not skip_payment_row:
            payment_rows.append((txn_id, order_id, payment_status, payment_amount, payment_ts))
            if duplicate_payment:
                # Simulate a duplicate capture event a few seconds later
                dup_ts = (ts + timedelta(seconds=random.randint(5, 30))).strftime("%Y-%m-%d %H:%M:%S")
                payment_rows.append((txn_id, order_id, payment_status, payment_amount, dup_ts))

        # --- Internal order DB row ---
        if not skip_order_row:
            order_rows.append((order_id, txn_id, order_status, order_amount, sku, qty))

    # Write web logs (JSON source)
    with open(JSON_PATH, "w") as f:
        json.dump(web_logs, f, indent=2)

    # Write SQL sources
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("DROP TABLE IF EXISTS payment_gateway_logs")
    cur.execute("DROP TABLE IF EXISTS internal_order_db")
    cur.execute("""
        CREATE TABLE payment_gateway_logs (
            payment_log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            transaction_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            payment_status TEXT NOT NULL,
            payment_amount REAL NOT NULL,
            payment_timestamp TEXT
        )
    """)
    cur.execute("""
        CREATE TABLE internal_order_db (
            order_log_id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id TEXT NOT NULL,
            transaction_id TEXT NOT NULL,
            fulfillment_status TEXT NOT NULL,
            order_amount REAL NOT NULL,
            sku TEXT,
            quantity INTEGER
        )
    """)
    cur.executemany(
        "INSERT INTO payment_gateway_logs (transaction_id, order_id, payment_status, payment_amount, payment_timestamp) VALUES (?,?,?,?,?)",
        payment_rows,
    )
    cur.executemany(
        "INSERT INTO internal_order_db (order_id, transaction_id, fulfillment_status, order_amount, sku, quantity) VALUES (?,?,?,?,?,?)",
        order_rows,
    )
    conn.commit()
    conn.close()

    print(f"Generated {len(web_logs)} web logs -> {JSON_PATH}")
    print(f"Generated {len(payment_rows)} payment_gateway_logs rows -> {DB_PATH}")
    print(f"Generated {len(order_rows)} internal_order_db rows -> {DB_PATH}")


if __name__ == "__main__":
    main()
