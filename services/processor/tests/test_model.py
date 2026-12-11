from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from processor.core import Predictor, SeenIDs, process_batch
from processor.model import Model, ModelRejected, ModelStore, check
from processor.modelfile import DAY_TYPES
from processor.state import States
from tests.helpers import at, iso, position

# A line A -> B -> C -> D -> E (main pattern) and a short turn A -> B -> X ending at X.
A, B, C, D, E, X = "41000", "41010", "41020", "41030", "41040", "41090"
SCORED = frozenset({C, D, X})
HORIZON = timedelta(minutes=15)
# T0 (tests/helpers.py) is Tue 2026-12-08 23:00 UTC = 17:00 in Chicago: weekday, hour 17.
HOUR = 17


def times(seconds: float, *, at_hour: float | None = None) -> dict[str, list[float]]:
    """Every day type and hour takes `seconds`, except weekday HOUR, which takes at_hour if given."""
    out = {d: [seconds] * 24 for d in DAY_TYPES}
    if at_hour is not None:
        out["weekday"][HOUR] = at_hour
    return out


def doc(**over: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "format_version": 1,
        "model_version": "2026-12-08-abc1234",
        "model_date": "2026-12-08",
        "built_at": "2026-12-08T09:00:00+00:00",
        "published_at": "2026-12-08T09:05:00+00:00",
        "day_types": list(DAY_TYPES),
        "segments": {
            "Red": {
                f"{A}>{B}": times(999, at_hour=60),
                f"{B}>{C}": times(60),
                f"{C}>{D}": times(120),
                f"{D}>{E}": times(600),
                f"{B}>{X}": times(30),
            }
        },
        "patterns": [
            {
                "route": "Red",
                "pattern_id": "MAIN",
                "trip_count": 100,
                "last_station_id": E,
                "stations": [A, B, C, D, E],
                "stops": ["3A", "3B", "3C", "3D", "3E"],
            },
            {
                "route": "Red",
                "pattern_id": "SHORT",
                "trip_count": 5,
                "last_station_id": X,
                "stations": [A, B, X],
                "stops": ["3A", "3B2", "3X"],
            },
        ],
        "stop_stations": {"30900": X, "30400": E},
    }
    d.update(over)
    return d


def predictor(model: Model | None = None) -> Predictor:
    return Predictor(model or Model(doc()), "live", SCORED, HORIZON)


def run(records: list[bytes], states: States | None = None, seen: SeenIDs | None = None, p: Predictor | None = None):  # type: ignore[no-untyped-def]
    states = states if states is not None else States()
    seen = seen if seen is not None else SeenIDs()
    return process_batch(records, states, seen, at(10_000), p or predictor()), states


def passed_a(t: float = 30, **extra: Any) -> list[bytes]:
    """Readings that show the train passing A at 15 s (midpoint of 0 and 30), now heading to B."""
    return [position("812", A, 0, **extra), position("812", B, t, **extra)]


# ── the ETA formula ───────────────────────────────────────────────────────


def test_eta_adds_up_the_stretches_ahead() -> None:
    res, _ = run(passed_a())
    # Passed A at 15 s; A->B takes 60 s at 17:00 on a weekday, so B at 75 s (reading at 30 s, 45 s left).
    # C = 75 + 60 = 135 s, D = 135 + 120 = 255 s. B and E aren't scored stations.
    got = {r["station_id"]: r["eta"] for r in res.model_predictions}
    assert got == {C: at(135), D: at(255)}
    row = res.model_predictions[0]
    assert row["made_at"] == at(35)  # the poll that brought the reading (helpers: polled 5 s after)
    assert row["reading_at"] == at(30)
    assert row["from_station_id"] == A and row["from_passed_at"] == at(15)
    assert row["model_version"] == "2026-12-08-abc1234"
    assert {r["station_id"]: r["stop_id"] for r in res.model_predictions} == {C: "3C", D: "3D"}


