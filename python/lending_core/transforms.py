"""pandas implementation of the Glue transformations (raw -> curated -> analytics fact).

Mirrors glue/jobs/raw_to_curated.py and glue/jobs/curated_to_analytics.py step for step
so reviewers can run the same logic locally without an AWS account.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import pii, rules

_DECIMAL = re.compile(r"decimal\((\d+),(\d+)\)")


class SchemaError(ValueError):
    """Raised when a raw file is structurally incompatible with its contract."""


@dataclass
class EnforceResult:
    clean: pd.DataFrame
    rejects: pd.DataFrame
    dropped_columns: list[str]


def _coerce(series: pd.Series, spark_type: str) -> pd.Series:
    s = series.astype("string").str.strip()
    s = s.mask(s == "")
    if spark_type == "string":
        return s
    if spark_type == "int":
        num = pd.to_numeric(s, errors="coerce")
        num = num.where(num.isna() | (num == np.floor(num)))
        return num.astype("Int64")
    m = _DECIMAL.fullmatch(spark_type)
    if m:
        return pd.to_numeric(s, errors="coerce").round(int(m.group(2)))
    if spark_type == "date":
        return pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    if spark_type == "timestamp":
        return pd.to_datetime(s, utc=True, errors="coerce", format="ISO8601")
    raise SchemaError(f"unsupported contract type {spark_type}")


def enforce_schema(raw: pd.DataFrame, entity: str) -> EnforceResult:
    """Cast every contract column; quarantine rows with failed casts or null violations.

    Equivalent Glue behaviour: `cast()` per contract column, then split the frame on
    `_reject_reason IS NULL` and write rejects to s3://<raw>/quarantine/.
    """
    contract = rules.CONTRACTS[entity]
    expected = [c[0] for c in contract["columns"]]
    missing = [c for c in expected if c not in raw.columns]
    if missing:
        raise SchemaError(f"{entity}: missing contract columns {missing}")
    dropped = [c for c in raw.columns if c not in expected]

    out = pd.DataFrame(index=raw.index)
    reason = pd.Series(pd.NA, index=raw.index, dtype="string")
    for name, spark_type, nullable in contract["columns"]:
        raw_col = raw[name].astype("string").str.strip()
        raw_present = raw_col.notna() & (raw_col != "")
        typed = _coerce(raw[name], spark_type)
        cast_failed = raw_present & typed.isna()
        null_violation = (~raw_present) & (not nullable)
        reason = reason.mask(reason.isna() & cast_failed, f"cast_failed:{name}")
        reason = reason.mask(reason.isna() & null_violation, f"null_violation:{name}")
        out[name] = typed

    bad = reason.notna()
    rejects = raw.loc[bad, expected].copy()
    rejects["_reject_reason"] = reason[bad]
    return EnforceResult(clean=out.loc[~bad].reset_index(drop=True), rejects=rejects.reset_index(drop=True),
                         dropped_columns=dropped)


def dedupe_latest(df: pd.DataFrame, keys: list[str], order_by: str) -> pd.DataFrame:
    """Keep the latest record per business key (row_number() over (partition by keys order by ts desc) = 1)."""
    ordered = df.sort_values(keys + [order_by], ascending=[True] * len(keys) + [False], kind="mergesort")
    return ordered.drop_duplicates(subset=keys, keep="first").reset_index(drop=True)


def curate_borrowers(borrowers: pd.DataFrame, pepper: str) -> pd.DataFrame:
    """Apply PII_POLICY: tokenize identifiers, drop direct identifiers, generalize quasi-identifiers."""
    out = borrowers.copy()
    policy = rules.PII_POLICY["borrowers"]
    for col, action in policy.items():
        if action == "tokenize":
            out[f"{col}_token"] = [pii.tokenize(None if pd.isna(v) else str(v), pepper, kind=col) for v in out[col]]
            out = out.drop(columns=[col])
        elif action == "drop":
            out = out.drop(columns=[col])
        elif action == "generalize_year":
            out["birth_year"] = out[col].dt.year.astype("Int64")
            out = out.drop(columns=[col])
        elif action == "generalize_zip3":
            out["postal_zip3"] = [pii.generalize_zip3(None if pd.isna(v) else str(v)) for v in out[col]]
            out = out.drop(columns=[col])
    out["email_domain"] = None  # derived below without exposing local-part
    if "email_token" in out.columns:
        # domain is low-risk and useful for fraud analytics; derived from raw before drop
        out["email_domain"] = [
            (str(e).strip().lower().split("@", 1)[1] if isinstance(e, str) and "@" in e else None)
            for e in borrowers["email"]
        ]
    return out


def curate_payments(payments: pd.DataFrame) -> pd.DataFrame:
    out = payments.copy()
    unknown = set(out["status_code"].unique()) - set(rules.STATUS_MAP)
    if unknown:
        raise SchemaError(f"unknown status codes {sorted(unknown)}")
    out["account_status"] = out["status_code"].map(rules.STATUS_MAP)
    out["payoff_type"] = np.select(
        [out["status_code"] == "PP", out["status_code"] == "PO"], ["PREPAID", "MATURED"], default=None
    )
    return out


def assign_buckets(dpd: pd.Series, status: pd.Series) -> pd.Series:
    """Vectorised version of rules.dpd_bucket (same precedence: terminal status first)."""
    conds, labels = [], []
    for s in rules.TERMINAL_STATES:
        conds.append(status == s)
        labels.append(s)
    d = dpd.astype("float64")
    if ((d < 0) & ~status.isin(rules.TERMINAL_STATES)).any():
        raise ValueError("negative days_past_due on active account")
    for label, lo, hi in rules.DPD_BUCKETS:
        conds.append((d >= lo) & (d <= hi) if hi is not None else d >= lo)
        labels.append(label)
    return pd.Series(np.select(conds, labels, default="UNKNOWN"), index=dpd.index)


def month_diff(later: pd.Series, earlier: pd.Series) -> pd.Series:
    return (later.dt.year - earlier.dt.year) * 12 + (later.dt.month - earlier.dt.month)


def build_loan_month(payments: pd.DataFrame, loans: pd.DataFrame, funding: pd.DataFrame) -> pd.DataFrame:
    """Loan x month performance snapshot (grain: one row per loan per servicing month-end).

    * beginning_balance = prior month ending balance (original principal in the first month)
    * mob = months on book, origination month = MOB 0, first payment month = MOB 1
    * prev_dpd_bucket drives roll-rate transitions (NULL in the first servicing month)
    * funding_cost = beginning_balance x monthly cost of funds (fund-transfer-pricing proxy)
    """
    cols = ["loan_id", "branch_id", "product_code", "channel", "risk_grade", "credit_score",
            "origination_date", "original_principal", "apr", "term_months"]
    df = payments.merge(loans[cols], on="loan_id", how="inner", validate="many_to_one")
    df["snapshot_month"] = df["as_of_date"].dt.to_period("M").dt.to_timestamp()
    df["vintage_month"] = df["origination_date"].dt.to_period("M").dt.to_timestamp()
    df["mob"] = month_diff(df["snapshot_month"], df["vintage_month"]).astype("int64")
    df = df.sort_values(["loan_id", "as_of_date"], kind="mergesort").reset_index(drop=True)
    g = df.groupby("loan_id", sort=False)
    df["beginning_balance"] = g["ending_balance"].shift(1)
    df["beginning_balance"] = df["beginning_balance"].fillna(df["original_principal"]).round(2)
    df["dpd_bucket"] = assign_buckets(df["days_past_due"], df["account_status"])
    df["prev_dpd_bucket"] = df.groupby("loan_id", sort=False)["dpd_bucket"].shift(1)
    f = funding.rename(columns={"month_start": "snapshot_month"})
    df = df.merge(f, on="snapshot_month", how="left", validate="many_to_one")
    if df["cost_of_funds_rate"].isna().any():
        raise ValueError("missing cost_of_funds_rate for some snapshot months")
    df["funding_cost"] = (df["beginning_balance"] * df["cost_of_funds_rate"] / 12).round(2)
    df["gross_charge_off"] = df["charge_off_amount"].astype(float)
    df["interest_income"] = df["interest_paid"].astype(float)
    keep = ["loan_id", "snapshot_month", "as_of_date", "vintage_month", "mob", "branch_id", "product_code",
            "channel", "risk_grade", "credit_score", "original_principal", "apr", "term_months",
            "beginning_balance", "scheduled_payment", "amount_paid", "principal_paid", "interest_income",
            "ending_balance", "days_past_due", "account_status", "payoff_type", "dpd_bucket", "prev_dpd_bucket",
            "gross_charge_off", "cost_of_funds_rate", "funding_cost"]
    return df[keep]
