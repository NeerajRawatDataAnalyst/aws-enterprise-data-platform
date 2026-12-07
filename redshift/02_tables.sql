-- =====================================================================================
-- Local serving tables (loaded from Spectrum by analytics.sp_refresh_marts)
--
-- Distribution / sort key rationale
--   fact_loan_month  DISTKEY(loan_id)
--       * loan_id is high-cardinality and evenly spread -> no skew.
--       * co-locates every month of a loan on one slice: LAG()/roll-rate windows
--         partitioned by loan_id and joins to dim_loan run without redistribution.
--     COMPOUND SORTKEY(snapshot_month, product_code)
--       * ~every BI query filters a month range first (zone maps prune blocks);
--         product is the next most common slicer.
--   dim_* tables     DISTSTYLE ALL  - small (< 1 M rows), replicated to every node so joins
--                                     from the fact never broadcast at query time.
--   Encodings        ENCODE AUTO    - let Redshift choose (AZ64 for numerics/dates, ZSTD text).
-- =====================================================================================

CREATE TABLE IF NOT EXISTS analytics.fact_loan_month (
    loan_id             VARCHAR(16)   NOT NULL,
    snapshot_month      DATE          NOT NULL,
    vintage_month       DATE          NOT NULL,
    mob                 SMALLINT      NOT NULL,
    branch_id           VARCHAR(8)    NOT NULL,
    region_code         VARCHAR(8)    NOT NULL,   -- denormalized for RLS + regional slicing
    product_code        VARCHAR(8)    NOT NULL,
    channel             VARCHAR(16),
    risk_grade          CHAR(1),
    credit_score        SMALLINT,
    original_principal  DECIMAL(18,2),
    apr                 DECIMAL(9,4),
    beginning_balance   DECIMAL(18,2),
    scheduled_payment   DECIMAL(18,2),
    amount_paid         DECIMAL(18,2),
    principal_paid      DECIMAL(18,2),
    interest_income     DECIMAL(18,2),
    ending_balance      DECIMAL(18,2),
    days_past_due       INTEGER,
    dpd_bucket          VARCHAR(16)   NOT NULL,
    prev_dpd_bucket     VARCHAR(16),
    gross_charge_off    DECIMAL(18,2),
    cost_of_funds_rate  DECIMAL(9,6),
    funding_cost        DECIMAL(18,2),
    PRIMARY KEY (loan_id, snapshot_month)        -- informational (optimizer hint, not enforced)
)
DISTSTYLE KEY
DISTKEY (loan_id)
COMPOUND SORTKEY (snapshot_month, product_code)
ENCODE AUTO;

CREATE TABLE IF NOT EXISTS analytics.dim_loan (
    loan_id             VARCHAR(16)  NOT NULL PRIMARY KEY,
    borrower_key        VARCHAR(64),                 -- pseudonymous token, never raw PII
    branch_id           VARCHAR(8),
    product_code        VARCHAR(8),
    channel             VARCHAR(16),
    origination_date    DATE,
    vintage_quarter     CHAR(6),
    original_principal  DECIMAL(18,2),
    apr                 DECIMAL(9,4),
    term_months         SMALLINT,
    risk_grade          CHAR(1),
    credit_score        SMALLINT,
    dti                 DECIMAL(9,4)
)
DISTKEY (loan_id)          -- same key as the fact: collocated join (6k rows demo, millions in reality)
SORTKEY (origination_date)
ENCODE AUTO;

CREATE TABLE IF NOT EXISTS analytics.dim_branch (
    branch_id    VARCHAR(8)  NOT NULL PRIMARY KEY,
    branch_name  VARCHAR(64),
    region_code  VARCHAR(8),
    state_code   CHAR(2),
    opened_date  DATE
) DISTSTYLE ALL;

CREATE TABLE IF NOT EXISTS analytics.dim_product (
    product_code    VARCHAR(8)  NOT NULL PRIMARY KEY,
    product_name    VARCHAR(64),
    secured_flag    CHAR(1),
    charge_off_dpd  SMALLINT
) DISTSTYLE ALL;

CREATE TABLE IF NOT EXISTS analytics.dim_date (
    month_start   DATE NOT NULL PRIMARY KEY,
    year_num      SMALLINT,
    quarter_num   SMALLINT,
    month_num     SMALLINT,
    month_label   CHAR(7)
) DISTSTYLE ALL SORTKEY (month_start);

CREATE TABLE IF NOT EXISTS analytics.recoveries (
    recovery_id      VARCHAR(16) NOT NULL,
    loan_id          VARCHAR(16) NOT NULL,
    recovery_month   DATE        NOT NULL,
    recovery_amount  DECIMAL(18,2),
    recovery_type    VARCHAR(16)
)
DISTKEY (loan_id)
SORTKEY (recovery_month);

-- RLS entitlement table: which regions each database user may see
CREATE TABLE IF NOT EXISTS security.user_region_access (
    user_name    VARCHAR(128) NOT NULL,
    region_code  VARCHAR(8)   NOT NULL
) DISTSTYLE ALL;
