# CI/CD (GitHub Actions)

Workflow: [`.github/workflows/ci.yml`](../.github/workflows/ci.yml). Authentication uses **GitHub OIDC → IAM role** (no long-lived keys). All ARNs below are placeholders.

## Pipeline
| Stage | Trigger | Steps |
|---|---|---|
| `test` | every PR / push | Python 3.12, `pip install -r python/requirements.txt`, generate data, run local pipeline, `pytest` |
| `terraform-check` | every PR / push | `terraform fmt -check -recursive`, `terraform init -backend=false`, `terraform validate` |
| `plan` | PR to `main` | OIDC assume `<dev-plan-role>`, `terraform plan -var-file=envs/dev.tfvars` → plan uploaded as artefact + PR comment |
| `deploy-dev` | merge to `main` | OIDC `<dev-deploy-role>`, `terraform apply` of the reviewed plan; Glue scripts, DQDL and `lending_core.zip` are uploaded by Terraform (`aws_s3_object` with `etag`) |
| `deploy-prod` | tag `v*` + GitHub Environment approval | same as dev with `envs/prod.tfvars`, prod role, required reviewers |

## OIDC trust policy (placeholder)
```json
{
  "Effect": "Allow",
  "Principal": { "Federated": "arn:aws:iam::<ACCOUNT_ID>:oidc-provider/token.actions.githubusercontent.com" },
  "Action": "sts:AssumeRoleWithWebIdentity",
  "Condition": {
    "StringEquals": { "token.actions.githubusercontent.com:aud": "sts.amazonaws.com" },
    "StringLike": { "token.actions.githubusercontent.com:sub": "repo:<org>/<repo>:environment:prod" }
  }
}
```

## Glue script deployment
- Scripts are immutable per commit: Terraform uploads `glue/jobs/*.py`, `emr/jobs/*.py`, `glue/dq/*.dqdl` and builds `lending_core.zip` (only `rules.py`, `pii.py`, `spark_marts.py`).
- Because Glue and EMR import the same zip, a mart definition change is one PR, tested once locally (DuckDB/pandas parity) and deployed to both runtimes atomically.
- Redshift SQL (`redshift/*.sql`) is applied by a migration step (`redshift-data execute-statement`) with an applied-migrations table (Flyway-style).

## Quality gates
- pytest must pass (bucketing, roll-rate matrix, vintage, PII, Lambda validation, ASL structure, shared-module parity).
- `terraform validate` must pass; `tfsec`/`checkov` run in soft-fail mode initially.
- Protected `main`, CODEOWNERS for `infra/` and `python/lending_core/rules.py` (definition changes need risk sign-off).
