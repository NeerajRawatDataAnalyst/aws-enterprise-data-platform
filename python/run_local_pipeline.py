"""Local, AWS-free reproduction of the lakehouse pipeline.

    raw (sample-data/*.csv)
      -> curated   : schema enforcement + quarantine, dedupe (latest ingest_ts), PII tokenization
      -> analytics : loan-month fact (buckets, prev bucket, MOB, funding cost)
      -> marts     : sql/marts/*.sql executed in DuckDB (same SQL shape as the Redshift MVs)
      -> DQ        : sql/dq/dq_checks.sql (CRITICAL failures stop the run)
      -> insights  : roll-rate matrix, vintage curves, runoff forecast + backtest, drivers, anomalies
      -> dashboard-screenshots/metrics.json (measured values that feed the README "Demo Results")

Mirrors glue/jobs/raw_to_curated.py and glue/jobs/curated_to_analytics.py.

Usage:  python python/run_local_pipeline.py [--data sample-data] [--out output]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time
from datetime import datetime, timezone

import duckdb
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

from lending_core import analytics as A  # noqa: E402
from lending_core import rules  # noqa: E402
from lending_core import transforms as T  # noqa: E402

# Local-only pepper. In AWS the pepper lives in Secrets Manager (see infra/terraform/glue.tf).
DEFAULT_PEPPER = "local-dev-pepper-not-a-secret"


def read_raw(path: str) -> pd.DataFrame:
    return pd.read_csv(path, dtype=str, keep_default_na=False)


def register(con: duckdb.DuckDBPyConnection, name: str, df: pd.DataFrame) -> None:
    """Register a DataFrame as a DuckDB table, storing pandas datetimes as DATE unless they are timestamps."""
    con.register("_tmp", df)
    casts = [f"CAST({c} AS DATE) AS {c}" for c in df.columns
             if pd.api.types.is_datetime64_any_dtype(df[c]) and c != "ingest_ts"]
    replace = f" REPLACE ({', '.join(casts)})" if casts else ""
    con.execute(f"CREATE OR REPLACE TABLE {name} AS SELECT *{replace} FROM _tmp")
    con.unregister("_tmp")


def run(data_dir: str, out_dir: str, metrics_path: str, pepper: str) -> dict:
    t_start = time.perf_counter()
    timings: dict[str, float] = {}
    os.makedirs(out_dir, exist_ok=True)

    # ---------------- raw -> curated ----------------
    t = time.perf_counter()
    raw_pay = pd.concat([read_raw(f) for f in sorted(glob.glob(os.path.join(data_dir, "payments", "*.csv")))],
                        ignore_index=True)
    enforced = {"loan_payments": T.enforce_schema(raw_pay, "loan_payments")}
    for ent in ["loans", "borrowers", "recoveries", "products", "branches", "funding_rates"]:
        enforced[ent] = T.enforce_schema(read_raw(os.path.join(data_dir, f"{ent}.csv")), ent)
    rejects = pd.concat([e.rejects.assign(_entity=k) for k, e in enforced.items() if len(e.rejects)], ignore_index=True) \
        if any(len(e.rejects) for e in enforced.values()) else pd.DataFrame()

    pay_clean = enforced["loan_payments"].clean
    pay_dedup = T.dedupe_latest(pay_clean, rules.CONTRACTS["loan_payments"]["primary_key"], "ingest_ts")
    curated = {
        "loan_payments": T.curate_payments(pay_dedup),
        "loans": T.dedupe_latest(enforced["loans"].clean, ["loan_id"], "origination_date"),
        "borrowers": T.curate_borrowers(enforced["borrowers"].clean, pepper),
        "recoveries": enforced["recoveries"].clean,
        "products": enforced["products"].clean,
        "branches": enforced["branches"].clean,
        "funding_rates": enforced["funding_rates"].clean,
    }
    timings["raw_to_curated_s"] = time.perf_counter() - t

    # ---------------- curated -> analytics ----------------
    t = time.perf_counter()
    fact = T.build_loan_month(curated["loan_payments"], curated["loans"], curated["funding_rates"])
    timings["curated_to_analytics_s"] = time.perf_counter() - t

    # ---------------- DuckDB: DQ + marts ----------------
    t = time.perf_counter()
    con = duckdb.connect(os.path.join(out_dir, "lakehouse_local.duckdb"))
    for k, df in curated.items():
        register(con, f"curated_{k}", df)
    register(con, "fact_loan_month", fact)
    dq = con.execute(open(os.path.join(ROOT, "sql", "dq", "dq_checks.sql")).read()).df()
    marts = {}
    for f in sorted(glob.glob(os.path.join(ROOT, "sql", "marts", "*.sql"))):
        name = "mart_" + os.path.basename(f)[3:-4]
        q = time.perf_counter()
        marts[name] = con.execute(open(f).read()).df()
        timings[f"{name}_s"] = time.perf_counter() - q
        register(con, name, marts[name])
    con.close()
    timings["duckdb_total_s"] = time.perf_counter() - t
    critical = dq[(dq["severity"] == "CRITICAL") & (dq["failed_rows"] > 0)]
    if len(critical):
        raise SystemExit(f"CRITICAL data-quality failures:\n{critical}")

    # ---------------- analytics (pandas) ----------------
    t = time.perf_counter()
    rec = curated["recoveries"]
    loans = curated["loans"]
    monthly = A.portfolio_monthly(fact, rec)
    as_of = fact["snapshot_month"].max()
    win_start = as_of - pd.DateOffset(months=5)
    matrix = A.roll_rate_matrix(fact, win_start, as_of)
    matrix_count = A.roll_rate_matrix(fact, win_start, as_of, weight="count")
    fwd = A.forward_roll_series(fact)
    vint = A.vintage_curves(fact, loans, rec, as_of)
    backtest = A.backtest_forecast(fact, as_of, horizon=6, fit_months=6)
    forecast = A.forecast_from_as_of(fact, as_of, horizon=12, fit_months=6)
    drivers = A.risk_driver_lift(fact, loans, as_of)
    anomalies = A.branch_anomalies(fact)
    timings["analytics_s"] = time.perf_counter() - t

    # ---------------- parity: pandas vs DuckDB SQL ----------------
    sqlm = marts["mart_portfolio_monthly"].copy()
    sqlm["snapshot_month"] = pd.to_datetime(sqlm["snapshot_month"])
    joined = monthly.merge(sqlm, on="snapshot_month", suffixes=("_py", "_sql"))
    parity = {c: float((joined[f"{c}_py"] - joined[f"{c}_sql"]).abs().max())
              for c in ["outstanding_balance", "dq30_rate", "nco_rate_annualized", "nim_annualized"]}
    flows = marts["mart_roll_rate_flows"]
    flows = flows[pd.to_datetime(flows["snapshot_month"]).between(win_start, as_of)]
    fm = flows.groupby(["from_bucket", "to_bucket"])["flow_balance"].sum().unstack(fill_value=0.0)
    fm = fm.reindex(index=list(rules.ACTIVE_BUCKETS), columns=list(rules.BUCKET_ORDER), fill_value=0.0)
    fm = fm.div(fm.sum(axis=1), axis=0)
    parity["roll_matrix_max_abs_diff"] = float((fm - matrix).abs().to_numpy().max())
    sv = marts["mart_vintage_curves"].merge(vint, on=["vintage", "mob"], suffixes=("_sql", "_py"))
    parity["vintage_cum_net_loss_max_abs_diff"] = float((sv["cum_net_loss_rate_sql"] - sv["cum_net_loss_rate_py"]).abs().max())
    parity["vintage_rows_sql_vs_py"] = [int(len(marts["mart_vintage_curves"])), int(len(vint))]

    # ---------------- persist outputs ----------------
    for sub in ("curated", "analytics", "quarantine"):
        os.makedirs(os.path.join(out_dir, sub), exist_ok=True)
    for k, df in curated.items():
        df.to_parquet(os.path.join(out_dir, "curated", f"{k}.parquet"), index=False)
    fact.to_parquet(os.path.join(out_dir, "analytics", "fact_loan_month.parquet"), index=False)
    for k, df in marts.items():
        df.to_csv(os.path.join(out_dir, "analytics", f"{k}.csv"), index=False)
    monthly.to_csv(os.path.join(out_dir, "analytics", "portfolio_monthly_pandas.csv"), index=False)
    matrix.to_csv(os.path.join(out_dir, "analytics", "roll_rate_matrix_trailing6m.csv"))
    fwd.to_csv(os.path.join(out_dir, "analytics", "forward_roll_rates.csv"), index=False)
    vint.to_csv(os.path.join(out_dir, "analytics", "vintage_curves.csv"), index=False)
    forecast.to_csv(os.path.join(out_dir, "analytics", "runoff_forecast_12m.csv"), index=False)
    drivers.to_csv(os.path.join(out_dir, "analytics", "risk_driver_lift.csv"), index=False)
    anomalies.to_csv(os.path.join(out_dir, "analytics", "branch_anomalies.csv"), index=False)
    dq.to_csv(os.path.join(out_dir, "analytics", "dq_results.csv"), index=False)
    if len(rejects):
        rejects.to_csv(os.path.join(out_dir, "quarantine", "rejects.csv"), index=False)

    # ---------------- metrics.json ----------------
    last = monthly.sort_values("snapshot_month").iloc[-1]
    trailing = A.trailing_rates(monthly, 12)
    by_prod = fact[fact["snapshot_month"] == as_of].groupby("product_code").agg(
        outstanding_balance=("ending_balance", "sum"),
        dq30=("ending_balance", lambda s: float(s[fact.loc[s.index, "dpd_bucket"].isin(rules.DQ30_BUCKETS)].sum())))
    prod_profit = marts["mart_profitability_by_product"]
    prod_profit = prod_profit[pd.to_datetime(prod_profit["snapshot_month"]) > as_of - pd.DateOffset(months=12)]
    pp = prod_profit.groupby("product_code")[["average_balance", "net_interest_income", "net_charge_off"]].sum()
    v_pick = vint[vint["mob"].isin([12, 24])].pivot(index="vintage", columns="mob", values="cum_net_loss_rate")
    flagged = anomalies[anomalies["anomaly_flag"]]
    planted = flagged[(flagged["branch_id"] == "BR07") & (flagged["snapshot_month"] >= "2026-03-01")]

    def r4(x):
        return None if x is None or pd.isna(x) else round(float(x), 4)

    metrics = {
        "measured": True,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "python/run_local_pipeline.py on sample-data/ (synthetic, seed 42)",
        "as_of_month": str(as_of.date()),
        "row_counts": {
            "raw_payment_rows": int(len(raw_pay)),
            "rejected_rows_quarantined": int(len(rejects)),
            "duplicate_rows_removed": int(len(pay_clean) - len(pay_dedup)),
            "curated_payment_rows": int(len(curated["loan_payments"])),
            "loans": int(len(loans)),
            "borrowers": int(len(curated["borrowers"])),
            "fact_loan_month_rows": int(len(fact)),
            "recoveries": int(len(rec)),
        },
        "data_quality": {
            "checks_run": int(len(dq)),
            "checks_passed": int((dq["failed_rows"] == 0).sum()),
            "failed": dq[dq["failed_rows"] > 0][["check_name", "severity", "failed_rows"]].to_dict("records"),
        },
        "executive_overview": {
            "outstanding_balance": round(float(last["outstanding_balance"]), 2),
            "active_accounts": int(last["active_accounts"]),
            "dq30_rate": r4(last["dq30_rate"]),
            "dq90_rate": r4(last["dq90_rate"]),
            "nco_rate_annualized_trailing12m": r4(trailing["nco_rate_annualized"]),
            "nim_annualized_trailing12m": r4(trailing["nim_annualized"]),
            "risk_adjusted_margin_trailing12m": r4(trailing["risk_adjusted_margin"]),
            "recovery_rate_trailing12m": r4(trailing["recovery_rate"]),
            "peak_outstanding_balance": round(float(monthly["outstanding_balance"].max()), 2),
            "peak_month": str(monthly.loc[monthly["outstanding_balance"].idxmax(), "snapshot_month"].date()),
        },
        "by_product_as_of": {
            p: {"outstanding_balance": round(float(r["outstanding_balance"]), 2),
                "dq30_rate": r4(r["dq30"] / r["outstanding_balance"]) if r["outstanding_balance"] else None,
                # 12 months: annualized rate = sum(flow) / mean(monthly average balance)
                "nim_annualized_trailing12m": r4(pp.loc[p, "net_interest_income"] / (pp.loc[p, "average_balance"] / 12)) if p in pp.index else None,
                "nco_rate_annualized_trailing12m": r4(pp.loc[p, "net_charge_off"] / (pp.loc[p, "average_balance"] / 12)) if p in pp.index else None}
            for p, r in by_prod.iterrows()
        },
        "roll_rates_trailing6m_balance_weighted": {
            f"{a}->{b}": r4(matrix.loc[a, b]) for a, b in rules.FORWARD_ROLLS
        },
        "roll_rates_trailing6m_count_weighted": {
            f"{a}->{b}": r4(matrix_count.loc[a, b]) for a, b in rules.FORWARD_ROLLS
        },
        "vintage_cum_net_loss_rate": {
            v: {"mob12": r4(row.get(12)), "mob24": r4(row.get(24))} for v, row in v_pick.iterrows()
        },
        "forecast": {
            "method": "balance-weighted roll-rate (Markov) runoff, trailing 6-month matrix, existing book only",
            "backtest": {k: (r4(v) if isinstance(v, float) else v) for k, v in backtest.items()},
            "next12m_projected_gross_co": round(float(forecast["projected_gross_co"].sum()), 2),
            "next12m_projected_end_balance": round(float(forecast["projected_balance"].iloc[-1]), 2),
        },
        "ai_insights": {
            "top_driver_lifts": drivers.sort_values("lift_vs_portfolio", ascending=False).head(5)[
                ["driver", "value", "loans", "ever60_rate", "lift_vs_portfolio"]].round(4).to_dict("records"),
            "anomaly_rule": "branch 30+ DQ excess over portfolio, z >= 3 vs own trailing 12m, >= 150 accounts",
            "branch_months_evaluated": int(anomalies["z_score"].notna().sum()),
            "branch_months_flagged": int(len(flagged)),
            "planted_event_BR07_2026_03_to_05_detected_in": [str(d.date()) for d in planted["snapshot_month"]],
        },
        "parity_pandas_vs_duckdb_sql": parity,
        "timings_seconds": {k: round(v, 3) for k, v in timings.items()} | {"total_s": round(time.perf_counter() - t_start, 3)},
    }
    os.makedirs(os.path.dirname(metrics_path), exist_ok=True)
    with open(metrics_path, "w", encoding="utf-8") as fh:
        json.dump(metrics, fh, indent=2, default=str)
    return metrics


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=os.path.join(ROOT, "sample-data"))
    ap.add_argument("--out", default=os.path.join(ROOT, "output"))
    ap.add_argument("--metrics", default=os.path.join(ROOT, "dashboard-screenshots", "metrics.json"))
    a = ap.parse_args()
    m = run(a.data, a.out, a.metrics, os.environ.get("LOCAL_PII_PEPPER", DEFAULT_PEPPER))
    eo = m["executive_overview"]
    print(f"as-of {m['as_of_month']}: balance {eo['outstanding_balance']:,.0f} | 30+ DQ {eo['dq30_rate']:.2%} | "
          f"90+ DQ {eo['dq90_rate']:.2%} | NCO(T12M) {eo['nco_rate_annualized_trailing12m']:.2%} | "
          f"NIM(T12M) {eo['nim_annualized_trailing12m']:.2%}")
    print(f"DQ checks passed {m['data_quality']['checks_passed']}/{m['data_quality']['checks_run']}; "
          f"parity {m['parity_pandas_vs_duckdb_sql']}")
    print(f"total {m['timings_seconds']['total_s']}s -> {a.metrics}")


if __name__ == "__main__":
    main()
