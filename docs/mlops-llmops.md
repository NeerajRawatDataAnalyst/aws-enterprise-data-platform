# MLOps & LLMOps (design only)

Nothing in this document is deployed by the repo; it defines the hooks the platform exposes.

## Credit-risk model hooks
| Hook | Design |
|---|---|
| Feature source | `analytics.fact_loan_month` + `curated.loans` → feature view (loan × month: bucket history, MOB, utilisation of term, score band, DTI band, product, region). Point-in-time correct by construction (snapshot_month). |
| Labels | `ever 60+ DPD within 12 months` and `charge-off within 12 months` derived from the fact (same bucket rules as reporting). |
| Training | SageMaker Pipelines (processing → training → evaluation → registry). Gradient-boosted PD model; monotonic constraints on score/DTI for explainability. |
| Registry & approval | SageMaker Model Registry; approval requires model-risk sign-off (documented validation report, challenger comparison). |
| Scoring | Batch transform monthly after the pipeline's `LakehouseRefreshCompleted` event; scores written to `analytics.loan_risk_scores` (Iceberg) and surfaced in Power BI. |
| Monitoring | Population stability index on inputs, AUC/KS drift vs labels as they mature, alert via CloudWatch → SNS. |
| Expected loss | EL = PD × LGD × EAD by segment; the demo's roll-rate runoff (`lending_core.analytics.forecast_from_as_of`) serves as the benchmark/challenger. |

The local demo already computes a transparent baseline: driver lift (ever-60 rate by grade/score/DTI band) and a backtested roll-rate forecast (6-month gross charge-off error 7.7 %, end-balance error 1.0 % on synthetic data).

## Bedrock insights (LLMOps)
| Concern | Design |
|---|---|
| Use case | Monthly narrative for the AI Insights page: "what moved 30+ DQ / NCO and where" |
| Grounding | Prompt contains **only aggregated** mart rows (portfolio, product, branch anomalies, roll rates) — no loan-level or PII data leaves the analytics zone |
| Invocation | Step Functions → Bedrock `InvokeModel` via VPC endpoint, model chosen per enterprise approval list |
| Guardrails | Bedrock Guardrails (deny financial advice, PII filters), numeric claims must cite a metric key; post-check validates every number in the text against the input JSON |
| Human in the loop | Draft stored in `analytics.ai_narratives` with status `DRAFT`; risk analyst approves before it is shown |
| Evaluation | Golden set of past months with analyst-written summaries; faithfulness + numeric accuracy scored per prompt version |
| Ops | Prompt templates versioned in Git; token usage and latency metrics in CloudWatch; cost cap via budget alarm |

See `ai-governance.md` for policy.
