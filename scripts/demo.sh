#!/usr/bin/env bash
# The whole pipeline on synthetic data, start to finish (make demo; CI's e2e runs the same).
# No CTA key, no AWS account: everything runs in Docker against Floci.
#
#   day 1 (2 days ago) replayed → lake → timetable → a model dated day 2, built from day 1 only (no look-ahead)
#   → model published → day 2 (yesterday) replayed → the processor predicts with it → dbt scores day 2
#   → stats published → the dashboard shows the head-to-head on http://localhost:3000
#
# Both days are in the past, as real scoring requires (an arrival is only "true" once it has happened).
set -euo pipefail
cd "$(dirname "$0")/.."
ENV=dev
export ENV
COMPOSE="docker compose --progress quiet --env-file .env.dev"
d() { TZ=America/Chicago date -d "$1" +%F 2>/dev/null || TZ=America/Chicago date -v"$2" +%F; }  # GNU, then macOS
D1=${D1:-$(d '-2 day' -2d)}
D2=${D2:-$(d '-1 day' -1d)}
# The code version in the model's name, with the Makefile's rule: "-dirty" if any baked code has uncommitted changes.
SHA=$(git rev-parse --short=7 HEAD 2>/dev/null || echo nogit)
[ -z "$(git status --porcelain -- transform/dbt orchestration/airflow services/processor 2>/dev/null)" ] || SHA="$SHA-dirty"
MODEL="${D2}-${SHA}-replay"   # what dbt names the model built for day 2 (macros/model_version.sql)
step() { printf '\n\033[1m▶ %s\033[0m\n' "$*"; }

# Never on a machine set up for the real-data run: every step below (dbt, model and stats publishing) would act
# on the live data. DATA_SOURCE is resolved the way Compose will (env files merged, .local included).
src=$($COMPOSE --profile app config --format json 2>/dev/null | python3 -c \
  'import json,sys; print(json.load(sys.stdin)["services"]["processor"]["environment"].get("DATA_SOURCE",""))' || true)
if [ "$src" != "replay" ]; then
  echo "make demo needs DATA_SOURCE=replay, but this machine resolves to '${src:-unknown}' (see .env.dev.local)."
  echo "The demo is for a fresh clone; it refuses here so it can't touch a real-data run's models or stats."
  exit 1
fi
running=$($COMPOSE --profile app ps --services --status running 2>/dev/null || true)
if printf '%s\n' "$running" | grep -qx ingest; then
  echo "An ingest container is running; the demo would mix into its stream. Stop it first (make ingest-stop)."
  exit 1
fi

step "Stack up + config check"
make --no-print-directory up
make --no-print-directory config-check

step "Synthetic recordings: day 1 = $D1 (history), day 2 = $D2 (the day we score)"
rm -rf fixtures/recordings/synth-* fixtures/recordings-day2   # only earlier demo files
make --no-print-directory synth SYNTH_ARGS="-start ${D1}T07:00 -duration 3h -seed 1"
make --no-print-directory synth SYNTH_ARGS="-start ${D2}T07:00 -duration 90m -seed 2 -out fixtures/recordings-day2"

step "Day 1 → Kinesis → processor → lake"
make --no-print-directory replay REPLAY_SPEED=120
make --no-print-directory processor
scripts/wait_for_lake.sh 240
scripts/wait_caught_up.sh 300   # all of day 1 committed, so the model sees the whole day

# The timetable comes from CTA's site (~51 MB, once; later runs skip a feed already loaded).
step "Timetable + a model dated $D2, built from day 1 only, then published"
make --no-print-directory gtfs
$COMPOSE build -q dbt
$COMPOSE run --rm -T --no-deps -e DBT_GIT_SHA="$SHA" dbt build --vars "{\"model_date\": \"$D2\"}"
make --no-print-directory model-publish PUBLISH_ARGS="--version $MODEL"   # exactly this model, even on a re-run

# Restart the processor: it loads the newest published model with day 2's first batch (a running one would
# only look again within the hour).
step "Day 2 → the processor predicts with $MODEL"
$COMPOSE restart processor
$COMPOSE run --rm -T -e DATA_SOURCE=replay -e REPLAY_PATH=fixtures/recordings-day2 -e REPLAY_SPEED=60 ingest
scripts/wait_caught_up.sh 300
loaded=$(curl -sf localhost:8082/healthz | python3 -c 'import json,sys; print(json.load(sys.stdin).get("model_version") or "")' || true)
[ "$loaded" = "$MODEL" ] || { echo "the processor predicted day 2 with '${loaded:-no model}', not $MODEL"; exit 1; }

step "Score day 2 (dbt build runs every test: unique pairs, no look-ahead, pairing window...)"
$COMPOSE run --rm -T --no-deps -e DBT_GIT_SHA="$SHA" dbt build --vars "{\"score_from\": \"$D1\"}"
make --no-print-directory stats-publish

step "Dashboard"
make --no-print-directory web
echo
echo "✅ Open http://localhost:3000/#/scoreboard for the head-to-head on $D2."
echo "   When you're done: make down (keeps the data) or make clean (deletes it)."
