# ---------------------------------------------------------------------------------------
# Redshift Serverless (serving layer for Power BI / Tableau) + Athena workgroup (ad hoc).
# ---------------------------------------------------------------------------------------

resource "aws_redshiftserverless_namespace" "this" {
  namespace_name                   = "${local.name}-ns"
  db_name                          = "lending"
  admin_username                   = "lakeadmin"
  manage_admin_password            = true # generated + rotated in Secrets Manager; never in state
  admin_password_secret_kms_key_id = aws_kms_key.data.arn
  kms_key_id                       = aws_kms_key.data.arn
  iam_roles                        = [aws_iam_role.redshift.arn]
  default_iam_role_arn             = aws_iam_role.redshift.arn
  log_exports                      = ["userlog", "connectionlog", "useractivitylog"]
}

resource "aws_security_group" "redshift" {
  name        = "${local.name}-redshift"
  description = "Redshift Serverless: BI gateways / VPN only"
  vpc_id      = var.vpc_id

  ingress {
    description = "Redshift from corporate network / BI gateway subnets"
    from_port   = 5439
    to_port     = 5439
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/8"]
  }

  egress {
    description = "HTTPS to VPC endpoints"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["10.0.0.0/8"]
  }
}

resource "aws_redshiftserverless_workgroup" "this" {
  workgroup_name       = "${local.name}-wg"
  namespace_name       = aws_redshiftserverless_namespace.this.namespace_name
  base_capacity        = var.redshift_base_rpu
  max_capacity         = var.redshift_max_rpu
  publicly_accessible  = false
  enhanced_vpc_routing = true # COPY/UNLOAD/Spectrum traffic stays on VPC endpoints
  subnet_ids           = var.private_subnet_ids
  security_group_ids   = [aws_security_group.redshift.id]

  config_parameter {
    parameter_key   = "require_ssl"
    parameter_value = "true"
  }
  config_parameter {
    parameter_key   = "enable_user_activity_logging"
    parameter_value = "true"
  }
  config_parameter {
    parameter_key   = "auto_mv"
    parameter_value = "true"
  }
  config_parameter {
    parameter_key   = "max_query_execution_time"
    parameter_value = "1800"
  }
}

resource "aws_redshiftserverless_usage_limit" "rpu" {
  resource_arn  = aws_redshiftserverless_workgroup.this.arn
  usage_type    = "serverless-compute"
  amount        = var.redshift_usage_limit_rpu_hours
  period        = "monthly"
  breach_action = var.environment == "prod" ? "emit-metric" : "deactivate"
}

resource "aws_athena_workgroup" "analysts" {
  name          = "${local.name}-analysts"
  force_destroy = var.environment != "prod"

  configuration {
    enforce_workgroup_configuration    = true
    publish_cloudwatch_metrics_enabled = true
    bytes_scanned_cutoff_per_query     = 10 * 1024 * 1024 * 1024 # 10 GB guardrail
    engine_version {
      selected_engine_version = "Athena engine version 3"
    }
    result_configuration {
      output_location = "s3://${local.buckets.athena}/results/"
      encryption_configuration {
        encryption_option = "SSE_KMS"
        kms_key_arn       = aws_kms_key.data.arn
      }
    }
  }
}
