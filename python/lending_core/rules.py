"""Single source of truth for lending business rules and data contracts.

Pure Python (stdlib only). Imported by:
  * glue/jobs/*.py (PySpark) - shipped as lending_core.zip via --extra-py-files
  * python/lending_core/transforms.py + analytics.py (pandas local runner)
  * python/tests (pytest)

Definitions follow common US consumer/commercial lending practice:
  * Delinquency is *contractual*: days past due (DPD) is measured at month-end from the
    oldest unpaid installment due date.
  * Buckets: Current (0), 1-29, 30-59, 60-89, 90+. "30+ delinquency" = 30-59 + 60-89 + 90+.
  * Charge-off: closed-end retail at 120 DPD; residential-secured (home equity) at 180 DPD
    (mirrors the FFIEC Uniform Retail Credit Classification policy, described generically).
  * Terminal states CHARGED_OFF and PAID_OFF override DPD.
"""

from __future__ import annotations

from typing import Optional

# --------------------------------------------------------------------------------------
# Delinquency buckets
# --------------------------------------------------------------------------------------
# (label, min_dpd inclusive, max_dpd inclusive | None = open-ended)
DPD_BUCKETS: list[tuple[str, int, Optional[int]]] = [
    ("CURRENT", 0, 0),
    ("DPD_1_29", 1, 29),
    ("DPD_30_59", 30, 59),
    ("DPD_60_89", 60, 89),
    ("DPD_90_PLUS", 90, None),
]
CHARGED_OFF = "CHARGED_OFF"
PAID_OFF = "PAID_OFF"
TERMINAL_STATES: tuple[str, ...] = (CHARGED_OFF, PAID_OFF)
ACTIVE_BUCKETS: tuple[str, ...] = tuple(b[0] for b in DPD_BUCKETS)
BUCKET_ORDER: tuple[str, ...] = ACTIVE_BUCKETS + TERMINAL_STATES
DQ30_BUCKETS: tuple[str, ...] = ("DPD_30_59", "DPD_60_89", "DPD_90_PLUS")
DQ90_BUCKETS: tuple[str, ...] = ("DPD_90_PLUS",)

# Forward roll rates reported to the risk committee (from -> next worse bucket / charge-off)
FORWARD_ROLLS: tuple[tuple[str, str], ...] = (
    ("CURRENT", "DPD_1_29"),
    ("DPD_1_29", "DPD_30_59"),
    ("DPD_30_59", "DPD_60_89"),
    ("DPD_60_89", "DPD_90_PLUS"),
    ("DPD_90_PLUS", CHARGED_OFF),
)

# Charge-off policy by product (days past due at which the balance is charged off)
CHARGE_OFF_DPD: dict[str, int] = {"PL": 120, "AUTO": 120, "SBL": 120, "HEL": 180}

# Raw servicing-tape status codes -> curated account_status
STATUS_MAP: dict[str, str] = {
    "C": "CURRENT",
    "D": "DELINQUENT",
    "CO": CHARGED_OFF,
    "PO": PAID_OFF,  # matured
    "PP": PAID_OFF,  # prepaid in full
}


def dpd_bucket(days_past_due: Optional[int], account_status: Optional[str] = None) -> str:
    """Map a month-end DPD (and account status) to a delinquency bucket.

    Terminal statuses take precedence over DPD (a charged-off account carries
    a zero balance and leaves the delinquency denominators).
    """
    if account_status in TERMINAL_STATES:
        return account_status  # type: ignore[return-value]
    if days_past_due is None:
        raise ValueError("days_past_due is required for non-terminal accounts")
    dpd = int(days_past_due)
    if dpd < 0:
        raise ValueError(f"days_past_due cannot be negative: {dpd}")
    for label, lo, hi in DPD_BUCKETS:
        if dpd >= lo and (hi is None or dpd <= hi):
            return label
    raise AssertionError("unreachable: buckets are exhaustive for dpd >= 0")


def spark_bucket_case_sql(dpd_col: str = "days_past_due", status_col: str = "account_status") -> str:
    """Render the bucket rule as an ANSI SQL CASE expression.

    Used by the Glue job (F.expr) so Spark, DuckDB and Redshift apply the identical rule.
    """
    parts = [f"WHEN {status_col} = '{s}' THEN '{s}'" for s in TERMINAL_STATES]
    for label, lo, hi in DPD_BUCKETS:
        if hi is None:
            parts.append(f"WHEN {dpd_col} >= {lo} THEN '{label}'")
        else:
            parts.append(f"WHEN {dpd_col} BETWEEN {lo} AND {hi} THEN '{label}'")
    return "CASE " + " ".join(parts) + " END"


