# Architecture — Enterprise AWS Data Platform (Lending Lakehouse)

Six views: business, solution, data, ETL, analytics, security. All diagrams are Mermaid and render on GitHub.

## 1. Business architecture
```mermaid
flowchart LR
    subgraph Producers["Source systems (synthetic)"]
        LOS["Loan origination system"]
        SVC["Loan servicing tape (monthly)"]
        CRM["Customer master (PII)"]
        COL["Collections & recoveries"]
        TRS["Treasury cost of funds"]
    end
    subgraph Platform["Governed lakehouse"]
        ING["Ingest & validate"]
        CUR["Curated, PII-tokenized data products"]
        ANA["Risk & finance marts"]
    end
    subgraph Consumers["Decision makers"]
        CRO["CRO / credit risk committee"]
        CFO["CFO / finance (NIM, NCO)"]
        OPS["Collections managers"]
        DS["Risk modelers"]
    end
    LOS --> ING
    SVC --> ING
    CRM --> ING
    COL --> ING
    TRS --> ING
    ING --> CUR --> ANA
    ANA -->|"Power BI exec packs"| CRO
    ANA -->|"Power BI finance"| CFO
    ANA -->|"Tableau / PBI (RLS by region)"| OPS
    CUR -->|"Feature tables"| DS
```

## 2. Solution architecture
```mermaid
flowchart LR
    SRC["Producers (SFTP / API / DB extracts)"] -->|"CSV + _manifest.json"| RAW[("S3 raw zone (SSE-KMS)")]
    RAW -->|"Object Created"| EB["EventBridge rule"]
    EB --> LMB["Lambda ingest_validator"]
    LMB -->|"invalid"| SNS["SNS alerts"]
    LMB -->|"StartExecution"| SFN["Step Functions pipeline"]
    SFN --> G1["Glue job raw_to_curated (PySpark + DQDL)"]
    G1 --> CURZ[("S3 curated zone - Iceberg")]
    SFN --> G2["Glue job curated_to_analytics"]
    SFN -->|"BACKFILL"| EMR["EMR Serverless backfill"]
    G2 --> ANZ[("S3 analytics zone - Iceberg")]
    EMR --> ANZ
    SFN --> DQ["Glue Data Quality evaluation"]
    SFN --> RS["Redshift Serverless (MVs, RLS)"]
    ANZ -->|"Spectrum"| RS
    ANZ --> ATH["Athena (ad hoc, time travel)"]
    CAT["Glue Data Catalog + Lake Formation LF-tags"] -.-> G1
    CAT -.-> G2
    CAT -.-> ATH
    CAT -.-> RS
    RS --> PBI["Power BI"]
    RS --> TAB["Tableau"]
    SFN -->|"Catch"| SNS
    SFN -->|"LakehouseRefreshCompleted"| EB2["EventBridge bus"]
    EB2 --> PBI
```
Shared logic: `lending_core` (rules + PII + Spark marts) is zipped once and used by both Glue and EMR Serverless; the pandas/DuckDB twin is tested locally.

## 3. Data architecture
```mermaid
flowchart TB
    subgraph RAWZ["Raw zone - landing/source/ingest_date=/batch_id/"]
        r1["loan_payments CSV"]
        r2["loans CSV"]
        r3["borrowers CSV (raw PII)"]
        r4["recoveries, products, branches, funding_rates"]
    end
    subgraph CURZ["Curated zone - Iceberg v2, MERGE upserts"]
        c1["loan_payments (months(as_of_date))"]
        c2["loans"]
        c3["borrowers (tokens, birth_year, zip3)"]
        c4["recoveries, products, branches, funding_rates"]
    end
    subgraph ANZ["Analytics zone - Iceberg"]
        f1["fact_loan_month (partition snapshot_month)"]
        m1["mart_portfolio_monthly"]
        m2["mart_roll_rate_flows"]
        m3["mart_vintage_curves"]
        m4["mart_profitability_by_product"]
    end
    subgraph SERVE["Redshift Serverless - analytics schema"]
        s1["fact_loan_month DISTKEY loan_id SORTKEY snapshot_month"]
        s2["mv_portfolio_monthly_base / mv_roll_rate_flows / mv_vintage_mob / mv_branch_product_monthly"]
    end
    Q[("raw/quarantine/ rejects")]
    r1 --> c1
    r2 --> c2
    r3 --> c3
    r4 --> c4
    r1 -.->|"failed casts / nulls"| Q
    c1 --> f1
    c2 --> f1
    c4 --> f1
    f1 --> m1
    f1 --> m2
    f1 --> m3
    f1 --> m4
    f1 -->|"Spectrum reload"| s1 --> s2
```

