from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from processor.core import BatchResult
from processor.live import LiveView, health_doc
from processor.sinks import LiveSnapshotSink
from processor.status import _plain

NOW = datetime(2026, 12, 10, 18, 0, tzinfo=UTC)


def s(seconds: float) -> datetime:
    return NOW + timedelta(seconds=seconds)


def cta(station: str, stop: str, run: str, eta: float, polled: float = 0, **over: Any) -> dict[str, Any]:
    return {
        "source": "live", "station_id": station, "stop_id": stop, "route": "Brn", "run_number": run,
        "arrival_at": s(eta), "polled_at": s(polled), "is_scheduled": False, "is_delayed": False,
        "destination_name": "Kimball", **over,
    }  # fmt: skip


def ours(station: str, stop: str, run: str, eta: float, made: float = 0, **over: Any) -> dict[str, Any]:
    return {
        "source": "live", "station_id": station, "stop_id": stop, "route": "Brn", "run_number": run,
        "eta": s(eta), "made_at": s(made), "model_version": "2026-12-10-abc", **over,
    }  # fmt: skip


def position(run: str, polled: float = 0, **over: Any) -> dict[str, Any]:
    return {
        "source": "live", "route": "Brn", "run_number": run, "predicted_at": s(polled - 5), "polled_at": s(polled),
        "lat": 41.9, "lon": -87.6, "heading": 90, "next_station_id": "40460", "next_station_name": "Merchandise Mart",
        "destination_name": "Kimball", "is_delayed": False, **over,
    }  # fmt: skip


def view(**rows: Any) -> LiveView:
    v = LiveView("live")
    v.add(BatchResult(**rows))
    return v


def board(v: LiveView, now: datetime = NOW) -> dict[str, list[dict[str, Any]]]:
    stations: dict[str, list[dict[str, Any]]] = v.boards_doc(now)["stations"]
    return stations


def test_cta_and_ours_side_by_side_per_platform() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 300)], model_predictions=[ours("40460", "30091", "424", 240)])
    (row,) = board(v)["40460"]
    assert row["cta_eta"] == "2026-12-10T18:05:00Z" and row["so_eta"] == "2026-12-10T18:04:00Z"
    assert row["destination"] == "Kimball" and row["stop_id"] == "30091"


def test_two_visits_are_two_rows_soonest_first() -> None:
    v = view(
        predictions=[cta("40460", "30090", "424", 1200), cta("40460", "30091", "424", 300)],
        model_predictions=[ours("40460", "30091", "424", 240)],
    )
    assert [r["stop_id"] for r in board(v)["40460"]] == ["30091", "30090"]


def test_the_newest_answer_wins_even_if_batches_arrive_out_of_order() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 300, polled=60)])
    v.add(BatchResult(predictions=[cta("40460", "30091", "424", 999, polled=0)]))
    assert board(v, s(60))["40460"][0]["cta_eta"] == "2026-12-10T18:05:00Z"


def test_stale_etas_are_hidden() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 900)], model_predictions=[ours("40460", "30091", "424", 900)])
    (row,) = board(v, s(90))["40460"]  # ours is 90 s old (> 1 min), CTA's is fine (< 3 min)
    assert row["so_eta"] is None and row["cta_eta"] is not None
    assert board(v, s(200)) == {}  # both stale: the row goes


def test_a_passage_clears_that_visit_but_not_the_next_one() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 300), cta("40460", "30090", "424", 1200)])
    v.add(
        BatchResult(
            passages=[
                {"source": "live", "station_id": "40460", "route": "Brn", "run_number": "424", "passed_at": s(290)}
            ]
        )
    )
    assert [r["stop_id"] for r in board(v)["40460"]] == ["30090"]


def test_an_overdue_train_drops_off_after_a_minute() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 60, polled=0)])
    assert board(v, s(110))  # 50 s overdue: still shown
    assert board(v, s(130)) == {}  # 70 s overdue


def test_other_source_is_ignored() -> None:
    v = view(
        predictions=[cta("40460", "30091", "424", 300, source="replay")],
        positions=[position("424", source="replay")],
    )
    assert board(v) == {} and v.trains_doc(NOW)["trains"] == []


def test_schedule_only_predictions_are_flagged() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 300, is_scheduled=True)])
    assert board(v)["40460"][0]["cta_is_scheduled"] is True


def test_trains_doc_has_each_trains_latest_reading_and_drops_silent_ones() -> None:
    v = view(positions=[position("424", 0, lat=41.0), position("424", 30, lat=42.0), position("425", -400)])
    doc = v.trains_doc(s(30))
    assert [(t["run"], t["lat"]) for t in doc["trains"]] == [("424", 42.0)]  # 425: silent for > 5 min
    assert doc["generated_at"] == "2026-12-10T18:00:30Z"


def test_prune_keeps_memory_flat() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 60)], positions=[position("424")])
    v.prune(s(3600))
    assert v.board == {} and v.trains == {}


def test_health_doc() -> None:
    ingest = {"last_poll_at": "2026-12-10T17:59:50Z", "state": "running", "calls_today": 9702, "call_budget": 100000}
    doc = health_doc(NOW, ingest, 1500, "2026-12-10-abc", "2026-12-10T09:00:00+00:00")
    assert doc["calls_today"] == 9702 and doc["processor_lag_s"] == 1.5 and doc["model_version"] == "2026-12-10-abc"
    json.dumps(doc)
    assert health_doc(NOW, None, None, None, None)["ingest_last_poll"] is None  # ingest row unreadable


