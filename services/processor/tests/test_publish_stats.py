import json
from datetime import UTC, date, datetime
from typing import Any

import pytest

from processor.publish_stats import (
    STATS_CACHE_CONTROL,
    StatsRefused,
    build_scoreboard,
    build_stations,
    check_meta,
    metrics,
    write,
)

NOW = datetime(2026, 12, 11, 10, 6, tzinfo=UTC)
AS_OF = date(2026, 12, 10)
TODAY = date(2026, 12, 11)  # the stats are as of yesterday
META: dict[str, Any] = {
    "source": "live",
    "as_of": AS_OF,
    "model_version": "2026-12-11-abc1234",
    "code_version": "abc1234",
    "built_at": datetime(2026, 12, 11, 10, 4, tzinfo=UTC),
    "min_cell_pairs": 200,
    "tie_seconds": 5,
    "leader_tie_seconds": 5,
    "horizon_max_minutes": 15,
    "pairing_window_seconds": 20,
    "truth_wait_minutes": 30,
    "bias_days": 7,
    "min_bias_pairs": 50,
}


def cell(**over: Any) -> dict[str, Any]:
    r: dict[str, Any] = {
        "period": "last_7_days",
        "scope": "overall",
        "route": None,
        "station_id": None,
        "horizon_bucket": None,
        "from_date": date(2026, 12, 4),
        "to_date": date(2026, 12, 10),
        "pairs": 900,
        "enough_pairs": True,
        "bias_corrected_pairs": 850,
        "so_wins": 500,
        "cta_wins": 350,
        "ties": 50,
        "so_win_rate": 0.55555,
        "cta_win_rate": 0.38888,
        "so_mae_s": 41.234,
        "cta_mae_s": 55.0,
        "so_mae_raw_s": 44.0,
        "cta_mae_raw_s": 71.0,
        "so_p90_s": 95.0,
        "cta_p90_s": 120.0,
        "so_median_bias_s": -3.0,
        "cta_median_bias_s": -40.0,
        "so_within_1min_rate": 0.7,
        "cta_within_1min_rate": 0.6,
    }
    r.update(over)
    return r


def test_a_small_cell_keeps_its_counts_but_hides_its_numbers() -> None:
    # Honesty rule (C4): under min_cell_pairs, no rate or error is published at all.
    m = metrics(cell(pairs=120, enough_pairs=False))
    assert m["pairs"] == 120 and m["so_wins"] == 500 and m["enough_pairs"] is False
    assert m["so_win_rate"] is None and m["so_mae_s"] is None and m["cta_p90_s"] is None


def test_numbers_are_rounded() -> None:
    m = metrics(cell())
    assert m["so_win_rate"] == 0.556 and m["so_mae_s"] == 41.2


def test_scoreboard_shape() -> None:
    rows = [
        cell(),
        cell(scope="line", route="Red"),
        cell(scope="horizon", horizon_bucket="0-2"),
        cell(scope="line_horizon", route="Red", horizon_bucket="0-2"),
        cell(scope="station", station_id="41400"),
        cell(scope="model_version", model_version="2026-12-11-abc1234"),
        cell(scope="hour", hour_of_day=8),
        cell(period="all_time", from_date=date(2026, 12, 1)),
    ]
    daily = [
        {**cell(), "service_date": date(2026, 12, 10), "route": "Red"},
        {**cell(), "service_date": date(2026, 12, 9), "route": "*"},
    ]
    coverage = [
        {
            "route": "*",
            "cta_predictions": 4000,
            "paired": 3800,
            "scored": 900,
            "unpaired_in_horizon": 100,
            "beyond_horizon": 50,
            "answered_share": 0.9,
            "schedule_only": 300,
            "ghosts": 70,
        },
    ]
    doc = build_scoreboard(rows, daily, coverage, META, NOW)
    week = doc["periods"]["last_7_days"]
    assert doc["as_of"] == "2026-12-10" and doc["generated_at"] == "2026-12-11T10:06:00Z"
    # where every number came from, and the thresholds behind them (so the UI never hard-codes 200)
    assert doc["source"] == "live" and doc["code_version"] == "abc1234" and doc["model_version"] == "2026-12-11-abc1234"
    assert doc["thresholds"]["min_cell_pairs"] == 200 and doc["built_at"] == "2026-12-11T10:04:00Z"
    assert week["window"] == {"from": "2026-12-04", "to": "2026-12-10"}
    assert week["from"] == "2026-12-04" and week["to"] == "2026-12-10" and week["overall"]["pairs"] == 900
    assert set(week["by_model_version"]) == {"2026-12-11-abc1234"}
    assert set(week["by_hour"]) == {"8"} and week["by_hour"]["8"]["pairs"] == 900  # JSON keys are strings
    assert set(week["by_line"]) == {"Red"} and set(week["by_horizon"]) == {"0-2"}
    assert week["by_line_horizon"]["Red"]["0-2"]["pairs"] == 900 and set(week["by_station"]) == {"41400"}
    assert doc["periods"]["all_time"]["from"] == "2026-12-01"
    assert [(d["service_date"], d["route"]) for d in doc["daily"]] == [("2026-12-09", "all"), ("2026-12-10", "Red")]
    assert doc["coverage"]["all"]["ghosts"] == 70 and doc["coverage"]["by_line"] == {}
    json.dumps(doc)


