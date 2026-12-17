"""The service day a run builds (docs/design.md C6.6 "All DAGs take a service date"), and what it means for dbt."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from include.tasks import (
    dbt_build_command,
    dbt_vars,
    is_tonight,
    mark_run_command,
    model_version,
    service_date,
    version_under_test,
)

# 04:02 Chicago on 2026-12-11 (CST, UTC-6): when the chain normally runs.
NIGHT = datetime(2026, 12, 11, 10, 2, tzinfo=UTC)


def test_tonight_is_the_chicago_day_of_the_run() -> None:
    assert service_date({}, NIGHT) == date(2026, 12, 11)
    assert service_date(None, NIGHT) == date(2026, 12, 11)  # a run with no params


def test_late_evening_utc_is_still_the_chicago_day() -> None:
    # 05:30 UTC on Dec 11 = 23:30 on Dec 10 in Chicago: a manual run then builds Dec 10, not Dec 11.
    assert service_date({}, datetime(2026, 12, 11, 5, 30, tzinfo=UTC)) == date(2026, 12, 10)


def test_dst_change_day() -> None:
    # 2027-03-14: clocks go forward at 02:00. 04:02 CDT = 09:02 UTC (UTC-5 from then on).
    assert service_date({}, datetime(2027, 3, 14, 9, 2, tzinfo=UTC)) == date(2027, 3, 14)
    # 2027-11-07: clocks go back at 02:00. 04:02 CST = 10:02 UTC.
    assert service_date({}, datetime(2027, 11, 7, 10, 2, tzinfo=UTC)) == date(2027, 11, 7)


def test_a_manual_run_can_name_a_past_day() -> None:
    assert service_date({"service_date": "2026-12-05"}, NIGHT) == date(2026, 12, 5)


def test_the_future_is_refused() -> None:
    # That model would learn from today's data (look-ahead, docs/design.md C5).
    with pytest.raises(ValueError, match="after today"):
        service_date({"service_date": "2026-12-12"}, NIGHT)


def test_bad_format_is_refused() -> None:
    with pytest.raises(ValueError, match="must look like"):
        service_date({"service_date": "12/05/2026"}, NIGHT)


def test_tonight_leaves_the_scoring_window_to_dbt() -> None:
    # dbt's own default rebuilds the last score_days days and catches up on missed nights.
    assert dbt_vars(date(2026, 12, 11), date(2026, 12, 11)) == {"model_date": "2026-12-11"}


def test_a_backfill_rescores_from_the_day_before() -> None:
    # The nightly run for Dec 5 would have scored Dec 4 (the day that had just finished).
    assert dbt_vars(date(2026, 12, 5), date(2026, 12, 11)) == {"model_date": "2026-12-05", "score_from": "2026-12-04"}


def test_build_command() -> None:
    cmd = dbt_build_command({"service_date": "2026-12-05"}, NIGHT)
    assert cmd == (
        'cd "$DBT_PROJECT_DIR" && "$SO_DBT" build --vars \'{"model_date": "2026-12-05", "score_from": "2026-12-04"}\''
        " --exclude path:models/stats"  # a backfill never rewrites the dashboard's stats as of an old day
    )
    assert "--exclude" not in dbt_build_command({}, NIGHT)


def test_model_version_matches_dbt() -> None:
    assert model_version(date(2026, 12, 11), "abc1234", "live") == "2026-12-11-abc1234"
    assert model_version(date(2026, 12, 11), "abc1234", "replay") == "2026-12-11-abc1234-replay"


def test_mark_run_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DBT_GIT_SHA", "abc1234")
    monkeypatch.setenv("DATA_SOURCE", "live")
    ok = mark_run_command("ok", {}, NIGHT)
    assert "-m processor.mark_run nightly_build --state ok --service-date 2026-12-11" in ok
    assert ok.endswith("--model-version 2026-12-11-abc1234")
    assert "--model-version" not in mark_run_command("failed", {}, NIGHT)


def test_only_tonights_run_publishes() -> None:
    assert is_tonight({}, NIGHT)
    assert not is_tonight({"service_date": "2026-12-05"}, NIGHT)  # a backfill
    assert is_tonight({"service_date": "2026-12-11"}, NIGHT)  # today, named explicitly


def test_a_failure_with_a_bad_date_is_still_recorded() -> None:
    # The build failed on the bad param; the failure row goes on the run's own day.
    assert "--service-date 2026-12-11" in mark_run_command("failed", {"service_date": "2026-12-31"}, NIGHT)


def test_gtfs_outcome_has_its_own_row() -> None:
    cmd = mark_run_command("ok", {}, NIGHT, "gtfs_static_refresh")
    assert "mark_run gtfs_static_refresh --state ok" in cmd and "--model-version" not in cmd


class Event:
    def __init__(self, extra: dict[str, str] | None) -> None:
        self.extra = extra


def test_version_under_test_comes_from_the_build_event() -> None:
    events = {"so://marts/nightly": [Event({"model_version": "2026-12-11-abc1234"})]}
    assert version_under_test(events) == "2026-12-11-abc1234"


def test_publish_without_a_build_event_refuses() -> None:
    # A manual publish has no tested version: it must not fall back to "newest", which could be a failed build.
    with pytest.raises(ValueError, match="trigger nightly_build"):
        version_under_test({})
    with pytest.raises(ValueError):
        version_under_test({"so://marts/nightly": [Event(None)]})
