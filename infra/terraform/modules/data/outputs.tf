# These outputs become the hybrid env file in P7 (scripts/gen_env.py).
output "stream_name" { value = aws_kinesis_stream.cta_events.name }
output "stream_arn" { value = aws_kinesis_stream.cta_events.arn }
output "lake_bucket" { value = aws_s3_bucket.lake.bucket }
output "serving_bucket" { value = aws_s3_bucket.serving.bucket }
output "live_table_name" { value = aws_dynamodb_table.live_trains.name }
output "status_table_name" { value = aws_dynamodb_table.pipeline_status.name }
output "athena_workgroup" { value = var.enable_athena ? aws_athena_workgroup.this[0].name : null }
output "athena_results_s3" { value = var.enable_athena ? "s3://${aws_s3_bucket.athena_results[0].bucket}/" : null }
