output "bucket_names" {
  description = "Lake zone and support buckets."
  value       = { for k, b in aws_s3_bucket.this : k => b.id }
}

output "glue_databases" {
  value = { for k, d in aws_glue_catalog_database.zone : k => d.name }
}

output "glue_jobs" {
  value = {
    raw_to_curated       = aws_glue_job.raw_to_curated.name
    curated_to_analytics = aws_glue_job.curated_to_analytics.name
  }
}

output "state_machine_arn" {
  value = aws_sfn_state_machine.pipeline.arn
}

output "ingest_validator_function" {
  value = aws_lambda_function.ingest_validator.function_name
}

output "emr_serverless_application_id" {
  value = aws_emrserverless_application.spark.id
}

output "redshift_workgroup_endpoint" {
  description = "Host for Power BI (Amazon Redshift connector) / Tableau."
  value       = aws_redshiftserverless_workgroup.this.endpoint
}

output "redshift_spectrum_role_arn" {
  value = aws_iam_role.redshift.arn
}

output "athena_workgroup" {
  value = aws_athena_workgroup.analysts.name
}

output "kms_key_arns" {
  value = { data = aws_kms_key.data.arn, logs = aws_kms_key.logs.arn }
}

output "alert_topic_arn" {
  value = aws_sns_topic.alerts.arn
}
