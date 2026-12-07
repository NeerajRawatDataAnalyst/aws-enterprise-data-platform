# Security

## Controls summary
| Domain | Control | Where |
|---|---|---|
| Encryption at rest | Two CMKs with rotation: `data` (S3 zones, Glue catalog/jobs, Secrets, Redshift, SNS, SFN) and `logs` (CloudTrail, CloudWatch Logs) | `kms.tf` |
| Encryption in transit | Bucket policy denies `aws:SecureTransport=false`; Redshift `require_ssl=true` | `s3.tf`, `redshift_athena.tf` |
| S3 hardening | Public access block (all four), BucketOwnerEnforced, versioning, deny non-KMS PUTs, bucket keys, access logging | `s3.tf` |
| Least privilege | One role per runtime, prefix-scoped S3, key-scoped KMS, resource-scoped Glue/SFN/EMR actions | `iam.tf` |
| Data access | Lake Formation LF-tags; IAMAllowedPrincipals removed | `lakeformation.tf` |
| Row-level | Redshift RLS by region (`pol_region_scope`) | `redshift/05_row_level_security.sql` |
| PII | Tokenize (keyed SHA-256 with pepper in Secrets Manager), drop names/address, generalize DOB→year, ZIP→3 digits | `lending_core/pii.py`, `raw_to_curated.py` |
| Network | Redshift + EMR in private subnets; enhanced VPC routing; security groups egress 443 to VPC endpoints only | `redshift_athena.tf`, `orchestration.tf` |
| Audit | CloudTrail multi-region, log-file validation, S3 data events on raw/curated | `monitoring.tf` |

## KMS
- Key policies delegate to IAM; services get only `Decrypt/GenerateDataKey` with `aws:SourceAccount` conditions.
- `logs` key is administered separately (security team), so platform engineers cannot tamper with audit evidence.
- S3 Bucket Keys reduce KMS request volume (and cost) on Iceberg's many small metadata objects.

## IAM
- No wildcard S3 or KMS resources. `*` resources remain only where the API has no resource-level support (`lakeformation:GetDataAccess`, Glue DQ publish, X-Ray, CloudWatch `PutMetricData` with namespace condition).
- `iam:PassRole` restricted by `iam:PassedToService`.
- Humans: SSO permission sets, no IAM users; break-glass role with MFA and CloudTrail alarm.
- CI: GitHub OIDC role scoped to `repo:<org>/<repo>:environment:<env>` (see `ci-cd.md`).

## VPC endpoints (required for private operation)
S3 (gateway), Glue, Lake Formation, STS, KMS, Secrets Manager, CloudWatch Logs/Monitoring, Redshift Data API, Redshift Serverless, EMR Serverless, Step Functions, SNS. Endpoint policies restrict S3 to the platform buckets (`aws:ResourceAccount`).

## Sensitive data discovery
- **Amazon Macie** scheduled job on the raw bucket (`landing/`) and a weekly sample of curated, alerting if raw-PII patterns (SSN, e-mail, phone) appear outside `raw` — a defence-in-depth check behind the DQDL rule `borrower_raw_pii_absent`.
- GuardDuty S3 Protection on all lake buckets.

## Secrets
- PII pepper and Redshift admin credentials live in Secrets Manager (KMS `data` key). Redshift uses `manage_admin_password`, so no password enters Terraform state.
- Local runner uses an obviously non-secret pepper (`local-dev-pepper-not-a-secret`) only for synthetic data.

## Generic regulatory control mapping
Described generically; not a compliance attestation.

| Control objective | Implementation |
|---|---|
| Data minimization / privacy-by-design | PII tokenized/generalized before curated; analysts never see raw PII |
| Access reviews | LF-tag grants are code (PR-reviewed); quarterly export of `ListPermissions` for owner attestation |
| Audit trail & immutability | CloudTrail with log validation; logs bucket versioned; optional S3 Object Lock (compliance mode) in prod |
| Change management | Terraform + PR approvals + plan artefacts; no console changes (SCP deny for non-CI roles in prod) |
| Model risk / reporting accuracy | Definitions tested (pytest), DQ gates before BI refresh, Iceberg time travel for restatement evidence |
| Records retention | Lifecycle rules per zone; legal hold supported via S3 Object Lock |
| Incident response | SNS alerts → on-call; CloudTrail Lake / Athena queries for forensic timelines |