def test_a_round_trip_predicts_the_right_visit() -> None:
    # A loop line: out A -> B -> C -> B' -> A' where B and A are visited again on other platforms.
    loop = doc(
        segments={"Red": {f"{A}>{B}": times(60), f"{B}>{C}": times(60), f"{C}>{B}": times(60), f"{B}>{A}": times(60)}},
        patterns=[
            {
                "route": "Red",
                "pattern_id": "LOOP",
                "trip_count": 10,
                "last_station_id": A,
                "stations": [A, B, C, B, A],
                "stops": ["3A-in", "3B-in", "3C", "3B-out", "3A-out"],
            }
        ],
    )
    p = Predictor(Model(loop), "live", frozenset({B}), HORIZON)
    # Heading in (A -> B): both visits of B are ahead, each on its own platform (like CTA's predictions).
    res, _ = run(passed_a(next_stop_id="3B-in"), p=p)
    assert [(r["stop_id"], r["eta"]) for r in res.model_predictions] == [("3B-in", at(75)), ("3B-out", at(195))]
    # Coming back (C -> B): the second visit, on the outbound platform.
    res, _ = run([position("812", C, 0), position("812", B, 30, next_stop_id="3B-out")], p=p)
    assert [r["stop_id"] for r in res.model_predictions] == ["3B-out"]


def test_the_reported_platform_picks_between_patterns() -> None:
    # A->B is in both patterns, and the destination is unknown. The train says it's heading to B's
    # platform "3B2", which only the short turn uses, so it follows the short turn.
    res, _ = run(passed_a(destination_stop_id="0", next_stop_id="3B2"))
    assert {r["station_id"] for r in res.model_predictions} == {X}


def test_uses_the_chicago_hour_the_train_starts_each_stretch() -> None:
    # 999 s is every other hour's A->B time: if the hour were read in UTC (23:00) the ETA would use it.
    res, _ = run(passed_a())
    assert min(r["eta"] for r in res.model_predictions) == at(135)


def test_a_late_train_still_has_at_least_15_seconds_left() -> None:
    # Reading at 100 s: it's been 85 s since A, longer than the 60 s typical, so B = now + 15 s.
    res, _ = run([position("812", A, 0), position("812", B, 30), position("812", B, 100)])
    eta_c = {r["station_id"]: r["eta"] for r in res.model_predictions if r["reading_at"] == at(100)}[C]
    assert eta_c == at(100 + 15 + 60)


def test_stops_at_the_horizon() -> None:
    m = Model(doc(segments={"Red": {f"{A}>{B}": times(60), f"{B}>{C}": times(60), f"{C}>{D}": times(900)}}))
    res, _ = run(passed_a(), p=predictor(m))
    assert {r["station_id"] for r in res.model_predictions} == {C}  # D would be ~17 min away


def test_destination_picks_the_pattern() -> None:
    # A->B is in both patterns. Heading to X's platform: the short turn, so X is predicted, not C/D.
    res, _ = run(passed_a(destination_stop_id="30900"))
    assert {r["station_id"] for r in res.model_predictions} == {X}
    # Unknown destination (CTA sends "0"): the most common pattern.
    res, _ = run(passed_a(destination_stop_id="0"))
    assert {r["station_id"] for r in res.model_predictions} == {C, D}


# ── when it doesn't predict ───────────────────────────────────────────────


def test_no_prediction_before_the_first_passage() -> None:
    res, _ = run([position("812", A, 0)])
    assert res.model_predictions == [] and res.not_predicted == {"no_last_passage": 1}


def test_no_prediction_when_the_step_is_not_in_any_pattern() -> None:
    # Passed C, now heading to A: backwards, not a step of any pattern.
    res, _ = run([position("812", C, 0), position("812", A, 30)])
    assert res.model_predictions == [] and res.not_predicted["no_path"] == 1


def test_no_prediction_when_the_model_lacks_the_stretch() -> None:
    m = Model(doc(segments={"Red": {f"{B}>{C}": times(60)}}))
    res, _ = run(passed_a(), p=predictor(m))
    assert res.not_predicted["no_time"] == 1


def test_other_sources_trains_are_not_predicted() -> None:
    res, _ = run(passed_a(source="replay"))
    assert res.model_predictions == [] and res.not_predicted == {}


def test_without_a_model_nothing_is_predicted() -> None:
    res = process_batch(passed_a(), States(), SeenIDs(), at(10_000), None)
    assert res.model_predictions == [] and len(res.passages) == 1  # passages still detected


# ── repeats and old readings ──────────────────────────────────────────────


