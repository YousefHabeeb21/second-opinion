# Values live in terraform.tfvars (committed, no secrets) and budget.secret.tfvars (gitignored: your email).

variable "region" {
  description = "AWS region (Ohio). Same as AWS_REGION in .env.dev."
  type        = string
}

variable "stream_name" {
  description = "Kinesis stream (CTA_EVENTS_STREAM)."
  type        = string
}

variable "live_table_name" {
  description = "DynamoDB table of each train's state (LIVE_TABLE_NAME)."
  type        = string
}

variable "status_table_name" {
  description = "DynamoDB table of heartbeats + checkpoint (STATUS_TABLE_NAME)."
  type        = string
}

variable "lake_bucket_prefix" {
  description = "Lake bucket name before the account id."
  type        = string
}

variable "serving_bucket_prefix" {
  description = "Serving bucket name before the account id."
  type        = string
}

variable "athena_results_bucket_prefix" {
  description = "Athena results bucket name before the account id."
  type        = string
}

variable "namespaces" {
  description = "Glue databases = the Iceberg namespaces (ICEBERG_NAMESPACE, REF_NAMESPACE, STAGING_NAMESPACE, MARTS_NAMESPACE, MODEL_NAMESPACE)."
  type        = list(string)
}

variable "athena_workgroup" {
  description = "Athena workgroup (ATHENA_WORKGROUP)."
  type        = string
}

variable "budget_limit_usd" {
  description = "Monthly budget in USD; you get an email at 80% (forecast) and 100% (actual)."
  type        = number
}

variable "budget_email" {
  description = "Who gets the budget emails. Set it in budget.secret.tfvars (gitignored)."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.budget_email))
    error_message = "budget_email must be an email address (put it in envs/hybrid/budget.secret.tfvars)."
  }
}