# --------------------------------------------------------------------------------------
# Data contracts (raw -> curated). Types are Spark SQL type names so the Glue job can
# `cast()` directly; the pandas runner maps them in transforms.py.
# --------------------------------------------------------------------------------------
CONTRACTS: dict[str, dict] = {
    "loan_payments": {
        "version": "1.0",
        "primary_key": ["loan_id", "as_of_date"],
        "dedupe_order_by": "ingest_ts",
        "partition_by": "as_of_date",
        "columns": [
            ("loan_id", "string", False),
            ("as_of_date", "date", False),
            ("scheduled_payment", "decimal(18,2)", False),
            ("amount_paid", "decimal(18,2)", False),
            ("principal_paid", "decimal(18,2)", False),
            ("interest_paid", "decimal(18,2)", False),
            ("ending_balance", "decimal(18,2)", False),
            ("days_past_due", "int", False),
            ("status_code", "string", False),
            ("charge_off_amount", "decimal(18,2)", False),
            ("ingest_ts", "timestamp", False),
        ],
    },
    "loans": {
        "version": "1.0",
        "primary_key": ["loan_id"],
        "columns": [
            ("loan_id", "string", False),
            ("borrower_id", "string", False),
            ("branch_id", "string", False),
            ("product_code", "string", False),
            ("channel", "string", False),
            ("origination_date", "date", False),
            ("first_payment_date", "date", False),
            ("original_principal", "decimal(18,2)", False),
            ("apr", "decimal(9,4)", False),
            ("term_months", "int", False),
            ("scheduled_payment", "decimal(18,2)", False),
            ("payment_due_day", "int", False),
            ("risk_grade", "string", False),
            ("credit_score", "int", False),
            ("dti", "decimal(9,4)", False),
            ("collateral_value", "decimal(18,2)", True),
        ],
    },
    "borrowers": {
        "version": "1.0",
        "primary_key": ["borrower_id"],
        "columns": [
            ("borrower_id", "string", False),
            ("first_name", "string", False),
            ("last_name", "string", False),
            ("email", "string", True),
            ("phone", "string", True),
            ("national_id", "string", False),
            ("date_of_birth", "date", False),
            ("address_line1", "string", True),
            ("postal_code", "string", False),
            ("state_code", "string", False),
            ("annual_income", "decimal(18,2)", False),
            ("employment_status", "string", False),
            ("customer_since", "date", False),
        ],
    },
    "recoveries": {
        "version": "1.0",
        "primary_key": ["recovery_id"],
        "columns": [
            ("recovery_id", "string", False),
            ("loan_id", "string", False),
            ("recovery_date", "date", False),
            ("recovery_amount", "decimal(18,2)", False),
            ("recovery_type", "string", False),
        ],
    },
    "products": {
        "version": "1.0",
        "primary_key": ["product_code"],
        "columns": [
            ("product_code", "string", False),
            ("product_name", "string", False),
            ("secured_flag", "string", False),
            ("charge_off_dpd", "int", False),
            ("min_term_months", "int", False),
            ("max_term_months", "int", False),
        ],
    },
    "branches": {
        "version": "1.0",
        "primary_key": ["branch_id"],
        "columns": [
            ("branch_id", "string", False),
            ("branch_name", "string", False),
            ("region_code", "string", False),
            ("state_code", "string", False),
            ("opened_date", "date", False),
        ],
    },
    "funding_rates": {
        "version": "1.0",
        "primary_key": ["month_start"],
        "columns": [
            ("month_start", "date", False),
            ("cost_of_funds_rate", "decimal(9,6)", False),
        ],
    },
}

# PII handling policy applied raw -> curated (see docs/security.md, docs/data-governance.md)
#   tokenize        -> salted SHA-256 token (deterministic, joinable, not reversible without the pepper)
#   drop            -> removed from curated
#   generalize_year -> date reduced to year
#   generalize_zip3 -> postal code reduced to 3-digit prefix
PII_POLICY: dict[str, dict[str, str]] = {
    "borrowers": {
        "email": "tokenize",
        "phone": "tokenize",
        "national_id": "tokenize",
        "first_name": "drop",
        "last_name": "drop",
        "address_line1": "drop",
        "date_of_birth": "generalize_year",
        "postal_code": "generalize_zip3",
    }
}

# Lake Formation LF-tag values per curated column (column-level governance)
LF_TAG_SENSITIVITY: dict[str, dict[str, str]] = {
    "borrowers": {
        "email_token": "confidential",
        "phone_token": "confidential",
        "national_id_token": "restricted",
        "annual_income": "confidential",
        "birth_year": "internal",
        "postal_zip3": "internal",
    }
}


def contract_columns(entity: str) -> list[str]:
    return [c[0] for c in CONTRACTS[entity]["columns"]]
