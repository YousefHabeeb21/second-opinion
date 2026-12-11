from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

import pytest

from processor.modelfile import DAY_TYPES, chicago_today, model_key, pointer_key
from processor.publish_model import (
    ModelInvalid,
    Version,
    build_document,
    latest_builds,
    moves_live_back,
    pick_live_version,
    steps_without_times,
    write,
)

STOPS = [{"stop_id": "30173", "station_id": "40900"}]

T = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)


def v(name: str, day: str, hour: int = 9, built_on: str | None = None) -> Version:
    """A version built at <hour> UTC on its own date (or on built_on). 09:00 UTC is 03:00 in Chicago."""
    d = date.fromisoformat(built_on or day)
    return Version(name, date.fromisoformat(day), datetime(d.year, d.month, d.day, hour, tzinfo=UTC))


def segment(route: str, a: str, b: str, p50: float = 60.0) -> list[dict[str, Any]]:
    return [
        {"route": route, "from_station_id": a, "to_station_id": b, "day_type": d, "hour_of_day": h, "p50_s": p50 + h}
        for d in DAY_TYPES
        for h in range(24)
    ]


def pattern(route: str, pid: str, stations: list[str], trip_count: int = 10) -> list[dict[str, Any]]:
    return [
        {
            "route": route,
            "pattern_id": pid,
            "seq": i + 1,
            "station_id": s,
            "stop_id": f"3{s}",
            "trip_count": trip_count,
            "last_station_id": stations[-1],
        }
        for i, s in enumerate(stations)
    ]


# ── which version is live ────────────────────────────────────────────────


def test_picks_newest_date_not_after_today() -> None:
    versions = [v("2026-12-08-a", "2026-12-08"), v("2026-12-10-a", "2026-12-10"), v("2026-12-09-a", "2026-12-09")]
    assert pick_live_version(versions, date(2026, 12, 10), "live") == versions[1]


def test_never_picks_a_future_preview() -> None:
    # A version dated tomorrow learned from today's data (look-ahead), so it must not go live today.
    versions = [v("2026-12-10-a", "2026-12-10"), v("2026-12-11-a", "2026-12-11")]
    assert pick_live_version(versions, date(2026, 12, 10), "live") == versions[0]


def test_same_day_tie_goes_to_the_latest_build() -> None:
    early, late = v("2026-12-10-a", "2026-12-10", hour=9), v("2026-12-10-b", "2026-12-10", hour=15)
    assert pick_live_version([late, early], date(2026, 12, 10), "live") == late


def test_a_preview_never_goes_live_even_on_its_date() -> None:
    # Built on Dec 10 for Dec 11: it saw only part of Dec 10. On Dec 11 it must still not be picked.
    preview = v("2026-12-11-a", "2026-12-11", built_on="2026-12-10")
    assert pick_live_version([preview], date(2026, 12, 11), "live") is None
    older = v("2026-12-10-a", "2026-12-10")
    assert pick_live_version([preview, older], date(2026, 12, 11), "live") == older


def test_live_skips_uncommitted_builds_unless_allowed() -> None:
    clean, dirty = v("2026-12-10-a", "2026-12-10", hour=9), v("2026-12-10-b-dirty", "2026-12-10", hour=15)
    nogit = v("2026-12-10-nogit", "2026-12-10", hour=16)
    today = date(2026, 12, 10)
    assert pick_live_version([clean, dirty, nogit], today, "live") == clean
    assert pick_live_version([clean, dirty, nogit], today, "live", allow_dirty=True) == nogit
    # Replay is practice data, so any build will do.
    replay_dirty = v("2026-12-10-b-dirty-replay", "2026-12-10")
    assert pick_live_version([replay_dirty], today, "replay") == replay_dirty


def test_chicago_today_across_midnight_utc() -> None:
    # Winter (UTC-6): 03:00 UTC Dec 10 is 21:00 Dec 9 in Chicago; 06:00 UTC is midnight Dec 10.
    assert chicago_today(datetime(2026, 12, 10, 3, 0, tzinfo=UTC)) == date(2026, 12, 9)
    assert chicago_today(datetime(2026, 12, 10, 6, 0, tzinfo=UTC)) == date(2026, 12, 10)
    # Summer (UTC-5): 04:59 UTC is still the day before.
    assert chicago_today(datetime(2026, 7, 2, 4, 59, tzinfo=UTC)) == date(2026, 7, 1)
    assert chicago_today(datetime(2026, 7, 2, 5, 0, tzinfo=UTC)) == date(2026, 7, 2)


def test_latest_builds_keeps_each_versions_newest_build() -> None:
    d = date(2026, 12, 10)
    rows = [
        {"model_version": "a", "model_date": d, "built_at": datetime(2026, 12, 10, 9, tzinfo=UTC)},
        {"model_version": "a", "model_date": d, "built_at": datetime(2026, 12, 10, 12, tzinfo=UTC)},
        {"model_version": "b", "model_date": d, "built_at": datetime(2026, 12, 10, 10)},  # no zone: read as UTC
    ]
    got = {x.model_version: x.built_at for x in latest_builds(rows)}
    assert got == {"a": datetime(2026, 12, 10, 12, tzinfo=UTC), "b": datetime(2026, 12, 10, 10, tzinfo=UTC)}


