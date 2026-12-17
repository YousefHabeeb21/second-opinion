"""The processor's logic, with no AWS calls: most tests target this module (docs/design.md C6.2).

process_batch() takes raw Kinesis records and the current train state, and returns the rows to write.

Passage detection (docs/design.md C4): a train has passed station S when its readings stop showing S as its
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
from processor.model import Model, predict, prediction_rows
from processor.modelfile import chicago_today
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
    model_predictions: list[dict[str, Any]] = field(default_factory=list)
    quarantined: list[Quarantined] = field(default_factory=list)
    duplicates: int = 0
    stale: int = 0
    passages_skipped_gap: int = 0
    glitches: int = 0
    not_predicted: dict[str, int] = field(default_factory=dict)  # why a reading got no path: reason -> count


@dataclass(frozen=True)
class Predictor:
    """What step 4 needs (docs/design.md C6.2): the model, which source's trains to predict, where and how far ahead."""

    model: Model
    data_source: str
    scored: frozenset[str]
    horizon: timedelta


def process_batch(
    records: list[bytes], states: States, seen: SeenIDs, now: datetime, predictor: Predictor | None = None
) -> BatchResult:
    """Validate, dedupe and process one batch. Mutates states and seen; returns rows to write."""
    res = BatchResult()
    positions: list[tuple[TrainPosition, bool]] = []  # (reading, is a repeat of one already seen)

    for raw in records:
        try:
            ev = parse(raw)
        except InvalidEvent as e:
            res.quarantined.append(Quarantined(str(e), raw))
            continue
        if not seen.check_and_add(ev.event_id):
            res.duplicates += 1
            # A repeat reading is not stored again, but it still means "at this poll, the train was
            # here": we predict again, so there's an answer at every poll to pair with CTA's (C4).
            if isinstance(ev, TrainPosition):
                positions.append((ev, True))
            continue
        if isinstance(ev, TrainPosition):
            positions.append((ev, False))
        else:
            res.predictions.append(prediction_row(ev, now))

    # Each train's readings in CTA reading order, so a batch that arrived shuffled is handled the same.
    # Predictions are made right after each reading is applied, so they never use a later reading.
    positions.sort(key=lambda x: (x[0].route, x[0].run_number, x[0].predicted_at, x[0].polled_at))
    for p, repeat in positions:
        current = is_current(p, states) if repeat else apply_position(p, states, res, now)
        if current and predictor is not None:
            predict_for(p, states, predictor, res, now)
    return res


def is_current(p: TrainPosition, states: States) -> bool:
    """A repeat reading describes the train's latest known state (not an old one re-delivered)."""
    s = states.trains.get((p.source or "live", p.route, p.run_number))
    return s is not None and s.last_predicted_at == p.predicted_at


def predict_for(p: TrainPosition, states: States, predictor: Predictor, res: BatchResult, now: datetime) -> None:
    s = states.trains[(p.source or "live", p.route, p.run_number)]
    if s.source != predictor.data_source:
        return  # the other source's trains (a replay during the live run) never use this model
    if predictor.model.model_date > chicago_today(p.polled_at).isoformat():
        # This model learned from the day of this reading, so using it would be look-ahead (docs/design.md C5): a live
        # backlog after downtime over midnight, or a replay (which keeps the recording's dates) with a model
        # built after the recording. Same rule for both sources; a replay demo builds its model dated on the
        # recording's first day.
        res.not_predicted["model_newer_than_reading"] = res.not_predicted.get("model_newer_than_reading", 0) + 1
        return
    preds, reason = predict(predictor.model, s, p, predictor.scored, predictor.horizon)
    if reason is not None:
        res.not_predicted[reason] = res.not_predicted.get(reason, 0) + 1
    res.model_predictions.extend(prediction_rows(predictor.model, s, p, preds, now))


def apply_position(p: TrainPosition, states: States, res: BatchResult, now: datetime) -> bool:
    """Apply one new reading. True if it is now the train's latest reading (so it can be predicted from)."""
    key = (p.source or "live", p.route, p.run_number)
    s = states.trains.get(key)

    if s is None:  # first time we see this train: nothing to compare with yet
        states.put(_new_state(p))
        res.positions.append(position_row(p, now))
        return True

    if p.predicted_at == s.last_predicted_at:
        # The train's latest reading again, not seen as a repeat because the id memory starts empty after
        # a restart. Not stale: it is still current, so it can be predicted from. (The row is a duplicate
        # for history; dbt removes it by event_id.)
        res.positions.append(position_row(p, now))
        return True

    if p.predicted_at < s.last_predicted_at:
        # Older than what we already know: arrived out of order. The row is still
        # kept for history, but it must not move the train backwards.
        res.stale += 1
        res.positions.append(position_row(p, now))
        return False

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
    return True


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
