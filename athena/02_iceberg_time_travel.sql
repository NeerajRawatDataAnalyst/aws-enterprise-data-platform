-- =====================================================================================
-- Iceberg time travel & audit: "what did the risk committee pack show on the 5th?"
-- Each pipeline run commits a new Iceberg snapshot; snapshots are retained 7 days by the
-- table property history.expire.max-snapshot-age-ms (longer for month-end tags, see
-- docs/disaster-recovery.md) so restatements are explainable.
-- =====================================================================================

-- 1. Snapshot history of the fact table
SELECT committed_at, snapshot_id, parent_id, operation,
       summary['added-records']   AS added_records,
       summary['deleted-records'] AS deleted_records
FROM "lendlake_prod_analytics"."fact_loan_month$snapshots"
ORDER BY committed_at DESC
LIMIT 20;

-- 2. Portfolio balance as the table looked at a point in time
SELECT snapshot_month, SUM(ending_balance) AS outstanding_balance
FROM lendlake_prod_analytics.fact_loan_month
FOR TIMESTAMP AS OF (current_timestamp - interval '1' day)
WHERE snapshot_month >= date '2026-06-01'
GROUP BY snapshot_month
ORDER BY snapshot_month;

-- 3. Same query pinned to an explicit snapshot id (copy from query 1)
SELECT snapshot_month, SUM(ending_balance) AS outstanding_balance
FROM lendlake_prod_analytics.fact_loan_month
FOR VERSION AS OF 1234567890123456789
WHERE snapshot_month >= date '2026-06-01'
GROUP BY snapshot_month
ORDER BY snapshot_month;

-- 4. Restatement diff: which loan-months changed between yesterday and now?
SELECT COALESCE(n.loan_id, o.loan_id)               AS loan_id,
       COALESCE(n.snapshot_month, o.snapshot_month) AS snapshot_month,
       o.dpd_bucket AS old_bucket, n.dpd_bucket AS new_bucket,
       o.ending_balance AS old_balance, n.ending_balance AS new_balance
FROM lendlake_prod_analytics.fact_loan_month n
FULL OUTER JOIN (
    SELECT * FROM lendlake_prod_analytics.fact_loan_month
    FOR TIMESTAMP AS OF (current_timestamp - interval '1' day)
) o
  ON o.loan_id = n.loan_id AND o.snapshot_month = n.snapshot_month
WHERE o.loan_id IS NULL OR n.loan_id IS NULL
   OR o.dpd_bucket <> n.dpd_bucket OR o.ending_balance <> n.ending_balance
LIMIT 500;

-- 5. Partition-level file stats (small-file monitoring)
SELECT partition, record_count, file_count, total_size
FROM "lendlake_prod_analytics"."fact_loan_month$partitions"
ORDER BY file_count DESC
LIMIT 20;
