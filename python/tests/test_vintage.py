import os

import duckdb
import pandas as pd
import pytest

from lending_core import analytics as A

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


@pytest.fixture
def vintage_inputs():
    """2025Q1 vintage: loan A originated Jan-2025 (600), loan B Mar-2025 (400). As-of Jun-2025.

    Loan A charges off 120 at MOB 2 (Mar-2025); recovery 30 in May-2025 (MOB 4 for A).
    Max MOB shown for 2025Q1 = months(Jun-2025 - Mar-2025) = 3  (censored by loan B).
    """
    loans = pd.DataFrame({
        "loan_id": ["A", "B"],
        "origination_date": pd.to_datetime(["2025-01-15", "2025-03-10"]),
        "original_principal": [600.0, 400.0],
    })
    def r(loan, month, mob, bucket, end, co=0.0):
        return {"loan_id": loan, "snapshot_month": pd.Timestamp(month), "mob": mob, "dpd_bucket": bucket,
                "ending_balance": end, "gross_charge_off": co}
    fact = pd.DataFrame([
        r("A", "2025-02-01", 1, "DPD_30_59", 580), r("A", "2025-03-01", 2, "CHARGED_OFF", 0, co=120),
        r("B", "2025-04-01", 1, "CURRENT", 390), r("B", "2025-05-01", 2, "DPD_30_59", 390),
        r("B", "2025-06-01", 3, "CURRENT", 380),
    ])
    rec = pd.DataFrame({"loan_id": ["A"], "recovery_date": pd.to_datetime(["2025-05-20"]), "recovery_amount": [30.0]})
    return fact, loans, rec


def test_censoring_and_cumulative_loss(vintage_inputs):
    fact, loans, rec = vintage_inputs
    v = A.vintage_curves(fact, loans, rec, "2025-06-01")
    assert v["mob"].tolist() == [1, 2, 3]  # censored at MOB 3
    assert v["original_principal"].iloc[0] == 1000.0
    assert v["cum_gross_loss_rate"].tolist() == pytest.approx([0.0, 0.12, 0.12])
    # recovery lands at MOB 4 relative to the Jan vintage month -> beyond the censor point
    assert v["cum_net_loss_rate"].iloc[-1] == pytest.approx(0.12)


def test_recovery_reduces_net_loss_when_observed(vintage_inputs):
    fact, loans, rec = vintage_inputs
    loans = loans.assign(origination_date=pd.to_datetime(["2025-01-15", "2025-01-20"]))
    v = A.vintage_curves(fact, loans, rec, "2025-06-01")
    assert v["mob"].max() == 5
    last = v.iloc[-1]
    assert last["cum_gross_loss_rate"] == pytest.approx(0.12)
    assert last["cum_net_loss_rate"] == pytest.approx(0.09)  # (120 - 30) / 1000


def test_cumulative_gross_is_monotonic(vintage_inputs):
    fact, loans, rec = vintage_inputs
    v = A.vintage_curves(fact, loans, rec, "2025-06-01")
    assert v["cum_gross_loss_rate"].is_monotonic_increasing


def test_dq30_rate_of_original(vintage_inputs):
    fact, loans, rec = vintage_inputs
    v = A.vintage_curves(fact, loans, rec, "2025-06-01").set_index("mob")
    assert v.loc[1, "dq30_rate_of_original"] == pytest.approx(0.58)  # A 580 in 30-59 at MOB1
    assert v.loc[2, "dq30_rate_of_original"] == pytest.approx(0.39)  # B 390 at MOB2


def test_duckdb_vintage_mart_matches_pandas(vintage_inputs):
    fact, loans, rec = vintage_inputs
    con = duckdb.connect()
    con.register("fact_loan_month", fact.assign(snapshot_month=fact.snapshot_month.dt.date))
    con.register("curated_loans", loans.assign(origination_date=loans.origination_date.dt.date))
    con.register("curated_recoveries", rec.assign(recovery_date=rec.recovery_date.dt.date))
    sql = open(os.path.join(ROOT, "sql", "marts", "03_vintage_curves.sql")).read()
    s = con.execute(sql).df()
    p = A.vintage_curves(fact, loans, rec, "2025-06-01")
    assert s["mob"].tolist() == p["mob"].tolist()
    assert s["cum_net_loss_rate"].tolist() == pytest.approx(p["cum_net_loss_rate"].tolist())
