#!/usr/bin/env bash
# Waits until the processor has committed rows to all three raw tables (used by CI).
# Usage: scripts/wait_for_lake.sh [timeout_seconds]   (ENV=dev by default, like the Makefile)
set -u
timeout="${1:-180}"
env_name="${ENV:-dev}"
env_file=".env.${env_name}"
ns=$(sed -n 's/^ICEBERG_NAMESPACE=\([^ #]*\).*/\1/p' "$env_file")
[ -n "$ns" ] || { echo "ICEBERG_NAMESPACE missing in $env_file"; exit 1; }
deadline=$(( $(date +%s) + timeout ))
q="SELECT (SELECT count(*) FROM iceberg.${ns}.train_positions) > 0
      AND (SELECT count(*) FROM iceberg.${ns}.cta_predictions) > 0
      AND (SELECT count(*) FROM iceberg.${ns}.station_passages) > 0"
while [ "$(date +%s)" -lt "$deadline" ]; do
  ok=$(docker compose --env-file "$env_file" exec -T trino trino --output-format TSV --execute "$q" 2>/dev/null | tail -1)
  if [ "$ok" = "true" ]; then
    make --no-print-directory lake-stats ENV="$env_name"
    exit 0
  fi
  sleep 10
done
echo "lake still empty after ${timeout}s; processor logs:"
docker compose --env-file "$env_file" logs --tail 40 processor
exit 1
