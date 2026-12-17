# Everything scripts/gen_env.py needs to write .env.hybrid (make env-hybrid). Names only: no secrets.
output "region" { value = var.region }
output "stream_name" { value = module.data.stream_name }
output "lake_bucket" { value = module.data.lake_bucket }
output "serving_bucket" { value = module.data.serving_bucket }
output "live_table_name" { value = module.data.live_table_name }
output "status_table_name" { value = module.data.status_table_name }
output "athena_workgroup" { value = module.data.athena_workgroup }
output "athena_results_s3" { value = module.data.athena_results_s3 }
# The dashboard's DATA_BASE_URL: the serving bucket's public address (only live/ and stats/ are readable).
output "serving_base_url" { value = "https://${module.data.serving_bucket}.s3.${var.region}.amazonaws.com" }
