"""AWS Glue 5.0 (Spark 3.5, Python 3.11) job: raw landing batch -> curated Iceberg table.

Steps (mirrors python/lending_core/transforms.py, exercised locally by run_local_pipeline.py):
  1. Read one landing batch (CSV, header) as a DynamicFrame -> DataFrame (all strings).
  2. Schema enforcement against lending_core.rules.CONTRACTS[entity]: cast every column,
     quarantine rows with failed casts / null violations to s3://<raw>/quarantine/.
  3. Dedupe on the business key keeping the latest ingest_ts (late re-deliveries win).
  4. Entity rules: status mapping (payments); PII tokenization + generalization (borrowers).
  5. Glue Data Quality (DQDL ruleset from S3) - results published to CloudWatch/EventBridge;
     CRITICAL failures stop the job (Step Functions catches the failure and alerts).
  6. MERGE INTO glue_catalog.<curated_db>.<entity> (Iceberg v2, hidden monthly partitioning).

Job parameters (set in infra/terraform/glue.tf default_arguments, overridden per run by Step Functions):
  --entity --source_path --ingest_date --batch_id --curated_db --warehouse_path
  --quarantine_path --dq_ruleset_s3_prefix --pii_pepper_secret_id --fail_on_dq
Extra files: --extra-py-files s3://<artifacts>/glue/lib/lending_core.zip
             --datalake-formats iceberg
"""

import json
import sys
from datetime import datetime, timezone

import boto3
from botocore.exceptions import ClientError
from awsglue.context import GlueContext
from awsglue.dynamicframe import DynamicFrame
from awsglue.job import Job
from awsglue.transforms import SelectFromCollection
from awsglue.utils import getResolvedOptions
from awsgluedq.transforms import EvaluateDataQuality
from pyspark.conf import SparkConf
from pyspark.context import SparkContext
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F
from pyspark.sql.utils import AnalysisException

from lending_core import rules  # shipped in lending_core.zip (pure Python, no pandas)

ARGS = getResolvedOptions(sys.argv, [
    "JOB_NAME", "entity", "source_path", "ingest_date", "batch_id", "curated_db", "warehouse_path",
    "quarantine_path", "dq_ruleset_s3_prefix", "pii_pepper_secret_id", "fail_on_dq",
])
ENTITY = ARGS["entity"]
CONTRACT = rules.CONTRACTS[ENTITY]
CATALOG = "glue_catalog"
TARGET = f"{CATALOG}.{ARGS['curated_db']}.{ENTITY}"

conf = (
    SparkConf()
    .set("spark.sql.extensions", "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions")
    .set(f"spark.sql.catalog.{CATALOG}", "org.apache.iceberg.spark.SparkCatalog")
    .set(f"spark.sql.catalog.{CATALOG}.catalog-impl", "org.apache.iceberg.aws.glue.GlueCatalog")
    .set(f"spark.sql.catalog.{CATALOG}.io-impl", "org.apache.iceberg.aws.s3.S3FileIO")
    .set(f"spark.sql.catalog.{CATALOG}.warehouse", ARGS["warehouse_path"])
    # Lake Formation credential vending: the job reads/writes with LF-granted, table-scoped credentials
    .set(f"spark.sql.catalog.{CATALOG}.glue.lakeformation-enabled", "true")
    .set("spark.sql.iceberg.handle-timestamp-without-timezone", "true")
)
sc = SparkContext.getOrCreate(conf=conf)
glue_context = GlueContext(sc)
spark = glue_context.spark_session
job = Job(glue_context)
job.init(ARGS["JOB_NAME"], ARGS)
logger = glue_context.get_logger()


# --------------------------------------------------------------------------------------
# 1. Read the landing batch
# --------------------------------------------------------------------------------------
def read_batch() -> DataFrame:
    dyf = glue_context.create_dynamic_frame.from_options(
        connection_type="s3",
        connection_options={"paths": [ARGS["source_path"]], "recurse": True, "exclusions": ["**_manifest.json"]},
        format="csv",
        format_options={"withHeader": True, "separator": ",", "quoteChar": '"'},
        transformation_ctx=f"read_{ENTITY}",
    )
    df = dyf.toDF()
    return df.select([F.col(c).cast("string").alias(c) for c in df.columns])


