# DevOps

## Environments
| Env | Account | Purpose | Data |
|---|---|---|---|
| dev | separate account | feature testing, small compute caps | synthetic only |
| test | separate account | integration / UAT, DQ threshold tuning | synthetic + masked samples |
| prod | separate account (SCP-guarded) | BI consumption | production (tokenized) |

Same Terraform root, different `envs/<env>.tfvars` + backend; no environment-specific code paths except sizing and `force_destroy`.

## Repository conventions
| Path | Owner | Change rule |
|---|---|---|
| `python/lending_core/rules.py` | Risk analytics + platform | Definition change → CODEOWNERS approval from risk; version bump of contract |
| `python/lending_core/spark_marts.py` | Platform | Must keep `sql/marts/*.sql` twins (test enforces 1:1) |
| `infra/terraform/` | Platform | Plan attached to PR |
| `redshift/` | Analytics engineering | Forward-only migrations |

## Local developer loop (no AWS)
```powershell
python -m venv .venv; .\.venv\Scripts\Activate.ps1
pip install -r python/requirements.txt
python python/generate_synthetic_data.py
python python/run_local_pipeline.py
python -m pytest
```
The local runner reproduces raw→curated→analytics with pandas + DuckDB and checks pandas vs SQL parity to ~1e-7.

## Release & rollback
- Glue/EMR scripts are versioned with the commit; rollback = re-apply previous tag.
- Data rollback = Iceberg `rollback_to_snapshot` (Spark procedure) or Athena time travel for diagnosis; Redshift fact reload via `sp_refresh_marts(N)`.
- Pipeline re-runs are idempotent (deterministic execution names; MERGE on keys; partition overwrite).

## Operational ownership
- On-call rotation receives SNS (via e-mail/ChatOps integration); runbook in `monitoring.md`.
- Monthly: review DQ quarantine trends, Glue DPU-hours, Redshift RPU-hours, Iceberg file counts.
