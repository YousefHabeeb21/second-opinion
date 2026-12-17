# Hybrid (docs/design.md B3, docs/going-live.md): the same data module as envs/local, built in a REAL AWS account. The programs still run
# in Docker on your laptop and reach these services over the internet with your SSO login.
#
# Never applied automatically. Run it only through `make aws-data-plan` and `make aws-data-apply`, which ask you
# to type the account id first (docs/design.md C6.7). `make aws-destroy` removes everything again.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  # State stays on your laptop (terraform.tfstate, gitignored). For one person and a short hybrid run that's
  # enough; a team would keep it in S3 with locking. Losing it means `terraform import` or deleting by hand,
  # so keep the file until `make aws-destroy` has run.
}

provider "aws" {
  region = var.region
  # Credentials come from AWS_PROFILE (aws sso login), never from this file.

  # Every resource gets these tags, so the console and the bill show what belongs to this project.
  default_tags {
    tags = {
      project    = "second-opinion"
      env        = "hybrid"
      managed_by = "terraform"
    }
  }
}

# Which account we're in: bucket names must be unique across all of AWS, so the account id is added to them.
data "aws_caller_identity" "current" {}

locals {
  suffix = data.aws_caller_identity.current.account_id
}

module "data" {
  source = "../../modules/data"

  stream_name       = var.stream_name
  lake_bucket       = "${var.lake_bucket_prefix}-${local.suffix}"
  serving_bucket    = "${var.serving_bucket_prefix}-${local.suffix}"
  live_table_name   = var.live_table_name
  status_table_name = var.status_table_name

  # Real AWS: Glue (the table catalog) + Athena (SQL) stand in for the Iceberg REST catalog + Trino.
  enable_athena         = true
  glue_databases        = var.namespaces
  athena_workgroup      = var.athena_workgroup
  athena_results_bucket = "${var.athena_results_bucket_prefix}-${local.suffix}"

  # The cost alarm is created before the two resources that cost money by the hour (Kinesis, Athena workgroup:
  # modules/data depends_on). S3 and DynamoDB here are pay-per-use and cost cents.
  enable_budget    = true
  budget_limit_usd = var.budget_limit_usd
  budget_email     = var.budget_email

  force_destroy_buckets = true # `make aws-destroy` must leave nothing behind
}