# --------------------------------------------------------------------------------------
# 2. Schema enforcement + quarantine
# --------------------------------------------------------------------------------------
def typed_col(name: str, spark_type: str):
    c = F.trim(F.col(name))
    c = F.when(c == "", F.lit(None)).otherwise(c)
    if spark_type == "date":
        return F.to_date(c, "yyyy-MM-dd")
    if spark_type == "timestamp":
        return F.to_timestamp(c)
    if spark_type == "int":
        # reject non-integral numerics ("1.5") instead of silently truncating
        d = c.cast("double")
        return F.when(d == F.floor(d), d.cast("int"))
    return c.cast(spark_type)


def enforce_schema(df: DataFrame):
    expected = [c[0] for c in CONTRACT["columns"]]
    missing = [c for c in expected if c not in df.columns]
    if missing:
        raise ValueError(f"{ENTITY}: missing contract columns {missing}")  # structural -> fail the run
    dropped = [c for c in df.columns if c not in expected]
    if dropped:
        logger.warn(f"{ENTITY}: dropping non-contract columns {dropped}")

    reasons = []
    projections = []
    for name, spark_type, nullable in CONTRACT["columns"]:
        raw_present = F.col(name).isNotNull() & (F.trim(F.col(name)) != "")
        typed = typed_col(name, spark_type)
        reasons.append(F.when(raw_present & typed.isNull(), F.lit(f"cast_failed:{name}")))
        if not nullable:
            reasons.append(F.when(~raw_present, F.lit(f"null_violation:{name}")))
        projections.append(typed.alias(name))

    flagged = df.select(*[F.col(c) for c in expected], F.coalesce(*reasons).alias("_reject_reason"))
    flagged = flagged.cache()
    rejects = flagged.filter(F.col("_reject_reason").isNotNull())
    clean = flagged.filter(F.col("_reject_reason").isNull()).select(*projections)
    return clean, rejects


# --------------------------------------------------------------------------------------
# 3-4. Dedupe + entity rules
# --------------------------------------------------------------------------------------
def dedupe(df: DataFrame) -> DataFrame:
    keys = CONTRACT["primary_key"]
    order_col = CONTRACT.get("dedupe_order_by")
    if not order_col:
        return df.dropDuplicates(keys)
    w = Window.partitionBy(*keys).orderBy(F.col(order_col).desc())
    return df.withColumn("_rn", F.row_number().over(w)).filter("_rn = 1").drop("_rn")


def get_pepper() -> str:
    sm = boto3.client("secretsmanager")
    return sm.get_secret_value(SecretId=ARGS["pii_pepper_secret_id"])["SecretString"]


def tokenize(col, pepper: str, kind: str):
    """Spark twin of lending_core.pii.tokenize: sha256(pepper || '|' || normalized)."""
    if kind == "email":
        norm = F.lower(F.trim(col))
    else:
        norm = F.regexp_replace(col, "[^0-9]", "")
    norm = F.when(norm == "", F.lit(None)).otherwise(norm)
    return F.when(norm.isNull(), F.lit(None)).otherwise(F.sha2(F.concat_ws("|", F.lit(pepper), norm), 256))


def apply_entity_rules(df: DataFrame) -> DataFrame:
    if ENTITY == "loan_payments":
        status_map = F.create_map(*[F.lit(x) for kv in rules.STATUS_MAP.items() for x in kv])
        df = (df.withColumn("account_status", status_map[F.col("status_code")])
                .withColumn("payoff_type", F.when(F.col("status_code") == "PP", "PREPAID")
                                            .when(F.col("status_code") == "PO", "MATURED")))
        unknown = df.filter(F.col("account_status").isNull()).limit(1).count()
        if unknown:
            raise ValueError("unknown status_code values in batch")
    elif ENTITY == "borrowers":
        pepper = get_pepper()
        df = df.withColumn("email_domain", F.when(F.col("email").contains("@"),
                                                  F.substring_index(F.lower(F.trim("email")), "@", -1)))
        for col_name, action in rules.PII_POLICY["borrowers"].items():
            if action == "tokenize":
                df = df.withColumn(f"{col_name}_token", tokenize(F.col(col_name), pepper, col_name)).drop(col_name)
            elif action == "drop":
                df = df.drop(col_name)
            elif action == "generalize_year":
                df = df.withColumn("birth_year", F.year(col_name)).drop(col_name)
            elif action == "generalize_zip3":
                digits = F.regexp_replace(F.col(col_name), "[^0-9]", "")
                df = df.withColumn("postal_zip3", F.when(F.length(digits) >= 3, F.substring(digits, 1, 3))).drop(col_name)
    return (df.withColumn("_batch_id", F.lit(ARGS["batch_id"]))
              .withColumn("_ingest_date", F.to_date(F.lit(ARGS["ingest_date"])))
              .withColumn("_processed_at", F.current_timestamp()))


