-- =====================================================================================
-- analytics.sp_refresh_marts() - called by Step Functions (RefreshRedshiftMarts state)
-- 1. Reload the months rebuilt by the Glue/EMR job from the Iceberg fact via Spectrum
--    (delete + insert of a bounded window = idempotent, re-runnable).
--    After an EMR BACKFILL call it with a large window, e.g. CALL analytics.sp_refresh_marts(240);
-- 2. Refresh MVs (incremental where eligible).
-- Dimensions (dim_loan/branch/product/date, recoveries) are reloaded by a sibling procedure
-- from the curated zone via a second external schema (omitted here for brevity).
-- =====================================================================================
CREATE OR REPLACE PROCEDURE analytics.sp_refresh_marts(rebuild_months INT DEFAULT 4)
AS $$
DECLARE
    v_from DATE;
BEGIN
    SELECT DATEADD(month, -(rebuild_months - 1), MAX(snapshot_month))::DATE
      INTO v_from
      FROM lake_analytics.fact_loan_month;

    DELETE FROM analytics.fact_loan_month WHERE snapshot_month >= v_from;

    INSERT INTO analytics.fact_loan_month
    SELECT f.loan_id, f.snapshot_month, f.vintage_month, f.mob, f.branch_id, b.region_code,
           f.product_code, f.channel, f.risk_grade, f.credit_score, f.original_principal, f.apr,
           f.beginning_balance, f.scheduled_payment, f.amount_paid, f.principal_paid,
           f.interest_income, f.ending_balance, f.days_past_due, f.dpd_bucket, f.prev_dpd_bucket,
           f.gross_charge_off, f.cost_of_funds_rate, f.funding_cost
      FROM lake_analytics.fact_loan_month f
      JOIN analytics.dim_branch b ON b.branch_id = f.branch_id
     WHERE f.snapshot_month >= v_from;

    REFRESH MATERIALIZED VIEW analytics.mv_portfolio_monthly_base;
    REFRESH MATERIALIZED VIEW analytics.mv_roll_rate_flows;
    REFRESH MATERIALIZED VIEW analytics.mv_vintage_mob;
    REFRESH MATERIALIZED VIEW analytics.mv_branch_product_monthly;

    RAISE INFO 'sp_refresh_marts reloaded months >= %', v_from;
END;
$$ LANGUAGE plpgsql
SECURITY DEFINER;

GRANT EXECUTE ON PROCEDURE analytics.sp_refresh_marts(INT) TO ROLE etl_pipeline;
-- NB: Redshift auto-runs ANALYZE / VACUUM (auto table optimization); no manual maintenance step.
