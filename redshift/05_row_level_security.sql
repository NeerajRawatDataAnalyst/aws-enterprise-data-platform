-- =====================================================================================
-- Row-level security: regional collections managers see only their regions.
-- Executives and risk analysts are not attached -> RLS-protected relations would return
-- zero rows to them, so they are explicitly attached to an "all rows" policy instead.
-- Entitlements live in security.user_region_access (maintained from the IdP group sync).
-- =====================================================================================

CREATE RLS POLICY pol_region_scope
WITH (region_code VARCHAR(8))
USING (
    region_code IN (
        SELECT a.region_code
        FROM security.user_region_access a
        WHERE a.user_name = current_user
    )
);

-- the policy's lookup must be readable by the policy itself (not by the users)
GRANT SELECT ON security.user_region_access TO RLS POLICY pol_region_scope;

CREATE RLS POLICY pol_all_rows
USING (true);

ATTACH RLS POLICY pol_region_scope ON analytics.fact_loan_month           TO ROLE bi_regional;
ATTACH RLS POLICY pol_region_scope ON analytics.mv_branch_product_monthly TO ROLE bi_regional;
ATTACH RLS POLICY pol_all_rows     ON analytics.fact_loan_month           TO ROLE bi_risk_analyst, ROLE etl_pipeline;
ATTACH RLS POLICY pol_all_rows     ON analytics.mv_branch_product_monthly TO ROLE bi_risk_analyst, ROLE etl_pipeline;

ALTER TABLE analytics.fact_loan_month ROW LEVEL SECURITY ON;
ALTER MATERIALIZED VIEW analytics.mv_branch_product_monthly ROW LEVEL SECURITY ON;

-- Example entitlements (synthetic users)
INSERT INTO security.user_region_access VALUES
    ('IAMR:collections-mgr-ne', 'NE'),
    ('IAMR:collections-mgr-mw', 'MW');

-- Verification (run as each role):
--   SET SESSION AUTHORIZATION 'IAMR:collections-mgr-ne';
--   SELECT DISTINCT region_code FROM analytics.fact_loan_month;   -- expect only NE
