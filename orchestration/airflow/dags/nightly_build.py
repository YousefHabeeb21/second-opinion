"""nightly_build (docs/design.md C6.6): rebuild tonight's model and the scores with dbt, every morning.

Starts when gtfs_static_refresh has finished (the GTFS_REFRESHED Asset), whether the timetable loaded, was
unchanged or failed: an old timetable still makes a good model, so a CTA download problem never blocks it.
The same command as `make dbt ARGS="build"`, for one service day:
  - the model for that day (model_date: learns only from the 28 days before it, C5)
  - scoring: the last score_days days (catching up on missed nights by itself); a past service_date is a
    backfill, which rebuilds scoring from the day before it (re-running it replaces rows, never adds them).
Every dbt test runs too. Then, side by side:
  - signal: tonight's run only, after every test passed: marks NIGHTLY_BUILT with the tested model_version,
    which starts publish. Not behind the status write, so a DynamoDB hiccup can't hold back a good model.
  - mark_ok / mark_failed: the outcome in pipeline_status, shown in live/health.json.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from airflow.providers.standard.operators.bash import BashOperator
from airflow.sdk import DAG, task
from airflow.sdk.exceptions import AirflowSkipException

from include.tasks import (
    DEFAULT_ARGS,
    GTFS_REFRESHED,
    LAKE_WRITERS,
    MACROS,
    NIGHTLY_BUILT,
    SERVICE_DATE_PARAM,
    START,
    is_tonight,
    model_version,
    service_date,
)

with DAG(
    dag_id="nightly_build",
    description="dbt build: tonight's model + scoring + tests, then publish (tonight only) and record the outcome",
    schedule=GTFS_REFRESHED,
    start_date=START,
    catchup=False,
    max_active_runs=1,  # dbt runs never overlap (they share the lake's catalog)
    default_args=DEFAULT_ARGS,
    params=SERVICE_DATE_PARAM,
    user_defined_macros=MACROS,
    tags=["nightly", "dbt"],
):

    @task(retries=0)
    def check_service_date(params: dict[str, Any], dag_run: Any) -> str:
        """Fail at once (no retries) on a bad or future service_date, before any dbt work."""
        return service_date(params, dag_run.run_after).isoformat()

    build = BashOperator(
        task_id="dbt_build",
        bash_command="{{ dbt_build_command(params, dag_run.run_after) }}",
        pool=LAKE_WRITERS,  # never at the same time as the GTFS load or maintenance
        retries=1,  # a failing test fails again; one retry covers a passing glitch (e.g. Trino restarting)
        execution_timeout=timedelta(minutes=60),
    )

    @task(outlets=[NIGHTLY_BUILT])
    def signal(params: dict[str, Any], dag_run: Any, outlet_events: Any) -> str:
        """Start publish with the version this run just tested. A backfill doesn't: it must not re-point the
        live model at an old day's rebuild."""
        import os

        if not is_tonight(params, dag_run.run_after):
            raise AirflowSkipException("a backfill: the live model stays as it is")
        day = service_date(params, dag_run.run_after)
        mv = model_version(day, os.environ.get("DBT_GIT_SHA", "nogit"), os.environ.get("DATA_SOURCE", "live"))
        outlet_events[NIGHTLY_BUILT].extra = {"model_version": mv}
        return mv

    ok = BashOperator(task_id="mark_ok", bash_command="{{ mark_run_command('ok', params, dag_run.run_after) }}")
    failed = BashOperator(
        task_id="mark_failed",
        bash_command="{{ mark_run_command('failed', params, dag_run.run_after) }}",
        trigger_rule="one_failed",  # only when the build (or the date check) failed, after retries
    )
    # Is live data still arriving? (dbt source freshness: the newest raw row against _sources.yml's limits.)
    # Beside the build, never in its way: a stalled collector turns this run red for someone to look at, but
    # the model and scores for the days already collected still build and publish.
    freshness = BashOperator(
        task_id="source_freshness",
        bash_command='cd "$DBT_PROJECT_DIR" && "$SO_DBT" source freshness',
        retries=0,
    )
    checked = check_service_date()
    checked >> build >> [signal(), ok]
    [checked, build] >> failed
    checked >> freshness
