# Hybrid settings (committed: no secrets, no account id). Names match .env.dev so both modes look alike.
region            = "us-east-2"
stream_name       = "cta-events"
live_table_name   = "live_trains"
status_table_name = "pipeline_status"

# The account id is appended (bucket names are global), e.g. so-lake-123456789012.
lake_bucket_prefix           = "so-lake"
serving_bucket_prefix        = "so-serving"
athena_results_bucket_prefix = "so-athena-results"

namespaces       = ["raw", "ref", "staging", "marts", "model"]
athena_workgroup = "second-opinion"

# ~$11/month is the Kinesis shard if left on all month; a few days of hybrid costs a few dollars.
budget_limit_usd = 20
