"""
test_reconciliation.py
QA test suite for the transaction audit pipeline.

Strategy:
  - Use small, hand-crafted DataFrames (NOT the big generated dataset) so each
    test isolates exactly ONE anomaly type. This is what makes the suite
    trustworthy: every assertion has a deterministic, known-correct expectation.
  - Also run an integration test against the real generated data/audit.db
    to confirm the pipeline works end-to-end on realistic volume.

Run with:  pytest tests/ -v
"""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
import pytest
from app.reconciliation import reconcile, load_sources, run_full_reconciliation


def _web(txn_id="TXN-1", order_id="ORD-1", amount=100.0, ts="2026-06-01 09:00:00"):
    return pd.DataFrame([{
        "transaction_id": txn_id, "order_id": order_id, "customer_id": "cust_1",
        "sku": "SKU-1", "product_name": "Widget", "quantity": 1,
        "amount_charged": amount, "currency": "INR", "timestamp": ts, "page": "checkout",
    }])


def _payment(txn_id="TXN-1", order_id="ORD-1", status="SUCCESS", amount=100.0, ts="2026-06-01 09:00:01"):
    return pd.DataFrame([{
        "transaction_id": txn_id, "order_id": order_id,
        "payment_status": status, "payment_amount": amount, "payment_timestamp": ts,
    }])


def _order(order_id="ORD-1", txn_id="TXN-1", status="FULFILLED", amount=100.0):
    return pd.DataFrame([{
        "order_id": order_id, "transaction_id": txn_id,
        "fulfillment_status": status, "order_amount": amount, "sku": "SKU-1", "quantity": 1,
    }])


def _empty(columns):
    return pd.DataFrame(columns=columns)


PAYMENT_COLS = ["transaction_id", "order_id", "payment_status", "payment_amount", "payment_timestamp"]
ORDER_COLS = ["order_id", "transaction_id", "fulfillment_status", "order_amount", "sku", "quantity"]


class TestHappyPath:
    def test_perfectly_matched_transaction_has_no_anomalies(self):
        web, pay, ord_ = _web(), _payment(), _order()
        anomalies = reconcile(web, pay, ord_)
        assert anomalies == []

    def test_multiple_clean_transactions_produce_no_anomalies(self):
        web = pd.concat([_web("TXN-1", "ORD-1"), _web("TXN-2", "ORD-2", amount=250.0)], ignore_index=True)
        pay = pd.concat([_payment("TXN-1", "ORD-1"), _payment("TXN-2", "ORD-2", amount=250.0)], ignore_index=True)
        ord_ = pd.concat([_order("ORD-1", "TXN-1"), _order("ORD-2", "TXN-2", amount=250.0)], ignore_index=True)
        assert reconcile(web, pay, ord_) == []


class TestAmountMismatch:
    def test_flags_amount_mismatch_between_web_and_order(self):
        web = _web(amount=50.0)
        pay = _payment(amount=50.0)
        ord_ = _order(amount=0.0)  # the exact "$50 vs $0" scenario from the spec
        anomalies = reconcile(web, pay, ord_)
        types = [a.anomaly_type for a in anomalies]
        assert "AMOUNT_MISMATCH" in types
        amt_anomaly = next(a for a in anomalies if a.anomaly_type == "AMOUNT_MISMATCH")
        assert amt_anomaly.severity == "HIGH"
        assert amt_anomaly.transaction_id == "TXN-1"

    def test_does_not_flag_subpaisa_floating_point_drift(self):
        web = _web(amount=100.00)
        pay = _payment(amount=100.001)  # within tolerance
        ord_ = _order(amount=100.00)
        anomalies = reconcile(web, pay, ord_)
        assert not any(a.anomaly_type == "AMOUNT_MISMATCH" for a in anomalies)

    def test_flags_mismatch_just_above_tolerance(self):
        web = _web(amount=100.00)
        pay = _payment(amount=100.02)
        ord_ = _order(amount=100.00)
        anomalies = reconcile(web, pay, ord_)
        assert any(a.anomaly_type == "AMOUNT_MISMATCH" for a in anomalies)


class TestStatusMismatch:
    def test_flags_payment_success_but_fulfillment_failed(self):
        web, pay = _web(), _payment(status="SUCCESS")
        ord_ = _order(status="FAILED")
        anomalies = reconcile(web, pay, ord_)
        status_anomalies = [a for a in anomalies if a.anomaly_type == "STATUS_MISMATCH"]
        assert len(status_anomalies) == 1
        assert status_anomalies[0].severity == "MEDIUM"

    def test_flags_payment_success_but_fulfillment_pending(self):
        web, pay = _web(), _payment(status="SUCCESS")
        ord_ = _order(status="PENDING")
        anomalies = reconcile(web, pay, ord_)
        assert any(a.anomaly_type == "STATUS_MISMATCH" for a in anomalies)

    def test_does_not_flag_when_payment_failed_and_order_failed(self):
        # Both failed consistently -> not an anomaly, system behaved correctly
        web, pay = _web(), _payment(status="FAILED")
        ord_ = _order(status="FAILED")
        anomalies = reconcile(web, pay, ord_)
        assert not any(a.anomaly_type == "STATUS_MISMATCH" for a in anomalies)