# --------------------------------------------------------------------------------------
# 5. Glue Data Quality
# --------------------------------------------------------------------------------------
def run_dq(df: DataFrame) -> None:
    bucket, _, prefix = ARGS["dq_ruleset_s3_prefix"].replace("s3://", "").partition("/")
    key = f"{prefix.rstrip('/')}/curated_{ENTITY}.dqdl"
    try:
        ruleset = boto3.client("s3").get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8")
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
            logger.warn(f"no DQDL ruleset for {ENTITY} at s3://{bucket}/{key}; contract checks only")
            return
        raise
    dq = EvaluateDataQuality().process_rows(
        frame=DynamicFrame.fromDF(df, glue_context, f"dq_{ENTITY}"),
        ruleset=ruleset,
        publishing_options={
            "dataQualityEvaluationContext": f"curated_{ENTITY}",
            "enableDataQualityCloudWatchMetrics": True,
            "enableDataQualityResultsPublishing": True,
        },
        additional_options={"performanceTuning.caching": "CACHE_NOTHING"},
    )
    outcomes = SelectFromCollection.apply(dfc=dq, key="ruleOutcomes").toDF()
    failed = outcomes.filter(F.col("Outcome") == "Failed").select("Rule", "FailureReason").collect()
    for r in failed:
        logger.error(f"DQ FAILED [{ENTITY}] {r['Rule']} :: {r['FailureReason']}")
    if failed and ARGS["fail_on_dq"].lower() == "true":
        raise RuntimeError(f"{len(failed)} data-quality rule(s) failed for {ENTITY}")


# --------------------------------------------------------------------------------------
# 6. Iceberg MERGE (idempotent upsert)
# --------------------------------------------------------------------------------------
def table_exists(name: str) -> bool:
    try:
        spark.table(name).limit(0).collect()
        return True
    except AnalysisException:
        return False


def write_iceberg(df: DataFrame) -> None:
    keys = CONTRACT["primary_key"]
    if not table_exists(TARGET):
        writer = (df.writeTo(TARGET).using("iceberg")
                    .tableProperty("format-version", "2")
                    .tableProperty("write.parquet.compression-codec", "zstd")
                    .tableProperty("write.merge.mode", "merge-on-read")
                    .tableProperty("history.expire.max-snapshot-age-ms", str(7 * 24 * 3600 * 1000)))
        part_col = CONTRACT.get("partition_by")
        if part_col:
            writer = writer.partitionedBy(F.months(F.col(part_col)))  # hidden partitioning
        writer.create()
        return
    df.createOrReplaceTempView("src")
    on = " AND ".join(f"t.{k} = s.{k}" for k in keys)
    newer = f"AND s.{CONTRACT['dedupe_order_by']} > t.{CONTRACT['dedupe_order_by']}" if CONTRACT.get("dedupe_order_by") else ""
    spark.sql(f"""
        MERGE INTO {TARGET} t
        USING src s
        ON {on}
        WHEN MATCHED {newer} THEN UPDATE SET *
        WHEN NOT MATCHED THEN INSERT *
    """)


def main() -> None:
    raw = read_batch()
    clean, rejects = enforce_schema(raw)
    n_rej = rejects.count()
    if n_rej:
        (rejects.withColumn("_batch_id", F.lit(ARGS["batch_id"]))
                .write.mode("append")
                .json(f"{ARGS['quarantine_path'].rstrip('/')}/{ENTITY}/ingest_date={ARGS['ingest_date']}/"))
    curated = apply_entity_rules(dedupe(clean))
    run_dq(curated)
    write_iceberg(curated)
    logger.info(json.dumps({
        "entity": ENTITY, "batch_id": ARGS["batch_id"], "rows_in": raw.count(), "rows_rejected": n_rej,
        "rows_written": curated.count(), "finished_at": datetime.now(timezone.utc).isoformat(),
    }))


main()
job.commit()
