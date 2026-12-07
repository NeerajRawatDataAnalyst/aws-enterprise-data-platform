-- =====================================================================================
-- mart_portfolio_monthly : portfolio KPIs by servicing month (DuckDB dialect)
-- Redshift equivalent    : redshift/03_materialized_views.sql (mv_portfolio_monthly)
-- Grain                  : one row per snapshot_month
-- Notes
--   * outstanding_balance is SEMI-ADDITIVE: valid across loans/products/branches,
--     never summed across months (use month-end or an average of month-ends).
--   * average_balance = (sum beginning + sum ending) / 2 for the month's population,
--     the denominator for annualized NCO and NIM.
-- =====================================================================================
WITH m AS (
    SELECT
        snapshot_month,
        SUM(CASE WHEN dpd_bucket NOT IN ('CHARGED_OFF', 'PAID_OFF') THEN 1 ELSE 0 END)              AS active_accounts,
        SUM(ending_balance)                                                                          AS outstanding_balance,
        SUM(beginning_balance)                                                                       AS beginning_balance,
        SUM(CASE WHEN dpd_bucket IN ('DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS') THEN ending_balance ELSE 0 END) AS dq30_balance,
        SUM(CASE WHEN dpd_bucket = 'DPD_90_PLUS' THEN ending_balance ELSE 0 END)                     AS dq90_balance,
        SUM(gross_charge_off)                                                                        AS gross_charge_off,
        SUM(CASE WHEN gross_charge_off > 0 THEN 1 ELSE 0 END)                                         AS charge_off_accounts,
        SUM(interest_income)                                                                         AS interest_income,
        SUM(funding_cost)                                                                            AS funding_cost
    FROM fact_loan_month
    GROUP BY snapshot_month
),
r AS (
    SELECT CAST(DATE_TRUNC('month', recovery_date) AS DATE) AS snapshot_month,
           SUM(recovery_amount)                             AS recoveries
    FROM curated_recoveries
    GROUP BY 1
)
SELECT
    m.snapshot_month,
    m.active_accounts,
    m.outstanding_balance,
    m.beginning_balance,
    m.dq30_balance,
    m.dq90_balance,
    m.gross_charge_off,
    m.charge_off_accounts,
    COALESCE(r.recoveries, 0)                                                     AS recoveries,
    m.gross_charge_off - COALESCE(r.recoveries, 0)                                AS net_charge_off,
    (m.beginning_balance + m.outstanding_balance) / 2                             AS average_balance,
    m.dq30_balance / NULLIF(m.outstanding_balance, 0)                             AS dq30_rate,
    m.dq90_balance / NULLIF(m.outstanding_balance, 0)                             AS dq90_rate,
    (m.gross_charge_off - COALESCE(r.recoveries, 0)) * 12
        / NULLIF((m.beginning_balance + m.outstanding_balance) / 2, 0)            AS nco_rate_annualized,
    m.interest_income,
    m.funding_cost,
    m.interest_income - m.funding_cost                                            AS net_interest_income,
    (m.interest_income - m.funding_cost) * 12
        / NULLIF((m.beginning_balance + m.outstanding_balance) / 2, 0)            AS nim_annualized,
    (m.interest_income - m.funding_cost - (m.gross_charge_off - COALESCE(r.recoveries, 0))) * 12
        / NULLIF((m.beginning_balance + m.outstanding_balance) / 2, 0)            AS risk_adjusted_margin
FROM m
LEFT JOIN r ON r.snapshot_month = m.snapshot_month
ORDER BY m.snapshot_month;
