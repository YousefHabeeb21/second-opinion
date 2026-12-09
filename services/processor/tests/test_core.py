from datetime import timedelta

from processor.core import MAX_PASSAGE_GAP, SeenIDs, process_batch
from processor.state import States, from_item, to_item
from tests.helpers import T0, at, position, prediction

LIVE_812 = ("live", "Red", "812")


def run(records: list[bytes], states: States | None = None, seen: SeenIDs | None = None):  # type: ignore[no-untyped-def]
    states = states if states is not None else States()
    seen = seen if seen is not None else SeenIDs()
    return process_batch(records, states, seen, at(10_000)), states


def test_passage_is_midpoint_of_reading_times() -> None:
    # Readings at 0 and 30 s show 41400 next; at 60 s it shows 41000. Passed between 30 and 60: 45 +/- 15.
    res, states = run([position("812", "41400", 0), position("812", "41400", 30), position("812", "41000", 60)])
    assert len(res.passages) == 1
    p = res.passages[0]
    assert p["station_id"] == "41400"
    assert p["passed_at"] == at(45)
    assert p["uncertainty_s"] == 15
    assert states.trains[LIVE_812].next_station_id == "41000"
    assert states.trains[LIVE_812].last_passed_station_id == "41400"


def test_duplicates_are_dropped() -> None:
    r = position("812", "41400", 0)
    res, _ = run([r, r, prediction("812", "40380", 0), prediction("812", "40380", 0)])
    assert res.duplicates == 2
    assert len(res.positions) == 1 and len(res.predictions) == 1


def test_duplicates_across_batches() -> None:
    seen, states = SeenIDs(), States()
    run([position("812", "41400", 0)], states, seen)
    res, _ = run([position("812", "41400", 0)], states, seen)
    assert res.duplicates == 1 and not res.positions


def test_shuffled_batch_gives_same_passages() -> None:
    readings = [position("812", "41400", 0), position("812", "41400", 30), position("812", "41000", 60)]
    ordered, _ = run(readings)
    shuffled, _ = run([readings[2], readings[0], readings[1]])
    assert [p["passed_at"] for p in shuffled.passages] == [p["passed_at"] for p in ordered.passages]


def test_late_reading_does_not_move_train_backwards() -> None:
    states = States()
    run([position("812", "41400", 0), position("812", "41000", 30)], states)
    # A reading from t=10 (still showing 41400) arrives late, in a later batch.
    res, _ = run([position("812", "41400", 10)], states)
    assert res.stale == 1 and not res.passages
    assert len(res.positions) == 1  # still kept as history
    assert states.trains[LIVE_812].next_station_id == "41000"


def test_long_gap_skips_the_passage() -> None:
    gap = MAX_PASSAGE_GAP.total_seconds() + 1
    res, states = run([position("812", "41400", 0), position("812", "41000", gap)])
    assert not res.passages and res.passages_skipped_gap == 1
    assert states.trains[LIVE_812].next_station_id == "41000"


def test_glitch_back_to_passed_station_is_ignored() -> None:
    res, _states = run(
        [
            position("812", "41400", 0),
            position("812", "41000", 30),  # passed 41400
            position("812", "41400", 45),  # glitch: points back, same direction
            position("812", "41000", 60),
            position("812", "40560", 90),  # carries on, passes 41000
        ]
    )
    assert res.glitches == 1
    assert [p["station_id"] for p in res.passages] == ["41400", "41000"]
    assert res.passages[1]["passed_at"] == at(75)  # since = 60 (last reading showing 41000), not 45


def test_terminal_turnaround_is_a_passage() -> None:
    # Arrives at Howard (40900), turns around: direction changes and next is the station it just passed.
    res, _ = run(
        [
            position("812", "41190", 0),
            position("812", "40900", 30, direction="1"),
            position("812", "41190", 60, direction="5"),
        ]
    )
    assert [p["station_id"] for p in res.passages] == ["41190", "40900"]


def test_trains_are_independent() -> None:
    res, _ = run(
        [
            position("812", "41400", 0),
            position("813", "41000", 0, route="Blue"),
            position("812", "41000", 30),
            position("813", "41000", 30, route="Blue"),
        ]
    )
    assert [(p["route"], p["station_id"]) for p in res.passages] == [("Red", "41400")]


def test_bad_records_are_quarantined_and_the_rest_processed() -> None:
    res, _ = run([b"garbage", position("812", "41400", 0), position("812", "", 30)])
    assert len(res.quarantined) == 2 and len(res.positions) == 1
    assert "not JSON" in res.quarantined[0].reason


def test_passage_ids_are_deterministic() -> None:
    readings = [position("812", "41400", 0), position("812", "41000", 30)]
    a, _ = run(readings)
    b, _ = run(readings)
    assert a.passages[0]["event_id"] == b.passages[0]["event_id"]


def test_restart_from_saved_state_detects_the_same_passages() -> None:
    """PLAN.md C11 P2: a processor restart keeps arrival detection working."""
    readings = [
        position("812", s, t) for s, t in [("41400", 0), ("41400", 30), ("41000", 60), ("41000", 90), ("40560", 120)]
    ]

    continuous, _ = run(readings)

    # First "process" handles 3 readings, saves state to a DynamoDB item, and dies.
    first_states = States()
    first, _ = run(readings[:3], first_states)
    items = [to_item(s, T0) for s in first_states.trains.values()]
    # Second process loads the state from those items (fresh dedupe memory) and continues.
    restored = States(trains={s.key: s for s in map(from_item, items)})
    second, _ = run(readings[3:], restored)

    assert [p["event_id"] for p in first.passages + second.passages] == [p["event_id"] for p in continuous.passages]


def test_state_item_round_trip_keeps_times_exact() -> None:
    _, states = run([position("812", "41400", 0), position("812", "41000", 30.5)])
    s = states.trains[LIVE_812]
    back = from_item(to_item(s, T0))
    assert back == s
    assert int(to_item(s, T0)["expires_at"]["N"]) == int((T0 + timedelta(hours=24)).timestamp())


def test_replay_never_touches_live_state() -> None:
    """A `make replay` during the real-data run must not move live trains or mix their passages."""
    res, states = run(
        [
            position("812", "41400", 0),
            position("812", "41000", 20, source="replay"),  # same run, newer time, but from a replay
            position("812", "41400", 30),
            position("812", "41000", 60),
        ]
    )
    assert [(p["source"], p["station_id"], p["passed_at"]) for p in res.passages] == [("live", "41400", at(45))]
    assert {k[0] for k in states.trains} == {"live", "replay"}


def test_live_and_replay_rows_get_separate_dynamo_keys() -> None:
    _, states = run([position("812", "41400", 0), position("812", "41400", 1, source="replay")])
    keys = sorted(to_item(s, T0)["run_number"]["S"] for s in states.trains.values())
    assert keys == ["812", "812@replay"]
    assert {from_item(to_item(s, T0)).key for s in states.trains.values()} == set(states.trains)


def test_prune_uses_cta_time_per_source() -> None:
    _, states = run(
        [
            position("812", "41400", 0),
            position("900", "41400", 20 * 60),  # 812 idle 20 min
            position("700", "41400", -86_400, source="replay"),  # old replay data, alone
        ]
    )
    assert states.prune() == 1
    assert set(states.trains) == {("live", "Red", "900"), ("replay", "Red", "700")}
