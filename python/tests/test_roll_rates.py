import os

import duckdb
import numpy as np
import pandas as pd
import pytest

from lending_core import analytics as A
from lending_core import rules

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def test_balance_weighted_matrix_known_values(toy_fact):
    m = A.roll_rate_matrix(toy_fact)
    assert m.loc["CURRENT", "CURRENT"] == pytest.approx(0.25)
    assert m.loc["CURRENT", "DPD_1_29"] == pytest.approx(0.75)
    assert m.loc["DPD_30_59", "DPD_60_89"] == pytest.approx(0.5)
    assert m.loc["DPD_30_59", "CURRENT"] == pytest.approx(0.5)


def test_count_weighted_differs_from_balance_weighted(toy_fact):
    m = A.roll_rate_matrix(toy_fact, weight="count")
    assert m.loc["CURRENT", "DPD_1_29"] == pytest.approx(0.5)


def test_rows_sum_to_one_or_zero(toy_fact):
    m = A.roll_rate_matrix(toy_fact)
    sums = m.sum(axis=1)
    for b, s in sums.items():
        assert s == pytest.approx(1.0) or s == 0.0, b
    assert list(m.columns) == list(rules.BUCKET_ORDER)
    assert list(m.index) == list(rules.ACTIVE_BUCKETS)


def test_first_servicing_month_excluded(toy_fact):
    """Rows without a prior bucket (new loans) are not transitions."""
    t = A.transitions(toy_fact)
    assert len(t) == 4 and t["snapshot_month"].nunique() == 1


def test_multi_month_matrix_sums_flows_not_rates(toy_fact):
    extra = toy_fact[toy_fact.snapshot_month == "2025-03-01"].copy()
    extra["snapshot_month"] = pd.Timestamp("2025-04-01")
    extra["prev_dpd_bucket"] = "CURRENT"
    extra["dpd_bucket"] = "CURRENT"
    extra["beginning_balance"] = [10.0, 10.0, 10.0, 10.0]  # tiny month, all stay current
    fact = pd.concat([toy_fact, extra], ignore_index=True)
    m = A.roll_rate_matrix(fact)
    # flow-weighted: (1000 + 40) / (4000 + 40), NOT the mean of 0.25 and 1.0
    assert m.loc["CURRENT", "CURRENT"] == pytest.approx(1040 / 4040)


def test_forward_roll_series(toy_fact):
    s = A.forward_roll_series(toy_fact)
    row = s.iloc[0]
    assert row["CURRENT->DPD_1_29"] == pytest.approx(0.75)
    assert row["DPD_30_59->DPD_60_89"] == pytest.approx(0.5)
    assert np.isnan(row["DPD_60_89->DPD_90_PLUS"])  # no balance in 60-89 last month


def test_duckdb_mart_matches_pandas(toy_fact):
    con = duckdb.connect()
    con.register("fact_loan_month", toy_fact)
    sql = open(os.path.join(ROOT, "sql", "marts", "02_roll_rate_flows.sql")).read()
    flows = con.execute(sql).df()
    m = A.roll_rate_matrix(toy_fact)
    for _, r in flows.iterrows():
        assert r["roll_rate_balance"] == pytest.approx(m.loc[r["from_bucket"], r["to_bucket"]])