def test_live_and_replay_models_never_mix() -> None:
    live, replay = v("2026-12-10-a", "2026-12-10", hour=9), v("2026-12-10-a-replay", "2026-12-10", hour=15)
    assert pick_live_version([live, replay], date(2026, 12, 10), "live") == live
    assert pick_live_version([live, replay], date(2026, 12, 10), "replay") == replay


def test_nothing_to_publish() -> None:
    assert pick_live_version([v("2026-12-11-a", "2026-12-11")], date(2026, 12, 10), "live") is None
    assert pick_live_version([], date(2026, 12, 10), "live") is None


# ── the file ──────────────────────────────────────────────────────────────


def test_document_shape() -> None:
    rows = segment("Brn", "40360", "40380") + segment("Brn", "40380", "40460")
    doc = build_document(
        v("2026-12-10-a", "2026-12-10"), rows, pattern("Brn", "P1", ["40360", "40380", "40460"]), STOPS, T
    )
    assert doc["model_version"] == "2026-12-10-a"
    assert doc["model_date"] == "2026-12-10"
    hours = doc["segments"]["Brn"]["40360>40380"]
    assert set(hours) == set(DAY_TYPES)
    assert hours["sunday"][0] == 60.0 and hours["sunday"][23] == 83.0  # indexed by hour of day
    assert doc["patterns"] == [
        {
            "route": "Brn",
            "pattern_id": "P1",
            "trip_count": 10,
            "last_station_id": "40460",
            "stations": ["40360", "40380", "40460"],
            "stops": ["340360", "340380", "340460"],
        }
    ]
    assert doc["stop_stations"] == {"30173": "40900"}
    assert steps_without_times(doc) == 0
    json.dumps(doc)  # must serialise as plain JSON


def test_rejects_a_missing_hour() -> None:
    rows = segment("Red", "1", "2")[:-1]
    with pytest.raises(ModelInvalid, match="missing hours"):
        build_document(v("x", "2026-12-10"), rows, pattern("Red", "P", ["1", "2"]), STOPS, T)


def test_rejects_a_null_time() -> None:
    rows = segment("Red", "1", "2")
    rows[5]["p50_s"] = None
    with pytest.raises(ModelInvalid, match="null p50"):
        build_document(v("x", "2026-12-10"), rows, pattern("Red", "P", ["1", "2"]), STOPS, T)


def test_rejects_an_empty_version() -> None:
    with pytest.raises(ModelInvalid, match="no rows"):
        build_document(v("x", "2026-12-10"), [], pattern("Red", "P", ["1", "2"]), STOPS, T)


def test_rejects_a_pattern_with_a_gap() -> None:
    stops = pattern("Red", "P", ["1", "2", "3"])
    del stops[1]
    with pytest.raises(ModelInvalid, match="gaps"):
        build_document(v("x", "2026-12-10"), segment("Red", "1", "2"), stops, STOPS, T)


def test_counts_steps_the_model_has_no_time_for() -> None:
    doc = build_document(v("x", "2026-12-10"), segment("Red", "1", "2"), pattern("Red", "P", ["1", "2", "3"]), STOPS, T)
    assert steps_without_times(doc) == 1  # 2>3 is in the timetable but not in this model


# ── writing ──────────────────────────────────────────────────────────────


class FakeS3:
    def __init__(self) -> None:
        self.puts: list[tuple[str, bytes]] = []

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.puts.append((Key, Body))


def test_writes_the_model_before_the_pointer() -> None:
    doc = build_document(
        v("2026-12-10-a", "2026-12-10"), segment("Red", "1", "2"), pattern("Red", "P", ["1", "2"]), STOPS, T
    )
    s3 = FakeS3()
    write(s3, "bucket", doc, "live")  # type: ignore[arg-type]
    assert [k for k, _ in s3.puts] == [model_key("2026-12-10-a"), "model/current-live.json"]
    assert pointer_key("replay") == "model/current-replay.json"  # a replay publish can't re-point live
    pointer = json.loads(s3.puts[1][1])
    assert pointer["model_version"] == "2026-12-10-a" and pointer["key"] == "model/2026-12-10-a.json"
    assert json.loads(s3.puts[0][1]) == doc


def test_only_the_tested_version_may_be_published() -> None:
    # Tonight's build failed its tests after writing its rows: Airflow names the version that passed instead.
    passed = Version("2026-12-09-abc1234", date(2026, 12, 9), datetime(2026, 12, 9, 10, 0, tzinfo=UTC))
    failed = Version("2026-12-10-def5678", date(2026, 12, 10), datetime(2026, 12, 10, 10, 0, tzinfo=UTC))
    today = date(2026, 12, 10)
    assert pick_live_version([passed, failed], today, "live") == failed  # by the rule alone: newest
    assert pick_live_version([passed, failed], today, "live", only=passed.model_version) == passed
    # The named version still has to pass every rule (here: dated after today).
    assert pick_live_version([passed, failed], date(2026, 12, 9), "live", only=failed.model_version) is None


def test_airflow_never_moves_the_live_model_back_in_time() -> None:
    today = date(2026, 12, 11)
    assert not moves_live_back(date(2026, 12, 11), today)  # tonight's build
    assert not moves_live_back(date(2026, 12, 10), today)  # tonight's build, finished after midnight
    assert moves_live_back(date(2026, 12, 9), today)  # an old run, cleared and re-run