def test_a_repeat_poll_predicts_again_with_its_own_poll_time() -> None:
    # The same CTA reading polled again 15 s later: still the latest, so there is a prediction at that poll too.
    states, seen = States(), SeenIDs()
    run(passed_a(), states, seen)
    res, _ = run([position("812", B, 30, polled_at=iso(at(50)))], states, seen)
    assert res.duplicates == 1 and res.positions == []
    assert {r["made_at"] for r in res.model_predictions} == {at(50)}
    assert {r["station_id"]: r["eta"] for r in res.model_predictions} == {C: at(135), D: at(255)}


def test_an_old_reading_never_predicts_with_newer_knowledge() -> None:
    states, seen = States(), SeenIDs()
    run([*passed_a(), position("812", C, 90)], states, seen)  # now past B
    res, _ = run([position("812", B, 30, polled_at=iso(at(60)))], states, seen)  # a late repeat of the 30 s reading
    assert res.model_predictions == []


def test_readings_in_one_batch_each_use_the_state_at_their_time() -> None:
    # Backlog: three readings in one batch. The 30 s reading must not know about the passage of B at 60 s.
    res, _ = run([*passed_a(), position("812", C, 90)])
    by_reading = {(r["reading_at"], r["station_id"]): r for r in res.model_predictions}
    assert by_reading[(at(30), C)]["from_station_id"] == A
    assert by_reading[(at(90), C)]["from_station_id"] == B


def test_prediction_ids_are_stable() -> None:
    a, _ = run(passed_a())
    b, _ = run(passed_a())
    assert [r["event_id"] for r in a.model_predictions] == [r["event_id"] for r in b.model_predictions]


# ── which model files are refused ─────────────────────────────────────────

NOW = datetime(2026, 12, 8, 18, tzinfo=UTC)  # noon in Chicago on the model's date


def test_check_accepts_todays_live_model() -> None:
    check(Model(doc()), "live", NOW)


@pytest.mark.parametrize(
    ("over", "source", "why"),
    [
        ({"model_version": "2026-12-08-abc1234-replay"}, "live", "not a live model"),
        ({}, "replay", "not a replay model"),
        ({"model_date": "2026-12-09", "model_version": "2026-12-09-abc"}, "live", "after today"),
        ({"built_at": "2026-12-08T03:00:00+00:00"}, "live", "preview"),  # 21:00 Dec 7 in Chicago
    ],
)
def test_check_refuses(over: dict[str, Any], source: str, why: str) -> None:
    with pytest.raises(ModelRejected, match=why):
        check(Model(doc(**over)), source, NOW)


def test_unknown_format_is_refused() -> None:
    with pytest.raises(ModelRejected, match="format_version"):
        Model(doc(format_version=2))


# ── loading from S3 ───────────────────────────────────────────────────────


class NoSuchKey(Exception):
    pass


class FakeS3:
    class exceptions:  # boto3's shape: client.exceptions.NoSuchKey
        NoSuchKey = NoSuchKey

    def __init__(self, files: dict[str, Any]) -> None:
        self.files = files
        self.gets = 0

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.gets += 1
        if Key not in self.files:
            raise NoSuchKey(Key)
        body = self.files[Key]

        class Body:
            def read(self) -> bytes:
                return body if isinstance(body, bytes) else json.dumps(body).encode()

        return {"Body": Body()}


def store(files: dict[str, Any]) -> tuple[ModelStore, FakeS3]:
    s3 = FakeS3(files)
    return ModelStore(s3, "bucket", "live", timedelta(minutes=60)), s3  # type: ignore[arg-type]


POINTER = {
    "model_version": "2026-12-08-abc1234",
    "key": "model/2026-12-08-abc1234.json",
    "published_at": "2026-12-08T09:05:00+00:00",
}


def test_store_loads_then_waits_for_the_refresh_interval() -> None:
    st, s3 = store({"model/current-live.json": POINTER, "model/2026-12-08-abc1234.json": doc()})
    m = st.refresh(NOW)
    assert m is not None and m.version == "2026-12-08-abc1234"
    st.refresh(NOW + timedelta(minutes=30))
    assert s3.gets == 2  # pointer + model, nothing more until the interval passes
    st.refresh(NOW + timedelta(minutes=61))
    assert s3.gets == 3  # pointer only: same version, so the model isn't downloaded again


def test_store_without_a_model_predicts_nothing() -> None:
    st, _ = store({})
    assert st.refresh(NOW) is None


