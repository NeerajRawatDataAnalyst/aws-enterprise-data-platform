# Power BI reports — design specs

> **Status: design spec — .pbix to be added.** No binaries are committed. Model and measures: [`../bi/`](../bi/README.md).

All three reports share one semantic model ("Lending Portfolio & Risk") over Redshift Serverless.

## 1. Executive_Dashboard
| Page | Purpose | Key visuals | Measures |
|---|---|---|---|
| Executive Overview | Portfolio health at a glance for the CRO/CFO | KPI cards (balance, active accounts, 30+/90+ DQ, NCO T12M, NIM T12M); balance trend; DQ by product bar | `Outstanding Balance`, `30+ Delinquency Rate`, `90+ Delinquency Rate`, `Annualized NCO Rate T12M`, `NIM Annualized` |
| Financial Analytics | Profitability and losses by product | Waterfall interest → funding cost → NCO → risk-adjusted margin; product matrix | `Net Interest Income`, `Net Charge-Offs`, `Risk-Adjusted Margin` |
| AI Insights | Narrative + drivers | Smart narrative (Bedrock-generated, reviewed text), driver-lift bar, anomaly table | driver lift / anomaly tables |

## 2. Operations_Dashboard
| Page | Purpose | Key visuals | Measures |
|---|---|---|---|
| Operational Analytics (Collections) | Daily collections focus by branch/region (RLS by region) | Bucket stacked area; branch heat map of 30+ DQ; accounts in 60-89 list (drill-through to loan) | `DQ30 Balance`, `Active Accounts`, `30+ DQ Rate MoM Change (bps)` |
| Trend Analysis | Credit migration | Roll-rate matrix (heat map), forward-roll line chart, vintage curves (line per vintage by MOB) | `Roll Rate`, `Flow To Loss`, `Vintage Cumulative Net Loss %` |

## 3. Forecasting_Dashboard
| Page | Purpose | Key visuals | Measures |
|---|---|---|---|
| Forecasting | 12-month runoff and expected charge-offs for the existing book | Projected balance by bucket (area), projected gross charge-offs (column), backtest error card | `Projected Ending Balance`, `Projected Gross Charge-Offs` |
| Scenario | What-if stress on roll rates | Numeric what-if parameter (roll-rate multiplier) applied to projections | parameterized forecast |

Refresh: dataset refresh triggered by the `LakehouseRefreshCompleted` EventBridge event (Power BI REST API), not on a fixed schedule.
