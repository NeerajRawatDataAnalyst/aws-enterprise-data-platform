# ---------------------------------------------------------------------------------------
# Least-privilege roles. Data access to catalog tables is granted by Lake Formation
# (lakeformation.tf); IAM grants only the service actions + the exact prefixes/keys needed.
# ---------------------------------------------------------------------------------------

locals {
  db_arns     = [for db in aws_glue_catalog_database.zone : "arn:${local.partition}:glue:${local.region}:${local.account_id}:database/${db.name}"]
  table_arns  = [for db in aws_glue_catalog_database.zone : "arn:${local.partition}:glue:${local.region}:${local.account_id}:table/${db.name}/*"]
  catalog_arn = "arn:${local.partition}:glue:${local.region}:${local.account_id}:catalog"
}

data "aws_iam_policy_document" "assume" {
  for_each = {
    glue      = "glue.amazonaws.com"
    lambda    = "lambda.amazonaws.com"
    sfn       = "states.amazonaws.com"
    emr       = "emr-serverless.amazonaws.com"
    redshift  = "redshift.amazonaws.com"
    scheduler = "scheduler.amazonaws.com"
  }
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = each.key == "redshift" ? [each.value, "redshift-serverless.amazonaws.com"] : [each.value]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

# ---------------- Glue jobs + crawler ----------------
resource "aws_iam_role" "glue" {
  name               = "${local.name}-glue"
  assume_role_policy = data.aws_iam_policy_document.assume["glue"].json
}

data "aws_iam_policy_document" "glue" {
  statement {
    sid       = "ReadLanding"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.this["raw"].arn}/landing/*"]
  }
  statement {
    sid       = "WriteQuarantine"
    actions   = ["s3:PutObject"]
    resources = ["${aws_s3_bucket.this["raw"].arn}/quarantine/*"]
  }
  statement {
    sid     = "ListZones"
    actions = ["s3:ListBucket"]
    resources = [
      aws_s3_bucket.this["raw"].arn, aws_s3_bucket.this["curated"].arn,
      aws_s3_bucket.this["analytics"].arn, aws_s3_bucket.this["artifacts"].arn,
    ]
  }
  statement {
    sid     = "IcebergWarehouses" # also vended by LF; IAM path needed for Iceberg metadata ops
    actions = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = [
      "${aws_s3_bucket.this["curated"].arn}/warehouse/*",
      "${aws_s3_bucket.this["analytics"].arn}/warehouse/*",
    ]
  }
  statement {
    sid       = "Artifacts"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.this["artifacts"].arn}/glue/*"]
  }
  statement {
    sid       = "GlueTemp"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["${aws_s3_bucket.this["artifacts"].arn}/glue/temp/*"]
  }
  statement {
    sid = "Catalog"
    actions = [
      "glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables", "glue:CreateTable",
      "glue:UpdateTable", "glue:GetPartition", "glue:GetPartitions", "glue:BatchCreatePartition",
      "glue:BatchGetPartition", "glue:CreatePartition", "glue:UpdatePartition",
    ]
    resources = concat([local.catalog_arn], local.db_arns, local.table_arns)
  }
  statement {
    sid       = "DataQuality"
    actions   = ["glue:PublishDataQuality", "glue:GetDataQualityRuleset", "glue:GetDataQualityResult"]
    resources = ["*"] # DQ APIs do not support resource-level permissions
  }
  statement {
    sid       = "LakeFormationVending"
    actions   = ["lakeformation:GetDataAccess"]
    resources = ["*"]
  }
  statement {
    sid       = "Pepper"
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_secretsmanager_secret.pii_pepper.arn]
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*", "kms:DescribeKey"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:AssociateKmsKey"]
    resources = ["arn:${local.partition}:logs:${local.region}:${local.account_id}:log-group:/aws-glue/*"]
  }
  statement {
    sid       = "Metrics"
    actions   = ["cloudwatch:PutMetricData"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "cloudwatch:namespace"
      values   = ["Glue", "Glue Data Quality"]
    }
  }
}

resource "aws_iam_role_policy" "glue" {
  name   = "glue-least-privilege"
  role   = aws_iam_role.glue.id
  policy = data.aws_iam_policy_document.glue.json
}

# ---------------- Lambda ingest validator ----------------
resource "aws_iam_role" "lambda" {
  name               = "${local.name}-ingest-validator"
  assume_role_policy = data.aws_iam_policy_document.assume["lambda"].json
}

data "aws_iam_policy_document" "lambda" {
  statement {
    sid       = "ReadLandingOnly"
    actions   = ["s3:GetObject"] # also authorizes HeadObject
    resources = ["${aws_s3_bucket.this["raw"].arn}/landing/*"]
  }
  statement {
    sid       = "StartPipeline"
    actions   = ["states:StartExecution"]
    resources = [aws_sfn_state_machine.pipeline.arn]
  }
  statement {
    sid       = "Alert"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.ingest_validator.arn}:*"]
  }
  statement {
    sid       = "XRay"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "lambda" {
  name   = "ingest-validator"
  role   = aws_iam_role.lambda.id
  policy = data.aws_iam_policy_document.lambda.json
}

# ---------------- Step Functions ----------------
resource "aws_iam_role" "sfn" {
  name               = "${local.name}-sfn"
  assume_role_policy = data.aws_iam_policy_document.assume["sfn"].json
}

data "aws_iam_policy_document" "sfn" {
  statement {
    sid     = "GlueJobs"
    actions = ["glue:StartJobRun", "glue:GetJobRun", "glue:GetJobRuns", "glue:BatchStopJobRun"]
    resources = [
      "arn:${local.partition}:glue:${local.region}:${local.account_id}:job/${aws_glue_job.raw_to_curated.name}",
      "arn:${local.partition}:glue:${local.region}:${local.account_id}:job/${aws_glue_job.curated_to_analytics.name}",
    ]
  }
  statement {
    sid       = "GlueDataQualityRuns"
    actions   = ["glue:StartDataQualityRulesetEvaluationRun", "glue:GetDataQualityRulesetEvaluationRun", "glue:GetDataQualityResult"]
    resources = ["*"]
  }
  statement {
    sid       = "PassGlueRoleForDq"
    actions   = ["iam:PassRole"]
    resources = [aws_iam_role.glue.arn, aws_iam_role.emr.arn]
    condition {
      test     = "StringLike"
      variable = "iam:PassedToService"
      values   = ["glue.amazonaws.com", "emr-serverless.amazonaws.com"]
    }
  }
  statement {
    sid     = "EmrServerless"
    actions = ["emr-serverless:StartJobRun", "emr-serverless:GetJobRun", "emr-serverless:CancelJobRun"]
    resources = [
      aws_emrserverless_application.spark.arn,
      "${aws_emrserverless_application.spark.arn}/jobruns/*",
    ]
  }
  statement {
    sid       = "SyncIntegrationRules" # .sync for EMR Serverless uses a managed EventBridge rule
    actions   = ["events:PutTargets", "events:PutRule", "events:DescribeRule"]
    resources = ["arn:${local.partition}:events:${local.region}:${local.account_id}:rule/StepFunctionsGetEventsForEMRServerlessJobRule"]
  }
  statement {
    sid       = "PublishEvents"
    actions   = ["events:PutEvents"]
    resources = ["arn:${local.partition}:events:${local.region}:${local.account_id}:event-bus/default"]
  }
  statement {
    sid       = "RedshiftDataApi"
    actions   = ["redshift-data:ExecuteStatement", "redshift-serverless:GetCredentials"]
    resources = [aws_redshiftserverless_workgroup.this.arn]
  }
  statement {
    sid       = "RedshiftDataApiStatus"
    actions   = ["redshift-data:DescribeStatement"]
    resources = ["*"]
  }
  statement {
    sid       = "Alert"
    actions   = ["sns:Publish"]
    resources = [aws_sns_topic.alerts.arn]
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:GenerateDataKey"]
    resources = [aws_kms_key.data.arn]
  }
  statement {
    sid = "LogDelivery"
    actions = [
      "logs:CreateLogDelivery", "logs:GetLogDelivery", "logs:UpdateLogDelivery", "logs:DeleteLogDelivery",
      "logs:ListLogDeliveries", "logs:PutResourcePolicy", "logs:DescribeResourcePolicies", "logs:DescribeLogGroups",
    ]
    resources = ["*"]
  }
  statement {
    sid       = "XRay"
    actions   = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "sfn" {
  name   = "pipeline"
  role   = aws_iam_role.sfn.id
  policy = data.aws_iam_policy_document.sfn.json
}

# ---------------- EMR Serverless job runtime ----------------
resource "aws_iam_role" "emr" {
  name               = "${local.name}-emr-runtime"
  assume_role_policy = data.aws_iam_policy_document.assume["emr"].json
}

data "aws_iam_policy_document" "emr" {
  statement {
    sid     = "ReadCuratedWriteAnalytics"
    actions = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = [
      "${aws_s3_bucket.this["analytics"].arn}/warehouse/*",
    ]
  }
  statement {
    sid       = "ReadCurated"
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.this["curated"].arn}/warehouse/*", "${aws_s3_bucket.this["artifacts"].arn}/*"]
  }
  statement {
    sid       = "List"
    actions   = ["s3:ListBucket"]
    resources = [aws_s3_bucket.this["curated"].arn, aws_s3_bucket.this["analytics"].arn, aws_s3_bucket.this["artifacts"].arn]
  }
  statement {
    sid       = "Catalog"
    actions   = ["glue:GetDatabase", "glue:GetTable", "glue:GetTables", "glue:CreateTable", "glue:UpdateTable", "glue:GetPartitions"]
    resources = concat([local.catalog_arn], local.db_arns, local.table_arns)
  }
  statement {
    sid       = "LakeFormationVending"
    actions   = ["lakeformation:GetDataAccess"]
    resources = ["*"]
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt", "kms:Encrypt", "kms:GenerateDataKey*"]
    resources = [aws_kms_key.data.arn]
  }
}

resource "aws_iam_role_policy" "emr" {
  name   = "emr-runtime"
  role   = aws_iam_role.emr.id
  policy = data.aws_iam_policy_document.emr.json
}

# ---------------- Redshift Serverless (Spectrum + COPY) ----------------
resource "aws_iam_role" "redshift" {
  name               = "${local.name}-redshift"
  assume_role_policy = data.aws_iam_policy_document.assume["redshift"].json
}

data "aws_iam_policy_document" "redshift" {
  statement {
    sid       = "SpectrumCatalog"
    actions   = ["glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables", "glue:GetPartition", "glue:GetPartitions"]
    resources = concat([local.catalog_arn], local.db_arns, local.table_arns)
  }
  statement {
    sid       = "LakeFormationVending"
    actions   = ["lakeformation:GetDataAccess"]
    resources = ["*"]
  }
  statement {
    sid       = "Kms"
    actions   = ["kms:Decrypt"]
    resources = [aws_kms_key.data.arn]
  }
}

resource "aws_iam_role_policy" "redshift" {
  name   = "spectrum"
  role   = aws_iam_role.redshift.id
  policy = data.aws_iam_policy_document.redshift.json
}

# ---------------- EventBridge Scheduler ----------------
resource "aws_iam_role" "scheduler" {
  name               = "${local.name}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.assume["scheduler"].json
}

resource "aws_iam_role_policy" "scheduler" {
  name = "start-pipeline"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "states:StartExecution", Resource = aws_sfn_state_machine.pipeline.arn }]
  })
}
