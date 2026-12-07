"""EMR Serverless (Spark) entry point: full-history rebuild of the analytics zone.

Used by the Step Functions BACKFILL branch (run_mode = "BACKFILL") when a definition changes
(e.g., a new charge-off policy) or years of history are re-landed. Same logic as the Glue
incremental job (lending_core/spark_marts.py) with rebuild_months = 0, on a runtime that
scales to hundreds of vCPUs without Glue DPU limits.

spark-submit parameters (see stepfunctions/lakehouse_pipeline.asl.json):
  --py-files s3://<artifacts>/glue/lib/lending_core.zip
  --conf spark.jars.packages is NOT needed: EMR 7.x ships Iceberg; enable with
  --conf spark.sql.catalog.glue_catalog.warehouse=s3://<analytics>/warehouse/
  args: <curated_db> <analytics_db>
"""

import sys

from pyspark.sql import SparkSession

from lending_core import spark_marts


def main(curated_db: str, analytics_db: str) -> None:
    builder = SparkSession.builder.appName("lakehouse-analytics-backfill")
    for k, v in spark_marts.ICEBERG_CONF.items():
        builder = builder.config(k, v)
    spark = builder.getOrCreate()
    spark_marts.run_curated_to_analytics(
        spark, cur=f"glue_catalog.{curated_db}", ana=f"glue_catalog.{analytics_db}", rebuild_months=0)
    spark.stop()


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
