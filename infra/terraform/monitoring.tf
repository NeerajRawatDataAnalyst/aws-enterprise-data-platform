# ---------------------------------------------------------------------------------------
# Observability & audit: CloudWatch alarms -> SNS, EventBridge rules for Glue/DQ state
# changes, CloudTrail (management + S3 data events on the lake), dashboard.
# ---------------------------------------------------------------------------------------

resource "aws_cloudwatch_metric_alarm" "sfn_failed" {
  alarm_name          = "${local.name}-pipeline-failed"
  alarm_description   = "Lakehouse pipeline execution failed / timed out / aborted"
  namespace           = "AWS/States"
  metric_name         = "ExecutionsFailed"
  dimensions          = { StateMachineArn = aws_sfn_state_machine.pipeline.arn }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "sfn_timed_out" {
  alarm_name          = "${local.name}-pipeline-timed-out"
  namespace           = "AWS/States"
  metric_name         = "ExecutionsTimedOut"
  dimensions          = { StateMachineArn = aws_sfn_state_machine.pipeline.arn }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "lambda_errors" {
  alarm_name          = "${local.name}-ingest-validator-errors"
  namespace           = "AWS/Lambda"
  metric_name         = "Errors"
  dimensions          = { FunctionName = aws_lambda_function.ingest_validator.function_name }
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# Freshness SLO: no successful pipeline run in 26h (daily servicing tape + 2h grace)
resource "aws_cloudwatch_metric_alarm" "freshness" {
  alarm_name          = "${local.name}-analytics-stale"
  alarm_description   = "No successful lakehouse pipeline execution in the last 26 hours"
  namespace           = "AWS/States"
  metric_name         = "ExecutionsSucceeded"
  dimensions          = { StateMachineArn = aws_sfn_state_machine.pipeline.arn }
  statistic           = "Sum"
  period              = 3600
  evaluation_periods  = 26
  threshold           = 1
  comparison_operator = "LessThanThreshold"
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "glue_job_failures" {
  for_each            = { r2c = aws_glue_job.raw_to_curated.name, c2a = aws_glue_job.curated_to_analytics.name }
  alarm_name          = "${local.name}-${each.key}-failed-tasks"
  namespace           = "Glue"
  metric_name         = "glue.driver.aggregate.numFailedTasks"
  dimensions          = { JobName = each.value, JobRunId = "ALL", Type = "count" }
  statistic           = "Sum"
  period              = 900
  evaluation_periods  = 1
  threshold           = 0
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

resource "aws_cloudwatch_metric_alarm" "redshift_rpu" {
  alarm_name          = "${local.name}-redshift-compute-high"
  alarm_description   = "Sustained RPU above 75% of cap - review MVs / workload before raising max_capacity"
  namespace           = "AWS/Redshift-Serverless"
  metric_name         = "ComputeCapacity"
  dimensions          = { Workgroup = aws_redshiftserverless_workgroup.this.workgroup_name }
  statistic           = "Average"
  period              = 900
  evaluation_periods  = 4
  threshold           = var.redshift_max_rpu * 0.75
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# Glue Data Quality results -> SNS when a ruleset fails (EventBridge native event)
resource "aws_cloudwatch_event_rule" "dq_failed" {
  name = "${local.name}-dq-failed"
  event_pattern = jsonencode({
    source        = ["aws.glue-dataquality"]
    "detail-type" = ["Data Quality Evaluation Results Available"]
    detail        = { state = ["FAILED"] }
  })
}

resource "aws_cloudwatch_event_target" "dq_failed_sns" {
  rule = aws_cloudwatch_event_rule.dq_failed.name
  arn  = aws_sns_topic.alerts.arn
}

resource "aws_sns_topic_policy" "alerts" {
  arn = aws_sns_topic.alerts.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "EventBridgeAndCloudWatch"
        Effect    = "Allow"
        Principal = { Service = ["events.amazonaws.com", "cloudwatch.amazonaws.com"] }
        Action    = "sns:Publish"
        Resource  = aws_sns_topic.alerts.arn
        Condition = { StringEquals = { "aws:SourceAccount" = local.account_id } }
      }
    ]
  })
}

# ---------------- CloudTrail ----------------
resource "aws_cloudtrail" "lake" {
  name                          = "${local.name}-lake-audit"
  s3_bucket_name                = aws_s3_bucket.this["logs"].id
  s3_key_prefix                 = "cloudtrail"
  kms_key_id                    = aws_kms_key.logs.arn
  include_global_service_events = true
  is_multi_region_trail         = true
  enable_log_file_validation    = true

  # Data events: who read/wrote which object in the lake zones (PII access evidence)
  advanced_event_selector {
    name = "LakeZoneObjectAccess"
    field_selector {
      field  = "eventCategory"
      equals = ["Data"]
    }
    field_selector {
      field  = "resources.type"
      equals = ["AWS::S3::Object"]
    }
    field_selector {
      field = "resources.ARN"
      starts_with = [
        "${aws_s3_bucket.this["raw"].arn}/",
        "${aws_s3_bucket.this["curated"].arn}/",
      ]
    }
  }

  advanced_event_selector {
    name = "ManagementEvents"
    field_selector {
      field  = "eventCategory"
      equals = ["Management"]
    }
  }

  depends_on = [aws_s3_bucket_policy.this]
}

resource "aws_cloudwatch_dashboard" "pipeline" {
  dashboard_name = "${local.name}-lakehouse"
  dashboard_body = jsonencode({
    widgets = [
      {
        type = "metric", x = 0, y = 0, width = 12, height = 6
        properties = {
          title  = "Pipeline executions"
          region = local.region
          stat   = "Sum"
          period = 3600
          metrics = [
            ["AWS/States", "ExecutionsSucceeded", "StateMachineArn", aws_sfn_state_machine.pipeline.arn],
            [".", "ExecutionsFailed", ".", "."],
          ]
        }
      },
      {
        type = "metric", x = 12, y = 0, width = 12, height = 6
        properties = {
          title   = "Redshift Serverless RPU"
          region  = local.region
          stat    = "Average"
          period  = 300
          metrics = [["AWS/Redshift-Serverless", "ComputeCapacity", "Workgroup", aws_redshiftserverless_workgroup.this.workgroup_name]]
        }
      },
    ]
  })
}
