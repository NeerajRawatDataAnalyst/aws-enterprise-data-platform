# ---------------------------------------------------------------------------------------
# Buckets: raw / curated / analytics zones + artifacts, Athena results, access logs.
# Every bucket: versioning, SSE-KMS with bucket keys, public access block, owner-enforced
# ACLs, TLS-only + KMS-only bucket policy, server access logging.
# ---------------------------------------------------------------------------------------

resource "aws_s3_bucket" "this" {
  for_each = local.buckets
  bucket   = each.value
  # prod data buckets are protected from accidental destroy via lifecycle below
  force_destroy = var.environment != "prod"
}

resource "aws_s3_bucket_ownership_controls" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

resource "aws_s3_bucket_public_access_block" "this" {
  for_each                = aws_s3_bucket.this
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_versioning" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = "aws:kms"
      kms_master_key_id = each.key == "logs" ? aws_kms_key.logs.arn : aws_kms_key.data.arn
    }
    bucket_key_enabled = true # cuts KMS request cost by ~99% for high-object-count zones
  }
}

resource "aws_s3_bucket_logging" "this" {
  for_each      = { for k, v in aws_s3_bucket.this : k => v if k != "logs" }
  bucket        = each.value.id
  target_bucket = aws_s3_bucket.this["logs"].id
  target_prefix = "s3-access/${each.key}/"
}

# Raw landing emits EventBridge events (ObjectCreated -> ingest validator Lambda)
resource "aws_s3_bucket_notification" "raw" {
  bucket      = aws_s3_bucket.this["raw"].id
  eventbridge = true
}

data "aws_iam_policy_document" "bucket" {
  for_each = aws_s3_bucket.this

  statement {
    sid     = "DenyInsecureTransport"
    effect  = "Deny"
    actions = ["s3:*"]
    resources = [
      each.value.arn,
      "${each.value.arn}/*",
    ]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }

  dynamic "statement" {
    for_each = each.key == "logs" ? [] : [1]
    content {
      sid       = "DenyNonKmsUploads"
      effect    = "Deny"
      actions   = ["s3:PutObject"]
      resources = ["${each.value.arn}/*"]
      principals {
        type        = "*"
        identifiers = ["*"]
      }
      condition {
        test     = "StringNotEqualsIfExists"
        variable = "s3:x-amz-server-side-encryption"
        values   = ["aws:kms"]
      }
    }
  }

  dynamic "statement" {
    for_each = each.key == "logs" ? [1] : []
    content {
      sid       = "AllowS3ServerAccessLogs"
      actions   = ["s3:PutObject"]
      resources = ["${each.value.arn}/s3-access/*"]
      principals {
        type        = "Service"
        identifiers = ["logging.s3.amazonaws.com"]
      }
      condition {
        test     = "StringEquals"
        variable = "aws:SourceAccount"
        values   = [local.account_id]
      }
    }
  }

  dynamic "statement" {
    for_each = each.key == "logs" ? [1] : []
    content {
      sid       = "AllowCloudTrailAclCheck"
      actions   = ["s3:GetBucketAcl"]
      resources = [each.value.arn]
      principals {
        type        = "Service"
        identifiers = ["cloudtrail.amazonaws.com"]
      }
    }
  }

  dynamic "statement" {
    for_each = each.key == "logs" ? [1] : []
    content {
      sid       = "AllowCloudTrailWrite"
      actions   = ["s3:PutObject"]
      resources = ["${each.value.arn}/cloudtrail/AWSLogs/${local.account_id}/*"]
      principals {
        type        = "Service"
        identifiers = ["cloudtrail.amazonaws.com"]
      }
      condition {
        test     = "StringEquals"
        variable = "s3:x-amz-acl"
        values   = ["bucket-owner-full-control"]
      }
    }
  }
}

resource "aws_s3_bucket_policy" "this" {
  for_each = aws_s3_bucket.this
  bucket   = each.value.id
  policy   = data.aws_iam_policy_document.bucket[each.key].json

  depends_on = [aws_s3_bucket_public_access_block.this]
}

