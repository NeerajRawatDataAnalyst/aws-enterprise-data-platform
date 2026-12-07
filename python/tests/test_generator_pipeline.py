"""End-to-end: small deterministic dataset -> local pipeline -> DQ + SQL/pandas parity."""

import glob
import hashlib
import json
import os

import pandas as pd
import pytest

import generate_synthetic_data as gen
import run_local_pipeline as runner
from lending_core import rules


def _digest(folder):
    h = hashlib.sha256()
    for f in sorted(glob.glob(os.path.join(folder, "**", "*.csv"), recursive=True)):
        h.update(open(f, "rb").read())
    return h.hexdigest()


@pytest.fixture(scope="module")
def small_run(tmp_path_factory):
    base = tmp_path_factory.mktemp("e2e")
    data = base / "data"
    stats = gen.generate(400, 7, str(data))
    metrics = runner.run(str(data), str(base / "out"), str(base / "metrics.json"), "test-pepper")
    return {"base": base, "data": data, "stats": stats, "metrics": metrics}


def test_generator_is_deterministic(small_run, tmp_path):
    gen.generate(400, 7, str(tmp_path / "again"))
    assert _digest(small_run["data"]) == _digest(tmp_path / "again")


def test_generated_tape_respects_rules(small_run):
    pay = pd.concat([pd.read_csv(f, dtype=str, keep_default_na=False)
                     for f in glob.glob(str(small_run["data"] / "payments" / "*.csv"))])
    pay = pay[pay["days_past_due"] != "N/A"].copy()  # planted corrupt rows
    pay["days_past_due"] = pay["days_past_due"].astype(int)
    pay["ending_balance"] = pay["ending_balance"].astype(float)
    loans = pd.read_csv(small_run["data"] / "loans.csv")
    p = pay.merge(loans[["loan_id", "product_code"]], on="loan_id")
    active = p[p["status_code"].isin(["C", "D"])]
    assert (active["days_past_due"] < active["product_code"].map(rules.CHARGE_OFF_DPD)).all()
    assert (p.loc[p["status_code"] == "C", "days_past_due"] == 0).all()
    assert (p.loc[p["status_code"] == "D", "days_past_due"] > 0).all()
    assert (p["ending_balance"] >= 0).all()


def test_pipeline_quarantines_and_dedupes(small_run):
    rc = small_run["metrics"]["row_counts"]
    st = small_run["stats"]
    assert rc["rejected_rows_quarantined"] == st["corrupt_rows_planted"]
    assert rc["duplicate_rows_removed"] == st["duplicate_rows_planted"]
    assert rc["curated_payment_rows"] == st["payment_rows_clean"]


def test_all_dq_checks_pass(small_run):
    dq = small_run["metrics"]["data_quality"]
    assert dq["checks_run"] >= 10 and dq["failed"] == []


def test_sql_marts_match_pandas(small_run):
    parity = small_run["metrics"]["parity_pandas_vs_duckdb_sql"]
    for k, v in parity.items():
        if isinstance(v, float):
            assert v < 1e-6, k
    assert parity["vintage_rows_sql_vs_py"][0] == parity["vintage_rows_sql_vs_py"][1]


def test_metrics_file_is_marked_measured(small_run):
    m = json.load(open(small_run["base"] / "metrics.json"))
    assert m["measured"] is True
    assert 0 <= m["executive_overview"]["dq30_rate"] < 1
