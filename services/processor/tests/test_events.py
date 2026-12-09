import json

import pytest

from processor.events import CtaPrediction, InvalidEvent, TrainPosition, parse
from tests.helpers import position, prediction


def test_parses_both_event_types() -> None:
    assert isinstance(parse(position("812", "41400", 0)), TrainPosition)
    assert isinstance(parse(prediction("812", "40380", 0)), CtaPrediction)


def test_accepts_go_nanosecond_timestamps() -> None:
    # Go's time.Time marshals with up to 9 fractional digits.
    raw = json.loads(position("812", "41400", 0))
    raw["emitted_at"] = "2026-12-09T00:25:09.150640553Z"
    ev = parse(json.dumps(raw).encode())
    assert ev.emitted_at.microsecond == 150640


def test_null_position_is_allowed() -> None:
    ev = parse(position("812", "41400", 0, lat=None, lon=None, heading=None))
    assert isinstance(ev, TrainPosition)
    assert ev.lat is None


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b"not json", "not JSON"),
        (b"[1,2]", "not a JSON object"),
        (json.dumps({"type": "weather", "schema_version": 1}).encode(), "type"),
        (position("812", "41400", 0, schema_version=2), "schema_version"),
        (position("812", "", 0), "next_station_id"),
        (position("812", "41400", 0, route="Silver"), "route"),
        (position("812", "41400", 0, lat=123.0), "lat"),
        (position("812", "41400", 0, predicted_at="2026-12-08T17:00:00"), "predicted_at"),  # no timezone
    ],
)
def test_rejects_bad_events_with_a_reason(raw: bytes, reason: str) -> None:
    with pytest.raises(InvalidEvent, match=reason):
        parse(raw)
