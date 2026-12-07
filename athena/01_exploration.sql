-- =====================================================================================
-- Athena (engine v3) ad hoc queries over the analytics Iceberg tables.
-- Workgroup: lendlake-<env>-analysts (10 GB scan cutoff, SSE-KMS results).
-- Lake Formation decides which tables/columns each analyst sees (LF-tags).
-- =====================================================================================

-- Latest-month portfolio snapshot (partition pruning on snapshot_month)
SELECT product_code,
       COUNT_IF(dpd_bucket NOT IN ('CHARGED_OFF', 'PAID_OFF'))                                   AS active_accounts,
       SUM(ending_balance)                                                                     AS outstanding_balance,
       SUM(IF(dpd_bucket IN ('DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS'), ending_balance, 0))
           / NULLIF(SUM(ending_balance), 0)                                                    AS dq30_rate
FROM lendlake_prod_analytics.fact_loan_month
WHERE snapshot_month = (SELECT MAX(snapshot_month) FROM lendlake_prod_analytics.fact_loan_month)
GROUP BY product_code
ORDER BY outstanding_balance DESC;

-- Trailing-6-month roll-rate matrix (sum flows first, then divide)
WITH flows AS (
    SELECT from_bucket, to_bucket, SUM(flow_balance) AS bal
    FROM lendlake_prod_analytics.mart_roll_rate_flows
    WHERE snapshot_month > date_add('month', -6, (SELECT MAX(snapshot_month) FROM lendlake_prod_analytics.mart_roll_rate_flows))
    GROUP BY 1, 2
)
SELECT from_bucket, to_bucket, bal / SUM(bal) OVER (PARTITION BY from_bucket) AS roll_rate
FROM flows
ORDER BY from_bucket, to_bucket;

-- Vintage curve for a single vintage
SELECT vintage, mob, cum_net_loss_rate, dq30_rate_of_original
FROM lendlake_prod_analytics.mart_vintage_curves
WHERE vintage = '2023Q1'
ORDER BY mob;
