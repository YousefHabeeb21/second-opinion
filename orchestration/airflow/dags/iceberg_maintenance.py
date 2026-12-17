"""iceberg_maintenance (docs/design.md C6.6): each morning, compact every lake table and expire its old snapshots.

The same command as `make maintain` (processor.maintain, through QueryEngine: Trino in dev, Athena on AWS).
06:00 Chicago: after the night's build and publish (done by ~04:40), before the morning rush. The clock alone
doesn't keep it apart from a late or backfill build: the lake_writers pool (one slot) does, so the GTFS load,
dbt_build and maintain never rewrite tables at the same time. Running it twice is harmless: compaction only
rewrites partitions with new files, and expiry only removes what's past the retention. A commit conflict with
the processor, which keeps writing outside Airflow, is retried inside the job.
"""

from __future__ import annotations

from datetime import timedelta

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG, CronTriggerTimetable

from include.settings import CTA_TZ
from include.tasks import DEFAULT_ARGS, LAKE_WRITERS, START, processor_module

with DAG(
    dag_id="iceberg_maintenance",
    description="Compact every Iceberg table and expire snapshots older than ICEBERG_SNAPSHOT_RETENTION_DAYS",
    schedule=CronTriggerTimetable("0 6 * * *", timezone=CTA_TZ),  # 06:00 Chicago
    start_date=START,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["nightly", "lake"],
):
    BashOperator(
        task_id="maintain",
        bash_command=processor_module("processor.maintain"),
        execution_timeout=timedelta(minutes=60),  # a week of missed runs means a lot of small files
        pool=LAKE_WRITERS,  # waits for a running GTFS load or dbt build (a late night, a backfill) to finish
    )
