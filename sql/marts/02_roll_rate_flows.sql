-- =====================================================================================
-- mart_roll_rate_flows : balance-weighted bucket transitions by month (DuckDB dialect)
-- Grain : snapshot_month x from_bucket x to_bucket
-- Definition
--   roll_rate(i -> j, t) = SUM(beginning_balance | prev bucket i at t-1, bucket j at t)
--                          / SUM(beginning_balance | prev bucket i at t-1)
--   Weighting by beginning balance (= prior month-end balance) means each row of the
--   matrix sums to 1 and the matrix can be chained (Markov flow-to-loss forecasting).
--   To compute a multi-month matrix, SUM the flows first, then divide (never average rates).
-- =====================================================================================
WITH t AS (
    SELECT snapshot_month,
           prev_dpd_bucket       AS from_bucket,
           dpd_bucket            AS to_bucket,
           SUM(beginning_balance) AS flow_balance,
           COUNT(*)               AS flow_accounts
    FROM fact_loan_month
    WHERE prev_dpd_bucket IN ('CURRENT', 'DPD_1_29', 'DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS')
    GROUP BY 1, 2, 3
)
SELECT
    snapshot_month,
    from_bucket,
    to_bucket,
    flow_balance,
    flow_accounts,
    flow_balance / NULLIF(SUM(flow_balance) OVER (PARTITION BY snapshot_month, from_bucket), 0) AS roll_rate_balance,
    flow_accounts * 1.0 / NULLIF(SUM(flow_accounts) OVER (PARTITION BY snapshot_month, from_bucket), 0) AS roll_rate_count
FROM t
ORDER BY snapshot_month, from_bucket, to_bucket;
