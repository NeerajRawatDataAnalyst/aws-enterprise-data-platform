import pandas as pd
import pytest

from lending_core import rules
from lending_core.transforms import SchemaError, curate_payments, dedupe_latest, enforce_schema


def _pay(**over):
    base = {"loan_id": "L1", "as_of_date": "2025-01-31", "scheduled_payment": "100.00", "amount_paid": "100.00",
            "principal_paid": "80.00", "interest_paid": "20.00", "ending_balance": "920.00",
            "days_past_due": "0", "status_code": "C", "charge_off_amount": "0.00",
            "ingest_ts": "2025-02-02T03:15:00Z"}
    base.update(over)
    return base


def test_valid_rows_are_typed():
    r = enforce_schema(pd.DataFrame([_pay()]), "loan_payments")
    assert len(r.clean) == 1 and len(r.rejects) == 0
    row = r.clean.iloc[0]
    assert row["days_past_due"] == 0 and row["ending_balance"] == 920.0
    assert row["as_of_date"] == pd.Timestamp("2025-01-31")


def test_cast_failures_and_null_violations_are_quarantined():
    df = pd.DataFrame([_pay(), _pay(days_past_due="N/A"), _pay(loan_id=""), _pay(as_of_date="2025-13-31"),
                       _pay(days_past_due="1.5")])
    r = enforce_schema(df, "loan_payments")
    assert len(r.clean) == 1
    assert sorted(r.rejects["_reject_reason"]) == sorted([
        "cast_failed:days_past_due", "null_violation:loan_id", "cast_failed:as_of_date", "cast_failed:days_past_due"])


def test_missing_contract_column_is_structural_error():
    df = pd.DataFrame([_pay()]).drop(columns=["ending_balance"])
    with pytest.raises(SchemaError):
        enforce_schema(df, "loan_payments")


def test_unexpected_columns_are_dropped_and_reported():
    df = pd.DataFrame([_pay(extra_col="x")])
    r = enforce_schema(df, "loan_payments")
    assert r.dropped_columns == ["extra_col"]
    assert "extra_col" not in r.clean.columns


def test_nullable_column_allows_blank():
    loans = {c: "1" for c in rules.contract_columns("loans")}
    loans.update({"origination_date": "2025-01-01", "first_payment_date": "2025-02-01", "collateral_value": ""})
    r = enforce_schema(pd.DataFrame([loans]), "loans")
    assert len(r.clean) == 1 and pd.isna(r.clean.loc[0, "collateral_value"])


def test_dedupe_keeps_latest_ingest():
    df = pd.DataFrame([_pay(ending_balance="900.00", ingest_ts="2025-02-02T03:15:00Z"),
                       _pay(ending_balance="920.00", ingest_ts="2025-02-03T03:15:00Z"),
                       _pay(as_of_date="2025-02-28", ingest_ts="2025-03-02T03:15:00Z")])
    clean = enforce_schema(df, "loan_payments").clean
    d = dedupe_latest(clean, ["loan_id", "as_of_date"], "ingest_ts")
    assert len(d) == 2
    assert d.loc[d.as_of_date == "2025-01-31", "ending_balance"].item() == 920.0


def test_status_mapping_and_unknown_codes():
    clean = enforce_schema(pd.DataFrame([_pay(status_code="PP"), _pay(status_code="CO")]), "loan_payments").clean
    out = curate_payments(clean)
    assert out["account_status"].tolist() == ["PAID_OFF", "CHARGED_OFF"]
    assert out["payoff_type"].tolist()[0] == "PREPAID"
    bad = enforce_schema(pd.DataFrame([_pay(status_code="ZZ")]), "loan_payments").clean
    with pytest.raises(SchemaError):
        curate_payments(bad)