def test_an_empty_week_is_null_not_an_error() -> None:
    # The first night (no complete day scored yet) still publishes a valid file.
    doc = build_scoreboard([], [], [], META, NOW)
    assert doc["periods"]["last_7_days"]["overall"] is None and doc["daily"] == []


def test_stations_with_their_platforms() -> None:
    stations = [
        {
            "station_id": "40460",
            "station_name": "Merchandise Mart",
            "routes": "Brn,P",
            "lat": 41.88,
            "lon": -87.63,
            "is_accessible": True,
            "pairs": 300,
            "enough_pairs": True,
            "so_win_rate": 0.61,
            "so_mae_s": 30.04,
            "cta_mae_s": 41.0,
            "leader": "so",
        },
        {
            "station_id": "40380",
            "station_name": "Clark/Lake",
            "routes": "Blue,Brn,G",
            "lat": 41.88,
            "lon": -87.63,
            "is_accessible": True,
            "pairs": 10,
            "enough_pairs": False,
            "so_win_rate": 0.9,
            "so_mae_s": 5.0,
            "cta_mae_s": 90.0,
            "leader": None,
        },
    ]
    platforms = [
        {"stop_id": "30091", "station_id": "40460", "platform_label": "to Loop"},
        {"stop_id": "30090", "station_id": "40460", "platform_label": "to Kimball, Linden"},
    ]
    lines = [{"route": "Red", "line_name": "Red Line", "color": "#C60C30", "text_color": "#FFFFFF"}]
    doc = build_stations(stations, platforms, lines, META, NOW)
    assert doc["lines"] == [{"route": "Red", "name": "Red Line", "color": "#C60C30", "text_color": "#FFFFFF"}]
    clark, mart = doc["stations"]  # sorted by name
    assert mart["lines"] == ["Brn", "P"] and mart["last_7_days"]["leader"] == "so"
    assert mart["platforms"] == [
        {"stop_id": "30090", "label": "to Kimball, Linden"},
        {"stop_id": "30091", "label": "to Loop"},
    ]
    assert clark["last_7_days"] == {
        "pairs": 10,
        "enough_pairs": False,
        "so_win_rate": None,
        "cta_win_rate": None,
        "so_mae_s": None,
        "cta_mae_s": None,
        "leader": None,
    }


def test_files_are_cacheable_json() -> None:
    sent: dict[str, Any] = {}

    class S3:
        def put_object(self, **kw: Any) -> None:
            sent.update(kw)

    write(S3(), "bucket", "stats/scoreboard.json", {"a": 1})  # type: ignore[arg-type]
    assert sent["CacheControl"] == STATS_CACHE_CONTROL and sent["ContentType"] == "application/json"
    assert json.loads(sent["Body"]) == {"a": 1}


TABLES: dict[str, list[dict[str, Any]]] = {"stats_scoreboard": [{"as_of": AS_OF}], "stats_daily": []}


def test_meta_matching_this_publish_is_accepted() -> None:
    assert check_meta([META], TABLES, "live", "2026-12-11-abc1234", allow_dirty=False, today=TODAY) is META


@pytest.mark.parametrize(
    ("meta", "source", "version", "allow_dirty", "why"),
    [
        ({**META, "source": "replay"}, "live", None, False, "built from replay data"),
        (META, "live", "2026-12-11-other", False, "not the tested"),
        ({**META, "code_version": "abc1234-dirty"}, "live", None, False, "uncommitted"),
        ({**META, "code_version": "nogit"}, "live", None, False, "uncommitted"),
    ],
)
def test_stats_that_dont_match_are_refused(
    meta: dict[str, Any], source: str, version: str | None, allow_dirty: bool, why: str
) -> None:
    with pytest.raises(StatsRefused, match=why):
        check_meta([meta], TABLES, source, version, allow_dirty, TODAY)


def test_dirty_is_allowed_only_when_asked_or_for_replay() -> None:
    dirty = {**META, "code_version": "abc1234-dirty"}
    assert check_meta([dirty], TABLES, "live", None, allow_dirty=True, today=TODAY)
    assert check_meta([{**dirty, "source": "replay"}], TABLES, "replay", None, allow_dirty=False, today=TODAY)


def test_tables_from_different_builds_are_refused() -> None:
    mixed = {**TABLES, "stats_daily": [{"as_of": date(2026, 12, 4)}]}  # a backfill rebuilt only part of them
    with pytest.raises(StatsRefused, match="stats_daily is from another build"):
        check_meta([META], mixed, "live", None, allow_dirty=False, today=TODAY)
    with pytest.raises(StatsRefused, match="expected 1"):
        check_meta([], TABLES, "live", None, allow_dirty=False, today=TODAY)


def test_stats_older_than_yesterday_are_refused() -> None:
    with pytest.raises(StatsRefused, match="older than yesterday"):
        check_meta([META], TABLES, "live", None, allow_dirty=False, today=date(2026, 12, 12))
    # Airflow's run that finished just after midnight: its version pins the build, so it still goes out.
    assert check_meta([META], TABLES, "live", META["model_version"], allow_dirty=False, today=date(2026, 12, 12))


def test_stats_including_today_are_refused() -> None:
    with pytest.raises(StatsRefused, match="unfinished day"):
        check_meta([META], TABLES, "live", None, allow_dirty=False, today=AS_OF)
