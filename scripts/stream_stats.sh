#!/usr/bin/env bash
# Counts what is in the Kinesis stream, by event type, and shows one sample record.
# Runs inside the aws-cli container (make stream-stats), so it uses the same AWS settings as the services.
# The stream keeps 24 h of events, so this counts everything from the last 24 h.
set -eu  # no pipefail: grep finding nothing (an empty page) is normal here
stream="${CTA_EVENTS_STREAM:?}"

total=0
positions=0
predictions=0
sample=""

for shard in $(aws kinesis list-shards --stream-name "$stream" --query 'Shards[].ShardId' --output text); do
  it=$(aws kinesis get-shard-iterator --stream-name "$stream" --shard-id "$shard" \
    --shard-iterator-type TRIM_HORIZON --query ShardIterator --output text)
  while [ -n "$it" ] && [ "$it" != "None" ]; do
    page=$(aws kinesis get-records --shard-iterator "$it" --limit 10000 --output json)
    decoded=$(printf '%s' "$page" | grep -o '"Data": "[^"]*"' | cut -d'"' -f4 |
      while read -r d; do printf '%s' "$d" | base64 -d; echo; done)
    n=$(printf '%s' "$decoded" | grep -c . || true)
    if [ "$n" -gt 0 ]; then
      positions=$((positions + $(printf '%s\n' "$decoded" | grep -c '"type":"train_position"' || true)))
      predictions=$((predictions + $(printf '%s\n' "$decoded" | grep -c '"type":"cta_prediction"' || true)))
      if [ -z "$sample" ]; then sample=$(printf '%s\n' "$decoded" | sed -n 1p); fi
    fi
    total=$((total + n))
    behind=$(printf '%s' "$page" | grep -o '"MillisBehindLatest": [0-9]*' | grep -o '[0-9]*$' || echo 0)
    if [ "$n" -eq 0 ] && [ "${behind:-0}" -eq 0 ]; then break; fi
    it=$(printf '%s' "$page" | grep -o '"NextShardIterator": "[^"]*"' | cut -d'"' -f4)
  done
done

echo "stream:          $stream"
echo "records:         $total"
echo "train_position:  $positions"
echo "cta_prediction:  $predictions"
echo "sample:          ${sample:0:400}"
[ "$total" -gt 0 ]
