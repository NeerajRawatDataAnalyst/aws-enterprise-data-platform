# ---------------------------------------------------------------------------------------
# Glue Data Catalog, crawler, jobs, Data Quality rulesets, PII pepper secret
# ---------------------------------------------------------------------------------------

resource "aws_glue_catalog_database" "zone" {
  for_each     = local.glue_databases
  name         = each.value
  description  = "Lending lakehouse - ${each.key} zone (${var.environment})"
  location_uri = "s3://${local.buckets[each.key]}/${each.key == "raw" ? "landing" : "warehouse"}/"
  # No IAMAllowedPrincipals defaults: disabled account-wide in lakeformation.tf, so Lake
  # Formation grants are the only path to table data.

  depends_on = [aws_lakeformation_data_lake_settings.this]
}

resource "aws_glue_catalog_database" "redshift_spectrum" {
  name        = "${var.project}_${var.environment}_spectrum_ext"
  description = "Placeholder namespace for Spectrum-only external tables (non-Iceberg archives)."
}

resource "aws_glue_data_catalog_encryption_settings" "this" {
  data_catalog_encryption_settings {
    connection_password_encryption {
      aws_kms_key_id                       = aws_kms_key.data.arn
      return_connection_password_encrypted = true
    }
    encryption_at_rest {
      catalog_encryption_mode = "SSE-KMS"
      sse_aws_kms_key_id      = aws_kms_key.data.arn
    }
  }
}

resource "aws_glue_security_configuration" "this" {
  name = "${local.name}-sec"
  encryption_configuration {
    cloudwatch_encryption {
      cloudwatch_encryption_mode = "SSE-KMS"
      kms_key_arn                = aws_kms_key.data.arn
    }
    job_bookmarks_encryption {
      job_bookmarks_encryption_mode = "CSE-KMS"
      kms_key_arn                   = aws_kms_key.data.arn
    }
    s3_encryption {
      s3_encryption_mode = "SSE-KMS"
      kms_key_arn        = aws_kms_key.data.arn
    }
  }
}

# Crawler: discovers raw landing partitions for ad-hoc Athena exploration of the raw zone.
# Curated/analytics tables are Iceberg and registered by the jobs themselves (no crawler).
resource "aws_glue_crawler" "raw_landing" {
  name                   = "${local.name}-raw-landing"
  role                   = aws_iam_role.glue.arn
  database_name          = aws_glue_catalog_database.zone["raw"].name
  security_configuration = aws_glue_security_configuration.this.name
  schedule               = "cron(30 5 * * ? *)"

  dynamic "s3_target" {
    for_each = local.ingest_sources
    content {
      path       = "s3://${local.buckets.raw}/landing/${s3_target.value}/"
      exclusions = ["**/_manifest.json"]
    }
  }

  recrawl_policy {
    recrawl_behavior = "CRAWL_NEW_FOLDERS_ONLY"
  }

  schema_change_policy {
    delete_behavior = "LOG"
    update_behavior = "LOG" # schema drift is logged, never auto-applied (data contracts own the schema)
  }

  lake_formation_configuration {
    use_lake_formation_credentials = true
  }

  configuration = jsonencode({
    Version  = 1.0
    Grouping = { TableGroupingPolicy = "CombineCompatibleSchemas" }
  })
}

# PII tokenization pepper (value set out-of-band; never in Terraform state)
resource "aws_secretsmanager_secret" "pii_pepper" {
  name                    = "${local.name}/pii-pepper"
  description             = "HMAC-style pepper for deterministic PII tokens (raw_to_curated)."
  kms_key_id              = aws_kms_key.data.arn
  recovery_window_in_days = 30
}

locals {
  glue_common_args = {
    "--enable-metrics"                   = "true"
    "--enable-observability-metrics"     = "true"
    "--enable-continuous-cloudwatch-log" = "true"
    "--enable-glue-datacatalog"          = "true"
    "--enable-auto-scaling"              = "true"
    "--job-language"                     = "python"
    "--datalake-formats"                 = "iceberg"
    "--extra-py-files"                   = "s3://${local.buckets.artifacts}/${aws_s3_object.lending_core.key}"
    "--TempDir"                          = "s3://${local.buckets.artifacts}/glue/temp/"
    "--warehouse_path"                   = "s3://${local.buckets.curated}/warehouse/"
  }
}

resource "aws_glue_job" "raw_to_curated" {
  name                   = "${local.name}-raw-to-curated"
  role_arn               = aws_iam_role.glue.arn
  glue_version           = var.glue_version
  worker_type            = var.glue_worker_type
  number_of_workers      = var.glue_max_workers
  timeout                = 60
  max_retries            = 0 # retries are owned by Step Functions (with backoff + alerting)
  security_configuration = aws_glue_security_configuration.this.name
  execution_class        = "STANDARD"

  command {
    name            = "glueetl"
    python_version  = "3"
    script_location = "s3://${local.buckets.artifacts}/glue/scripts/raw_to_curated.py"
  }

  execution_property {
    max_concurrent_runs = 4 # one per entity in parallel
  }

  default_arguments = merge(local.glue_common_args, {
    "--curated_db"           = aws_glue_catalog_database.zone["curated"].name
    "--quarantine_path"      = "s3://${local.buckets.raw}/quarantine/"
    "--dq_ruleset_s3_prefix" = "s3://${local.buckets.artifacts}/glue/dq/"
    "--pii_pepper_secret_id" = aws_secretsmanager_secret.pii_pepper.arn
    "--fail_on_dq"           = "true"
    "--job-bookmark-option"  = "job-bookmark-disable"
    "--enable-spark-ui"      = "false"
    "--conf"                 = "spark.sql.shuffle.partitions=64"
  })
}

resource "aws_glue_job" "curated_to_analytics" {
  name                   = "${local.name}-curated-to-analytics"
  role_arn               = aws_iam_role.glue.arn
  glue_version           = var.glue_version
  worker_type            = var.glue_worker_type
  number_of_workers      = var.glue_max_workers
  timeout                = 90
  max_retries            = 0
  security_configuration = aws_glue_security_configuration.this.name

  command {
    name            = "glueetl"
    python_version  = "3"
    script_location = "s3://${local.buckets.artifacts}/glue/scripts/curated_to_analytics.py"
  }

  execution_property {
    max_concurrent_runs = 1 # partition overwrite must not race
  }

  default_arguments = merge(local.glue_common_args, {
    "--curated_db"     = aws_glue_catalog_database.zone["curated"].name
    "--analytics_db"   = aws_glue_catalog_database.zone["analytics"].name
    "--warehouse_path" = "s3://${local.buckets.analytics}/warehouse/"
    "--rebuild_months" = tostring(var.analytics_rebuild_months)
  })
}

# Glue Data Quality rulesets attached to catalog tables (evaluated from Step Functions).
# The curated rulesets are also evaluated in-job (EvaluateDataQuality) from S3 copies.
resource "aws_glue_data_quality_ruleset" "fact_loan_month" {
  name        = "${local.name}-analytics-fact-loan-month"
  description = "Post-load DQ for analytics.fact_loan_month"
  ruleset     = file("${path.module}/../../glue/dq/analytics_fact_loan_month.dqdl")

  target_table {
    database_name = aws_glue_catalog_database.zone["analytics"].name
    table_name    = "fact_loan_month"
  }
}
