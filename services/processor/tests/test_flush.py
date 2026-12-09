"""The flush order is the processor's delivery guarantee: test what happens when each step fails."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from processor.flush import Flusher

from processor.core import SeenIDs, process_batch
from processor.sinks import IcebergSink
from processor.state import States, StateStore, to_item
from tests.helpers import T0, position


class Calls:
    def __init__(self) -> None:
        self.log: list[str] = []


class FakeTable:
    def __init__(self, calls: Calls, name: str, fail: bool = False) -> None:
        self.calls, self.name, self.fail = calls, name, fail

    def schema(self) -> Any:
        from processor.tables import STATION_PASSAGES

        return STATION_PASSAGES.schema

    def append(self, _data: Any) -> None:
        if self.fail:
            raise RuntimeError(f"commit {self.name} failed")
        self.calls.log.append(f"iceberg:{self.name}")


class FakeQuarantine:
    def __init__(self, calls: Calls) -> None:
        self.calls = calls

    def flush(self, _now: Any) -> int:
        self.calls.log.append("quarantine")
        return 0


class FakeStateStore:
    def __init__(self, calls: Calls, fail: bool = False) -> None:
        self.calls, self.fail = calls, fail

    def save_dirty(self, states: States, _now: Any) -> int:
        if self.fail:
            raise RuntimeError("dynamodb down")
        self.calls.log.append("state")
        n = len(states.dirty)
        states.dirty.clear()
        return n


class FakeReader:
    def __init__(self, calls: Calls) -> None:
        self.calls = calls
        self.checkpoints: dict[str, str] = {"shardId-0": "1"}
        self.last_read = {"shardId-0": "9"}
        self.epoch, self.lag_ms = "e1", 0

    def commit(self) -> None:
        self.calls.log.append("checkpoint")
        self.checkpoints.update(self.last_read)


class FakeStatus:
    def __init__(self, calls: Calls) -> None:
        self.calls = calls
        self.saved: list[dict[str, str]] = []

    def save(self, _state: str, checkpoints: dict[str, str], *_: Any) -> None:
        self.calls.log.append("status")
        self.saved.append(dict(checkpoints))


def passage_row() -> dict[str, Any]:
    return {
        "event_id": "x" * 64, "source": "live", "route": "Red", "run_number": "812", "direction_code": "1",
        "station_id": "41400", "station_name": "S", "passed_at": T0, "uncertainty_s": 7.5,
        "last_seen_at": T0, "first_gone_at": T0, "detected_at": T0,
    }  # fmt: skip


def setup(iceberg_fail: bool = False, state_fail: bool = False):  # type: ignore[no-untyped-def]
    calls = Calls()
    sink = IcebergSink({"a": FakeTable(calls, "a"), "b": FakeTable(calls, "b", fail=iceberg_fail)})  # type: ignore[dict-item]
    sink.add("a", [passage_row()])
    sink.add("b", [passage_row()])
    states = States()
    process_batch([position("812", "41400", 0)], states, SeenIDs(), T0)
    reader, status = FakeReader(calls), FakeStatus(calls)
    f = Flusher(sink, FakeQuarantine(calls), FakeStateStore(calls, state_fail), status, reader, states)  # type: ignore[arg-type]
    return f, calls, sink, states, reader, status


def test_order_is_lake_then_state_then_checkpoint() -> None:
    f, calls, _, _, reader, status = setup()
    f.flush(T0, {})
    assert calls.log == ["iceberg:a", "iceberg:b", "quarantine", "state", "checkpoint", "status"]
    assert status.saved == [{"shardId-0": "9"}] and reader.checkpoints == {"shardId-0": "9"}


def test_iceberg_failure_writes_no_state_or_checkpoint_and_keeps_buffers() -> None:
    f, calls, sink, states, reader, _ = setup(iceberg_fail=True)
    with pytest.raises(RuntimeError):
        f.flush(T0, {})
    assert calls.log == ["iceberg:a"]  # table a committed, b failed, nothing after
    assert sink.buffers["a"] == [] and len(sink.buffers["b"]) == 1  # b retried next flush, a not repeated
    assert states.dirty and reader.checkpoints == {"shardId-0": "1"}


def test_state_failure_keeps_old_checkpoint() -> None:
    f, calls, _, states, reader, status = setup(state_fail=True)
    with pytest.raises(RuntimeError):
        f.flush(T0, {})
    assert "checkpoint" not in calls.log and not status.saved
    assert reader.checkpoints == {"shardId-0": "1"} and states.dirty


# ── StateStore against a fake DynamoDB ──────────────────────────────────


class FakeDynamo:
    def __init__(self, unprocessed_rounds: int = 0) -> None:
        self.unprocessed_rounds = unprocessed_rounds
        self.writes: list[int] = []
        self.items: list[dict[str, Any]] = []

    def batch_write_item(self, RequestItems: dict[str, list[Any]]) -> dict[str, Any]:
        reqs = next(iter(RequestItems.values()))
        self.writes.append(len(reqs))
        if self.unprocessed_rounds:
            self.unprocessed_rounds -= 1
            return {"UnprocessedItems": {"live_trains": reqs[:1]}}
        return {}

    def get_paginator(self, _name: str) -> Any:
        items = self.items

        class P:
            def paginate(self, **_: Any) -> list[dict[str, Any]]:
                return [{"Items": items}]

        return P()


def many_states(n: int) -> States:
    states = States()
    process_batch([position(str(800 + i), "41400", 0) for i in range(n)], states, SeenIDs(), T0)
    return states


def test_save_batches_by_25_and_retries_unprocessed() -> None:
    db = FakeDynamo(unprocessed_rounds=2)
    states = many_states(30)
    assert StateStore(db, "live_trains").save_dirty(states, T0) == 30  # type: ignore[arg-type]
    assert db.writes == [25, 1, 1, 5] and not states.dirty


def test_save_gives_up_after_retries_and_keeps_dirty() -> None:
    db = FakeDynamo(unprocessed_rounds=99)
    states = many_states(3)
    with pytest.raises(RuntimeError, match="unwritten"):
        StateStore(db, "live_trains").save_dirty(states, T0)  # type: ignore[arg-type]
    assert len(states.dirty) == 3


def test_load_skips_rows_past_their_ttl() -> None:
    states = many_states(2)
    a, b = list(states.trains.values())
    db = FakeDynamo()
    db.items = [to_item(a, T0), to_item(b, T0 - timedelta(hours=25))]
    loaded = StateStore(db, "live_trains").load(T0)  # type: ignore[arg-type]
    assert set(loaded.trains) == {a.key}
