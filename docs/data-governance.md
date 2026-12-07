# Data Governance

## Operating model
| Role | Responsibility |
|---|---|
| Data owner (Head of Credit Risk) | Approves definitions (DPD buckets, charge-off policy) and access to `confidential` data |
| Data steward (risk analytics) | Maintains contracts, DQ thresholds, glossary terms |
| Platform team | Implements controls (LF-tags, KMS, pipelines); cannot self-grant `restricted` |
| Consumers | Request access via LF-tag based grants; no table-level ad hoc grants |

## Zones & data products
| Zone | Content | Default LF-tag `sensitivity` | Who reads |
|---|---|---|---|
| raw | Landed files incl. untokenized PII | `restricted` | Pipeline roles only |
| curated | Typed, deduped Iceberg tables; PII tokenized/generalized | `internal` (+ column overrides) | Risk analysts, pipeline |
| analytics | Loan-month fact + marts | `internal` | Analysts, BI service identities, Redshift Spectrum |

## Lake Formation tag-based access control (LF-TBAC)
Implemented in `infra/terraform/lakeformation.tf`.

| LF-tag | Values | Assigned at |
|---|---|---|
| `zone` | raw, curated, analytics | database |
| `domain` | lending | database |
| `sensitivity` | public, internal, confidential, restricted | database, overridden per column |

Column overrides on `curated.borrowers` (mirrors `lending_core.rules.LF_TAG_SENSITIVITY`): `email_token`, `phone_token`, `annual_income` → `confidential`; `national_id_token` → `restricted`.

Grant expressions (not table lists) mean new tables are governed the moment they are tagged:
- Analysts: `zone=analytics AND sensitivity IN (public, internal)` → SELECT, DESCRIBE
- Risk analysts: `zone IN (curated, analytics) AND sensitivity ≤ confidential`
- `IAMAllowedPrincipals` defaults are removed (`aws_lakeformation_data_lake_settings`), so IAM alone never grants table data.

## Data Catalog
- One Glue database per zone and environment: `lendlake_<env>_{raw,curated,analytics}`.
- Curated/analytics tables are Iceberg, registered by the jobs; the crawler only covers raw landing with `update_behavior = LOG` (schema drift is reported, never auto-applied).
- Table descriptions, owners and glossary links are set as table parameters (`owner`, `contract_version`, `glossary_term`) and surfaced in Amazon DataZone (roadmap).

## Data contracts
Source of truth: `python/lending_core/rules.py::CONTRACTS` (columns, Spark types, nullability, primary key, dedupe order, partition column, version).

| Enforcement point | Check |
|---|---|
| Lambda `ingest_validator` | manifest fields, source allow-list, **major** schema version, exact column set, file prefix/extension, row counts, object size and SSE-KMS |
| Glue `raw_to_curated` | type casts per column, null violations → quarantine; missing columns → fail run |
| Glue DQDL (`glue/dq/*.dqdl`) | business rules (PK uniqueness, balance roll-forward, charge-off policy, PII absence) |
| pytest `test_lambda_contracts_match_lending_core` | Lambda contracts cannot drift from the Glue contract |

Versioning: additive columns = minor version (accepted); renames/type changes = major version → new landing source name and a parallel curated table until consumers migrate.

## Data quality
- 12 local DuckDB checks (`sql/dq/dq_checks.sql`) mirror the DQDL rules; CRITICAL failures stop the run.
- Glue DQ results publish to CloudWatch + EventBridge (`aws.glue-dataquality`), failures alert via SNS.
- Quarantine (`raw/quarantine/`) is retained 180 days with reason codes (`cast_failed:<col>`, `null_violation:<col>`).

## Retention
| Data | Retention |
|---|---|
| Raw landing | Standard-IA at 30 d, Glacier IR at 90 d, versions per env (90–365 d) |
| Curated/analytics Iceberg snapshots | 7 d (curated), 30 d (published fact) |
| CloudTrail / access logs | 400 d in S3 |
