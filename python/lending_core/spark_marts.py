"""PySpark implementation of curated -> analytics, shared by two runtimes:

  * glue/jobs/curated_to_analytics.py      (AWS Glue 5.0, incremental: last N months)
  * emr/jobs/backfill_analytics.py         (EMR Serverless, full-history backfill)

Requires pyspark + Iceberg runtime (present on Glue/EMR). Not imported by the local runner
or pytest; the pandas twin lives in transforms.py / analytics.py and sql/marts/*.sql, and the
local runner proves those two agree exactly on the synthetic data.
"""

from __future__ import annotations

from pyspark.sql import DataFrame, SparkSession, Window
from pyspark.sql import functions as F

from . import rules

ACTIVE = list(rules.ACTIVE_BUCKETS)
DQ30 = list(rules.DQ30_BUCKETS)

ICEBERG_CONF = {
    "spark.sql.extensions": "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions",
    "spark.sql.catalog.glue_catalog": "org.apache.iceberg.spark.SparkCatalog",
    "spark.sql.catalog.glue_catalog.catalog-impl": "org.apache.iceberg.aws.glue.GlueCatalog",
    "spark.sql.catalog.glue_catalog.io-impl": "org.apache.iceberg.aws.s3.S3FileIO",
    "spark.sql.catalog.glue_catalog.glue.lakeformation-enabled": "true",
    "spark.sql.sources.partitionOverwriteMode": "dynamic",
    "spark.sql.adaptive.enabled": "true",
}


def build_fact(spark: SparkSession, cur: str, rebuild_months: int) -> DataFrame:
    pay = spark.table(f"{cur}.loan_payments")
    loans = spark.table(f"{cur}.loans").select(
        "loan_id", "branch_id", "product_code", "channel", "risk_grade", "credit_score",
        "origination_date", "original_principal", "apr", "term_months")
    funding = spark.table(f"{cur}.funding_rates").withColumnRenamed("month_start", "snapshot_month")

    df = pay.withColumn("snapshot_month", F.trunc("as_of_date", "month"))
    if rebuild_months > 0:  # 0 = full-history rebuild (backfill / definition change)
        max_month = df.agg(F.max("snapshot_month")).first()[0]
        look_back = F.add_months(F.lit(max_month), -rebuild_months)  # one extra month feeds LAG()
        df = df.filter(F.col("snapshot_month") >= look_back)
    df = df.join(loans, "loan_id", "inner")  # AQE broadcasts the small side
    df = (df.withColumn("vintage_month", F.trunc("origination_date", "month"))
            .withColumn("mob", F.months_between("snapshot_month", "vintage_month").cast("int")))

    w = Window.partitionBy("loan_id").orderBy("as_of_date")
    df = (df.withColumn("beginning_balance",
                        F.round(F.coalesce(F.lag("ending_balance").over(w), F.col("original_principal")), 2))
            .withColumn("dpd_bucket", F.expr(rules.spark_bucket_case_sql()))
            .withColumn("prev_dpd_bucket", F.lag("dpd_bucket").over(w)))
    if rebuild_months > 0:
        # drop the look-back month: it only fed LAG(). Loans whose first servicing month is inside
        # the window correctly get original_principal and a NULL prev bucket.
        first_out = F.add_months(F.lit(max_month), -(rebuild_months - 1))
        df = df.filter(F.col("snapshot_month") >= first_out)

    df = (df.join(F.broadcast(funding), "snapshot_month", "left")
            .withColumn("funding_cost", F.round(F.col("beginning_balance") * F.col("cost_of_funds_rate") / 12, 2))
            .withColumn("gross_charge_off", F.col("charge_off_amount"))
            .withColumn("interest_income", F.col("interest_paid")))
    return df.select(
        "loan_id", "snapshot_month", "as_of_date", "vintage_month", "mob", "branch_id", "product_code", "channel",
        "risk_grade", "credit_score", "original_principal", "apr", "term_months", "beginning_balance",
        "scheduled_payment", "amount_paid", "principal_paid", "interest_income", "ending_balance", "days_past_due",
        "account_status", "payoff_type", "dpd_bucket", "prev_dpd_bucket", "gross_charge_off",
        "cost_of_funds_rate", "funding_cost")


