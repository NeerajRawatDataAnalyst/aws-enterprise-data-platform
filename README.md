# Enterprise AWS Data Platform — Reference Architecture

**A governed AWS lakehouse that turns a lender's servicing, collections and treasury data into trusted, PII-safe portfolio & risk analytics for Power BI and Tableau.**

![AWS](https://img.shields.io/badge/AWS-Lakehouse-FF9900?logo=amazonaws&logoColor=white)
![Apache Iceberg](https://img.shields.io/badge/Apache%20Iceberg-v2-4E8EE9)
![AWS Glue](https://img.shields.io/badge/AWS%20Glue-5.0%20PySpark-8C4FFF)
![EMR Serverless](https://img.shields.io/badge/EMR-Serverless-8C4FFF)
![Redshift](https://img.shields.io/badge/Redshift-Serverless-205B98?logo=amazonredshift&logoColor=white)
![Lake Formation](https://img.shields.io/badge/Lake%20Formation-LF--tags-3F8624)
![Terraform](https://img.shields.io/badge/Terraform-AWS%20provider%205.x-7B42BC?logo=terraform&logoColor=white)
![Python](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![DuckDB](https://img.shields.io/badge/DuckDB-local%20marts-FFF000?logo=duckdb&logoColor=black)
![Power BI](https://img.shields.io/badge/Power%20BI-DAX-F2C811?logo=powerbi&logoColor=black)
![Tableau](https://img.shields.io/badge/Tableau-coexistence-E97627?logo=tableau&logoColor=white)

---

## Executive Summary
A financial-services lender (personal, auto, small-business and home-equity loans) needs one governed source for **portfolio and credit-risk analytics**: outstanding balance, 30+/90+ delinquency, roll rates, vintage loss curves, net charge-offs and profitability. This repository is a **reference architecture with working demo code**: Terraform for the AWS estate, PySpark jobs for Glue and EMR Serverless built on one shared module, Step Functions orchestration, Redshift serving DDL with RLS, and a **local runner** that reproduces the curated→analytics logic in pandas + DuckDB on synthetic data so every KPI can be checked without an AWS account.

It doubles as the portfolio's **Financial Performance & Risk Analytics** use case. One-page version: [`executive-summary/EXECUTIVE_SUMMARY.md`](executive-summary/EXECUTIVE_SUMMARY.md).

## Business Challenge
| Pain point | Consequence |
|---|---|
| Finance and risk compute "30+ DQ" and "NCO" differently | Month-end reconciliation breaks; credibility of the risk pack |
| Servicing tape re-deliveries and corrupt rows are fixed by hand | Late packs (≈ BD 8), silent double-counting |
| Raw PII copied into analyst workspaces | Privacy exposure, audit findings |
| Roll rates & vintages built in spreadsheets | No history, no backtesting, no drill-down |
| Restatements cannot be explained | "What did the committee see on the 5th?" is unanswerable |
| Two BI tools (Power BI, Tableau) with separate logic | Conflicting numbers in the same meeting |

## Solution Architecture
```mermaid
flowchart LR
    SRC["Producers: servicing, LOS, CRM, collections, treasury"] -->|"CSV + _manifest.json"| RAW[("S3 raw zone")]
    RAW -->|"Object Created"| EB["EventBridge"]
    EB --> LMB["Lambda ingest_validator"]
    LMB -->|"contract violation"| SNS["SNS alerts"]
    LMB -->|"StartExecution"| SFN["Step Functions"]
    SFN --> G1["Glue raw_to_curated"]
    G1 --> CUR[("S3 curated - Iceberg")]
    SFN --> G2["Glue curated_to_analytics"]
    SFN -->|"BACKFILL"| EMR["EMR Serverless"]
    G2 --> ANA[("S3 analytics - Iceberg")]
    EMR --> ANA
    SFN --> DQ["Glue Data Quality gate"]
    SFN --> RS["Redshift Serverless MVs + RLS"]
    ANA -->|"Spectrum"| RS
    ANA --> ATH["Athena + time travel"]
    LF["Glue Catalog + Lake Formation LF-tags"] -.-> G1
    LF -.-> G2
    LF -.-> RS
    LF -.-> ATH
    RS --> PBI["Power BI"]
    RS --> TAB["Tableau"]
    SFN -->|"Catch"| SNS
```
- **Ingest is contract-first:** producers write data files, then a manifest. The Lambda validates path, source, schema version, column set, row counts, object size and SSE-KMS before any compute is spent ([`lambda/ingest_validator`](lambda/ingest_validator/handler.py)).
- **Orchestration** ([`stepfunctions/lakehouse_pipeline.asl.json`](stepfunctions/lakehouse_pipeline.asl.json)): Glue raw→curated → Glue curated→analytics (or EMR Serverless backfill) → Glue DQ ruleset → Redshift `sp_refresh_marts()` → EventBridge `LakehouseRefreshCompleted`. Every task retries with backoff and catches to SNS.
- **Shared Spark module:** `python/lending_core/spark_marts.py` is shipped once as `lending_core.zip`; the Glue job and the EMR job are ~40-line wrappers, so both runtimes produce identical tables.

All six diagrams (business, solution, data, ETL, analytics, security): [`architecture/README.md`](architecture/README.md).

## Data Architecture
```mermaid
flowchart LR
    subgraph RAW["Raw (restricted)"]
        R1["loan_payments CSV by ingest_date/batch"]
        R2["loans, borrowers (PII), recoveries"]
        R3["products, branches, funding_rates"]
    end
    subgraph CUR["Curated (Iceberg v2, MERGE)"]
        C1["loan_payments - months(as_of_date)"]
        C2["loans, recoveries, reference"]
        C3["borrowers - tokens, birth_year, zip3"]
    end
    subgraph ANA["Analytics (Iceberg)"]
        F["fact_loan_month - partition snapshot_month"]
        M["marts: portfolio_monthly, roll_rate_flows, vintage_curves, profitability_by_product"]
    end
    Q[("quarantine")]
    R1 --> C1
    R2 --> C2
    R2 --> C3
    R3 --> C2
    R1 -.->|"failed casts / nulls"| Q
    C1 --> F
    C2 --> F
    F --> M
    M --> RS["Redshift MVs"]
```
| Zone | Format | Write pattern | Key rules |
|---|---|---|---|
| Raw | CSV + manifest | append, immutable | `landing/<source>/ingest_date=YYYY-MM-DD/<batch_id>/` |
| Curated | Iceberg v2 (zstd, merge-on-read) | `MERGE INTO` on business key, newer `ingest_ts` wins | schema enforcement, dedupe, PII tokenization, hidden monthly partitions |
| Analytics | Iceberg v2 | dynamic `overwritePartitions` for the last N months; marts `createOrReplace` | bucket rule, LAG-based prior bucket, MOB, funding cost |

## Analytics Architecture
```mermaid
flowchart LR
    MV["Redshift: v_portfolio_monthly, mv_roll_rate_flows, mv_vintage_mob, mv_branch_product_monthly"] --> SM["Power BI semantic model (star, aggregations)"]
    SM --> P1["Executive Overview"]
    SM --> P2["Operational"]
    SM --> P3["Financial"]
    SM --> P4["Trend"]
    SM --> P5["Forecasting"]
    SM --> P6["AI Insights"]
    MV --> TB["Tableau certified data sources"]
    ATH["Athena ad hoc + time travel"] --> RISK["Risk analysts"]
```
Business logic lives in SQL/MVs and one DAX measure catalogue ([`bi/powerbi_measures.dax`](bi/powerbi_measures.dax)); Tableau reads the same objects ([`bi/README.md`](bi/README.md#tableau-coexistence)).

## Technology Stack
| Layer | Technology | Why chosen |
|---|---|---|
| Storage | Amazon S3 (3 zone buckets), SSE-KMS, versioning, lifecycle | Cheap durable lake; per-zone keys/policies/lifecycle |
| Table format | Apache Iceberg v2 | ACID MERGE for re-delivered tapes, hidden partitioning, time travel for restatements |
| Catalog & governance | Glue Data Catalog, Lake Formation LF-tags | One catalog for Glue/EMR/Athena/Redshift; tag-based grants scale with new tables |
| Ingest validation | Lambda (Python 3.12, arm64) + EventBridge | Reject bad batches in milliseconds before Spark spend |
| Orchestration | Step Functions (Standard) | Native `.sync` integrations for Glue/EMR, retries/catch, auditable history |
| Transform (incremental) | AWS Glue 5.0 PySpark | Serverless, per-second billing for daily batches, built-in DQDL |
| Transform (backfill) | EMR Serverless (Spark) | Scales to hundreds of vCPU for multi-year rebuilds, same code |
| Data quality | Glue Data Quality (DQDL) + DuckDB checks locally | Rules versioned with code; results to CloudWatch/EventBridge |
| Serving | Redshift Serverless (+ Spectrum), MVs, RLS | BI concurrency, sub-second aggregates, row-level security by region |
| Ad hoc | Athena engine v3 | Pay-per-scan exploration, Iceberg time travel & maintenance |
| Security | KMS (2 CMKs), Secrets Manager, CloudTrail, Macie, VPC endpoints | Defence in depth, audit evidence |
| IaC / CI | Terraform (AWS provider 5.x), GitHub Actions + OIDC | Reviewable, repeatable environments without static keys |
| BI | Power BI (DAX), Tableau | Executive packs + analyst exploration on one serving layer |
| Local demo | Python 3.12, pandas, DuckDB, pytest | Run and test every definition without AWS |

## Data Engineering

### Sources
Synthetic, deterministic (seed 42) generator [`python/generate_synthetic_data.py`](python/generate_synthetic_data.py): 6,000 loans across 4 products and 12 branches, originated 2022-01 → 2025-12, serviced monthly to 2026-09 with a behavioural delinquency model (miss / roll / stay / partial & full cure), product-specific charge-off (120 DPD; 180 for home equity), prepayment, and lagged recoveries. Planted signals (disclosed): looser 2022-H2/2023-H1 underwriting, a 2023-10→2024-06 stress period, tax-refund seasonality, a BR07 collections disruption (2026-03→05), ~0.5 % duplicate re-deliveries and 12 corrupt rows. Total sample data ≈ 13 MB, each file < 5 MB.

### ETL Pipeline
[`glue/jobs/raw_to_curated.py`](glue/jobs/raw_to_curated.py): read batch → cast every column to the contract type (`lending_core.rules.CONTRACTS`), quarantine failed casts / null violations with a reason code → dedupe on the business key keeping the latest `ingest_ts` → status mapping, PII tokenization (`sha256(pepper|normalized)`, pepper from Secrets Manager), drop names/address, DOB→year, ZIP→3 digits → DQDL → Iceberg `MERGE`.

### ELT Pipeline
[`glue/jobs/curated_to_analytics.py`](glue/jobs/curated_to_analytics.py) and [`emr/jobs/backfill_analytics.py`](emr/jobs/backfill_analytics.py) both call `lending_core.spark_marts.run_curated_to_analytics()`:
loan-month fact (bucket via `rules.spark_bucket_case_sql()`, `LAG` for beginning balance and prior bucket, MOB, funding cost) → `mart_portfolio_monthly`, `mart_roll_rate_flows`, `mart_vintage_curves`, `mart_profitability_by_product`. Redshift reloads the rebuilt months via Spectrum and refreshes MVs ([`redshift/`](redshift/)).

### Data Quality
| Layer | Rules (examples) | Where |
|---|---|---|
| Ingest | manifest/contract/row-count/SSE-KMS | Lambda |
| Curated | PK unique, no orphan loans, non-negative amounts, principal+interest = paid, status/DPD consistent, raw PII absent | [`glue/dq/*.dqdl`](glue/dq/), [`sql/dq/dq_checks.sql`](sql/dq/dq_checks.sql) |
| Analytics | balance roll-forward (beg − principal − CO = end), charge-off policy breach, no rows after terminal state, bucket domain, funding-rate coverage | same |

### Data Validation
- Lambda contracts are pinned to the Glue contracts by a test (`test_lambda_contracts_match_lending_core`).
- Pandas vs DuckDB SQL **parity** is computed on every local run (portfolio KPIs, roll-rate matrix, vintage curves).
- Static tests ensure every SQL mart has a Spark twin and that Glue/EMR stay thin wrappers over the shared module.

### Monitoring
CloudWatch alarms → SNS for SFN failures/timeouts, a 26-hour **freshness SLO**, Lambda errors, Glue failed tasks, Redshift RPU saturation; Glue DQ failure events via EventBridge. Details: [`docs/monitoring.md`](docs/monitoring.md).

### Performance Tuning
| Technique | Applied to |
|---|---|
| Incremental rebuild of last N months + one look-back month for `LAG` | Glue curated→analytics |
| Dynamic partition overwrite on `snapshot_month` | Iceberg fact |
| AQE + broadcast of small dimensions/funding curve | Spark |
| Iceberg compaction (`OPTIMIZE … BIN_PACK`) and `VACUUM` | [`athena/03_iceberg_maintenance.sql`](athena/03_iceberg_maintenance.sql) |
| `DISTKEY(loan_id)` + `SORTKEY(snapshot_month, product_code)`, `DISTSTYLE ALL` dims | [`redshift/02_tables.sql`](redshift/02_tables.sql) |
| Materialized views at month / month×branch×product grain | [`redshift/03_materialized_views.sql`](redshift/03_materialized_views.sql) |

## BI & Semantic Model

### KPIs
| KPI | Definition |
|---|---|
| Outstanding Balance | Σ month-end principal of open loans — **semi-additive** (last month in context) |
| Active Accounts | Loans not CHARGED_OFF / PAID_OFF at month-end |
| 30+ Delinquency Rate | Balance in 30–59, 60–89, 90+ buckets ÷ outstanding balance |
| 90+ Delinquency Rate | Balance 90+ ÷ outstanding balance |
| Annualized NCO Rate | (gross charge-offs − recoveries) × 12 ÷ (average balance × months) |
| Roll Rate i→j | Σ beginning balance moving from bucket i to j ÷ Σ beginning balance in i (sum flows, then divide) |
| Vintage Cumulative Net Loss | (cum. gross CO − cum. recoveries through MOB m) ÷ vintage original principal; right-censored |
| NIM (annualized) | (interest income − funding cost) × 12 ÷ (average balance × months) |
| Risk-Adjusted Margin | (NII − NCO) × 12 ÷ (average balance × months) |

### Key DAX
```dax
Outstanding Balance =
CALCULATE (
    SUM ( FactLoanMonth[ending_balance] ),
    LASTNONBLANK ( 'Date'[MonthStart], CALCULATE ( COUNTROWS ( FactLoanMonth ) ) )
)

30+ Delinquency Rate =
DIVIDE (
    CALCULATE ( [Outstanding Balance], FactLoanMonth[dpd_bucket] IN { "DPD_30_59", "DPD_60_89", "DPD_90_PLUS" } ),
    [Outstanding Balance]
)

Annualized NCO Rate =
DIVIDE ( [Net Charge-Offs] * 12, [Average Balance] * [Months In Context] )

Roll Rate =
DIVIDE (
    SUM ( FactRollRateFlows[flow_balance] ),
    CALCULATE ( SUM ( FactRollRateFlows[flow_balance] ), REMOVEFILTERS ( FactRollRateFlows[to_bucket] ) )
)

Vintage Cumulative Net Loss % =
VAR CurMob = MAX ( VintageCurves[mob] )
VAR CumNet =
    CALCULATE (
        SUM ( VintageCurves[gross_co] ) - SUM ( VintageCurves[recoveries] ),
        REMOVEFILTERS ( VintageCurves[mob] ),
        VintageCurves[mob] <= CurMob
    )
RETURN DIVIDE ( CumNet, [Vintage Original Principal] )

Risk-Adjusted Margin =
DIVIDE ( ( [Net Interest Income] - [Net Charge-Offs] ) * 12, [Average Balance] * [Months In Context] )
```
Full catalogue (30+ measures incl. flow-to-loss, T12M variants, forecast): [`bi/powerbi_measures.dax`](bi/powerbi_measures.dax).

### Semantic Model
Star schema over Redshift: `FactLoanMonth` (DirectQuery in prod, RLS via SSO), `FactRollRateFlows`, `VintageCurves`, `FactRecoveries`, `RunoffForecast` (Import), `'Date'`/`DimProduct`/`DimBranch`/`DimLoan` (Dual). `mv_branch_product_monthly` is a user-defined aggregation so executive visuals never touch loan grain. Details: [`bi/README.md`](bi/README.md).

### Dashboard Pages
1. **Executive Overview** — portfolio health: KPI cards (balance, accounts, 30+/90+ DQ, NCO, NIM), balance trend, DQ by product.
2. **Operational Analytics** — collections/delinquency by branch & region (RLS): bucket stacked area, branch heat map, 60–89 work list.
3. **Financial Analytics** — profitability & charge-offs: margin waterfall, product matrix, NCO trend.
4. **Trend Analysis** — roll-rate heat map, forward-roll lines, vintage curves by MOB.
5. **Forecasting** — 12-month roll-rate runoff: projected balance by bucket, expected gross charge-offs, backtest accuracy.
6. **AI Insights** — risk-driver lift, branch anomaly table, reviewed AI narrative (design).

### Executive Reporting
Monthly risk-committee pack (Power BI paginated export) generated after the `LakehouseRefreshCompleted` event; every figure is reproducible through Iceberg time travel ([`athena/02_iceberg_time_travel.sql`](athena/02_iceberg_time_travel.sql)). Report specs: [`pbix/README.md`](pbix/README.md).

## Dashboard Snapshots
Report designs rendered from the demo's measured metrics on synthetic data; .pbix files are design specs in /pbix.

**Executive Overview**

![Executive Overview](dashboard-screenshots/01-executive-overview.png)

**Trend Analysis — roll rates & vintage curves**

![Trend Analysis — roll rates & vintage curves](dashboard-screenshots/02-trend-roll-rates-vintages.png)

## Security
- Two CMKs with rotation (data vs logs); SSE-KMS + bucket keys; TLS-only and KMS-only bucket policies; public access blocked on every bucket.
- Least-privilege roles per runtime (prefix-scoped S3, key-scoped KMS, `PassRole` conditioned); GitHub OIDC for CI.
- PII tokenized before curated; pepper in Secrets Manager; Macie on raw; DQ rule proves raw PII absence.
- Redshift private, `require_ssl`, enhanced VPC routing, **RLS by region**; CloudTrail with S3 data events and log validation.
Details: [`docs/security.md`](docs/security.md).

## Governance
LF-tags `zone` / `domain` / `sensitivity` with column overrides (`national_id_token` = restricted); grants are tag expressions, `IAMAllowedPrincipals` removed. Contracts in code, versioned, enforced at ingest and in Glue. Details: [`docs/data-governance.md`](docs/data-governance.md).

## Scalability
- Iceberg + Spark scale horizontally; Glue auto scaling for daily increments, EMR Serverless (200 vCPU cap) for full rebuilds — same module.
- Redshift Serverless scales RPU with BI concurrency; MVs keep BI queries at aggregate grain.
- New products/sources = new contract entry + LF-tags; no new pipeline code.

## Cost Optimization
Bucket keys, tiering & Intelligent-Tiering, incremental rebuilds, scale-to-zero compute (Glue, EMR auto-stop, Redshift Serverless), RPU and Athena scan guardrails, arm64 Lambda. Details: [`docs/cost-optimization.md`](docs/cost-optimization.md).

## Demo Results
Measured by `python/run_local_pipeline.py` on the synthetic sample data (seed 42); raw values in [`dashboard-screenshots/metrics.json`](dashboard-screenshots/metrics.json) (`"measured": true`). AWS-side numbers (Glue runtimes, RPU, cost) were **not** measured — no AWS deployment was made.

| Area | Measured result |
|---|---|
| Pipeline volumes | 140,436 raw payment rows → **12** rows quarantined, **698** duplicates removed → 139,726 curated loan-months; 6,000 loans, 5,400 borrowers, 247 recoveries |
| Data quality | **12 / 12** checks passed (incl. raw-PII-absent, balance roll-forward, charge-off policy) |
| Portfolio as of Sep-2026 | Outstanding **$94.91 M**, 3,403 active accounts; peak $123.37 M in Jan-2026 (book in runoff, originations stop Dec-2025) |
| Delinquency | 30+ DQ **1.37 %**, 90+ DQ **0.43 %**; by product 30+ DQ: PL 2.61 %, AUTO 1.87 %, HEL 1.34 %, SBL 0.46 % |
| Losses & profitability (T12M) | Annualized NCO **2.22 %**, NIM **8.43 %**, risk-adjusted margin **6.21 %**, recovery rate 30.8 % |
| Roll rates (trailing 6 m, balance-weighted) | Current→1-29 1.39 %, 1-29→30-59 29.1 %, 30-59→60-89 48.4 %, 60-89→90+ 71.3 %, 90+→CO 49.8 % |
| Vintages (cum. net loss @ MOB 24) | Loose-underwriting vintages 2022Q3 4.81 %, 2023Q1 5.21 % vs 2024Q2 1.56 % — planted signal recovered |
| Forecast backtest (6 m, roll-rate runoff) | Gross charge-off error **7.7 %**, ending-balance error **1.0 %**; next 12 m projected gross CO $2.04 M |
| Risk drivers | Grade E ever-60 rate 13.7 % (lift 2.9×); DTI 45 %+ lift 1.9× |
| Anomalies | 11 of 528 branch-months flagged; planted BR07 disruption (Mar–May 2026) detected only in **Jun-2026** (rule lags the event — see learnings) |
| Definition parity | pandas vs DuckDB SQL max abs diff ≤ **3.1e-7** (balances) and ≤ 1e-15 (rates); vintage rows 504 = 504 |
| Local runtime | 3.2 s end-to-end (raw→curated 1.3 s, DuckDB marts 0.65 s) on a laptop |
| Tests | `pytest`: **76 passed** |

## Target Outcomes & Business Impact
Targets for a real deployment — not results.

| Dimension | Target outcome | How it would be measured |
|---|---|---|
| Strategic | One definition of portfolio & risk KPIs across finance, risk and BI tools | Count of month-end reconciliation breaks between finance and risk packs (baseline: last 6 month-ends) |
| Operational | Risk pack available by business day 2 instead of ~BD 8 | `LakehouseRefreshCompleted` timestamp vs month-end calendar; freshness SLO breaches per month |
| Financial | Earlier collections action on rising roll rates; lower platform run cost per report | Roll-rate alert lead time vs charge-off realization; cost per pipeline run and per BI query (tagged Cost Explorer) vs current tooling |
| Technology | Zero manual fixes for re-delivered or corrupt tape rows | Quarantine/duplicate counts handled automatically vs manual tickets (baseline: ticket history) |
| Data Maturity | PII never leaves the raw zone; every KPI traceable to a snapshot | Macie findings outside raw = 0; % of KPIs with lineage + time-travel reproducibility |

## Key Learnings & Design Decisions

### Technical
- Balance-weighted roll rates must **sum flows before dividing**; averaging monthly rates biases the matrix — enforced in SQL, pandas, Spark and DAX.
- `LAG()` for prior bucket needs one extra look-back month in incremental runs; the Spark module reads N+1 months and writes N.
- Planted defects (duplicates, unparseable DPD) make the DQ path testable rather than theoretical.

### Architecture
- One shared PySpark module for Glue and EMR Serverless avoids two diverging implementations; runtime wrappers are ~40 lines and tests enforce it.
- Contract validation in Lambda before Spark: the cheapest place to reject a bad batch.
- Redshift holds a local copy of the fact for MVs/RLS; the lake stays the system of record and Redshift is rebuildable.

### Governance
- LF-tag expressions instead of table grants: new tables are governed on creation.
- Tokenize (joinable) vs drop vs generalize is a per-column policy in code (`PII_POLICY`), reviewed like any other change.
- Iceberg time travel is a governance feature: restatements become explainable.

### Stakeholder
- Risk owns definitions (CODEOWNERS on `rules.py`); platform owns implementation.
- Disclosing planted signals keeps "AI insights" honest — the anomaly rule found BR07 one month late, which is reported, not hidden.
- Power BI for executive packs, Tableau for analyst exploration — same MVs, no logic in workbooks.

### Cost Optimization
- Incremental month rebuilds keep Glue runs small; full rebuilds go to EMR Serverless only when definitions change.
- Bucket keys matter for Iceberg (many small metadata objects).
- Usage limits on Redshift and scan cutoffs on Athena are guardrails, not afterthoughts.

### Scalability
- Partition on `snapshot_month`, distribute on `loan_id`: both match the dominant access paths.
- Adding a product = contract + charge-off policy entry; buckets and marts are product-agnostic.

### AI Adoption
- Start with transparent baselines (driver lift, roll-rate runoff with backtest) before PD models; they become the challenger.
- LLM narratives get aggregates only, numeric post-checks and analyst approval ([`docs/ai-governance.md`](docs/ai-governance.md)).

## Enterprise Frameworks
- [Data Governance](docs/data-governance.md) — LF-tags, catalog, data contracts, DQ, retention
- [Security](docs/security.md) — KMS, IAM, VPC endpoints, Macie, CloudTrail, regulatory mapping
- [Monitoring](docs/monitoring.md) — alarms, SLOs, runbook
- [CI/CD](docs/ci-cd.md) — GitHub Actions, OIDC, Terraform plan/apply, Glue script deployment
- [DevOps](docs/devops.md) — environments, ownership, release & rollback
- [MLOps & LLMOps](docs/mlops-llmops.md) — credit-risk model hooks, Bedrock insights (design)
- [AI Governance](docs/ai-governance.md) — principles, controls, risk tiers
- [Metadata & Lineage](docs/metadata-lineage.md) — catalog, column lineage, OpenLineage plan
- [Disaster Recovery](docs/disaster-recovery.md) — RPO/RTO, snapshots, cross-region
- [Cost Optimization](docs/cost-optimization.md) — levers and unit economics
- [Roadmap](docs/roadmap.md) — phases and known gaps

## Repository Structure
```
aws-enterprise-data-platform/
├── README.md
├── .gitignore
├── .github/workflows/ci.yml          # pytest, terraform fmt/validate, OIDC plan/apply
├── architecture/README.md            # 6 Mermaid views
├── athena/                           # exploration, Iceberg time travel, maintenance
├── bi/                               # DAX measures, semantic model, Tableau coexistence
├── dashboard-screenshots/            # README (6 pages) + measured metrics.json
├── docs/                             # governance, security, monitoring, CI/CD, DevOps, MLOps, DR, cost, roadmap
├── emr/jobs/backfill_analytics.py    # EMR Serverless wrapper -> lending_core.spark_marts
├── executive-summary/EXECUTIVE_SUMMARY.md
├── glue/
│   ├── dq/                           # DQDL rulesets
│   └── jobs/                         # raw_to_curated.py, curated_to_analytics.py
├── infra/terraform/                  # S3/KMS/Glue/IAM/Lambda/SFN/EMR/Redshift/LF/CloudWatch + envs/*.example
├── lambda/ingest_validator/          # handler.py, contracts.py
├── pbix/README.md                    # report specs (no binaries)
├── python/
│   ├── lending_core/                 # rules, pii, transforms, analytics, spark_marts (shared)
│   ├── tests/                        # pytest
│   ├── generate_synthetic_data.py
│   ├── run_local_pipeline.py
│   └── requirements.txt
├── redshift/                         # schemas+Spectrum, tables (dist/sort), MVs, refresh proc, RLS
├── sample-data/                      # synthetic CSV (seed 42)
├── sql/                              # DuckDB marts + DQ checks
├── stepfunctions/lakehouse_pipeline.asl.json
└── pytest.ini
```

## Quick Start
Windows / PowerShell, from the repository root (no AWS account needed):
```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r python\requirements.txt
python python\generate_synthetic_data.py          # writes sample-data\ (deterministic, seed 42)
python python\run_local_pipeline.py               # output\ + dashboard-screenshots\metrics.json
python -m pytest                                  # 76 tests
```
Terraform (requires your own AWS account and placeholders filled in):
```powershell
cd infra\terraform
copy envs\dev.tfvars.example envs\dev.tfvars
copy envs\dev.backend.hcl.example envs\dev.backend.hcl
terraform init -backend-config=envs\dev.backend.hcl
terraform plan -var-file=envs\dev.tfvars
```

> Reference architecture built on synthetic data for portfolio purposes. No client or production data is included.
