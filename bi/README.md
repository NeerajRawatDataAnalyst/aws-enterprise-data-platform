# BI Layer — Power BI semantic model & Tableau coexistence

Measures: [`powerbi_measures.dax`](powerbi_measures.dax). Report specs: [`../pbix/README.md`](../pbix/README.md).

## Semantic model (star schema)

| Table | Source (Redshift `analytics`) | Grain | Storage mode | Notes |
|---|---|---|---|---|
| FactLoanMonth | `fact_loan_month` | loan × month | DirectQuery (prod) / Import (dev) | RLS in Redshift (region) flows through SSO |
| FactRollRateFlows | `mv_roll_rate_flows` | month × from × to bucket | Import | Small; roll-rate matrix visuals |
| VintageCurves | `mart_vintage_curves` (Spectrum) | vintage × MOB | Import | Right-censored at the youngest loan's MOB |
| FactRecoveries | `recoveries` | recovery | Import | Joined on month for NCO |
| RunoffForecast | `runoff_forecast` (planned) | forecast month | Import | Roll-rate (Markov) runoff; today produced only by the local runner (`output/analytics/runoff_forecast_12m.csv`) |
| 'Date' | `dim_date` | month | Import (Dual) | Marked date table, `MonthStart` |
| DimProduct / DimBranch / DimLoan | `dim_*` | entity | Dual | 1:* single-direction filters |

Aggregations: `mv_branch_product_monthly` is registered as a **user-defined aggregation** over FactLoanMonth so executive visuals never hit loan grain.

### Semi-additivity rules
- `Outstanding Balance`, `Active Accounts`, `DQ30/DQ90 Balance` use `LASTNONBLANK('Date'[MonthStart])` — summing balances across months is wrong.
- Flow measures (`Gross Charge-Offs`, `Recoveries`, `Interest Income`) are additive across time.
- Annualized rates = flow × 12 / (average balance × months in context) — identical to `sql/marts/01_portfolio_monthly.sql` and `lending_core.analytics.trailing_rates`.
- Roll rates: **sum flows, then divide** (never average monthly rates).

### Security
- Power BI connects to Redshift Serverless with **Microsoft Entra ID SSO / IAM IdP federation**, so Redshift RLS (`pol_region_scope`) applies per user; no duplicate RLS in the dataset.
- Gateway: on-premises data gateway in the VPC (DirectQuery) reaching Redshift through a private subnet.
- Sensitivity labels: dataset labelled *Confidential*; no PII columns exist in the analytics zone (tokens only in curated).

## Tableau coexistence

| Concern | Approach |
|---|---|
| Single source of truth | Both tools read the **same Redshift MVs / views**; business logic lives in SQL (MVs) + this measure catalogue, not in workbook calcs. |
| Metric parity | Tableau calculated fields are generated from the same definitions (e.g. `SUM([flow_balance]) / {FIXED [snapshot_month],[from_bucket]: SUM([flow_balance])}` for roll rate). A monthly parity check compares Tableau and Power BI KPI exports to `metrics` queries. |
| Semi-additive balance | Tableau uses an LOD `{FIXED [loan_id]: MAX(IF [snapshot_month] = {MAX([snapshot_month])} THEN [ending_balance] END)}` or simply filters to last month — documented in the data contract. |
| Security | Tableau Server/Cloud connects with per-user OAuth/IAM federation → same Redshift RLS. No embedded service-account credentials for RLS-protected sources. |
| Extracts | Tableau extracts allowed only on aggregate MVs (no loan grain) and refreshed via the `LakehouseRefreshCompleted` EventBridge event (REST API call from a small Lambda). |
| Ownership | Power BI = executive/finance packs (Fabric/PBI tenant); Tableau = credit-risk analyst exploration. Certified data sources in both point at the same objects. |
| Retirement path | If consolidation is decided, MVs stay; only the presentation layer moves. |
