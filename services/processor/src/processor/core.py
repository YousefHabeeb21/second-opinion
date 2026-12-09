"""The processor's logic, with no AWS calls: most tests target this module (PLAN.md C6.2).

process_batch() takes raw Kinesis records and the current train state, and returns the rows to write.

Passage detection (PLAN.md C4): a train has passed station S when its readings stop showing S as its
next station. passed_at is the midpoint between CTA's reading time (predicted_at) of the last reading
still showing S and the first reading that doesn't, so the uncertainty is half that gap.
"""

from __future__ import annotations

import hashlib
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from processor.events import CtaPrediction, InvalidEvent, TrainPosition, parse
from processor.state import States, TrainState

# If the readings either side of a passage are further apart than this (the train vanished from the
# feed, or the processor was down), the midpoint is too vague to score against: skip the passage.
MAX_PASSAGE_GAP = timedelta(minutes=2)

# How many event_ids to remember for dedupe. ~1 hour of traffic; older duplicates are caught by the
# stale-reading check (positions) and by event_id dedupe in dbt (everything).
DEDUPE_CAPACITY = 200_000


class SeenIDs:
    """Remembers the most recent event_ids (oldest forgotten first)."""

    def __init__(self, capacity: int = DEDUPE_CAPACITY) -> None:
        self.capacity = capacity
        self._ids: OrderedDict[str, None] = OrderedDict()

    def check_and_add(self, event_id: str) -> bool:
        """True if this id is new."""
        if event_id in self._ids:
            return False
        self._ids[event_id] = None
        if len(self._ids) > self.capacity:
            self._ids.popitem(last=False)
        return True


@dataclass
class Quarantined:
    reason: str
    raw: bytes


@dataclass
class BatchResult:
    positions: list[dict[str, Any]] = field(default_factory=list)
    predictions: list[dict[str, Any]] = field(default_factory=list)
    passages: list[dict[str, Any]] = field(default_factory=list)
    quarantined: list[Quarantined] = field(default_factory=list)
    duplicates: int = 0
    stale: int = 0
    passages_skipped_gap: int = 0
    glitches: int = 0


def process_batch(records: list[bytes], states: States, seen: SeenIDs, now: datetime) -> BatchResult:
    """Validate, dedupe and process one batch. Mutates states and seen; returns rows to write."""
    res = BatchResult()
    positions: list[TrainPosition] = []

    for raw in records:
        try:
            ev = parse(raw)
        except InvalidEvent as e:
            res.quarantined.append(Quarantined(str(e), raw))
            continue
        if not seen.check_and_add(ev.event_id):
            res.duplicates += 1
            continue
        if isinstance(ev, TrainPosition):
            positions.append(ev)
        else:
            res.predictions.append(prediction_row(ev, now))

    # Each train's readings in CTA reading order, so a batch that arrived shuffled is handled the same.
    positions.sort(key=lambda p: (p.route, p.run_number, p.predicted_at))
    for p in positions:
        apply_position(p, states, res, now)
    return res


def apply_position(p: TrainPosition, states: States, res: BatchResult, now: datetime) -> None:
    key = (p.source or "live", p.route, p.run_number)
    s = states.trains.get(key)

    if s is None:  # first time we see this train: nothing to compare with yet
        states.put(_new_state(p))
        res.positions.append(position_row(p, now))
        return

    if p.predicted_at <= s.last_predicted_at:
        # Older than (or the same as) what we already know: arrived out of order. The row is still
        # kept for history, but it must not move the train backwards.
        res.stale += 1
        res.positions.append(position_row(p, now))
        return

    res.positions.append(position_row(p, now))

    if p.next_station_id == s.next_station_id:
        s.next_station_since = p.predicted_at
    elif p.next_station_id == s.last_passed_station_id and p.direction_code == s.direction_code:
        # Pointing back at the station it just passed, same direction: a feed glitch, not a reversal.
        # (At a terminal the direction code changes, so a real turnaround isn't caught here.)
        res.glitches += 1
    else:
        gap = p.predicted_at - s.next_station_since
        if gap <= MAX_PASSAGE_GAP:
            passed_at = s.next_station_since + gap / 2
            res.passages.append(passage_row(s, passed_at, gap / 2, p, now))
            s.last_passed_station_id, s.last_passed_at = s.next_station_id, passed_at
        else:
            res.passages_skipped_gap += 1
            s.last_passed_station_id, s.last_passed_at = None, None
        s.next_station_id, s.next_station_name = p.next_station_id, p.next_station_name
        s.next_station_since = p.predicted_at

    s.direction_code = p.direction_code
    s.last_predicted_at = p.predicted_at
    s.lat, s.lon, s.heading = p.lat, p.lon, p.heading
    states.dirty.add(key)


def _new_state(p: TrainPosition) -> TrainState:
    return TrainState(
        route=p.route,
        run_number=p.run_number,
        direction_code=p.direction_code,
        source=p.source or "live",
        next_station_id=p.next_station_id,
        next_station_name=p.next_station_name,
        last_predicted_at=p.predicted_at,
        next_station_since=p.predicted_at,
        lat=p.lat,
        lon=p.lon,
        heading=p.heading,
    )


# ── Rows (columns match tables.py) ───────────────────────────────────────


def position_row(p: TrainPosition, now: datetime) -> dict[str, Any]:
    return {**p.model_dump(exclude={"type", "schema_version"}), "ingested_at": now}


def prediction_row(p: CtaPrediction, now: datetime) -> dict[str, Any]:
    return {**p.model_dump(exclude={"type", "schema_version"}), "ingested_at": now}


def passage_row(
    s: TrainState, passed_at: datetime, uncertainty: timedelta, p: TrainPosition, now: datetime
) -> dict[str, Any]:
    return {
        # Deterministic: re-processing the same readings after a restart gives the same id.
        "event_id": hashlib.sha256(
            f"{s.source}|{s.route}|{s.run_number}|{s.next_station_id}|{passed_at.isoformat()}".encode()
        ).hexdigest(),
        "source": s.source,
        "route": s.route,
        "run_number": s.run_number,
        "direction_code": s.direction_code,
        "station_id": s.next_station_id,
        "station_name": s.next_station_name,
        "passed_at": passed_at,
        "uncertainty_s": uncertainty.total_seconds(),
        "last_seen_at": s.next_station_since,
        "first_gone_at": p.predicted_at,
        "detected_at": now,
    }
