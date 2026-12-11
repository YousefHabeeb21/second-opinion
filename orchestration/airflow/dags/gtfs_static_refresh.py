"""gtfs_static_refresh (PLAN.md C6.6): load CTA's published timetable every morning, before the nightly build.

The same command as `make gtfs`. It is safe to run daily: the feed version is a hash of the timetable's
contents, so an unchanged feed is skipped, and a new one replaces its own rows (processor/gtfs.py).
CTA's timetable runs out on a set date (the current one on 2026-12-31), so this keeps the model's fallback
times and station order current without anyone remembering to run it.
"""

from __future__ import annotations

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG, CronTriggerTimetable

from include.settings import CTA_TZ
from include.tasks import DEFAULT_ARGS, START, processor_module

with DAG(
    dag_id="gtfs_static_refresh",
    description="Load CTA's GTFS rail timetable into ref.gtfs_* (skips an unchanged feed)",
    schedule=CronTriggerTimetable("0 4 * * *", timezone=CTA_TZ),  # 04:00 Chicago
    start_date=START,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["nightly", "gtfs"],
):
    BashOperator(task_id="load_gtfs", bash_command=processor_module("processor.gtfs"))
