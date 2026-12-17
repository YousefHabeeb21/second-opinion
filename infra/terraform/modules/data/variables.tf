variable "stream_name" {
  description = "Kinesis stream that carries every CTA event (CTA_EVENTS_STREAM)."
  type        = string
}

variable "stream_shard_count" {
  description = "Kinesis shards. One shard takes 1 MB/s or 1,000 records/s of writes, far above our load. Each shard costs about $0.015/hour (~$11/month) on AWS while it exists."
  type        = number
  default     = 1
}

variable "stream_retention_hours" {
  description = "How long Kinesis keeps events, so the processor can crash and catch up."
  type        = number
  default     = 24
}

variable "lake_bucket" {
  description = "Private bucket for the Iceberg data lake (LAKE_BUCKET)."
  type        = string
}

variable "serving_bucket" {
  description = "Bucket the dashboard reads JSON from (SERVING_BUCKET). Only public_prefixes are public."
  type        = string
}

variable "public_prefixes" {
  description = "Serving-bucket prefixes anyone may read. Everything else stays private (docs/design.md C6.7)."
  type        = list(string)
  default     = ["live/", "stats/"]
}

variable "live_table_name" {
  description = "DynamoDB table holding each train's current state (LIVE_TABLE_NAME)."
  type        = string
}

variable "status_table_name" {
  description = "DynamoDB table holding heartbeats and the processor checkpoint (STATUS_TABLE_NAME)."
  type        = string
}

variable "force_destroy_buckets" {
  description = "Let terraform destroy delete buckets that still hold files. True for dev/hybrid so `make aws-destroy` cleans up."
  type        = bool
  default     = true
}

# ── Real-AWS-only pieces. In dev, the Iceberg REST catalog + Trino stand in for Glue + Athena. ──

variable "enable_athena" {
  description = "Create Glue databases, the Athena workgroup and its results bucket."
  type        = bool
  default     = false
}

variable "glue_databases" {
  description = "Glue databases (= Iceberg namespaces) to create when enable_athena is true."
  type        = list(string)
  default     = ["raw", "ref", "model", "marts"]
}

variable "athena_workgroup" {
  description = "Athena workgroup name (ATHENA_WORKGROUP)."
  type        = string
  default     = "second-opinion"
}

variable "athena_results_bucket" {
  description = "Bucket for Athena query results."
  type        = string
  default     = ""
}

variable "athena_bytes_scanned_cutoff" {
  description = "Athena cancels any single query that would scan more than this (cost guard). Default 1 GB."
  type        = number
  default     = 1073741824
}

variable "enable_budget" {
  description = "Create an AWS Budgets cost alarm."
  type        = bool
  default     = false
}

variable "budget_name" {
  description = "Name of the AWS Budgets alarm."
  type        = string
  default     = "second-opinion-monthly"
}

variable "budget_limit_usd" {
  description = "Monthly budget in USD. The Kinesis shard alone is ~$11/month if left running all month."
  type        = number
  default     = 20
}

variable "budget_email" {
  description = "Who gets the budget alert email. Put it in envs/<env>/budget.secret.tfvars (gitignored) or TF_VAR_budget_email."
  type        = string
  default     = ""
}
