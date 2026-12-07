import pandas as pd
import pytest

from lending_core import analytics as A
from lending_core import rules


def _recs(rows):
    return pd.DataFrame(rows, columns=["loan_id", "recovery_date", "recovery_amount"]).assign(
        recovery_date=lambda d: pd.to_datetime(d["recovery_date"]))


def test_outstanding_balance_is_semi_additive(toy_fact):
    m = A.portfolio_monthly(toy_fact, _recs([]))
    last = m.sort_values("snapshot_month").iloc[-1]
    assert last["outstanding_balance"] == 900 + 3000 + 500 + 400
    # summing across months would double count (anti-pattern the DAX avoids)
    assert m["outstanding_balance"].sum() != last["outstanding_balance"]


def test_delinquency_rates(toy_fact):
    m = A.portfolio_monthly(toy_fact, _recs([])).set_index("snapshot_month")
    mar = m.loc["2025-03-01"]
    assert mar["dq30_balance"] == 500  # L3 60-89; L2 is 1-29 and excluded from 30+
    assert mar["dq30_rate"] == pytest.approx(500 / 4800)
    assert mar["dq90_rate"] == 0


def test_nco_rate_annualized_uses_average_balance():
    fact = pd.DataFrame({
        "loan_id": ["A", "B"], "snapshot_month": pd.to_datetime(["2025-03-01"] * 2),
        "dpd_bucket": ["CHARGED_OFF", "CURRENT"], "beginning_balance": [100.0, 900.0],
        "ending_balance": [0.0, 900.0], "gross_charge_off": [100.0, 0.0], "interest_income": [0.0, 9.0],
        "funding_cost": [0.3, 2.7],
    })
    m = A.portfolio_monthly(fact, _recs([["A", "2025-03-25", 20.0]])).iloc[0]
    assert m["net_charge_off"] == pytest.approx(80.0)
    assert m["average_balance"] == pytest.approx((1000 + 900) / 2)
    assert m["nco_rate_annualized"] == pytest.approx(80 * 12 / 950)
    assert m["nim_annualized"] == pytest.approx((9 - 3) * 12 / 950)
    assert m["active_accounts"] == 1


def test_trailing_rates_weight_by_balance():
    monthly = pd.DataFrame({
        "snapshot_month": pd.to_datetime(["2025-01-01", "2025-02-01"]),
        "average_balance": [1000.0, 3000.0], "net_charge_off": [10.0, 10.0],
        "net_interest_income": [8.0, 24.0], "gross_charge_off": [12.0, 12.0], "recoveries": [2.0, 2.0],
    })
    t = A.trailing_rates(monthly, 12)
    assert t["months"] == 2
    assert t["nco_rate_annualized"] == pytest.approx(20 * 12 / 2 / 2000)
    assert t["recovery_rate"] == pytest.approx(4 / 24)


def test_runoff_projection_conserves_balance_without_amortisation():
    states = list(rules.BUCKET_ORDER)
    M = pd.DataFrame(0.0, index=list(rules.ACTIVE_BUCKETS), columns=states)
    M.loc["CURRENT", ["CURRENT", "DPD_1_29", "PAID_OFF"]] = [0.9, 0.05, 0.05]
    M.loc["DPD_1_29", ["CURRENT", "DPD_30_59"]] = [0.6, 0.4]
    M.loc["DPD_30_59", ["DPD_60_89"]] = [1.0]
    M.loc["DPD_60_89", ["DPD_90_PLUS"]] = [1.0]
    M.loc["DPD_90_PLUS", ["CHARGED_OFF"]] = [1.0]
    amort = {b: 1.0 for b in rules.ACTIVE_BUCKETS}
    p = A.project_runoff({"CURRENT": 1000.0}, M, amort, 24)
    total = p["projected_balance"].iloc[-1] + p["projected_gross_co"].sum() + p["projected_payoff"].sum()
    assert total == pytest.approx(1000.0)
    # first charge-off can only arrive 5 transitions after a current loan misses
    assert p["projected_gross_co"].iloc[:4].sum() == pytest.approx(0.0)
    assert p["projected_gross_co"].iloc[4] > 0


def test_branch_anomaly_flags_spike():
    rows = []
    for i, month in enumerate(pd.date_range("2024-01-01", periods=16, freq="MS")):
        for br in ["BR01", "BR02"]:
            spike = br == "BR02" and i == 15
            for j in range(200):
                bad = (j < 4) or (spike and j < 30)
                rows.append({"loan_id": f"{br}-{j}", "branch_id": br, "snapshot_month": month,
                             "dpd_bucket": "DPD_30_59" if bad else "CURRENT", "ending_balance": 100.0})
    b = A.branch_anomalies(pd.DataFrame(rows))
    flagged = b[b["anomaly_flag"]]
    assert flagged[["branch_id"]].values.ravel().tolist() == ["BR02"]
    assert flagged["snapshot_month"].iloc[0] == pd.Timestamp("2025-04-01")
