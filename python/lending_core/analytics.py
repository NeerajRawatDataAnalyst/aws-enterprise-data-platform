"""Portfolio analytics on the loan-month fact: KPIs, roll rates, vintage curves,
roll-rate (Markov) runoff forecast, risk-driver lift and branch anomaly flags.

Definitions (also in README KPI table and the DAX / SQL equivalents):
  * Outstanding balance is SEMI-ADDITIVE: additive across loans, never across months
    (take the month-end value, or average month-ends for rate denominators).
  * Average balance (month) = (sum beginning balance + sum ending balance) / 2.
  * NCO rate (annualized) = (gross charge-offs - recoveries) x 12 / average balance.
  * Delinquency rate 30+ = balance 30+ DPD / outstanding balance (month-end).
  * Roll rate i->j (month t) = beginning balance of loans in bucket i at t-1 that are in
    bucket j at t / beginning balance of all loans in bucket i at t-1 (balance-weighted).
  * Vintage cumulative net loss at MOB m = (cum gross CO - cum recoveries through MOB m)
    / original principal of the vintage. Only MOBs observed for every loan are shown.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from . import rules
from .transforms import month_diff

ACTIVE = list(rules.ACTIVE_BUCKETS)
ALL_STATES = list(rules.BUCKET_ORDER)


# --------------------------------------------------------------------------------------
# Portfolio KPIs by month
# --------------------------------------------------------------------------------------
def recoveries_by_month(recoveries: pd.DataFrame) -> pd.DataFrame:
    r = recoveries.copy()
    r["snapshot_month"] = r["recovery_date"].dt.to_period("M").dt.to_timestamp()
    return r.groupby("snapshot_month", as_index=False)["recovery_amount"].sum().rename(
        columns={"recovery_amount": "recoveries"})


def portfolio_monthly(fact: pd.DataFrame, recoveries: pd.DataFrame) -> pd.DataFrame:
    f = fact.assign(
        is_active=fact["dpd_bucket"].isin(ACTIVE),
        dq30_bal=np.where(fact["dpd_bucket"].isin(rules.DQ30_BUCKETS), fact["ending_balance"], 0.0),
        dq90_bal=np.where(fact["dpd_bucket"].isin(rules.DQ90_BUCKETS), fact["ending_balance"], 0.0),
        new_co=(fact["gross_charge_off"] > 0).astype(int),
    )
    m = f.groupby("snapshot_month").agg(
        active_accounts=("is_active", "sum"),
        outstanding_balance=("ending_balance", "sum"),
        beginning_balance=("beginning_balance", "sum"),
        dq30_balance=("dq30_bal", "sum"),
        dq90_balance=("dq90_bal", "sum"),
        gross_charge_off=("gross_charge_off", "sum"),
        charge_off_accounts=("new_co", "sum"),
        interest_income=("interest_income", "sum"),
        funding_cost=("funding_cost", "sum"),
    ).reset_index()
    m = m.merge(recoveries_by_month(recoveries), on="snapshot_month", how="left")
    m["recoveries"] = m["recoveries"].fillna(0.0)
    m["net_charge_off"] = m["gross_charge_off"] - m["recoveries"]
    m["average_balance"] = (m["beginning_balance"] + m["outstanding_balance"]) / 2
    m["dq30_rate"] = m["dq30_balance"] / m["outstanding_balance"]
    m["dq90_rate"] = m["dq90_balance"] / m["outstanding_balance"]
    m["nco_rate_annualized"] = m["net_charge_off"] * 12 / m["average_balance"]
    m["net_interest_income"] = m["interest_income"] - m["funding_cost"]
    m["nim_annualized"] = m["net_interest_income"] * 12 / m["average_balance"]
    m["risk_adjusted_margin"] = (m["net_interest_income"] - m["net_charge_off"]) * 12 / m["average_balance"]
    return m


def trailing_rates(monthly: pd.DataFrame, months: int = 12) -> dict:
    t = monthly.sort_values("snapshot_month").tail(months)
    avg_bal = t["average_balance"].mean()
    return {
        "months": int(len(t)),
        "nco_rate_annualized": float(t["net_charge_off"].sum() * 12 / len(t) / avg_bal),
        "nim_annualized": float(t["net_interest_income"].sum() * 12 / len(t) / avg_bal),
        "risk_adjusted_margin": float((t["net_interest_income"] - t["net_charge_off"]).sum() * 12 / len(t) / avg_bal),
        "gross_charge_off": float(t["gross_charge_off"].sum()),
        "recoveries": float(t["recoveries"].sum()),
        "recovery_rate": float(t["recoveries"].sum() / t["gross_charge_off"].sum()) if t["gross_charge_off"].sum() else 0.0,
    }


# --------------------------------------------------------------------------------------
# Roll rates
# --------------------------------------------------------------------------------------
def transitions(fact: pd.DataFrame) -> pd.DataFrame:
    """Loan-month transitions with a known prior active bucket."""
    return fact[fact["prev_dpd_bucket"].isin(ACTIVE)]


def roll_rate_matrix(fact: pd.DataFrame, start_month=None, end_month=None, weight: str = "balance") -> pd.DataFrame:
    """Balance-weighted (default) or count-weighted transition matrix; rows sum to 1."""
    t = transitions(fact)
    if start_month is not None:
        t = t[t["snapshot_month"] >= pd.Timestamp(start_month)]
    if end_month is not None:
        t = t[t["snapshot_month"] <= pd.Timestamp(end_month)]
    w = t["beginning_balance"] if weight == "balance" else pd.Series(1.0, index=t.index)
    flows = w.groupby([t["prev_dpd_bucket"], t["dpd_bucket"]]).sum().unstack(fill_value=0.0)
    flows = flows.reindex(index=ACTIVE, columns=ALL_STATES, fill_value=0.0)
    totals = flows.sum(axis=1)
    return flows.div(totals.where(totals > 0), axis=0).fillna(0.0)


def forward_roll_series(fact: pd.DataFrame) -> pd.DataFrame:
    t = transitions(fact)
    from_bal = t.groupby(["snapshot_month", "prev_dpd_bucket"])["beginning_balance"].sum()
    pair_bal = t.groupby(["snapshot_month", "prev_dpd_bucket", "dpd_bucket"])["beginning_balance"].sum()
    rows = []
    for month in sorted(t["snapshot_month"].unique()):
        rec = {"snapshot_month": month}
        for a, b in rules.FORWARD_ROLLS:
            denom = from_bal.get((month, a), 0.0)
            num = pair_bal.get((month, a, b), 0.0)
            rec[f"{a}->{b}"] = num / denom if denom else np.nan
        rows.append(rec)
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------------------
# Vintage curves
# --------------------------------------------------------------------------------------
def vintage_curves(fact: pd.DataFrame, loans: pd.DataFrame, recoveries: pd.DataFrame,
                   as_of_month, grain: str = "Q") -> pd.DataFrame:
    """Cumulative gross / net loss and 30+ DPD (as % of original principal) by vintage and MOB.

    Right-censoring: a vintage group is shown only up to the MOB that *every* origination
    month in the group has reached by `as_of_month`.
    """
    as_of = pd.Timestamp(as_of_month)
    ln = loans[["loan_id", "origination_date", "original_principal"]].copy()
    ln["vintage_month"] = ln["origination_date"].dt.to_period("M").dt.to_timestamp()
    ln["vintage"] = ln["vintage_month"].dt.to_period(grain).astype(str)
    grp = ln.groupby("vintage").agg(original_principal=("original_principal", "sum"),
                                    loans=("loan_id", "count"),
                                    last_vintage_month=("vintage_month", "max")).reset_index()
    grp["max_mob"] = month_diff(pd.Series([as_of] * len(grp)), grp["last_vintage_month"]).values

    f = fact.merge(ln[["loan_id", "vintage"]], on="loan_id")
    f["dq30_bal"] = np.where(f["dpd_bucket"].isin(rules.DQ30_BUCKETS), f["ending_balance"], 0.0)
    by_mob = f.groupby(["vintage", "mob"]).agg(gross_co=("gross_charge_off", "sum"),
                                               dq30_bal=("dq30_bal", "sum"),
                                               outstanding=("ending_balance", "sum")).reset_index()
    r = recoveries.merge(ln[["loan_id", "vintage", "vintage_month"]], on="loan_id")
    r["mob"] = month_diff(r["recovery_date"].dt.to_period("M").dt.to_timestamp(), r["vintage_month"])
    rec = r.groupby(["vintage", "mob"])["recovery_amount"].sum().rename("recoveries").reset_index()

    out = []
    for _, g in grp.iterrows():
        if g["max_mob"] < 1:
            continue
        grid = pd.DataFrame({"mob": np.arange(1, int(g["max_mob"]) + 1)})
        x = grid.merge(by_mob[by_mob["vintage"] == g["vintage"]], on="mob", how="left")
        x = x.merge(rec[rec["vintage"] == g["vintage"]][["mob", "recoveries"]], on="mob", how="left")
        x[["gross_co", "dq30_bal", "outstanding", "recoveries"]] = x[
            ["gross_co", "dq30_bal", "outstanding", "recoveries"]].fillna(0.0)
        x["vintage"] = g["vintage"]
        x["loans"] = int(g["loans"])
        x["original_principal"] = float(g["original_principal"])
        x["cum_gross_loss_rate"] = x["gross_co"].cumsum() / g["original_principal"]
        x["cum_net_loss_rate"] = (x["gross_co"].cumsum() - x["recoveries"].cumsum()) / g["original_principal"]
        x["dq30_rate_of_original"] = x["dq30_bal"] / g["original_principal"]
        x["pct_balance_remaining"] = x["outstanding"] / g["original_principal"]
        out.append(x)
    cols = ["vintage", "mob", "loans", "original_principal", "gross_co", "recoveries", "cum_gross_loss_rate",
            "cum_net_loss_rate", "dq30_rate_of_original", "pct_balance_remaining"]
    return pd.concat(out, ignore_index=True)[cols]


# --------------------------------------------------------------------------------------
# Roll-rate (Markov) runoff forecast + backtest
# --------------------------------------------------------------------------------------
def _fit(fact: pd.DataFrame, end_month, months: int):
    end = pd.Timestamp(end_month)
    start = end - pd.DateOffset(months=months - 1)
    M = roll_rate_matrix(fact, start, end, weight="balance")
    t = transitions(fact)
    t = t[(t["snapshot_month"] >= start) & (t["snapshot_month"] <= end)]
    amort = {}
    for b in ACTIVE:
        s = t[t["dpd_bucket"] == b]
        amort[b] = float(s["ending_balance"].sum() / s["beginning_balance"].sum()) if len(s) else 1.0
    return M, amort


def project_runoff(start_balances: dict, M: pd.DataFrame, amort: dict, horizon: int) -> pd.DataFrame:
    v = np.array([start_balances.get(b, 0.0) for b in ACTIVE])
    P = M.loc[ACTIVE, ACTIVE].to_numpy()
    a = np.array([amort[b] for b in ACTIVE])
    co = M.loc[ACTIVE, rules.CHARGED_OFF].to_numpy()
    po = M.loc[ACTIVE, rules.PAID_OFF].to_numpy()
    rows = []
    for h in range(1, horizon + 1):
        co_flow = float(v @ co)
        po_flow = float(v @ po)
        v = (v @ P) * a
        rows.append({"horizon": h, "projected_balance": float(v.sum()), "projected_gross_co": co_flow,
                     "projected_payoff": po_flow,
                     **{f"bal_{b}": float(x) for b, x in zip(ACTIVE, v)}})
    return pd.DataFrame(rows)


def backtest_forecast(fact: pd.DataFrame, as_of_month, horizon: int = 6, fit_months: int = 6) -> dict:
    """Fit at t0 = as_of - horizon on data <= t0, project the t0 book, compare to actuals."""
    as_of = pd.Timestamp(as_of_month)
    t0 = as_of - pd.DateOffset(months=horizon)
    M, amort = _fit(fact, t0, fit_months)
    book = fact[(fact["snapshot_month"] == t0) & fact["dpd_bucket"].isin(ACTIVE)]
    start = book.groupby("dpd_bucket")["ending_balance"].sum().to_dict()
    proj = project_runoff(start, M, amort, horizon)
    ids = set(book["loan_id"])
    fut = fact[(fact["snapshot_month"] > t0) & (fact["snapshot_month"] <= as_of) & fact["loan_id"].isin(ids)]
    actual_co = float(fut["gross_charge_off"].sum())
    actual_bal = float(fut[fut["snapshot_month"] == as_of]["ending_balance"].sum())
    pred_co = float(proj["projected_gross_co"].sum())
    pred_bal = float(proj["projected_balance"].iloc[-1])
    return {
        "t0": str(t0.date()), "horizon_months": horizon, "fit_months": fit_months,
        "start_balance": float(sum(start.values())),
        "forecast_gross_co": pred_co, "actual_gross_co": actual_co,
        "gross_co_error_pct": (pred_co - actual_co) / actual_co if actual_co else None,
        "forecast_end_balance": pred_bal, "actual_end_balance": actual_bal,
        "end_balance_error_pct": (pred_bal - actual_bal) / actual_bal if actual_bal else None,
    }


def forecast_from_as_of(fact: pd.DataFrame, as_of_month, horizon: int = 12, fit_months: int = 6) -> pd.DataFrame:
    as_of = pd.Timestamp(as_of_month)
    M, amort = _fit(fact, as_of, fit_months)
    book = fact[(fact["snapshot_month"] == as_of) & fact["dpd_bucket"].isin(ACTIVE)]
    start = book.groupby("dpd_bucket")["ending_balance"].sum().to_dict()
    proj = project_runoff(start, M, amort, horizon)
    proj["forecast_month"] = [as_of + pd.DateOffset(months=h) for h in proj["horizon"]]
    return proj


# --------------------------------------------------------------------------------------
# AI-insight inputs: risk-driver lift and anomaly flags (transparent statistics)
# --------------------------------------------------------------------------------------
def risk_driver_lift(fact: pd.DataFrame, loans: pd.DataFrame, as_of_month, window_mob: int = 12) -> pd.DataFrame:
    """Ever-60+ DPD (or charge-off) within the first `window_mob` months, by driver band."""
    as_of = pd.Timestamp(as_of_month)
    ln = loans.copy()
    ln["vintage_month"] = ln["origination_date"].dt.to_period("M").dt.to_timestamp()
    ln = ln[month_diff(pd.Series([as_of] * len(ln), index=ln.index), ln["vintage_month"]) >= window_mob]
    w = fact[(fact["mob"] <= window_mob) & fact["loan_id"].isin(ln["loan_id"])]
    bad_ids = set(w.loc[(w["days_past_due"] >= 60) | (w["dpd_bucket"] == rules.CHARGED_OFF), "loan_id"])
    ln["bad"] = ln["loan_id"].isin(bad_ids).astype(int)
    ln["score_band"] = pd.cut(ln["credit_score"], [0, 619, 659, 699, 759, 900],
                              labels=["<620", "620-659", "660-699", "700-759", "760+"]).astype(str)
    ln["dti_band"] = pd.cut(ln["dti"], [-1, 0.2, 0.35, 0.45, 10], labels=["<20%", "20-35%", "35-45%", "45%+"]).astype(str)
    base = ln["bad"].mean()
    out = []
    for driver in ["risk_grade", "product_code", "score_band", "dti_band", "channel"]:
        g = ln.groupby(driver)["bad"].agg(["mean", "count"]).reset_index()
        for _, r in g.iterrows():
            out.append({"driver": driver, "value": str(r[driver]), "loans": int(r["count"]),
                        "ever60_rate": float(r["mean"]), "lift_vs_portfolio": float(r["mean"] / base) if base else None})
    return pd.DataFrame(out).sort_values(["driver", "lift_vs_portfolio"], ascending=[True, False])


def branch_anomalies(fact: pd.DataFrame, z_threshold: float = 3.0, lookback: int = 12, min_history: int = 12,
                     std_floor: float = 0.004, min_accounts: int = 150) -> pd.DataFrame:
    """Flag branch-months whose 30+ delinquency rate departs from the branch's own baseline.

    Uses the *excess* over the portfolio rate in the same month, so portfolio-wide moves
    (seasonality, vintage mix, macro stress) do not trigger every branch at once. The
    trailing std is floored to avoid infinite z-scores on small, quiet books.
    """
    f = fact[fact["dpd_bucket"].isin(ACTIVE)].assign(
        dq30=lambda d: np.where(d["dpd_bucket"].isin(rules.DQ30_BUCKETS), d["ending_balance"], 0.0))
    b = f.groupby(["branch_id", "snapshot_month"]).agg(accounts=("loan_id", "count"), bal=("ending_balance", "sum"),
                                                       dq30=("dq30", "sum")).reset_index()
    port = f.groupby("snapshot_month").agg(p_bal=("ending_balance", "sum"), p_dq30=("dq30", "sum")).reset_index()
    b = b.merge(port, on="snapshot_month")
    b["dq30_rate"] = b["dq30"] / b["bal"]
    b["portfolio_dq30_rate"] = b["p_dq30"] / b["p_bal"]
    b["excess"] = b["dq30_rate"] - b["portfolio_dq30_rate"]
    b = b.sort_values(["branch_id", "snapshot_month"]).reset_index(drop=True)
    grp = b.groupby("branch_id")["excess"]
    b["baseline_mean"] = grp.transform(lambda s: s.shift(1).rolling(lookback, min_periods=min_history).mean())
    b["baseline_std"] = grp.transform(lambda s: s.shift(1).rolling(lookback, min_periods=min_history).std())
    b["baseline_std"] = b["baseline_std"].clip(lower=std_floor)
    b["z_score"] = (b["excess"] - b["baseline_mean"]) / b["baseline_std"]
    b["anomaly_flag"] = (b["z_score"] >= z_threshold) & (b["accounts"] >= min_accounts)
    return b.drop(columns=["p_bal", "p_dq30"])
