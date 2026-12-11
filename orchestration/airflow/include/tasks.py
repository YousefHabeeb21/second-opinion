"""Shared pieces for the DAGs: default retry settings and the commands they run.

Each job is the same command the Makefile runs by hand, so a DAG adds ordering, retries and history, never
different logic (PLAN.md C6.6). Commands use the image's virtualenvs ($SO_PYTHON, $SO_DBT).
"""

from __future__ import annotations

from datetime import timedelta

import pendulum

from include.settings import CTA_TZ

# The day DAG schedules start from. No catch-up: missed nights are rebuilt by the next run (dbt reaches back
# to the last day it scored) or on purpose with a backfill.
START = pendulum.datetime(2026, 12, 1, tz=CTA_TZ)

DEFAULT_ARGS = {
    "owner": "second-opinion",
    "retries": 2,
    "retry_delay": timedelta(minutes=10),
}


def processor_module(module: str, args: str = "") -> str:
    """Run one of the processor's command-line modules (e.g. processor.gtfs) in its virtualenv."""
    return f'PYTHONPATH=/opt/so/processor "$SO_PYTHON" -m {module} {args}'.strip()
