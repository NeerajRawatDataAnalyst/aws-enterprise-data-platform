-- =====================================================================================
-- mart_profitability_product : NIM-style profitability by product and month
-- Grain : snapshot_month x product_code
--   net_interest_income  = interest income - funding cost (beginning balance x cost of funds / 12)
--   risk_adjusted_margin = (NII - net charge-offs) annualized / average balance
-- Fee income, operating expense and loss provisions (CECL) are out of scope for the demo.
-- =====================================================================================
WITH rec AS (
    SELECT CAST(DATE_TRUNC('month', r.recovery_date) AS DATE) AS snapshot_month,
           l.product_code,
           SUM(r.recovery_amount) AS recoveries
    FROM curated_recoveries r
    JOIN curated_loans l USING (loan_id)
    GROUP BY 1, 2
),
m AS (
    SELECT snapshot_month, product_code,
           SUM(beginning_balance) AS beginning_balance,
           SUM(ending_balance)    AS outstanding_balance,
           SUM(interest_income)   AS interest_income,
           SUM(funding_cost)      AS funding_cost,
           SUM(gross_charge_off)  AS gross_charge_off
    FROM fact_loan_month
    GROUP BY 1, 2
)
SELECT
    m.snapshot_month,
    m.product_code,
    m.outstanding_balance,
    (m.beginning_balance + m.outstanding_balance) / 2 AS average_balance,
    m.interest_income,
    m.funding_cost,
    m.interest_income - m.funding_cost AS net_interest_income,
    m.gross_charge_off,
    COALESCE(rec.recoveries, 0) AS recoveries,
    m.gross_charge_off - COALESCE(rec.recoveries, 0) AS net_charge_off,
    (m.interest_income - m.funding_cost) * 12 / NULLIF((m.beginning_balance + m.outstanding_balance) / 2, 0) AS nim_annualized,
    (m.interest_income - m.funding_cost - m.gross_charge_off + COALESCE(rec.recoveries, 0)) * 12
        / NULLIF((m.beginning_balance + m.outstanding_balance) / 2, 0) AS risk_adjusted_margin
FROM m
LEFT JOIN rec ON rec.snapshot_month = m.snapshot_month AND rec.product_code = m.product_code
ORDER BY 1, 2;
