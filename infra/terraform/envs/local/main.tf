# Dev: builds the data services inside Floci (fake AWS on your laptop).
# Run it with `make tf-local` (or as part of `make up ENV=dev`); Terraform runs in a container.
#
# There is no Floci address in this file. The AWS provider reads AWS_ENDPOINT_URL from .env.dev,
# exactly like the Go and Python SDKs do. Unset it and the same code talks to real AWS.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
}

provider "aws" {
  region = var.region

  # Floci accepts the dummy test/test credentials; these skip checks that only real AWS can answer.
  s3_use_path_style           = true
  skip_credentials_validation = true
  skip_metadata_api_check     = true
  skip_requesting_account_id  = true
}

module "data" {
  source = "../../modules/data"

  stream_name       = var.stream_name
  lake_bucket       = var.lake_bucket
  serving_bucket    = var.serving_bucket
  live_table_name   = var.live_table_name
  status_table_name = var.status_table_name

  enable_athena = false # Trino + Iceberg REST stand in locally
  enable_budget = false # nothing to pay for
}

output "data" { value = module.data }
