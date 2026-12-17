"""Every DAG imports cleanly, keeps the schedule docs/design.md C6.6 gives it, and the chain is wired by data."""

from __future__ import annotations

from pathlib import Path

import pytest
from airflow.dag_processing.dagbag import DagBag

from include.tasks import GTFS_REFRESHED, LAKE_WRITERS, NIGHTLY_BUILT

CRON = {"gtfs_static_refresh": "0 4 * * *", "iceberg_maintenance": "0 6 * * *"}  # dag_id: cron (Chicago)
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
    # Side by side: a model problem never holds back the stats, or the other way round.
    stats = dagbag.dags["publish"].get_task("publish_stats")
    tested = "--version {{ version_under_test(triggering_asset_events) }}"
    assert f"-m processor.publish_stats {tested}" in stats.bash_command
    assert stats.upstream_task_ids == set()


def test_processor_commands_set_their_own_pythonpath() -> None:
    from include.tasks import processor_module

    # Overrides (not appends to) Airflow's PYTHONPATH, so `include` and `processor` can't shadow each other.
    assert processor_module("processor.gtfs", "--force").startswith("PYTHONPATH=/opt/so/processor ")
    assert processor_module("processor.gtfs", "--force").endswith("-m processor.gtfs --force")


def test_maintenance_runs_the_processor_job_with_time_to_spare(dagbag: DagBag) -> None:
    task = dagbag.dags["iceberg_maintenance"].get_task("maintain")
    assert "-m processor.maintain" in task.bash_command
    assert task.execution_timeout is not None and task.execution_timeout.total_seconds() == 3600


def test_jobs_that_rewrite_lake_tables_take_turns(dagbag: DagBag) -> None:
    writers = {
        ("gtfs_static_refresh", "load_gtfs"),
        ("nightly_build", "dbt_build"),
        ("iceberg_maintenance", "maintain"),
    }
    for dag_id, task_id in writers:
        assert dagbag.dags[dag_id].get_task(task_id).pool == LAKE_WRITERS, (dag_id, task_id)
    # The pool has one slot, and it exists before the scheduler starts.
    here = Path(__file__).resolve()  # the repo has it beside dags/; the image puts it one level up
    entrypoint = next(d / "entrypoint.sh" for d in here.parents[1:3] if (d / "entrypoint.sh").exists()).read_text()
    assert f"airflow pools set {LAKE_WRITERS} 1 " in entrypoint


def test_freshness_is_checked_but_never_blocks_the_build(dagbag: DagBag) -> None:
    dag = dagbag.dags["nightly_build"]
    fresh = dag.get_task("source_freshness")
    assert "source freshness" in fresh.bash_command and fresh.downstream_task_ids == set()
    blocked = dag.get_task("signal").upstream_task_ids | dag.get_task("mark_failed").upstream_task_ids
    assert "source_freshness" not in blocked
