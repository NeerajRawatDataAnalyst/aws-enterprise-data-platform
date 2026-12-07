"""Landing-zone contracts known to the ingest validator Lambda.

Kept dependency-free so the Lambda zip stays tiny. A pytest (test_lambda_validation.py::
test_lambda_contracts_match_lending_core) fails the build if these drift from
python/lending_core/rules.py, the single source of truth used by the Glue jobs.
"""

SOURCES = {
    "loan_payments": {
        "version": "1.0",
        "columns": ["loan_id", "as_of_date", "scheduled_payment", "amount_paid", "principal_paid", "interest_paid",
                    "ending_balance", "days_past_due", "status_code", "charge_off_amount", "ingest_ts"],
        "glue_job_key": "raw_to_curated",
    },
    "loans": {
        "version": "1.0",
        "columns": ["loan_id", "borrower_id", "branch_id", "product_code", "channel", "origination_date",
                    "first_payment_date", "original_principal", "apr", "term_months", "scheduled_payment",
                    "payment_due_day", "risk_grade", "credit_score", "dti", "collateral_value"],
        "glue_job_key": "raw_to_curated",
    },
    "borrowers": {
        "version": "1.0",
        "columns": ["borrower_id", "first_name", "last_name", "email", "phone", "national_id", "date_of_birth",
                    "address_line1", "postal_code", "state_code", "annual_income", "employment_status",
                    "customer_since"],
        "glue_job_key": "raw_to_curated",
    },
    "recoveries": {
        "version": "1.0",
        "columns": ["recovery_id", "loan_id", "recovery_date", "recovery_amount", "recovery_type"],
        "glue_job_key": "raw_to_curated",
    },
}

ALLOWED_EXTENSIONS = (".csv", ".csv.gz", ".parquet")
MAX_FILES_PER_BATCH = 500
