"""gtfs_static_refresh (docs/design.md C6.6): load CTA's published timetable every morning, before the nightly build.

The same command as `make gtfs`. It is safe to run daily: the feed version is a hash of the timetable's
contents, so an unchanged feed is skipped, and a new one replaces its own rows (processor/gtfs.py).
CTA's timetable runs out on a set date (the current one on 2026-12-31), so this keeps the model's fallback
times and station order current without anyone remembering to run it.

`done` marks GTFS_REFRESHED whatever happened to the load, so nightly_build always runs (an old timetable still
makes a good model). The outcome is recorded (mark_ok / mark_failed, shown in live/health.json), and a failed
load turns this run red (mark_ok is then upstream_failed), so a timetable that keeps failing gets noticed.
"""

from __future__ import annotations

from airflow.providers.standard.operators.bash import BashOperator
from airflow.providers.standard.operators.empty import EmptyOperator
from airflow.sdk import DAG, CronTriggerTimetable

from include.settings import CTA_TZ
from include.tasks import DEFAULT_ARGS, GTFS_REFRESHED, LAKE_WRITERS, MACROS, START, processor_module

JOB = "gtfs_static_refresh"

with DAG(
    dag_id=JOB,
    description="Load CTA's GTFS rail timetable into ref.gtfs_* (skips an unchanged feed)",
    schedule=CronTriggerTimetable("0 4 * * *", timezone=CTA_TZ),  # 04:00 Chicago
    start_date=START,
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    user_defined_macros=MACROS,
    tags=["nightly", "gtfs"],
):
    load = BashOperator(task_id="load_gtfs", bash_command=processor_module("processor.gtfs"), pool=LAKE_WRITERS)
    done = EmptyOperator(task_id="done", trigger_rule="all_done", outlets=[GTFS_REFRESHED])
    ok = BashOperator(
        task_id="mark_ok", bash_command="{{ mark_run_command('ok', params, dag_run.run_after, '" + JOB + "') }}"
    )
    failed = BashOperator(
        task_id="mark_failed",
        bash_command="{{ mark_run_command('failed', params, dag_run.run_after, '" + JOB + "') }}",
        trigger_rule="one_failed",
    )
    load >> [done, ok, failed]
