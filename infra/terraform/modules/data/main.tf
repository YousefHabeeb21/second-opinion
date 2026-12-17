# Every data service Second Opinion uses (docs/design.md C6.7).
# The same module builds the Floci stand-ins in dev and the real resources in hybrid/prod:
# where the provider points is decided by AWS_ENDPOINT_URL, not by this code.

# ── Budget: on real AWS, the first thing that exists (docs/going-live.md) ──
# Paid resources list it in depends_on, so the alarm is created before anything can cost money.
resource "aws_budgets_budget" "monthly" {
  count        = var.enable_budget ? 1 : 0
  name         = var.budget_name
  budget_type  = "COST"
  limit_amount = tostring(var.budget_limit_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  lifecycle {
    precondition {
      condition     = var.budget_email != ""
      error_message = "enable_budget is true but budget_email is empty."
    }
  }
}

# ── Kinesis: the conveyor belt between ingest (Go) and the processor (Python) ──
resource "aws_kinesis_stream" "cta_events" {
  name             = var.stream_name
  shard_count      = var.stream_shard_count
  retention_period = var.stream_retention_hours

  stream_mode_details {
    stream_mode = "PROVISIONED"
  }

  depends_on = [aws_budgets_budget.monthly]
}

# ── S3: the lake (private) ──
resource "aws_s3_bucket" "lake" {
  bucket        = var.lake_bucket
  force_destroy = var.force_destroy_buckets
}

resource "aws_s3_bucket_public_access_block" "lake" {
  bucket                  = aws_s3_bucket.lake.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# ── S3: the serving bucket (public read on live/ and stats/ only) ──
resource "aws_s3_bucket" "serving" {
  bucket        = var.serving_bucket
  force_destroy = var.force_destroy_buckets
}

# A public bucket policy is allowed, but ACLs (the old per-object permission system) stay blocked.
resource "aws_s3_bucket_public_access_block" "serving" {
  bucket                  = aws_s3_bucket.serving.id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = false
  restrict_public_buckets = false
}

data "aws_iam_policy_document" "serving_public_read" {
  statement {
    sid       = "PublicReadLiveAndStatsOnly"
    effect    = "Allow"
    actions   = ["s3:GetObject"]
    resources = [for p in var.public_prefixes : "${aws_s3_bucket.serving.arn}/${p}*"]

    principals {
      type        = "*"
      identifiers = ["*"]
    }
  }
}

resource "aws_s3_bucket_policy" "serving_public_read" {
  bucket = aws_s3_bucket.serving.id
  policy = data.aws_iam_policy_document.serving_public_read.json

  # The policy is rejected while the public-access block is still on.
  depends_on = [aws_s3_bucket_public_access_block.serving]
}

# The browser fetches these files from another origin (the dashboard), so allow GETs.
resource "aws_s3_bucket_cors_configuration" "serving" {
  bucket = aws_s3_bucket.serving.id

  cors_rule {
    allowed_methods = ["GET", "HEAD"]
    allowed_origins = ["*"]
    allowed_headers = ["*"]
    max_age_seconds = 300
  }
}

# ── DynamoDB: each train's current state (expires 15 min after its last update) ──
resource "aws_dynamodb_table" "live_trains" {
  name         = var.live_table_name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "route"
  range_key    = "run_number"

  attribute {
    name = "route"
    type = "S"
  }

  attribute {
    name = "run_number"
    type = "S"
  }

  ttl {
    attribute_name = "expires_at"
    enabled        = true
  }
}

# ── DynamoDB: heartbeats + processor checkpoint, one row per component ──
resource "aws_dynamodb_table" "pipeline_status" {
  name         = var.status_table_name
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "component"

  attribute {
    name = "component"
    type = "S"
  }
}

# ── Glue + Athena (real AWS only; dev uses the Iceberg REST catalog + Trino) ──
# Dev bootstraps only raw/ref (our own writers) and lets dbt create model/marts. On AWS all four are
# created here so their S3 location is fixed and IAM can be scoped to them.
resource "aws_glue_catalog_database" "this" {
  for_each     = var.enable_athena ? toset(var.glue_databases) : toset([])
  name         = each.value
  location_uri = "s3://${aws_s3_bucket.lake.bucket}/warehouse/${each.value}.db"
}

resource "aws_s3_bucket" "athena_results" {
  count         = var.enable_athena ? 1 : 0
  bucket        = var.athena_results_bucket
  force_destroy = var.force_destroy_buckets

  lifecycle {
    precondition {
      condition     = var.athena_results_bucket != ""
      error_message = "enable_athena is true but athena_results_bucket is empty."
    }
  }
}

resource "aws_s3_bucket_public_access_block" "athena_results" {
  count                   = var.enable_athena ? 1 : 0
  bucket                  = aws_s3_bucket.athena_results[0].id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# Query results are throwaway: delete them after 7 days.
resource "aws_s3_bucket_lifecycle_configuration" "athena_results" {
  count  = var.enable_athena ? 1 : 0
  bucket = aws_s3_bucket.athena_results[0].id

  rule {
    id     = "expire-query-results"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
  }
}

resource "aws_athena_workgroup" "this" {
  count         = var.enable_athena ? 1 : 0
  name          = var.athena_workgroup
  force_destroy = true
  depends_on    = [aws_budgets_budget.monthly]

  configuration {
    enforce_workgroup_configuration = true
    bytes_scanned_cutoff_per_query  = var.athena_bytes_scanned_cutoff

    engine_version {
      selected_engine_version = "Athena engine version 3"
    }

    result_configuration {
      output_location = "s3://${aws_s3_bucket.athena_results[0].bucket}/"
    }
  }
}