def write_fact(spark: SparkSession, df: DataFrame, ana: str) -> None:
    target = f"{ana}.fact_loan_month"
    if not spark.catalog.tableExists(target):
        (df.writeTo(target).using("iceberg").tableProperty("format-version", "2")
           .tableProperty("write.parquet.compression-codec", "zstd")
           .partitionedBy(F.col("snapshot_month")).create())
    else:
        df.writeTo(target).overwritePartitions()  # idempotent re-runs of rebuilt months


def portfolio_monthly(fact: DataFrame, rec: DataFrame) -> DataFrame:
    m = fact.groupBy("snapshot_month").agg(
        F.sum(F.when(F.col("dpd_bucket").isin(ACTIVE), 1).otherwise(0)).alias("active_accounts"),
        F.sum("ending_balance").alias("outstanding_balance"),
        F.sum("beginning_balance").alias("beginning_balance"),
        F.sum(F.when(F.col("dpd_bucket").isin(DQ30), F.col("ending_balance")).otherwise(0)).alias("dq30_balance"),
        F.sum(F.when(F.col("dpd_bucket") == "DPD_90_PLUS", F.col("ending_balance")).otherwise(0)).alias("dq90_balance"),
        F.sum("gross_charge_off").alias("gross_charge_off"),
        F.sum(F.when(F.col("gross_charge_off") > 0, 1).otherwise(0)).alias("charge_off_accounts"),
        F.sum("interest_income").alias("interest_income"),
        F.sum("funding_cost").alias("funding_cost"))
    r = (rec.groupBy(F.trunc("recovery_date", "month").alias("snapshot_month"))
            .agg(F.sum("recovery_amount").alias("recoveries")))
    avg_bal = (F.col("beginning_balance") + F.col("outstanding_balance")) / 2
    return (m.join(r, "snapshot_month", "left").fillna({"recoveries": 0})
             .withColumn("net_charge_off", F.col("gross_charge_off") - F.col("recoveries"))
             .withColumn("average_balance", avg_bal)
             .withColumn("dq30_rate", F.col("dq30_balance") / F.col("outstanding_balance"))
             .withColumn("dq90_rate", F.col("dq90_balance") / F.col("outstanding_balance"))
             .withColumn("nco_rate_annualized", F.col("net_charge_off") * 12 / avg_bal)
             .withColumn("net_interest_income", F.col("interest_income") - F.col("funding_cost"))
             .withColumn("nim_annualized", F.col("net_interest_income") * 12 / avg_bal)
             .withColumn("risk_adjusted_margin",
                         (F.col("net_interest_income") - F.col("net_charge_off")) * 12 / avg_bal))


def roll_rate_flows(fact: DataFrame) -> DataFrame:
    t = (fact.filter(F.col("prev_dpd_bucket").isin(ACTIVE))
             .groupBy("snapshot_month", F.col("prev_dpd_bucket").alias("from_bucket"),
                      F.col("dpd_bucket").alias("to_bucket"))
             .agg(F.sum("beginning_balance").alias("flow_balance"), F.count("*").alias("flow_accounts")))
    w = Window.partitionBy("snapshot_month", "from_bucket")
    return (t.withColumn("roll_rate_balance", F.col("flow_balance") / F.sum("flow_balance").over(w))
             .withColumn("roll_rate_count", F.col("flow_accounts") / F.sum("flow_accounts").over(w)))


