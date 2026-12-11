"""Every DAG imports cleanly, keeps the schedule PLAN.md C6.6 gives it, and the chain is wired by data."""

from __future__ import annotations

import pytest
from airflow.dag_processing.dagbag import DagBag

from include.tasks import GTFS_REFRESHED, NIGHTLY_BUILT

CRON = {"gtfs_static_refresh": "0 4 * * *"}  # dag_id: cron (Chicago)
TRIGGERED_BY = {"nightly_build": GTFS_REFRESHED, "publish": NIGHTLY_BUILT}  # dag_id: the Asset that starts it


@pytest.fixture(scope="module")
def dagbag() -> DagBag:
    return DagBag(dag_folder="dags")


def test_no_import_errors(dagbag: DagBag) -> None:
    assert dagbag.import_errors == {}


def test_expected_dags(dagbag: DagBag) -> None:
    assert set(dagbag.dag_ids) == set(CRON) | set(TRIGGERED_BY)
    for dag in dagbag.dags.values():
        assert dag.catchup is False and dag.max_active_runs == 1
        assert dag.default_args["retries"] == 2


def test_cron_schedules_are_chicago_time(dagbag: DagBag) -> None:
    for dag_id, cron in CRON.items():
        t = dagbag.dags[dag_id].timetable
        assert t.expression == cron
        assert str(t.timezone) in ("America/Chicago", "Timezone('America/Chicago')")


def test_chain_is_by_data_not_by_clock(dagbag: DagBag) -> None:
    for dag_id, asset in TRIGGERED_BY.items():
        assert dagbag.dags[dag_id].timetable.asset_condition == asset


def test_gtfs_marks_done_even_when_the_load_fails(dagbag: DagBag) -> None:
    dag = dagbag.dags["gtfs_static_refresh"]
    assert "-m processor.gtfs" in dag.get_task("load_gtfs").bash_command
    done = dag.get_task("done")
    assert done.trigger_rule == "all_done" and GTFS_REFRESHED in done.outlets
    # ...but the outcome is recorded, and a failed load turns the run red (mark_ok upstream_failed).
    assert dag.get_task("mark_ok").trigger_rule == "all_success"
    assert dag.get_task("mark_failed").trigger_rule == "one_failed"
    assert "gtfs_static_refresh" in dag.get_task("mark_failed").bash_command


def test_publish_starts_only_after_tonights_tests_passed(dagbag: DagBag) -> None:
    dag = dagbag.dags["nightly_build"]
    signal, ok, failed = dag.get_task("signal"), dag.get_task("mark_ok"), dag.get_task("mark_failed")
    assert NIGHTLY_BUILT in signal.outlets and signal.trigger_rule == "all_success"
    assert signal.upstream_task_ids == {"dbt_build"}  # not behind the status write
    assert NIGHTLY_BUILT not in ok.outlets and NIGHTLY_BUILT not in failed.outlets
    assert failed.trigger_rule == "one_failed" and failed.upstream_task_ids == {"check_service_date", "dbt_build"}


def test_a_failing_build_is_not_retried_twice(dagbag: DagBag) -> None:
    dag = dagbag.dags["nightly_build"]
    assert dag.get_task("dbt_build").retries == 1 and dag.get_task("check_service_date").retries == 0
    assert dag.get_task("dbt_build").execution_timeout.total_seconds() == 3600


def test_publish_publishes_exactly_the_version_under_test(dagbag: DagBag) -> None:
    cmd = dagbag.dags["publish"].get_task("publish_model").bash_command
    assert "-m processor.publish_model --version {{ version_under_test(triggering_asset_events) }}" in cmd


def test_processor_commands_set_their_own_pythonpath() -> None:
    from include.tasks import processor_module

    # Overrides (not appends to) Airflow's PYTHONPATH, so `include` and `processor` can't shadow each other.
    assert processor_module("processor.gtfs", "--force").startswith("PYTHONPATH=/opt/so/processor ")
    assert processor_module("processor.gtfs", "--force").endswith("-m processor.gtfs --force")
