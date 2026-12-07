# Cost Optimization

| Area | Lever | Implemented |
|---|---|---|
| S3 | Bucket Keys (cut KMS calls), raw → Standard-IA (30 d) → Glacier IR (90 d), Intelligent-Tiering on Iceberg zones, noncurrent-version expiry, abort MPU after 7 d | `s3.tf` |
| Iceberg | zstd Parquet, compaction (`OPTIMIZE`), snapshot expiry + orphan cleanup (`VACUUM`) — fewer files = cheaper scans & requests | `athena/03_iceberg_maintenance.sql` |
| Glue | Auto scaling (max workers cap), job runs only on manifest arrival, incremental `rebuild_months` instead of full history, retries owned by SFN (no double runs) | `glue.tf` |
| EMR Serverless | Used only for backfills; auto-stop after 10 min idle; capacity cap 200 vCPU | `orchestration.tf` |
| Redshift Serverless | Base 8 RPU in dev, max RPU cap, monthly RPU-hour usage limit (deactivate in dev), MVs so BI never scans loan grain | `redshift_athena.tf`, `redshift/03_*` |
| Athena | 10 GB per-query cutoff, partition pruning on `snapshot_month`, results expire after 30 d | `redshift_athena.tf` |
| Lambda | arm64, 256 MB, reserved concurrency 5 | `orchestration.tf` |
| Logs | Retention 30 d dev / 400 d prod, ERROR-level SFN logs without payloads | `orchestration.tf` |
| Governance | Default tags (`Project`, `Environment`, `Owner`) → cost allocation; AWS Budgets per env | `versions.tf` |

## Unit economics to track
| KPI | Definition |
|---|---|
| Cost per pipeline run | (Glue DPU-hours × rate + SFN transitions + Lambda) per execution |
| Cost per BI query | Redshift RPU-seconds / queries (SYS_QUERY_HISTORY) |
| Storage per loan-month | S3 bytes in analytics / fact rows |

## Design choices that save money
- Redshift Serverless instead of provisioned: lending BI load is business-hours and month-end spiky.
- Glue for incremental, EMR Serverless for backfill: Glue's per-second DPU billing suits small daily batches; EMR Serverless scales cheaper for multi-year rebuilds.
- One shared Spark module: no duplicated job code to maintain and test.
