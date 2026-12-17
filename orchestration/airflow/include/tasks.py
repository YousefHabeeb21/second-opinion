"""Shared pieces for the DAGs: retry settings, the service date, the Assets that chain them, and the commands.

Each job is the same command the Makefile runs by hand, so a DAG adds ordering, retries and history, never
different logic (docs/design.md C6.6). Commands use the image's virtualenvs ($SO_PYTHON, $SO_DBT).
"""

from __future__ import annotations

import json
import os
import re
import shlex
from datetime import date, datetime, timedelta
from typing import Any

import pendulum
from airflow.sdk import Asset, Param

from include.settings import CTA_TZ

# The day DAG schedules start from. No catch-up: missed nights are rebuilt by the next run (dbt reaches back
# to the last day it scored) or on purpose with a backfill.
START = pendulum.datetime(2026, 12, 1, tz=CTA_TZ)

# The Airflow pool (one slot, created by entrypoint.sh) for every task that rewrites lake tables.
LAKE_WRITERS = "lake_writers"

DEFAULT_ARGS = {
    "owner": "second-opinion",
    "retries": 2,
    "retry_delay": timedelta(minutes=10),
    # A hung job would block its DAG for good (max_active_runs=1); dbt_build gets longer.
    "execution_timeout": timedelta(minutes=30),
}

# The chain, by data rather than by clock (docs/design.md C6.6): each DAG starts when the one before it has finished.
GTFS_REFRESHED = Asset("so://ref/gtfs")  # the timetable check ran (loaded, unchanged, or failed: build anyway)
# dbt built TONIGHT's model and scores and every test passed. Its event carries {"model_version": ...}: the one
# version publish may publish (dbt writes the model table before its tests run, so a version that failed them is
# still in the table). A backfill of an old day never marks it, so it never re-points the live model.
NIGHTLY_BUILT = Asset("so://marts/nightly")

# A manual run can name the day to (re)build; empty = the day the run happens (Chicago).
SERVICE_DATE_PARAM = {
    "service_date": Param(
        "",
        type="string",
        pattern=r"^$|^\d{4}-\d{2}-\d{2}$",
        description="Service day to build (YYYY-MM-DD, Chicago). Empty = today. A past day is a backfill.",
    )
}


def service_date(params: dict[str, Any] | None, run_after: datetime) -> date:
    """The Chicago service day a run is for: the service_date param if given, else the day the run happened.

    Uses run_after (when the run was due), not the logical date: in Airflow 3 a manual or Asset-triggered run
    may have no logical date. Never in the future (that model would learn from today, docs/design.md C5)."""
    today = pendulum.instance(run_after).in_timezone(CTA_TZ).date()
    chosen = (params or {}).get("service_date") or ""
    if not chosen:
        return today
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", chosen):
        raise ValueError(f"service_date must look like 2026-12-11, got {chosen!r}")
    d = date.fromisoformat(chosen)
    if d > today:
        raise ValueError(f"service_date {d} is after today ({today}, Chicago)")
    return d


def dbt_vars(day: date, today: date) -> dict[str, str]:
    """What dbt needs for a service day: that day's model, and for a backfill, scoring rebuilt from the day before.

    Tonight (day = today) the scoring window is dbt's own default: the last score_days days, reaching back to
    the last day already scored if builds were missed (macros/model_version.sql score_from)."""
    v = {"model_date": day.isoformat()}
    if day < today:
        v["score_from"] = (day - timedelta(days=1)).isoformat()
    return v


def model_version(day: date, git_sha: str, data_source: str) -> str:
    """The model version dbt builds for a day (same rule as macros/model_version.sql), for pipeline_status."""
    return f"{day.isoformat()}-{git_sha}" + ("" if data_source == "live" else f"-{data_source}")


def dbt_build_command(params: dict[str, Any] | None, run_after: datetime) -> str:
    """`dbt build` for the run's service day (every model and test; a failing test fails the run).

    A backfill leaves out the stats models: they always describe the days up to yesterday (what the dashboard
    shows), and rebuilding them "as of" an old day would leave week-old numbers there until the next night."""
    day = service_date(params, run_after)
    today = pendulum.instance(run_after).in_timezone(CTA_TZ).date()
    cmd = f'cd "$DBT_PROJECT_DIR" && "$SO_DBT" build --vars {shlex.quote(json.dumps(dbt_vars(day, today)))}'
    return cmd + (" --exclude path:models/stats" if day < today else "")


def is_tonight(params: dict[str, Any] | None, run_after: datetime) -> bool:
    """The run builds the day it runs on (not a backfill of an earlier day)."""
    return service_date(params, run_after) == pendulum.instance(run_after).in_timezone(CTA_TZ).date()


def mark_run_command(state: str, params: dict[str, Any] | None, run_after: datetime, job: str = "nightly_build") -> str:
    """Record a job's outcome in pipeline_status (read into live/health.json). An invalid service_date param
    (the build already failed on it) is recorded against the run's own day, so the failure is still written."""
    try:
        day = service_date(params, run_after)
    except ValueError:
        day = service_date(None, run_after)
    args = f"{job} --state {state} --service-date {day.isoformat()}"
    if state == "ok" and job == "nightly_build":
        mv = model_version(day, os.environ.get("DBT_GIT_SHA", "nogit"), os.environ.get("DATA_SOURCE", "live"))
        args += f" --model-version {shlex.quote(mv)}"
    return processor_module("processor.mark_run", args)


def processor_module(module: str, args: str = "") -> str:
    """Run one of the processor's command-line modules (e.g. processor.gtfs) in its virtualenv."""
    return f'PYTHONPATH=/opt/so/processor "$SO_PYTHON" -m {module} {args}'.strip()


def version_under_test(triggering_asset_events: Any) -> str:
    """The model version the triggering nightly build tested (from its NIGHTLY_BUILT event), for publish."""
    versions = [
        e.extra["model_version"]
        for events in triggering_asset_events.values()
        for e in events
        if (e.extra or {}).get("model_version")
    ]
    if not versions:
        raise ValueError(
            "publish runs after nightly_build, which names the version it tested; trigger nightly_build instead "
            "(or run make model-publish by hand after a passing dbt build)"
        )
    return versions[-1]


# Available in every DAG's templates as {{ dbt_build_command(params, dag_run.run_after) }} etc.
MACROS = {
    "dbt_build_command": dbt_build_command,
    "mark_run_command": mark_run_command,
    "version_under_test": version_under_test,
}
