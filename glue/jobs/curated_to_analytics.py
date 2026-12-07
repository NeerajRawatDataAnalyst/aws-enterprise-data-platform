"""AWS Glue 5.0 job: curated Iceberg tables -> analytics Iceberg tables (incremental).

Thin runtime wrapper. The transformation logic lives in lending_core/spark_marts.py
(shipped via --extra-py-files lending_core.zip) and is shared with the EMR Serverless
backfill (emr/jobs/backfill_analytics.py) so both runtimes produce identical tables:

  fact_loan_month         loan x month snapshot          [Iceberg, partition: snapshot_month]
  mart_portfolio_monthly  KPIs by month (semi-additive balance, 30+/90+ DQ, NCO, NIM)
  mart_roll_rate_flows    balance-weighted bucket transitions by month
  mart_vintage_curves     cumulative loss by quarterly vintage x MOB (right-censored)
  mart_profitability_by_product  NII, NCO, NIM and risk-adjusted margin by product x month

Incremental strategy: recompute the last --rebuild_months snapshot months (+1 look-back month
for LAG) and dynamically overwrite those fact partitions; marts are rebuilt from the fact.
Definitions match python/lending_core/{transforms,analytics}.py and sql/marts/*.sql.
"""

import sys

from awsglue.context import GlueContext
from awsglue.job import Job
from awsglue.utils import getResolvedOptions
from pyspark.conf import SparkConf
from pyspark.context import SparkContext

from lending_core import spark_marts

ARGS = getResolvedOptions(sys.argv, ["JOB_NAME", "curated_db", "analytics_db", "warehouse_path", "rebuild_months"])

conf = SparkConf()
for k, v in spark_marts.ICEBERG_CONF.items():
    conf.set(k, v)
conf.set("spark.sql.catalog.glue_catalog.warehouse", ARGS["warehouse_path"])

sc = SparkContext.getOrCreate(conf=conf)
glue_context = GlueContext(sc)
spark = glue_context.spark_session
job = Job(glue_context)
job.init(ARGS["JOB_NAME"], ARGS)

spark_marts.run_curated_to_analytics(
    spark,
    cur=f"glue_catalog.{ARGS['curated_db']}",
    ana=f"glue_catalog.{ARGS['analytics_db']}",
    rebuild_months=int(ARGS["rebuild_months"]),
)
job.commit()
