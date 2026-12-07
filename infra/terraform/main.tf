locals {
  name       = "${var.project}-${var.environment}"
  account_id = data.aws_caller_identity.current.account_id
  partition  = data.aws_partition.current.partition
  region     = data.aws_region.current.name

  tags = {
    Project     = var.project
    Environment = var.environment
    Owner       = var.owner_tag
    ManagedBy   = "terraform"
    DataClass   = "synthetic"
  }

  # Lakehouse zones. Each zone is its own bucket so KMS grants, lifecycle rules, Lake Formation
  # registration and blast radius are scoped per zone.
  zones = ["raw", "curated", "analytics"]

  buckets = {
    raw       = "${local.name}-raw-${local.account_id}"
    curated   = "${local.name}-curated-${local.account_id}"
    analytics = "${local.name}-analytics-${local.account_id}"
    artifacts = "${local.name}-artifacts-${local.account_id}"
    athena    = "${local.name}-athena-results-${local.account_id}"
    logs      = "${local.name}-logs-${local.account_id}"
  }

  glue_databases = {
    raw       = "${var.project}_${var.environment}_raw"
    curated   = "${var.project}_${var.environment}_curated"
    analytics = "${var.project}_${var.environment}_analytics"
  }

  # Entities landed through the ingest validator (must match lambda/ingest_validator/contracts.py)
  ingest_sources = ["loan_payments", "loans", "borrowers", "recoveries"]
}
