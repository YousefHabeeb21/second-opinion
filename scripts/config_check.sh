#!/usr/bin/env bash
# The connection half of `make config-check` (docs/design.md B3). Runs in the aws-cli container with the env file's
# settings, so every call goes wherever AWS_ENDPOINT_URL says: Floci in dev, real AWS in hybrid.
# Read-only: it only asks "does this exist / can I reach it", and checks the serving bucket's privacy rule.
set -uo pipefail
fail=0
ok()  { printf '  ✓ %s\n' "$1"; }
bad() { printf '  ✗ %s\n' "$1"; fail=1; }
try() { local name=$1; shift; if "$@" >/dev/null 2>&1; then ok "$name"; else bad "$name"; fi; }

echo "[config] connections (APP_ENV=${APP_ENV}, AWS at ${AWS_ENDPOINT_URL:-real AWS, profile ${AWS_PROFILE:-?}})"
if [ -z "${AWS_ENDPOINT_URL:-}" ]; then
  try "signed in to AWS" aws sts get-caller-identity
fi
try "Kinesis stream ${CTA_EVENTS_STREAM}" aws kinesis describe-stream-summary --stream-name "$CTA_EVENTS_STREAM"
try "S3 lake bucket ${LAKE_BUCKET}" aws s3api head-bucket --bucket "$LAKE_BUCKET"
try "S3 serving bucket ${SERVING_BUCKET}" aws s3api head-bucket --bucket "$SERVING_BUCKET"
try "DynamoDB ${LIVE_TABLE_NAME}" aws dynamodb describe-table --table-name "$LIVE_TABLE_NAME"
try "DynamoDB ${STATUS_TABLE_NAME}" aws dynamodb describe-table --table-name "$STATUS_TABLE_NAME"

# The two allowed switches (docs/design.md C2): which catalog and which SQL engine to check.
case "$CATALOG_TYPE" in
  rest) try "Iceberg REST catalog ${CATALOG_URI}" curl -sf "${CATALOG_URI}/v1/config" ;;
  glue) for ns in "$ICEBERG_NAMESPACE" "$REF_NAMESPACE" "$STAGING_NAMESPACE" "$MARTS_NAMESPACE" "$MODEL_NAMESPACE"; do
          try "Glue database ${ns}" aws glue get-database --name "$ns"
        done ;;
esac
case "$QUERY_ENGINE" in
  trino)  try "Trino ${TRINO_HOST}:${TRINO_PORT}" curl -sf "http://${TRINO_HOST}:${TRINO_PORT}/v1/info" ;;
  athena) try "Athena workgroup ${ATHENA_WORKGROUP}" aws athena get-work-group --work-group "$ATHENA_WORKGROUP" ;;
esac

# Privacy rule (docs/design.md C6.7): anyone may read live/ and stats/, nobody may read anything else.
# Checked on the bucket policy itself: an anonymous request for a file that doesn't exist yet also gets 403
# (S3 and Floci both), so a probe alone can't tell "private" from "not written yet".
# The policy is saved for `gen_env.py policy` (the next step of make config-check), which judges it.
mkdir -p /work/data
aws s3api get-bucket-policy --bucket "$SERVING_BUCKET" --query Policy --output text > /work/data/serving-policy.json 2>/dev/null \
  || echo '{}' > /work/data/serving-policy.json
# Best effort, by HTTP like a browser: 200 once the processor has written it; 403 = not written yet (or not public).
live=$(curl -s -o /dev/null -w '%{http_code}' "${DATA_BASE_URL}/live/health.json")
[ "$live" = 200 ] && ok "browser can fetch live/health.json" || echo "  · live/health.json answered ${live} (normal before the processor's first write)"

exit "$fail"
