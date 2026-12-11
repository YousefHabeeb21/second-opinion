"""Every DAG imports cleanly and keeps the schedule PLAN.md C6.6 gives it."""

from __future__ import annotations

import pytest
from airflow.dag_processing.dagbag import DagBag

EXPECTED = {
    # dag_id: cron (Chicago)
    "gtfs_static_refresh": "0 4 * * *",
}


@pytest.fixture(scope="module")
def dagbag() -> DagBag:
    return DagBag(dag_folder="dags")


def test_no_import_errors(dagbag: DagBag) -> None:
    assert dagbag.import_errors == {}


def test_expected_dags_and_schedules(dagbag: DagBag) -> None:
    assert set(dagbag.dag_ids) == set(EXPECTED)
    for dag_id, cron in EXPECTED.items():
        dag = dagbag.dags[dag_id]
        assert dag.timetable.expression == cron
        assert str(dag.timetable.timezone) in ("America/Chicago", "Timezone('America/Chicago')")
        assert dag.catchup is False and dag.max_active_runs == 1
        assert dag.default_args["retries"] == 2


def test_gtfs_runs_the_same_command_as_make_gtfs(dagbag: DagBag) -> None:
    task = dagbag.dags["gtfs_static_refresh"].get_task("load_gtfs")
    assert "-m processor.gtfs" in task.bash_command


def test_processor_commands_set_their_own_pythonpath() -> None:
    from include.tasks import processor_module

    # Overrides (not appends to) Airflow's PYTHONPATH, so `include` and `processor` can't shadow each other.
    assert processor_module("processor.gtfs", "--force").startswith("PYTHONPATH=/opt/so/processor ")
    assert processor_module("processor.gtfs", "--force").endswith("-m processor.gtfs --force")
