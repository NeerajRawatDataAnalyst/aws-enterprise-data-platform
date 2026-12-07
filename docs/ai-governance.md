# AI Governance

Scope: the credit-risk model hooks and the Bedrock narrative described in `mlops-llmops.md` (design only).

## Principles
1. **Decision support, not decisioning.** AI outputs inform analysts; no automated credit decision or adverse action is driven by the LLM.
2. **Data minimization.** LLM prompts receive aggregates only; PII and loan-level rows are out of scope by construction.
3. **Explainability.** PD models use interpretable features with monotonic constraints; reason codes accompany scores.
4. **Fairness.** Protected attributes are not collected in the demo data; proxies (e.g., ZIP3) are excluded from model features and tested for disparate impact before approval.
5. **Accountability.** Each model/prompt has a named owner, a version, and an approval record.

## Controls
| Control | Implementation |
|---|---|
| Inventory | Model & prompt registry (SageMaker Model Registry + Git) with owner, purpose, data sources, risk tier |
| Validation | Independent validation for PD models (discrimination, calibration, stability, benchmark vs roll-rate model) |
| Change management | New model version / prompt version → PR + validation evidence + approval |
| Monitoring | PSI, performance drift, narrative faithfulness score; thresholds trigger review |
| Human oversight | Narratives require analyst approval; model overrides logged |
| Transparency | Dashboards label AI-generated content and show the generating version |
| Security | Bedrock via VPC endpoint, KMS-encrypted logs, no training on customer prompts (provider setting) |
| Incident handling | Bad output → disable flag on the page, root cause, re-evaluate golden set |

## Risk tiers
| Tier | Example | Required evidence |
|---|---|---|
| High | PD model feeding loss forecasts | Full validation, annual review |
| Medium | Anomaly detection on branches | Back-testing on planted/known events |
| Low | Narrative summarization | Golden-set eval, numeric post-check |
