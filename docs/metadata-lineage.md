# Metadata & Lineage

## Technical metadata
| Asset | Captured in |
|---|---|
| Schemas, partitions, Iceberg snapshots | Glue Data Catalog (Iceberg metadata in S3) |
| Contracts (types, keys, versions) | `lending_core/rules.py` → table parameters `contract_version` |
| DQ results | Glue Data Quality results (per run, per rule) + CloudWatch metrics |
| Job runs | Step Functions execution history (input: source, batch_id, ingest_date) |
| Row-level provenance | `_batch_id`, `_ingest_date`, `_processed_at` columns on every curated row |

## Lineage (column-level, simplified)
```mermaid
flowchart LR
    A["raw.loan_payments.days_past_due + status_code"] --> B["curated.loan_payments.account_status"]
    B --> C["analytics.fact_loan_month.dpd_bucket"]
    C --> D["analytics.fact_loan_month.prev_dpd_bucket (LAG by loan)"]
    C --> E["mart_portfolio_monthly.dq30_rate"]
    D --> F["mart_roll_rate_flows.roll_rate_balance"]
    G["raw.borrowers.email"] --> H["curated.borrowers.email_token (SHA-256 + pepper)"]
    I["raw.loan_payments.ending_balance"] --> J["fact_loan_month.beginning_balance (LAG)"]
    J --> F
    E --> K["Power BI: 30+ Delinquency Rate"]
    F --> L["Power BI: Roll Rate"]
```

## Lineage capture plan
- **Runtime lineage:** Glue 5.0 / EMR jobs emit OpenLineage events (Spark listener) to Amazon DataZone / SageMaker Unified Studio lineage API; the Step Functions `LakehouseRefreshCompleted` event links runs to BI refreshes.
- **Static lineage:** SQL marts are parsed (sqlglot) in CI to produce column lineage JSON committed as an artefact.
- **Business metadata:** glossary terms (Outstanding Balance, 30+ DQ, NCO, Roll Rate, Vintage) defined once in `bi/powerbi_measures.dax` comments + DataZone glossary, linked to the columns above.

## Definition traceability
Every KPI has three implementations kept equal by tests: Spark (`spark_marts.py`), DuckDB/Redshift SQL (`sql/marts`, `redshift/03_*`), pandas (`analytics.py`). The local runner reports parity (max abs diff ≤ 3e-7 on the demo).
