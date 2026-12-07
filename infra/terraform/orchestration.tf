# ---------------------------------------------------------------------------------------
# Event-driven orchestration:
#   S3 (raw/landing/**/_manifest.json) --EventBridge--> Lambda ingest_validator
#   --StartExecution--> Step Functions (Glue raw->curated -> Glue curated->analytics -> DQ
#   -> Redshift MV refresh) | BACKFILL -> EMR Serverless.  Failures -> SNS.
# ---------------------------------------------------------------------------------------

resource "aws_sns_topic" "alerts" {
  name              = "${local.name}-pipeline-alerts"
  kms_master_key_id = aws_kms_key.data.arn
}

resource "aws_sns_topic_subscription" "alert_email" {
  count     = var.alert_email == "" ? 0 : 1
  topic_arn = aws_sns_topic.alerts.arn
  protocol  = "email"
  endpoint  = var.alert_email
}

# ---------------- Lambda ----------------
data "archive_file" "ingest_validator" {
  type        = "zip"
  source_dir  = "${path.module}/../../lambda/ingest_validator"
  output_path = "${path.module}/.build/ingest_validator.zip"
  excludes    = ["**/__pycache__/**"]
}

resource "aws_cloudwatch_log_group" "ingest_validator" {
  name              = "/aws/lambda/${local.name}-ingest-validator"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.logs.arn
}

resource "aws_lambda_function" "ingest_validator" {
  function_name    = "${local.name}-ingest-validator"
  role             = aws_iam_role.lambda.arn
  runtime          = "python3.12"
  architectures    = ["arm64"]
  handler          = "handler.lambda_handler"
  filename         = data.archive_file.ingest_validator.output_path
  source_code_hash = data.archive_file.ingest_validator.output_base64sha256
  timeout          = 60
  memory_size      = 256
  kms_key_arn      = aws_kms_key.data.arn

  # A burst of manifests cannot overrun Glue concurrency
  reserved_concurrent_executions = 5

  environment {
    variables = {
      STATE_MACHINE_ARN = aws_sfn_state_machine.pipeline.arn
      ALERT_TOPIC_ARN   = aws_sns_topic.alerts.arn
      REQUIRE_SSE_KMS   = "true"
      LOG_LEVEL         = "INFO"
    }
  }

  tracing_config {
    mode = "Active"
  }

  dead_letter_config {
    target_arn = aws_sns_topic.alerts.arn
  }

  depends_on = [aws_cloudwatch_log_group.ingest_validator]
}

resource "aws_cloudwatch_event_rule" "manifest_created" {
  name        = "${local.name}-manifest-created"
  description = "Raw landing batch manifest written -> validate & start pipeline"
  event_pattern = jsonencode({
    source        = ["aws.s3"]
    "detail-type" = ["Object Created"]
    detail = {
      bucket = { name = [local.buckets.raw] }
      object = { key = [{ wildcard = "landing/*/_manifest.json" }] }
    }
  })
}

resource "aws_cloudwatch_event_target" "manifest_to_lambda" {
  rule      = aws_cloudwatch_event_rule.manifest_created.name
  target_id = "ingest-validator"
  arn       = aws_lambda_function.ingest_validator.arn

  retry_policy {
    maximum_event_age_in_seconds = 3600
    maximum_retry_attempts       = 8
  }
}

resource "aws_lambda_permission" "eventbridge" {
  statement_id  = "AllowEventBridgeInvoke"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.ingest_validator.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.manifest_created.arn
}

# ---------------- EMR Serverless (backfill runtime) ----------------
resource "aws_emrserverless_application" "spark" {
  name          = "${local.name}-spark-backfill"
  release_label = var.emr_release_label
  type          = "spark"

  maximum_capacity {
    cpu    = "200 vCPU"
    memory = "800 GB"
  }

  auto_start_configuration {
    enabled = true
  }

  auto_stop_configuration {
    enabled              = true
    idle_timeout_minutes = 10
  }

  network_configuration {
    subnet_ids         = var.private_subnet_ids
    security_group_ids = [aws_security_group.emr.id]
  }
}

resource "aws_security_group" "emr" {
  name        = "${local.name}-emr-serverless"
  description = "EMR Serverless workers: egress to VPC endpoints only"
  vpc_id      = var.vpc_id

  egress {
    description = "HTTPS to VPC endpoints (S3 gateway, Glue, STS, KMS, Lake Formation)"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/8"]
  }
}

# ---------------- Step Functions ----------------
resource "aws_cloudwatch_log_group" "sfn" {
  name              = "/aws/vendedlogs/states/${local.name}-lakehouse-pipeline"
  retention_in_days = var.log_retention_days
  kms_key_id        = aws_kms_key.logs.arn
}

resource "aws_sfn_state_machine" "pipeline" {
  name     = "${local.name}-lakehouse-pipeline"
  role_arn = aws_iam_role.sfn.arn
  type     = "STANDARD"

  definition = templatefile("${path.module}/../../stepfunctions/lakehouse_pipeline.asl.json", {
    raw_to_curated_job       = aws_glue_job.raw_to_curated.name
    curated_to_analytics_job = aws_glue_job.curated_to_analytics.name
    dq_ruleset_name          = aws_glue_data_quality_ruleset.fact_loan_month.name
    analytics_db             = aws_glue_catalog_database.zone["analytics"].name
    curated_db               = aws_glue_catalog_database.zone["curated"].name
    glue_dq_role_arn         = aws_iam_role.glue.arn
    emr_application_id       = aws_emrserverless_application.spark.id
    emr_execution_role_arn   = aws_iam_role.emr.arn
    artifacts_bucket         = local.buckets.artifacts
    analytics_bucket         = local.buckets.analytics
    redshift_workgroup       = aws_redshiftserverless_workgroup.this.workgroup_name
    redshift_database        = aws_redshiftserverless_namespace.this.db_name
    alert_topic_arn          = aws_sns_topic.alerts.arn
    event_bus_name           = "default"
  })

  logging_configuration {
    log_destination        = "${aws_cloudwatch_log_group.sfn.arn}:*"
    include_execution_data = false # execution input may carry batch metadata; keep logs lean
    level                  = "ERROR"
  }

  tracing_configuration {
    enabled = true
  }

  encryption_configuration {
    type                              = "CUSTOMER_MANAGED_KMS_KEY"
    kms_key_id                        = aws_kms_key.data.arn
    kms_data_key_reuse_period_seconds = 300
  }
}

# Monthly full rebuild safety net (definitions drift, late corrections): EventBridge Scheduler
resource "aws_scheduler_schedule" "monthly_backfill" {
  name                         = "${local.name}-monthly-backfill"
  schedule_expression          = "cron(0 3 2 * ? *)"
  schedule_expression_timezone = "UTC"

  flexible_time_window {
    mode = "OFF"
  }

  target {
    arn      = aws_sfn_state_machine.pipeline.arn
    role_arn = aws_iam_role.scheduler.arn
    input = jsonencode({
      source   = "loan_payments", ingest_date = "scheduled", batch_id = "monthly-backfill",
      run_mode = "BACKFILL", source_path = "", raw_bucket = local.buckets.raw
    })
  }
}
