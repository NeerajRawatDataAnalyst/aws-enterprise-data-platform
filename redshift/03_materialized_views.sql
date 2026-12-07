-- =====================================================================================
-- Materialized views consumed by Power BI (DirectQuery/Import) and Tableau (live/extract).
-- Same definitions as sql/marts/*.sql (DuckDB) and lending_core/spark_marts.py (Spark).
-- Built on LOCAL tables so they are eligible for incremental refresh; refreshed explicitly
-- by analytics.sp_refresh_marts() at the end of each pipeline run (AUTO REFRESH NO keeps
-- BI numbers consistent within a load).
-- =====================================================================================

-- 1. Portfolio KPIs by month ---------------------------------------------------------
CREATE MATERIALIZED VIEW analytics.mv_portfolio_monthly_base
AUTO REFRESH NO
AS
SELECT
    snapshot_month,
    SUM(CASE WHEN dpd_bucket NOT IN ('CHARGED_OFF', 'PAID_OFF') THEN 1 ELSE 0 END)                         AS active_accounts,
    SUM(ending_balance)                                                                                      AS outstanding_balance,
    SUM(beginning_balance)                                                                                   AS beginning_balance,
    SUM(CASE WHEN dpd_bucket IN ('DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS') THEN ending_balance ELSE 0 END)    AS dq30_balance,
    SUM(CASE WHEN dpd_bucket = 'DPD_90_PLUS' THEN ending_balance ELSE 0 END)                                 AS dq90_balance,
    SUM(gross_charge_off)                                                                                    AS gross_charge_off,
    SUM(interest_income)                                                                                     AS interest_income,
    SUM(funding_cost)                                                                                        AS funding_cost
FROM analytics.fact_loan_month
GROUP BY snapshot_month;

-- Ratio layer as a regular view over the MV (ratios are not additive, keep them out of the MV)
CREATE OR REPLACE VIEW analytics.v_portfolio_monthly AS
SELECT
    m.*,
    COALESCE(r.recoveries, 0)                                                    AS recoveries,
    m.gross_charge_off - COALESCE(r.recoveries, 0)                               AS net_charge_off,
    (m.beginning_balance + m.outstanding_balance) / 2.0                          AS average_balance,
    m.dq30_balance / NULLIF(m.outstanding_balance, 0)                            AS dq30_rate,
    m.dq90_balance / NULLIF(m.outstanding_balance, 0)                            AS dq90_rate,
    (m.gross_charge_off - COALESCE(r.recoveries, 0)) * 12
        / NULLIF((m.beginning_balance + m.outstanding_balance) / 2.0, 0)         AS nco_rate_annualized,
    (m.interest_income - m.funding_cost) * 12
        / NULLIF((m.beginning_balance + m.outstanding_balance) / 2.0, 0)         AS nim_annualized
FROM analytics.mv_portfolio_monthly_base m
LEFT JOIN (
    SELECT recovery_month, SUM(recovery_amount) AS recoveries
    FROM analytics.recoveries GROUP BY recovery_month
) r ON r.recovery_month = m.snapshot_month
WITH NO SCHEMA BINDING;

-- 2. Roll-rate flows (balance + count weighted) --------------------------------------
CREATE MATERIALIZED VIEW analytics.mv_roll_rate_flows
AUTO REFRESH NO
AS
SELECT
    snapshot_month,
    prev_dpd_bucket        AS from_bucket,
    dpd_bucket             AS to_bucket,
    SUM(beginning_balance) AS flow_balance,
    COUNT(*)               AS flow_accounts
FROM analytics.fact_loan_month
WHERE prev_dpd_bucket IN ('CURRENT', 'DPD_1_29', 'DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS')
GROUP BY snapshot_month, prev_dpd_bucket, dpd_bucket;

-- 3. Vintage performance by MOB (cumulative curves computed in the semantic layer / view) ---
CREATE MATERIALIZED VIEW analytics.mv_vintage_mob
AUTO REFRESH NO
AS
SELECT
    d.vintage_quarter,
    f.mob,
    SUM(f.gross_charge_off)                                                                                  AS gross_co,
    SUM(CASE WHEN f.dpd_bucket IN ('DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS') THEN f.ending_balance ELSE 0 END) AS dq30_balance,
    SUM(f.ending_balance)                                                                                    AS outstanding
FROM analytics.fact_loan_month f
JOIN analytics.dim_loan d ON d.loan_id = f.loan_id
GROUP BY d.vintage_quarter, f.mob;

-- 4. Branch x product x month (operational / collections pages; RLS attached in 05) ------
CREATE MATERIALIZED VIEW analytics.mv_branch_product_monthly
AUTO REFRESH NO
AS
SELECT
    snapshot_month,
    region_code,
    branch_id,
    product_code,
    SUM(CASE WHEN dpd_bucket NOT IN ('CHARGED_OFF', 'PAID_OFF') THEN 1 ELSE 0 END)                         AS active_accounts,
    SUM(ending_balance)                                                                                      AS outstanding_balance,
    SUM(beginning_balance)                                                                                   AS beginning_balance,
    SUM(CASE WHEN dpd_bucket IN ('DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS') THEN ending_balance ELSE 0 END)    AS dq30_balance,
    SUM(CASE WHEN dpd_bucket = 'DPD_90_PLUS' THEN ending_balance ELSE 0 END)                                 AS dq90_balance,
    SUM(gross_charge_off)                                                                                    AS gross_charge_off,
    SUM(interest_income)                                                                                     AS interest_income,
    SUM(funding_cost)                                                                                        AS funding_cost
FROM analytics.fact_loan_month
GROUP BY snapshot_month, region_code, branch_id, product_code;

GRANT SELECT ON analytics.mv_portfolio_monthly_base, analytics.v_portfolio_monthly,
                analytics.mv_roll_rate_flows, analytics.mv_vintage_mob
    TO ROLE bi_executive, ROLE bi_risk_analyst;
GRANT SELECT ON analytics.mv_branch_product_monthly, analytics.fact_loan_month,
                analytics.dim_loan, analytics.dim_branch, analytics.dim_product, analytics.dim_date
    TO ROLE bi_risk_analyst, ROLE bi_regional;