class TestMissingRecords:
    def test_flags_missing_payment_record(self):
        web = _web()
        pay = _empty(PAYMENT_COLS)
        ord_ = _order()
        anomalies = reconcile(web, pay, ord_)
        assert any(a.anomaly_type == "MISSING_PAYMENT_RECORD" for a in anomalies)

    def test_flags_missing_order_record(self):
        web, pay = _web(), _payment()
        ord_ = _empty(ORDER_COLS)
        anomalies = reconcile(web, pay, ord_)
        missing = [a for a in anomalies if a.anomaly_type == "MISSING_ORDER_RECORD"]
        assert len(missing) == 1
        assert missing[0].severity == "HIGH"


class TestDuplicatePayment:
    def test_flags_duplicate_payment_capture(self):
        web = _web()
        pay = pd.concat([_payment(ts="2026-06-01 09:00:01"), _payment(ts="2026-06-01 09:00:15")], ignore_index=True)
        ord_ = _order()
        anomalies = reconcile(web, pay, ord_)
        dup = [a for a in anomalies if a.anomaly_type == "DUPLICATE_PAYMENT"]
        assert len(dup) == 1
        assert dup[0].severity == "HIGH"

    def test_does_not_double_count_amount_mismatch_for_deduped_transaction(self):
        # Even with a duplicate payment row, amount comparison should use ONE
        # deduplicated value, not flag spuriously
        web = _web(amount=100.0)
        pay = pd.concat([_payment(amount=100.0), _payment(amount=100.0)], ignore_index=True)
        ord_ = _order(amount=100.0)
        anomalies = reconcile(web, pay, ord_)
        assert not any(a.anomaly_type == "AMOUNT_MISMATCH" for a in anomalies)


class TestNullTimestamp:
    def test_flags_null_payment_timestamp(self):
        web, pay = _web(), _payment(ts=None)
        ord_ = _order()
        anomalies = reconcile(web, pay, ord_)
        assert any(a.anomaly_type == "NULL_TIMESTAMP" for a in anomalies)

    def test_no_null_timestamp_flag_when_timestamp_present(self):
        web, pay, ord_ = _web(), _payment(), _order()
        anomalies = reconcile(web, pay, ord_)
        assert not any(a.anomaly_type == "NULL_TIMESTAMP" for a in anomalies)


class TestCombinedAnomalies:
    def test_single_transaction_can_have_multiple_anomaly_types(self):
        # Payment succeeded, but amount differs AND fulfillment failed
        web = _web(amount=100.0)
        pay = _payment(amount=100.0, status="SUCCESS")
        ord_ = _order(amount=80.0, status="FAILED")
        anomalies = reconcile(web, pay, ord_)
        types = {a.anomaly_type for a in anomalies}
        assert "AMOUNT_MISMATCH" in types
        assert "STATUS_MISMATCH" in types

    def test_anomalies_for_different_transactions_dont_leak_into_each_other(self):
        web = pd.concat([_web("TXN-1", "ORD-1"), _web("TXN-2", "ORD-2")], ignore_index=True)
        pay = pd.concat([_payment("TXN-1", "ORD-1"), _payment("TXN-2", "ORD-2", amount=999.0)], ignore_index=True)
        ord_ = pd.concat([_order("ORD-1", "TXN-1"), _order("ORD-2", "TXN-2")], ignore_index=True)
        anomalies = reconcile(web, pay, ord_)
        # Only TXN-2 should be flagged (amount mismatch); TXN-1 is clean
        flagged_txns = {a.transaction_id for a in anomalies}
        assert flagged_txns == {"TXN-2"}


class TestIntegrationOnGeneratedData:
    """Sanity checks against the actual generated dataset (data/audit.db + JSON)."""

    def test_pipeline_runs_end_to_end_without_error(self):
        anomalies, df, summary = run_full_reconciliation()
        assert summary["total_transactions"] > 0

    def test_flagged_count_is_consistent_with_dataframe(self):
        anomalies, df, summary = run_full_reconciliation()
        assert len(anomalies) == len(df)

    def test_clean_plus_flagged_equals_total(self):
        anomalies, df, summary = run_full_reconciliation()
        assert summary["clean_transactions"] + summary["flagged_transactions"] == summary["total_transactions"]

    def test_every_anomaly_has_a_known_type(self):
        anomalies, df, summary = run_full_reconciliation()
        known_types = {
            "AMOUNT_MISMATCH", "STATUS_MISMATCH", "MISSING_PAYMENT_RECORD",
            "MISSING_ORDER_RECORD", "DUPLICATE_PAYMENT", "NULL_TIMESTAMP",
        }
        assert set(df["anomaly_type"].unique()).issubset(known_types)

    def test_every_anomaly_has_valid_severity(self):
        anomalies, df, summary = run_full_reconciliation()
        assert set(df["severity"].unique()).issubset({"HIGH", "MEDIUM", "LOW"})