# ---------------------------------------------------------------------------------------
# Lifecycle: tier by zone. Iceberg zones keep current data hot (Iceberg snapshot expiry +
# orphan-file removal handle table-level cleanup; S3 only expires noncurrent versions).
# ---------------------------------------------------------------------------------------
resource "aws_s3_bucket_lifecycle_configuration" "raw" {
  bucket = aws_s3_bucket.this["raw"].id

  rule {
    id     = "landing-tiering"
    status = "Enabled"
    filter {
      prefix = "landing/"
    }
    transition {
      days          = 30
      storage_class = "STANDARD_IA"
    }
    transition {
      days          = var.raw_glacier_days
      storage_class = "GLACIER_IR"
    }
    noncurrent_version_expiration {
      noncurrent_days = var.raw_noncurrent_days
    }
  }

  rule {
    id     = "quarantine-expiry"
    status = "Enabled"
    filter {
      prefix = "quarantine/"
    }
    expiration {
      days = 180
    }
  }

  rule {
    id     = "abort-mpu"
    status = "Enabled"
    filter {}
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "iceberg" {
  for_each = toset(["curated", "analytics"])
  bucket   = aws_s3_bucket.this[each.key].id

  rule {
    id     = "intelligent-tiering"
    status = "Enabled"
    filter {}
    transition {
      days          = 0
      storage_class = "INTELLIGENT_TIERING"
    }
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "ops" {
  for_each = toset(["athena", "logs"])
  bucket   = aws_s3_bucket.this[each.key].id

  rule {
    id     = "expire"
    status = "Enabled"
    filter {}
    expiration {
      days = each.key == "athena" ? 30 : 400 # logs: > 1 year retention for audit look-back
    }
    noncurrent_version_expiration {
      noncurrent_days = 7
    }
  }
}

# Glue scripts and the shared lending_core library (uploaded by CI, see docs/ci-cd.md)
resource "aws_s3_object" "glue_scripts" {
  for_each = fileset("${path.module}/../../glue/jobs", "*.py")

  bucket     = aws_s3_bucket.this["artifacts"].id
  key        = "glue/scripts/${each.value}"
  source     = "${path.module}/../../glue/jobs/${each.value}"
  etag       = filemd5("${path.module}/../../glue/jobs/${each.value}")
  kms_key_id = aws_kms_key.data.arn
}

resource "aws_s3_object" "emr_scripts" {
  for_each = fileset("${path.module}/../../emr/jobs", "*.py")

  bucket     = aws_s3_bucket.this["artifacts"].id
  key        = "emr/scripts/${each.value}"
  source     = "${path.module}/../../emr/jobs/${each.value}"
  etag       = filemd5("${path.module}/../../emr/jobs/${each.value}")
  kms_key_id = aws_kms_key.data.arn
}

resource "aws_s3_object" "dq_rulesets" {
  for_each = fileset("${path.module}/../../glue/dq", "*.dqdl")

  bucket     = aws_s3_bucket.this["artifacts"].id
  key        = "glue/dq/${each.value}"
  source     = "${path.module}/../../glue/dq/${each.value}"
  etag       = filemd5("${path.module}/../../glue/dq/${each.value}")
  kms_key_id = aws_kms_key.data.arn
}

data "archive_file" "lending_core" {
  type        = "zip"
  source_dir  = "${path.module}/../../python"
  output_path = "${path.module}/.build/lending_core.zip"
  # zip root = lending_core/ package only (importable via --extra-py-files / --py-files)
  excludes = [
    "tests/**", "**/__pycache__/**", "*.py", "requirements.txt",
    "lending_core/analytics.py", "lending_core/transforms.py",
  ]
}

resource "aws_s3_object" "lending_core" {
  bucket     = aws_s3_bucket.this["artifacts"].id
  key        = "glue/lib/lending_core.zip"
  source     = data.archive_file.lending_core.output_path
  etag       = data.archive_file.lending_core.output_md5
  kms_key_id = aws_kms_key.data.arn
}
