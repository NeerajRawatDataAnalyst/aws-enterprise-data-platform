# Dashboard screenshots

## Files

| File | Page | Source |
|---|---|---|
| [`01-executive-overview.png`](01-executive-overview.png) | 1 Executive Overview | `metrics.json` (`executive_overview`, `by_product_as_of`); monthly balance and DQ trends from `output/analytics/mart_portfolio_monthly.csv` (reconciles: Sep 2026 balance $94,913,629.50, 30+ DQ 1.37%) |
| [`02-trend-roll-rates-vintages.png`](02-trend-roll-rates-vintages.png) | 4 Trend Analysis (Roll Rates, Vintages) | `metrics.json` (`roll_rates_trailing6m_*`, `vintage_cum_net_loss_rate`); forward-roll lines (3-month moving average) from `output/analytics/forward_roll_rates.csv`, matrix from `roll_rate_matrix_trailing6m.csv`, vintage curves from `vintage_curves.csv` |

Report designs rendered from the demo's measured metrics on synthetic data; .pbix files are design specs in /pbix. The PNGs are 1600x900 renders from `_tools/render-flagships.js` + `_tools/screenshot-flagships.ps1` in the portfolio root. Pages 2, 3, 5 and 6 are not rendered yet.

`metrics.json` is **measured** output of `python/run_local_pipeline.py` on the synthetic sample data (seed 42, `"measured": true`) and is the single source for the numbers quoted in the main README's Demo Results.

| # | Page | Purpose | Key visuals | Values available in `metrics.json` |
|---|---|---|---|---|
| 1 | Executive Overview | Portfolio health for CRO/CFO | KPI cards (balance, active accounts, 30+/90+ DQ, NCO T12M, NIM T12M), balance trend, DQ by product | `executive_overview`, `by_product_as_of` |
| 2 | Operational Analytics (Collections / Delinquency) | Where delinquency sits and where it is moving, by branch/region | Bucket stacked area, branch 30+ DQ heat map, 60–89 work list | `by_product_as_of`, `ai_insights.branch_months_flagged` |
| 3 | Financial Analytics (Profitability, Charge-offs) | NII, NCO and risk-adjusted margin by product | Margin waterfall, product matrix, NCO trend | `executive_overview.*_trailing12m`, `by_product_as_of` |
| 4 | Trend Analysis (Roll Rates, Vintages) | Credit migration and cohort quality | Roll-rate heat map, forward-roll lines, vintage curves by MOB | `roll_rates_trailing6m_*`, `vintage_cum_net_loss_rate` |
| 5 | Forecasting (Expected Loss / Runoff) | 12-month runoff of the existing book | Projected balance by bucket, projected gross charge-offs, backtest card | `forecast` |
| 6 | AI Insights (Risk Drivers / Anomalies) | Explainable drivers and branch anomalies | Driver-lift bar, anomaly table, narrative (design) | `ai_insights` |

File naming: `NN-<page-slug>.png` (for example `01-executive-overview.png`).