def test_health_doc_shows_the_last_nightly_build() -> None:
    nightly = {
        "component": "nightly_build",
        "state": "ok",
        "service_date": "2026-12-11",
        "finished_at": "2026-12-11T10:40:00Z",
        "model_version": "2026-12-11-abc1234",
    }
    doc = health_doc(NOW, None, None, None, None, nightly)
    assert doc["last_nightly_build"] == {
        "state": "ok",
        "service_date": "2026-12-11",
        "finished_at": "2026-12-11T10:40:00Z",
        "model_version": "2026-12-11-abc1234",
    }
    assert health_doc(NOW, None, None, None, None)["last_nightly_build"] is None  # never run yet
    gtfs = {"state": "failed", "service_date": "2026-12-11", "finished_at": "2026-12-11T10:05:00Z"}
    assert health_doc(NOW, None, None, None, None, None, gtfs)["last_gtfs_refresh"] == gtfs


def test_dynamodb_numbers_become_plain() -> None:
    assert _plain(Decimal("9702")) == 9702 and isinstance(_plain(Decimal("9702")), int)
    assert _plain(Decimal("1.5")) == 1.5 and _plain("x") == "x"


class FakeS3:
    def __init__(self) -> None:
        self.puts: list[dict[str, Any]] = []

    def put_object(self, **kw: Any) -> None:
        self.puts.append(kw)


def test_sink_writes_three_public_files_with_short_caching() -> None:
    s3 = FakeS3()
    LiveSnapshotSink(s3, "serving").write({"trains": {}, "boards": {}, "health": {}})  # type: ignore[arg-type]
    assert [p["Key"] for p in s3.puts] == ["live/trains.json", "live/boards.json", "live/health.json"]
    assert all(p["CacheControl"] == "public, max-age=5" and p["ContentType"] == "application/json" for p in s3.puts)


# ── review fixes (P4 step 3) ──────────────────────────────────────────────


def passage(station: str, run: str, at_s: float) -> dict[str, Any]:
    return {"source": "live", "station_id": station, "route": "Brn", "run_number": run, "passed_at": s(at_s)}


def test_replay_uses_its_own_clock() -> None:
    # Replayed rows keep the recording's times (weeks ago). Against the wall clock they'd all be stale.
    v = LiveView("replay")
    old = -30 * 86400  # a month ago
    v.add(BatchResult(predictions=[cta("40460", "30091", "424", old + 300, polled=old, source="replay")]))
    v.add(BatchResult(positions=[position("424", old, source="replay")]))
    doc = v.boards_doc(NOW)
    assert doc["generated_at"] == "2026-12-10T18:00:00Z" and doc["as_of"] == "2026-11-10T18:00:00Z"
    assert doc["stations"]["40460"][0]["cta_eta"] == "2026-11-10T18:05:00Z"
    assert len(v.trains_doc(NOW)["trains"]) == 1
    v.prune(NOW)  # pruning uses the replay clock too
    assert v.board and v.trains


def test_live_uses_the_wall_clock() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 300)])
    assert v.boards_doc(s(3600))["as_of"] == "2026-12-10T19:00:00Z" and board(v, s(3600)) == {}


def test_a_late_train_is_cleared_when_it_passes() -> None:
    # CTA said 18:01, the train passed at 18:03 (late): the row still goes.
    v = view(predictions=[cta("40460", "30091", "424", 60)])
    v.add(BatchResult(passages=[passage("40460", "424", 180)]))
    assert board(v, s(100)) == {}


def test_a_cta_poll_just_after_the_passage_does_not_bring_the_visit_back() -> None:
    v = view(predictions=[cta("40460", "30091", "424", 60)])
    v.add(BatchResult(passages=[passage("40460", "424", 50)]))
    v.add(BatchResult(predictions=[cta("40460", "30091", "424", 70, polled=55)]))  # "Due", polled after it passed
    assert board(v, s(60)) == {}
    v.add(BatchResult(predictions=[cta("40460", "30090", "424", 1000, polled=60)]))  # its second visit, later
    assert [r["stop_id"] for r in board(v, s(60))["40460"]] == ["30090"]


class FakeDynamo:
    def __init__(self, item: dict[str, Any] | None) -> None:
        self.item = item

    def get_item(self, **kw: Any) -> dict[str, Any]:
        return {"Item": self.item} if self.item else {}


def test_status_read_returns_plain_values() -> None:
    from processor.status import StatusStore

    item = {"component": {"S": "ingest"}, "calls_today": {"N": "9702"}, "last_poll_at": {"S": "2026-12-10T17:59:50Z"}}
    row = StatusStore(FakeDynamo(item), "pipeline_status").read("ingest")  # type: ignore[arg-type]
    assert row == {"component": "ingest", "calls_today": 9702, "last_poll_at": "2026-12-10T17:59:50Z"}
    assert StatusStore(FakeDynamo(None), "pipeline_status").read("ingest") is None  # type: ignore[arg-type]