def vintage_curves(fact: DataFrame, loans: DataFrame, rec: DataFrame) -> DataFrame:
    ln = (loans.withColumn("vintage_month", F.trunc("origination_date", "month"))
               .withColumn("vintage", F.concat(F.year("origination_date").cast("string"), F.lit("Q"),
                                               F.quarter("origination_date").cast("string"))))
    as_of = fact.agg(F.max("snapshot_month")).first()[0]
    grp = (ln.groupBy("vintage").agg(F.count("*").alias("loans"),
                                      F.sum("original_principal").alias("original_principal"),
                                      F.max("vintage_month").alias("last_vintage_month"))
             .withColumn("max_mob", F.months_between(F.lit(as_of), "last_vintage_month").cast("int"))
             .filter("max_mob >= 1")
             .withColumn("mob", F.explode(F.sequence(F.lit(1), F.col("max_mob")))))
    perf = (fact.join(ln.select("loan_id", "vintage"), "loan_id")
                .groupBy("vintage", "mob")
                .agg(F.sum("gross_charge_off").alias("gross_co"),
                     F.sum(F.when(F.col("dpd_bucket").isin(DQ30), F.col("ending_balance")).otherwise(0)).alias("dq30_balance"),
                     F.sum("ending_balance").alias("outstanding")))
    recov = (rec.join(ln.select("loan_id", "vintage", "vintage_month"), "loan_id")
                .withColumn("mob", F.months_between(F.trunc("recovery_date", "month"), "vintage_month").cast("int"))
                .groupBy("vintage", "mob").agg(F.sum("recovery_amount").alias("recoveries")))
    w = Window.partitionBy("vintage").orderBy("mob").rowsBetween(Window.unboundedPreceding, Window.currentRow)
    return (grp.join(perf, ["vintage", "mob"], "left").join(recov, ["vintage", "mob"], "left")
               .fillna(0, ["gross_co", "dq30_balance", "outstanding", "recoveries"])
               .withColumn("cum_gross_loss_rate", F.sum("gross_co").over(w) / F.col("original_principal"))
               .withColumn("cum_net_loss_rate",
                           (F.sum("gross_co").over(w) - F.sum("recoveries").over(w)) / F.col("original_principal"))
               .withColumn("dq30_rate_of_original", F.col("dq30_balance") / F.col("original_principal"))
               .withColumn("pct_balance_remaining", F.col("outstanding") / F.col("original_principal"))
               .drop("last_vintage_month", "max_mob"))


def profitability_by_product(fact: DataFrame, loans: DataFrame, rec: DataFrame) -> DataFrame:
    """Twin of sql/marts/04_profitability_by_product.sql (grain: snapshot_month x product_code)."""
    m = fact.groupBy("snapshot_month", "product_code").agg(
        F.sum("beginning_balance").alias("beginning_balance"),
        F.sum("ending_balance").alias("outstanding_balance"),
        F.sum("interest_income").alias("interest_income"),
        F.sum("funding_cost").alias("funding_cost"),
        F.sum("gross_charge_off").alias("gross_charge_off"))
    r = (rec.join(loans.select("loan_id", "product_code"), "loan_id")
            .groupBy(F.trunc("recovery_date", "month").alias("snapshot_month"), "product_code")
            .agg(F.sum("recovery_amount").alias("recoveries")))
    avg_bal = (F.col("beginning_balance") + F.col("outstanding_balance")) / 2
    nii = F.col("interest_income") - F.col("funding_cost")
    return (m.join(r, ["snapshot_month", "product_code"], "left").fillna({"recoveries": 0})
             .withColumn("average_balance", avg_bal)
             .withColumn("net_interest_income", nii)
             .withColumn("net_charge_off", F.col("gross_charge_off") - F.col("recoveries"))
             .withColumn("nim_annualized", nii * 12 / avg_bal)
             .withColumn("risk_adjusted_margin", (nii - F.col("net_charge_off")) * 12 / avg_bal)
             .drop("beginning_balance"))


def replace_table(df: DataFrame, target: str) -> None:
    df.writeTo(target).using("iceberg").tableProperty("format-version", "2").createOrReplace()


def run_curated_to_analytics(spark: SparkSession, cur: str, ana: str, rebuild_months: int) -> None:
    write_fact(spark, build_fact(spark, cur, rebuild_months), ana)
    fact = spark.table(f"{ana}.fact_loan_month")
    rec = spark.table(f"{cur}.recoveries")
    loans = spark.table(f"{cur}.loans")
    replace_table(portfolio_monthly(fact, rec), f"{ana}.mart_portfolio_monthly")
    replace_table(roll_rate_flows(fact), f"{ana}.mart_roll_rate_flows")
    replace_table(vintage_curves(fact, loans, rec), f"{ana}.mart_vintage_curves")
    replace_table(profitability_by_product(fact, loans, rec), f"{ana}.mart_profitability_by_product")
