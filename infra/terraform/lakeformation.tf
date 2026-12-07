# ---------------------------------------------------------------------------------------
# Lake Formation: tag-based access control (LF-TBAC).
#   LF-tags : zone (raw|curated|analytics), domain (lending), sensitivity
#             (public|internal|confidential|restricted)
#   Grants  : analysts       -> analytics zone, sensitivity in (public, internal)
#             risk analysts  -> curated + analytics, sensitivity up to confidential
#             nobody         -> restricted columns (national_id_token) except the pipeline roles
# ---------------------------------------------------------------------------------------

resource "aws_lakeformation_data_lake_settings" "this" {
  admins = var.lake_admin_arns

  # Remove the legacy IAMAllowedPrincipals defaults: LF grants are the only access path.
  create_database_default_permissions {}
  create_table_default_permissions {}
}

resource "aws_lakeformation_resource" "zone" {
  for_each                = toset(local.zones)
  arn                     = aws_s3_bucket.this[each.key].arn
  use_service_linked_role = true
}

resource "aws_lakeformation_lf_tag" "zone" {
  key    = "zone"
  values = local.zones
}

resource "aws_lakeformation_lf_tag" "domain" {
  key    = "domain"
  values = ["lending"]
}

resource "aws_lakeformation_lf_tag" "sensitivity" {
  key    = "sensitivity"
  values = ["public", "internal", "confidential", "restricted"]
}

# Database-level tags (inherited by every table/column unless overridden)
resource "aws_lakeformation_resource_lf_tags" "db" {
  for_each = aws_glue_catalog_database.zone

  database {
    name = each.value.name
  }

  lf_tag {
    key   = aws_lakeformation_lf_tag.zone.key
    value = each.key
  }
  lf_tag {
    key   = aws_lakeformation_lf_tag.domain.key
    value = "lending"
  }
  lf_tag {
    key   = aws_lakeformation_lf_tag.sensitivity.key
    value = each.key == "raw" ? "restricted" : "internal" # raw holds untokenized PII
  }
}

# Column-level overrides on curated.borrowers (see lending_core.rules.LF_TAG_SENSITIVITY).
# Table is created by the first raw_to_curated run, hence the feature flag.
locals {
  borrower_column_tags = var.tag_pii_columns ? {
    confidential = ["email_token", "phone_token", "annual_income"]
    restricted   = ["national_id_token"]
  } : {}
}

resource "aws_lakeformation_resource_lf_tags" "borrower_columns" {
  for_each = local.borrower_column_tags

  table_with_columns {
    database_name = aws_glue_catalog_database.zone["curated"].name
    name          = "borrowers"
    column_names  = each.value
  }

  lf_tag {
    key   = aws_lakeformation_lf_tag.sensitivity.key
    value = each.key
  }
}

# ---------------- Pipeline roles ----------------
resource "aws_lakeformation_permissions" "pipeline_location" {
  for_each = {
    glue_curated   = { principal = aws_iam_role.glue.arn, zone = "curated" }
    glue_analytics = { principal = aws_iam_role.glue.arn, zone = "analytics" }
    emr_analytics  = { principal = aws_iam_role.emr.arn, zone = "analytics" }
  }
  principal   = each.value.principal
  permissions = ["DATA_LOCATION_ACCESS"]

  data_location {
    arn = aws_lakeformation_resource.zone[each.value.zone].arn
  }
}

resource "aws_lakeformation_permissions" "pipeline_tables" {
  for_each    = { glue = aws_iam_role.glue.arn, emr = aws_iam_role.emr.arn }
  principal   = each.value
  permissions = ["SELECT", "INSERT", "DELETE", "DESCRIBE", "ALTER"]

  lf_tag_policy {
    resource_type = "TABLE"
    expression {
      key    = "domain"
      values = ["lending"]
    }
    expression {
      key    = "zone"
      values = ["curated", "analytics"]
    }
  }
}

resource "aws_lakeformation_permissions" "pipeline_databases" {
  for_each    = { glue = aws_iam_role.glue.arn, emr = aws_iam_role.emr.arn }
  principal   = each.value
  permissions = ["CREATE_TABLE", "DESCRIBE"]

  lf_tag_policy {
    resource_type = "DATABASE"
    expression {
      key    = "zone"
      values = ["curated", "analytics"]
    }
  }
}

# ---------------- Consumers ----------------
resource "aws_lakeformation_permissions" "analysts" {
  for_each    = toset(var.analyst_role_arns)
  principal   = each.value
  permissions = ["SELECT", "DESCRIBE"]

  lf_tag_policy {
    resource_type = "TABLE"
    expression {
      key    = "zone"
      values = ["analytics"]
    }
    expression {
      key    = "sensitivity"
      values = ["public", "internal"]
    }
  }
}

resource "aws_lakeformation_permissions" "risk_analysts" {
  for_each    = toset(var.risk_analyst_role_arns)
  principal   = each.value
  permissions = ["SELECT", "DESCRIBE"]

  lf_tag_policy {
    resource_type = "TABLE"
    expression {
      key    = "zone"
      values = ["curated", "analytics"]
    }
    expression {
      key    = "sensitivity"
      values = ["public", "internal", "confidential"]
    }
  }
}

# Redshift Spectrum reads analytics Iceberg tables through LF as well
resource "aws_lakeformation_permissions" "redshift_spectrum" {
  principal   = aws_iam_role.redshift.arn
  permissions = ["SELECT", "DESCRIBE"]

  lf_tag_policy {
    resource_type = "TABLE"
    expression {
      key    = "zone"
      values = ["analytics"]
    }
    expression {
      key    = "sensitivity"
      values = ["public", "internal"]
    }
  }
}
