# Executive Summary — Enterprise AWS Data Platform for Lending Portfolio & Risk Analytics

**Audience:** CIO / CDO / CRO · **Type:** reference architecture with working demo code on synthetic data

## The problem
A consumer & small-business lender (personal, auto, small-business and home-equity loans) reports portfolio and risk KPIs from spreadsheets stitched together from the servicing tape, collections and treasury. Definitions of "30+ delinquent", "net charge-off" and "vintage loss" differ between finance and risk; PII is copied into analyst workspaces; month-end restatements cannot be explained.

## The solution
A governed AWS lakehouse that turns each landed servicing batch into trusted, PII-safe risk marts within one automated run:

- **Event-driven ingest:** a validator Lambda checks every batch manifest against its data contract before any compute starts.
- **One definition, three runtimes:** delinquency buckets, roll rates, vintage curves and profitability are implemented once in a shared module used by Glue (daily incremental) and EMR Serverless (backfills), with SQL twins for Redshift/DuckDB — parity is tested.
- **Governance by design:** Lake Formation LF-tags (zone / sensitivity), tokenized PII, KMS everywhere, CloudTrail data events, Redshift row-level security by region.
- **Consumption:** Redshift Serverless materialized views serve Power BI (executive, operations, forecasting packs) and Tableau from the same objects.

## What the demo proves (measured locally, synthetic data)
| Measure | Result |
|---|---|
| Pipeline | 140,436 raw payment rows → 12 quarantined, 698 duplicates removed → 139,726 curated loan-months in 3.2 s locally |
| Data quality | 12 / 12 checks passed; zero raw PII in curated |
| Portfolio (Sep-2026) | $94.9 M outstanding, 3,403 active accounts, 30+ DQ 1.37 %, 90+ DQ 0.43 % |
| Profitability (T12M) | NIM 8.43 %, annualized NCO 2.22 %, risk-adjusted margin 6.21 % |
| Forecast backtest | 6-month gross charge-off error 7.7 %, ending balance error 1.0 % |
| Definition parity | pandas vs SQL marts max abs difference ≤ 3e-7 |

## Target outcomes (to be measured in a real deployment)
| Outcome | How measured |
|---|---|
| Month-end risk pack available on business day 2 (from ~BD 8) | Timestamp of `LakehouseRefreshCompleted` vs calendar |
| One KPI definition across finance and risk | Reconciliation breaks per month-end → 0 |
| No raw PII outside the raw zone | Macie findings + DQ rule `borrower_raw_pii_absent` |
| Lower analytics run cost | Cost per pipeline run & per BI query (tagged Cost Explorer) vs baseline |

## Decisions requested
1. Approve the LF-tag taxonomy and data-owner roles (Credit Risk owns definitions).
2. Fund Phase 0–2 (≈ 16 weeks) — foundations, ingest/curate, analytics & serving.
3. Nominate a model-risk reviewer for the Phase 4 AI hooks.

> Reference architecture built on synthetic data for portfolio purposes. No client or production data is included.