def test_store_keeps_the_old_model_when_the_new_one_is_bad() -> None:
    files: dict[str, Any] = {"model/current-live.json": POINTER, "model/2026-12-08-abc1234.json": doc()}
    st, _ = store(files)
    st.refresh(NOW)
    files["model/current-live.json"] = {"model_version": "2026-12-08-new", "key": "model/new.json"}
    files["model/new.json"] = b"{not json"
    m = st.refresh(NOW + timedelta(minutes=61))
    assert m is not None and m.version == "2026-12-08-abc1234"


# ── review fixes (P4 step 2) ──────────────────────────────────────────────


def test_a_backlog_reading_is_not_predicted_with_a_model_that_learned_from_its_day() -> None:
    # Catching up after downtime: the reading is from Dec 8 (Chicago), the model is dated Dec 9, so its
    # 28-day window includes Dec 8. Using it would be look-ahead.
    m = Model(doc(model_date="2026-12-09", model_version="2026-12-09-abc1234"))
    res, _ = run(passed_a(), p=predictor(m))
    assert res.model_predictions == [] and res.not_predicted["model_newer_than_reading"] == 2


def test_after_a_restart_the_latest_reading_is_still_current() -> None:
    # State came back from DynamoDB but the id memory is empty: the same reading polled again is not stale.
    _, states = run(passed_a())
    res, _ = run([position("812", B, 30, polled_at=iso(at(50)))], states, SeenIDs())
    assert res.stale == 0 and {r["made_at"] for r in res.model_predictions} == {at(50)}


def test_the_next_platform_comes_from_the_train() -> None:
    m = Model(doc())
    p = Predictor(m, "live", frozenset({B}), HORIZON)
    res, _ = run(passed_a(next_stop_id="3B-actual"), p=p)
    assert [r["stop_id"] for r in res.model_predictions] == ["3B-actual"]


@pytest.mark.parametrize(
    "broken",
    [
        {"segments": {"Red": {f"{A}>{B}": {"weekday": [60] * 23, "saturday": [60] * 24, "sunday": [60] * 24}}}},
        {"segments": {"Red": {f"{A}>{B}": {"weekday": [60] * 24, "saturday": [60] * 24}}}},
        {"segments": {"Red": {f"{A}>{B}": {d: [None] * 24 for d in DAY_TYPES}}}},
        {
            "patterns": [
                {
                    "route": "Red",
                    "pattern_id": "P",
                    "trip_count": 1,
                    "last_station_id": B,
                    "stations": [A, B],
                    "stops": ["3A"],
                }
            ]
        },
        {"stop_stations": None},
    ],
)
def test_a_malformed_file_is_refused_not_crashed_on(broken: dict[str, Any]) -> None:
    with pytest.raises(ModelRejected):
        Model(doc(**broken))


def test_store_retries_a_minute_after_a_failure() -> None:
    files: dict[str, Any] = {}
    st, _ = store(files)
    assert st.refresh(NOW) is None
    files.update({"model/current-live.json": POINTER, "model/2026-12-08-abc1234.json": doc()})
    assert st.refresh(NOW + timedelta(seconds=30)) is None  # too soon
    m = st.refresh(NOW + timedelta(minutes=1))
    assert m is not None and m.version == "2026-12-08-abc1234"


# ── review fixes (P4 wrap-up) ─────────────────────────────────────────────


def test_a_replay_reading_is_not_predicted_with_a_model_built_after_the_recording() -> None:
    # Replay keeps the recording's dates (Dec 8 here); a replay model dated Dec 9 learned from Dec 8.
    m = Model(doc(model_date="2026-12-09", model_version="2026-12-09-abc1234-replay"))
    res, _ = run(passed_a(source="replay"), p=Predictor(m, "replay", SCORED, HORIZON))
    assert res.model_predictions == [] and res.not_predicted["model_newer_than_reading"] == 2


def test_store_reloads_a_same_version_republished() -> None:
    files: dict[str, Any] = {"model/current-live.json": POINTER, "model/2026-12-08-abc1234.json": doc()}
    st, _ = store(files)
    st.refresh(NOW)
    files["model/current-live.json"] = {**POINTER, "published_at": "2026-12-08T11:00:00+00:00"}
    files["model/2026-12-08-abc1234.json"] = doc(published_at="2026-12-08T11:00:00+00:00")
    m = st.refresh(NOW + timedelta(minutes=61))
    assert m is not None and m.published_at == "2026-12-08T11:00:00+00:00"
