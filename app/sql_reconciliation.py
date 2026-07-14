"""
sql_reconciliation.py
The "raw SQL mastery" component called out in the spec.

SQLite doesn't support FULL OUTER JOIN natively, so the standard production
pattern is: LEFT JOIN + LEFT JOIN reversed + UNION, which is exactly what a
senior engineer would write for SQLite/MySQL (neither support FULL OUTER JOIN).
On Postgres/SQL Server this could be a single FULL OUTER JOIN — both versions
are included below so you can show either depending on what the interviewer
asks about.
"""

import sqlite3

DB_PATH = "data/audit.db"

# --- Portable version (works on SQLite, MySQL): LEFT JOIN UNION pattern ---
SQLITE_RECONCILIATION_QUERY = """
WITH payments_dedup AS (
    -- Collapse duplicate captures down to one row per transaction_id
    -- (duplicates are flagged separately as DUPLICATE_PAYMENT anomalies)
    SELECT *
    FROM payment_gateway_logs
    WHERE payment_log_id IN (
        SELECT MIN(payment_log_id)
        FROM payment_gateway_logs
        GROUP BY transaction_id
    )
),
left_side AS (
    -- Every payment, matched to its order if one exists
    SELECT
        p.transaction_id,
        p.order_id        AS payment_order_id,
        o.order_id         AS order_order_id,
        p.payment_status,
        o.fulfillment_status,
        p.payment_amount,
        o.order_amount,
        p.payment_timestamp
    FROM payments_dedup p
    LEFT JOIN internal_order_db o ON p.transaction_id = o.transaction_id
),
right_side AS (
    -- Every order that has NO matching payment at all (orphaned orders)
    SELECT
        o.transaction_id,
        p.order_id         AS payment_order_id,
        o.order_id          AS order_order_id,
        p.payment_status,
        o.fulfillment_status,
        p.payment_amount,
        o.order_amount,
        p.payment_timestamp
    FROM internal_order_db o
    LEFT JOIN payments_dedup p ON o.transaction_id = p.transaction_id
    WHERE p.transaction_id IS NULL
)
SELECT * FROM left_side
UNION ALL
SELECT * FROM right_side;
"""

# --- Postgres / SQL Server version: native FULL OUTER JOIN ---
POSTGRES_RECONCILIATION_QUERY = """
WITH payments_dedup AS (
    SELECT DISTINCT ON (transaction_id) *
    FROM payment_gateway_logs
    ORDER BY transaction_id, payment_log_id
)
SELECT
    COALESCE(p.transaction_id, o.transaction_id) AS transaction_id,
    p.order_id  AS payment_order_id,
    o.order_id  AS order_order_id,
    p.payment_status,
    o.fulfillment_status,
    p.payment_amount,
    o.order_amount,
    p.payment_timestamp,
    CASE
        WHEN p.transaction_id IS NULL THEN 'MISSING_PAYMENT_RECORD'
        WHEN o.transaction_id IS NULL THEN 'MISSING_ORDER_RECORD'
        WHEN p.payment_status = 'SUCCESS' AND o.fulfillment_status IN ('FAILED','PENDING','CANCELLED')
            THEN 'STATUS_MISMATCH'
        WHEN ABS(COALESCE(p.payment_amount,0) - COALESCE(o.order_amount,0)) > 0.01
            THEN 'AMOUNT_MISMATCH'
        ELSE 'OK'
    END AS flag
FROM payments_dedup p
FULL OUTER JOIN internal_order_db o ON p.transaction_id = o.transaction_id;
"""

# --- The single most "interview-quotable" query: just the discrepancies ---
DISCREPANCY_ONLY_QUERY = """
SELECT
    p.transaction_id,
    p.order_id,
    p.payment_status,
    o.fulfillment_status,
    p.payment_amount,
    o.order_amount
FROM payment_gateway_logs p
LEFT JOIN internal_order_db o ON p.transaction_id = o.transaction_id
WHERE
    o.transaction_id IS NULL                                          -- order missing entirely
    OR (p.payment_status = 'SUCCESS' AND o.fulfillment_status IN ('FAILED', 'PENDING', 'CANCELLED'))  -- paid but not fulfilled
    OR ABS(COALESCE(p.payment_amount, 0) - COALESCE(o.order_amount, 0)) > 0.01;                       -- amount drift
"""


def run_discrepancy_query(db_path: str = DB_PATH):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(DISCREPANCY_ONLY_QUERY)
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


if __name__ == "__main__":
    rows = run_discrepancy_query()
    print(f"Found {len(rows)} discrepancies via raw SQL query:")
    for r in rows[:5]:
        print(r)
