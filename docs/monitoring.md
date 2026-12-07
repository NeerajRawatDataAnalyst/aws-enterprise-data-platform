# Monitoring & Observability

## Signals
| Layer | Signal | Threshold / action | Implemented |
|---|---|---|---|
| Ingest | Lambda `Errors` | > 0 in 5 min → SNS | `monitoring.tf` |
| Ingest | Rejected manifests | SNS message per rejection with error list | `handler.py` |
| Pipeline | SFN `ExecutionsFailed`, `ExecutionsTimedOut` | > 0 → SNS | `monitoring.tf` |
| Freshness | SFN `ExecutionsSucceeded` | < 1 in 26 h → SNS (SLO: analytics ≤ 26 h old) | `monitoring.tf` |
| Glue | `glue.driver.aggregate.numFailedTasks` | > 0 → SNS | `monitoring.tf` |
| Data quality | Glue DQ result event `state=FAILED` | EventBridge → SNS; SFN blocks BI refresh if score < 1 | `monitoring.tf`, ASL |
| Serving | Redshift `ComputeCapacity` | > 75 % of max RPU for 1 h → SNS | `monitoring.tf` |
| Cost | Redshift usage limit, Athena 10 GB/query cutoff, AWS Budgets | breach → deactivate (dev) / metric (prod) | `redshift_athena.tf` |

## Logs & traces
- Structured JSON logs from Lambda and Glue (`rows_in`, `rows_rejected`, `rows_written`, `batch_id`).
- X-Ray tracing on Lambda and Step Functions; SFN logs at `ERROR` level without execution data.
- All log groups encrypted with the `logs` CMK, retention per env (30–400 d).

## Dashboards
- CloudWatch dashboard `lendlake-<env>-lakehouse`: executions, RPU.
- Operational KPIs (row counts, quarantine rate, DQ pass rate) are also written to `metrics.json` locally and, in AWS, as CloudWatch custom metrics from the jobs (roadmap).

## Runbook (abridged)
| Alert | First checks |
|---|---|
| Ingest rejected | Read SNS error list → contact producer; re-drop manifest after fix (idempotent execution name) |
| Glue DQ failed | `GetDataQualityResult` rule outcomes → quarantine sample → decide override (`fail_on_dq=false` one-off, approved by data owner) |
| Freshness breach | SFN execution history → Glue job run logs → re-run with same input |
| RPU high | Redshift SYS_QUERY_HISTORY top queries → missing MV / DirectQuery visual |
