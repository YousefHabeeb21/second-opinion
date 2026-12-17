#!/usr/bin/env bash
# Waits until the processor has read everything in the stream and committed it (used by CI's e2e):
# its /healthz says lag 0 and records_in has stopped growing across two Iceberg commit periods.
# Usage: scripts/wait_caught_up.sh [timeout_seconds]   (ENV=dev by default, like the Makefile)
set -u
timeout="${1:-300}"
env_file=".env.${ENV:-dev}"
commit=$(sed -n 's/^ICEBERG_COMMIT_SECONDS=\([0-9]*\).*/\1/p' "$env_file")
deadline=$(( $(date +%s) + timeout ))
last=-1
while [ "$(date +%s)" -lt "$deadline" ]; do
  h=$(curl -sf localhost:8082/healthz || echo '{}')
  n=$(echo "$h" | python3 -c 'import json,sys; d=json.load(sys.stdin); print(d.get("records_in",-1) if d.get("lag_ms",1)==0 else -1)')
  if [ "$n" -ge 0 ] && [ "$n" = "$last" ]; then
    echo "processor caught up: ${n} records in"; exit 0
  fi
  last=$n
  sleep $(( ${commit:-60} + 5 ))
done
echo "processor still busy after ${timeout}s"; curl -s localhost:8082/healthz; exit 1
