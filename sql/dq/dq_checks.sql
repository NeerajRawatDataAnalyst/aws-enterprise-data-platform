-- =====================================================================================
-- Data-quality checks on curated + analytics tables (DuckDB dialect).
-- Each branch returns: check_name, severity, layer, failed_rows. Expectation: failed_rows = 0.
-- The same rules run in Glue Data Quality as DQDL (glue/dq/*.dqdl); this file lets the
-- local runner and CI enforce them without AWS. severity CRITICAL fails the pipeline.
-- =====================================================================================
SELECT 'payments_pk_unique' AS check_name, 'CRITICAL' AS severity, 'curated' AS layer,
       COUNT(*) AS failed_rows
FROM (SELECT loan_id, as_of_date FROM curated_loan_payments GROUP BY 1, 2 HAVING COUNT(*) > 1)

UNION ALL
SELECT 'payments_orphan_loan', 'CRITICAL', 'curated', COUNT(*)
FROM curated_loan_payments p LEFT JOIN curated_loans l USING (loan_id) WHERE l.loan_id IS NULL

UNION ALL
SELECT 'payments_non_negative_amounts', 'CRITICAL', 'curated', COUNT(*)
FROM curated_loan_payments
WHERE ending_balance < 0 OR amount_paid < 0 OR principal_paid < 0 OR interest_paid < 0 OR days_past_due < 0

UNION ALL
SELECT 'payments_split_reconciles', 'HIGH', 'curated', COUNT(*)
FROM curated_loan_payments
WHERE ABS(amount_paid - principal_paid - interest_paid) > 0.05

UNION ALL
SELECT 'status_dpd_consistent', 'HIGH', 'curated', COUNT(*)
FROM curated_loan_payments
WHERE (account_status = 'CURRENT' AND days_past_due > 0)
   OR (account_status = 'DELINQUENT' AND days_past_due = 0)

UNION ALL
SELECT 'balance_roll_forward', 'CRITICAL', 'analytics', COUNT(*)
FROM fact_loan_month
WHERE ABS(beginning_balance - principal_paid - gross_charge_off - ending_balance) > 0.05

UNION ALL
SELECT 'charge_off_policy_breach', 'HIGH', 'analytics', COUNT(*)
FROM fact_loan_month f JOIN curated_products p USING (product_code)
WHERE f.dpd_bucket NOT IN ('CHARGED_OFF', 'PAID_OFF') AND f.days_past_due >= p.charge_off_dpd

UNION ALL
SELECT 'rows_after_terminal_state', 'CRITICAL', 'analytics', COUNT(*)
FROM (
    SELECT loan_id, snapshot_month,
           LAG(dpd_bucket) OVER (PARTITION BY loan_id ORDER BY snapshot_month) AS prev_bucket
    FROM fact_loan_month
) x
WHERE prev_bucket IN ('CHARGED_OFF', 'PAID_OFF')

UNION ALL
SELECT 'recovery_without_charge_off', 'HIGH', 'curated', COUNT(*)
FROM curated_recoveries r
LEFT JOIN (SELECT loan_id, MIN(as_of_date) AS co_date FROM curated_loan_payments
           WHERE account_status = 'CHARGED_OFF' GROUP BY 1) c USING (loan_id)
WHERE c.loan_id IS NULL OR r.recovery_date <= c.co_date

UNION ALL
SELECT 'funding_rate_coverage', 'CRITICAL', 'analytics', COUNT(*)
FROM fact_loan_month WHERE cost_of_funds_rate IS NULL

UNION ALL
SELECT 'bucket_domain', 'CRITICAL', 'analytics', COUNT(*)
FROM fact_loan_month
WHERE dpd_bucket NOT IN ('CURRENT', 'DPD_1_29', 'DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS', 'CHARGED_OFF', 'PAID_OFF')

UNION ALL
SELECT 'borrower_raw_pii_absent', 'CRITICAL', 'curated', COUNT(*)
FROM information_schema.columns
WHERE table_name = 'curated_borrowers'
  AND column_name IN ('first_name', 'last_name', 'email', 'phone', 'national_id', 'address_line1', 'date_of_birth', 'postal_code');
