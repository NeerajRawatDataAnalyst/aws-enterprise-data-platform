-- =====================================================================================
-- Iceberg table maintenance (scheduled weekly; alternatively Glue Data Catalog automatic
-- compaction / snapshot retention can be enabled per table).
-- =====================================================================================

-- Compact small files written by daily MERGEs (merge-on-read delete files included)
OPTIMIZE lendlake_prod_curated.loan_payments REWRITE DATA USING BIN_PACK
WHERE as_of_date >= date_add('month', -3, current_date);

OPTIMIZE lendlake_prod_analytics.fact_loan_month REWRITE DATA USING BIN_PACK;

-- Expire snapshots older than the table's retention and remove orphan files
VACUUM lendlake_prod_curated.loan_payments;
VACUUM lendlake_prod_analytics.fact_loan_month;

-- Retention is a table property (Athena honours it in VACUUM)
ALTER TABLE lendlake_prod_analytics.fact_loan_month SET TBLPROPERTIES (
    'vacuum_max_snapshot_age_seconds' = '2592000',   -- 30 days of time travel on the published fact
    'vacuum_min_snapshots_to_keep'    = '10'
);
