# Names come from .env.dev (passed in as TF_VAR_* by docker-compose), so they're defined in one place.
variable "region" { type = string }
variable "stream_name" { type = string }
variable "lake_bucket" { type = string }
variable "serving_bucket" { type = string }
variable "live_table_name" { type = string }
variable "status_table_name" { type = string }
