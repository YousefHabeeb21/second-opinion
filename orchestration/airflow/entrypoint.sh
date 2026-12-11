#!/usr/bin/env bash
# Check the settings first (one-line banner, or exit with the problem), then start Airflow.
set -euo pipefail
python -m include.settings
# One slot: the jobs that rewrite lake tables (GTFS load, dbt build, maintenance) take turns, so a slow or
# backfill build never races the morning compaction on the same table. The processor isn't in Airflow: its
# appends are retried on both sides instead (processor.maintain).
airflow db migrate >/dev/null
airflow pools set lake_writers 1 "Jobs that rewrite lake tables run one at a time" >/dev/null
exec airflow standalone
