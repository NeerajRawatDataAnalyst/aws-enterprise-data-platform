# Roadmap

| Phase | Horizon | Scope | Exit criteria |
|---|---|---|---|
| 0 — Foundations | Weeks 0–4 | Accounts, Terraform baseline (KMS, S3 zones, LF settings, CloudTrail), CI with OIDC | `terraform plan` clean in dev/prod; security review sign-off |
| 1 — Ingest & curate | Weeks 4–10 | Ingest validator, raw→curated for 4 sources, PII tokenization, DQDL, quarantine | 30 consecutive daily loads with DQ pass ≥ 99 %, zero raw PII outside raw (Macie) |
| 2 — Analytics & serving | Weeks 10–16 | Loan-month fact, marts, Redshift MVs + RLS, Power BI exec + ops packs, Tableau certified sources | KPI reconciliation to finance GL within tolerance for 3 month-ends |
| 3 — Risk analytics | Weeks 16–24 | Roll-rate forecasting, vintage monitoring, branch anomaly detection in production, EMR backfills | Forecast backtest error within agreed band; risk committee uses pack |
| 4 — AI & self-service | Months 6–9 | PD model hooks (SageMaker), Bedrock narratives with approval workflow, DataZone catalog/glossary, OpenLineage | Model validation approved; narrative faithfulness ≥ target on golden set |
| 5 — Scale & resilience | Months 9–12 | Cross-region replication, Object Lock, cost dashboards, additional products (cards, mortgages) | DR test passed; unit cost per run tracked |

## Backlog (known gaps in this repo)
- Terraform not yet `validate`d in CI history (no terraform binary in the authoring environment).
- Runoff forecast and AI insights are computed by the local runner only; Spark/Redshift versions are planned.
- Dimension reload procedure for Redshift is described, not implemented.
- VPC endpoints are assumed to exist (network stack out of scope).
- `.pbix` files and dashboard screenshots to be produced.
