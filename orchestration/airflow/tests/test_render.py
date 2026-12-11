"""The commands as Airflow itself renders them (its Jinja environment and the DAG's macros), not just the helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from airflow.dag_processing.dagbag import DagBag

NIGHT = datetime(2026, 12, 11, 10, 2, tzinfo=UTC)


@pytest.fixture(scope="module")
def dagbag() -> DagBag:
    return DagBag(dag_folder="dags")


def render(dagbag: DagBag, dag_id: str, task_id: str, **context: object) -> str:
    dag = dagbag.dags[dag_id]
    t = dag.get_task(task_id)
    return t.render_template(t.bash_command, context, jinja_env=dag.get_template_env())


def test_dbt_build_renders_tonight(dagbag: DagBag) -> None:
    cmd = render(
        dagbag, "nightly_build", "dbt_build", params={"service_date": ""}, dag_run=SimpleNamespace(run_after=NIGHT)
    )
    assert cmd.endswith("""build --vars '{"model_date": "2026-12-11"}'""")


def test_dbt_build_renders_a_backfill(dagbag: DagBag) -> None:
    cmd = render(
        dagbag,
        "nightly_build",
        "dbt_build",
        params={"service_date": "2026-12-05"},
        dag_run=SimpleNamespace(run_after=NIGHT),
    )
    assert """'{"model_date": "2026-12-05", "score_from": "2026-12-04"}'""" in cmd


def test_publish_renders_the_version_under_test(dagbag: DagBag) -> None:
    events = {"so://marts/nightly": [SimpleNamespace(extra={"model_version": "2026-12-11-abc1234"})]}
    cmd = render(dagbag, "publish", "publish_model", triggering_asset_events=events)
    assert cmd.endswith("-m processor.publish_model --version 2026-12-11-abc1234")


def test_gtfs_mark_renders(dagbag: DagBag) -> None:
    cmd = render(dagbag, "gtfs_static_refresh", "mark_failed", params={}, dag_run=SimpleNamespace(run_after=NIGHT))
    assert cmd.endswith("-m processor.mark_run gtfs_static_refresh --state failed --service-date 2026-12-11")
