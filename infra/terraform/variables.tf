variable "project" {
  description = "Short project prefix used in resource names."
  type        = string
  default     = "lendlake"
}

variable "environment" {
  description = "Deployment environment (dev | test | prod)."
  type        = string
  validation {
    condition     = contains(["dev", "test", "prod"], var.environment)
    error_message = "environment must be dev, test or prod."
  }
}

variable "region" {
  description = "AWS region."
  type        = string
  default     = "us-east-1"
}

variable "owner_tag" {
  description = "Value of the Owner cost-allocation tag."
  type        = string
  default     = "data-platform"
}

variable "alert_email" {
  description = "Optional e-mail endpoint subscribed to the pipeline alert topic (empty = none)."
  type        = string
  default     = ""
}

variable "lake_admin_arns" {
  description = "IAM principals that administer Lake Formation (e.g. the CI deploy role)."
  type        = list(string)
}

variable "analyst_role_arns" {
  description = "IAM roles of BI analysts (Athena / Power BI / Tableau service identities): internal-only data."
  type        = list(string)
  default     = []
}

variable "risk_analyst_role_arns" {
  description = "IAM roles of credit-risk analysts: internal + confidential data (never restricted)."
  type        = list(string)
  default     = []
}

variable "glue_version" {
  type    = string
  default = "5.0"
}

variable "glue_worker_type" {
  type    = string
  default = "G.1X"
}

variable "glue_max_workers" {
  description = "Upper bound for Glue auto scaling (number_of_workers acts as the max with auto scaling on)."
  type        = number
  default     = 10
}

variable "analytics_rebuild_months" {
  description = "Months recomputed by the incremental curated->analytics job (1 extra look-back month is read)."
  type        = number
  default     = 3
}

variable "emr_release_label" {
  type    = string
  default = "emr-7.5.0"
}

variable "redshift_base_rpu" {
  description = "Redshift Serverless base capacity (RPU). 8 is the minimum."
  type        = number
  default     = 8
}

variable "redshift_max_rpu" {
  description = "Upper cap on RPUs (cost guardrail)."
  type        = number
  default     = 64
}

variable "redshift_usage_limit_rpu_hours" {
  description = "Monthly RPU-hour usage limit; breaching it deactivates user queries (cost guardrail)."
  type        = number
  default     = 500
}

variable "vpc_id" {
  description = "VPC hosting the Redshift workgroup and interface endpoints."
  type        = string
}

variable "private_subnet_ids" {
  description = "Private subnets (>= 3 AZs for Redshift Serverless)."
  type        = list(string)
}

variable "raw_noncurrent_days" {
  description = "Days to keep noncurrent object versions in the raw zone."
  type        = number
  default     = 90
}

variable "raw_glacier_days" {
  description = "Days before raw landing objects transition to Glacier Instant Retrieval."
  type        = number
  default     = 90
}

variable "log_retention_days" {
  type    = number
  default = 90
}

variable "tag_pii_columns" {
  description = "Set true after the first raw_to_curated run created curated.borrowers, to apply column-level LF-tags."
  type        = bool
  default     = false
}
