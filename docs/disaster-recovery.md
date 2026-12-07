# Disaster Recovery & Resilience

## Targets (design)
| Tier | Asset | RPO | RTO |
|---|---|---|---|
| 1 | Curated + analytics Iceberg tables | 24 h | 8 h |
| 1 | Redshift serving layer | 24 h | 4 h (rebuildable from lake) |
| 2 | Raw landing | 0 (source systems can re-send) – 24 h | 24 h |
| 3 | Athena results, temp | n/a | n/a |

## Mechanisms
| Failure | Protection | Recovery |
|---|---|---|
| Bad load / logic bug | Iceberg snapshots (7–30 d), S3 versioning | `CALL glue_catalog.system.rollback_to_snapshot(...)`; re-run pipeline (idempotent) |
| Accidental delete | Versioning + MFA delete (prod) + `force_destroy=false` | Restore noncurrent versions |
| Ransomware / insider | S3 Object Lock (compliance, prod logs), separate logs KMS key, cross-account backup | AWS Backup vault in a separate account |
| AZ failure | S3, Glue, SFN, Lambda regional; Redshift Serverless multi-AZ subnets | Automatic |
| Region failure | S3 Cross-Region Replication of curated/analytics (+ KMS multi-Region key), Terraform for second region | Apply stack in DR region, point catalog at replicas, re-register LF; Redshift restored from snapshot copy or rebuilt via `sp_refresh_marts(240)` |
| Redshift corruption | Automatic recovery points (24 h) + manual snapshots before migrations | Restore namespace from snapshot |

## Rebuildability
The analytics zone and Redshift are **derived**: the EMR Serverless backfill (`run_mode=BACKFILL`) recomputes the full history from curated with the same shared module, so Tier 1 for derived layers reduces to "curated is safe".

## Testing
- Quarterly game day: delete an analytics partition in dev, restore via snapshot rollback, measure time.
- Semi-annual: region failover rehearsal of curated replicas + Terraform apply in DR region (dev account).
