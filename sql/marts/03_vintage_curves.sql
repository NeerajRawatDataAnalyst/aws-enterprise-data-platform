-- =====================================================================================
-- mart_vintage_curves : cumulative loss curves by quarterly vintage x months on book
-- Grain : vintage (YYYYQn) x mob
-- Definitions
--   MOB 0 = origination month, MOB 1 = first payment month.
--   cum_net_loss_rate(m) = (cum gross charge-offs - cum recoveries, both through MOB m)
--                          / original principal of the vintage.
--   Right-censoring: a vintage is shown only to the MOB reached by its LATEST origination
--   month, so every loan in the vintage has been observed at each plotted MOB.
-- =====================================================================================
WITH loans AS (
    SELECT loan_id,
           original_principal,
           CAST(DATE_TRUNC('month', origination_date) AS DATE)                              AS vintage_month,
           CAST(YEAR(origination_date) AS VARCHAR) || 'Q' || CAST(QUARTER(origination_date) AS VARCHAR) AS vintage
    FROM curated_loans
),
as_of AS (SELECT MAX(snapshot_month) AS as_of_month FROM fact_loan_month),
grp AS (
    SELECT vintage, COUNT(*) AS loans, SUM(original_principal) AS original_principal,
           MAX(vintage_month) AS last_vintage_month
    FROM loans GROUP BY vintage
),
grid AS (
    SELECT g.vintage, g.loans, g.original_principal, s.mob
    FROM grp g
    CROSS JOIN as_of a
    CROSS JOIN range(1, 241) AS s(mob)
    WHERE s.mob <= DATE_DIFF('month', g.last_vintage_month, a.as_of_month)
),
perf AS (
    SELECT l.vintage, f.mob,
           SUM(f.gross_charge_off) AS gross_co,
           SUM(CASE WHEN f.dpd_bucket IN ('DPD_30_59', 'DPD_60_89', 'DPD_90_PLUS') THEN f.ending_balance ELSE 0 END) AS dq30_balance,
           SUM(f.ending_balance) AS outstanding
    FROM fact_loan_month f
    JOIN loans l USING (loan_id)
    GROUP BY 1, 2
),
rec AS (
    SELECT l.vintage,
           DATE_DIFF('month', l.vintage_month, CAST(DATE_TRUNC('month', r.recovery_date) AS DATE)) AS mob,
           SUM(r.recovery_amount) AS recoveries
    FROM curated_recoveries r
    JOIN loans l USING (loan_id)
    GROUP BY 1, 2
)
SELECT
    g.vintage,
    g.mob,
    g.loans,
    g.original_principal,
    COALESCE(p.gross_co, 0)   AS gross_co,
    COALESCE(r.recoveries, 0) AS recoveries,
    SUM(COALESCE(p.gross_co, 0)) OVER w / g.original_principal                                  AS cum_gross_loss_rate,
    (SUM(COALESCE(p.gross_co, 0)) OVER w - SUM(COALESCE(r.recoveries, 0)) OVER w) / g.original_principal AS cum_net_loss_rate,
    COALESCE(p.dq30_balance, 0) / g.original_principal                                          AS dq30_rate_of_original,
    COALESCE(p.outstanding, 0) / g.original_principal                                           AS pct_balance_remaining
FROM grid g
LEFT JOIN perf p ON p.vintage = g.vintage AND p.mob = g.mob
LEFT JOIN rec  r ON r.vintage = g.vintage AND r.mob = g.mob
WINDOW w AS (PARTITION BY g.vintage ORDER BY g.mob ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)
ORDER BY g.vintage, g.mob;
