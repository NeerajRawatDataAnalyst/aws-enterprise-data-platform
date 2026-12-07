-- =====================================================================================
-- Redshift Serverless serving layer: schemas, Spectrum external schema, roles
-- Run as the namespace admin (CI: redshift-data execute-statement). Database: lending
-- Replace <env> with dev|prod (Glue database names come from Terraform outputs).
-- =====================================================================================

-- Spectrum: the analytics Iceberg tables in the Glue Data Catalog, governed by Lake
-- Formation (the namespace default IAM role is granted SELECT via LF-tags, zone=analytics).
CREATE EXTERNAL SCHEMA IF NOT EXISTS lake_analytics
FROM DATA CATALOG
DATABASE 'lendlake_<env>_analytics'
IAM_ROLE default;

CREATE SCHEMA IF NOT EXISTS analytics;   -- local, BI-facing tables + materialized views
CREATE SCHEMA IF NOT EXISTS security;    -- RLS entitlement tables (owned by the platform team)

-- Role-based access (BI tools connect with IAM / IdP federation mapped to these roles)
CREATE ROLE bi_executive;      -- portfolio-level marts only
CREATE ROLE bi_risk_analyst;   -- all marts + loan-level fact (all regions)
CREATE ROLE bi_regional;       -- loan-level fact restricted by RLS to the user's regions
CREATE ROLE etl_pipeline;      -- Step Functions / Redshift Data API principal

GRANT USAGE ON SCHEMA analytics TO ROLE bi_executive, ROLE bi_risk_analyst, ROLE bi_regional;
GRANT USAGE ON SCHEMA lake_analytics TO ROLE bi_risk_analyst;   -- ad hoc lake access
GRANT USAGE, CREATE ON SCHEMA analytics TO ROLE etl_pipeline;
GRANT USAGE ON SCHEMA lake_analytics TO ROLE etl_pipeline;
