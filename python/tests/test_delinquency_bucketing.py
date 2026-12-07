import duckdb
import pandas as pd
import pytest

from lending_core import rules
from lending_core.transforms import assign_buckets


@pytest.mark.parametrize("dpd,expected", [
    (0, "CURRENT"), (1, "DPD_1_29"), (29, "DPD_1_29"), (30, "DPD_30_59"), (59, "DPD_30_59"),
    (60, "DPD_60_89"), (89, "DPD_60_89"), (90, "DPD_90_PLUS"), (119, "DPD_90_PLUS"), (179, "DPD_90_PLUS"),
])
def test_bucket_boundaries(dpd, expected):
    assert rules.dpd_bucket(dpd, "DELINQUENT" if dpd else "CURRENT") == expected


@pytest.mark.parametrize("status", ["CHARGED_OFF", "PAID_OFF"])
def test_terminal_status_overrides_dpd(status):
    assert rules.dpd_bucket(150, status) == status
    assert rules.dpd_bucket(None, status) == status


def test_negative_or_missing_dpd_rejected():
    with pytest.raises(ValueError):
        rules.dpd_bucket(-1, "CURRENT")
    with pytest.raises(ValueError):
        rules.dpd_bucket(None, "DELINQUENT")


def test_dq30_definition_excludes_1_29():
    assert "DPD_1_29" not in rules.DQ30_BUCKETS
    assert set(rules.DQ30_BUCKETS) == {"DPD_30_59", "DPD_60_89", "DPD_90_PLUS"}


def test_charge_off_policy():
    assert rules.CHARGE_OFF_DPD["PL"] == 120
    assert rules.CHARGE_OFF_DPD["HEL"] == 180  # residential-secured


def test_vectorised_matches_scalar():
    dpd = pd.Series(list(range(0, 200)) + [130, 0])
    status = pd.Series(["DELINQUENT"] * 200 + ["CHARGED_OFF", "PAID_OFF"])
    vec = assign_buckets(dpd, status)
    scalar = [rules.dpd_bucket(d, s) for d, s in zip(dpd, status)]
    assert vec.tolist() == scalar


def test_spark_case_sql_matches_python_rule():
    """The CASE expression the Glue job injects via F.expr gives identical results (executed in DuckDB)."""
    df = pd.DataFrame({"days_past_due": list(range(0, 200)) + [130],
                       "account_status": ["DELINQUENT"] * 200 + ["CHARGED_OFF"]})
    con = duckdb.connect()
    con.register("t", df)
    out = con.execute(f"SELECT {rules.spark_bucket_case_sql()} AS b FROM t").df()["b"].tolist()
    assert out == [rules.dpd_bucket(d, s) for d, s in zip(df.days_past_due, df.account_status)]