## 4. ETL architecture (Step Functions)
```mermaid
flowchart TB
    S(["Start: manifest validated"]) --> C{"run_mode = BACKFILL?"}
    C -->|"no"| R2C["Glue raw_to_curated: cast + quarantine, dedupe latest ingest_ts, PII tokenize, DQDL, MERGE"]
    C -->|"yes"| BF["EMR Serverless: spark_marts rebuild_months = 0"]
    R2C --> A{"source = borrowers?"}
    A -->|"yes"| EV["PutEvents LakehouseRefreshCompleted"]
    A -->|"no"| C2A["Glue curated_to_analytics: last N months, overwritePartitions"]
    C2A --> DQ["Glue DQ ruleset on fact_loan_month"]
    BF --> DQ
    DQ --> P{"score = 1.0?"}
    P -->|"yes"| RS["Redshift Data API: CALL sp_refresh_marts()"]
    P -->|"no"| F["SNS alert + Fail"]
    RS --> EV --> OK(["Succeed"])
    R2C -.->|"Retry, then Catch"| F
    C2A -.->|"Retry, then Catch"| F
    BF -.->|"Retry, then Catch"| F
    RS -.->|"Catch"| F
```

## 5. Analytics architecture
```mermaid
flowchart LR
    subgraph Marts["Redshift MVs + views"]
        PM["v_portfolio_monthly"]
        RR["mv_roll_rate_flows"]
        VM["mv_vintage_mob"]
        BP["mv_branch_product_monthly (RLS)"]
    end
    subgraph Model["Power BI semantic model"]
        ME["Measures: balance (semi-additive), 30+/90+ DQ, NCO, roll rates, vintage loss, NIM"]
        AG["User-defined aggregations"]
    end
    subgraph Reports["Reports"]
        P1["1 Executive Overview"]
        P2["2 Operational (collections)"]
        P3["3 Financial"]
        P4["4 Trend (roll rates, vintages)"]
        P5["5 Forecasting (runoff, expected loss)"]
        P6["6 AI Insights"]
    end
    ML["Credit-risk model scores (SageMaker - design)"] --> Marts
    BR["Bedrock narrative (design)"] --> P6
    Marts --> Model --> Reports
    Marts --> TB["Tableau certified data sources"]
```

## 6. Security architecture
```mermaid
flowchart TB
    subgraph Identity["Identity"]
        IDP["Corporate IdP (SAML / OIDC)"]
        GHA["GitHub Actions OIDC role"]
    end
    subgraph Govern["Governance"]
        LF["Lake Formation LF-tags: zone, domain, sensitivity"]
        CAT["Glue Data Catalog (SSE-KMS)"]
        MAC["Amazon Macie (raw zone PII discovery)"]
    end
    subgraph Data["Data plane (private subnets)"]
        S3[("S3 zones: SSE-KMS, versioning, TLS-only, public access blocked")]
        RS["Redshift Serverless: private, require_ssl, RLS"]
        VPCE["VPC endpoints: S3 gateway, Glue, STS, KMS, LF, Secrets Manager, Redshift Data"]
    end
    subgraph Keys["Keys and secrets"]
        KD["KMS data key (rotation on)"]
        KL["KMS logs key (separate admins)"]
        SM["Secrets Manager: PII pepper, Redshift admin"]
    end
    subgraph Audit["Audit and detection"]
        CT["CloudTrail: management + S3 data events, log validation"]
        CW["CloudWatch alarms -> SNS"]
        GD["GuardDuty S3 protection"]
    end
    IDP --> RS
    IDP --> LF
    GHA -->|"terraform plan/apply"| Data
    LF --> S3
    CAT --> LF
    KD --> S3
    KD --> RS
    KL --> CT
    SM --> S3
    MAC --> S3
    S3 --> VPCE
    CT --> CW
    GD --> CW
```
