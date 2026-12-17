"""Second Opinion's own arrival predictions (docs/design.md C5 "Prediction", C6.2 step 4).

The model file (published by processor.publish_model) holds, for every stretch of track, the typical
travel time for each day type and hour. For a train that passed station S0 at time p and is now heading
to S1, at reading time t:

    ETA(S1) = t + max(p50(S0->S1) - (t - p), 15 s)      the rest of the stretch it is on
    ETA(Sk) = ETA(S(k-1)) + p50(S(k-1)->Sk)              each stretch after that

Each stretch's time is looked up for the Chicago day type and hour the train starts it.
Only stations in SCORED_STATIONS, within PREDICTION_HORIZON_MAX_MIN, get a prediction.

Model is pure (no AWS), so the tests target it. ModelStore loads and refreshes it from S3.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from processor.modelfile import (
    CTA_TZ,
    DAY_TYPES,
    FORMAT_VERSION,
    HOURS,
    chicago_today,
    day_type,
    is_from_source,
    pointer_key,
)

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client

    from processor.events import TrainPosition
    from processor.state import TrainState

log = logging.getLogger("processor")

# Never predict that a train still has less than this left of the stretch it's on: it hasn't passed
# the next station yet, so "already there" would be wrong (docs/design.md C5).
MIN_REMAINING = timedelta(seconds=15)

# After a failed model check, try again this soon (not a whole MODEL_REFRESH_MINUTES later).
RETRY_AFTER = timedelta(minutes=1)


class ModelRejected(Exception):
    """A model file the processor must not use. The previous model (if any) stays in use."""


@dataclass(frozen=True)
class Pattern:
    route: str
    pattern_id: str
    trip_count: int
    last_station_id: str
    stations: tuple[str, ...]
    stops: tuple[
        str, ...
    ]  # the platform of each visit: a round trip passes some stations twice, on different platforms


@dataclass(frozen=True)
class Prediction:
    station_id: str
    stop_id: str  # which platform, i.e. which visit (CTA predicts each visit separately)
    eta: datetime


class Model:
    def __init__(self, doc: dict[str, Any]) -> None:
        if doc.get("format_version") != FORMAT_VERSION:
            raise ModelRejected(f"format_version {doc.get('format_version')!r}, expected {FORMAT_VERSION}")
        if tuple(doc["day_types"]) != DAY_TYPES:
            raise ModelRejected(f"day_types {doc['day_types']!r}")
        _check_shape(doc)
        self.version: str = doc["model_version"]
        self.model_date: str = doc["model_date"]
        self.built_at: datetime = datetime.fromisoformat(doc["built_at"])
        self.published_at: str | None = doc.get("published_at")
        self.segments: dict[str, dict[str, dict[str, list[float]]]] = doc["segments"]
        self.stop_stations: dict[str, str] = doc["stop_stations"]
        # (route, from, to) -> the patterns holding that step and where; most common pattern first.
        self.steps: dict[tuple[str, str, str], list[tuple[Pattern, int]]] = {}
        patterns = [
            Pattern(
                p["route"],
                p["pattern_id"],
                p["trip_count"],
                p["last_station_id"],
                tuple(p["stations"]),
                tuple(p["stops"]),
            )
            for p in doc["patterns"]
        ]
        for p in sorted(patterns, key=lambda p: (-p.trip_count, p.pattern_id)):
            for i in range(len(p.stations) - 1):
                self.steps.setdefault((p.route, p.stations[i], p.stations[i + 1]), []).append((p, i))

    def travel_s(self, route: str, a: str, b: str, at: datetime) -> float | None:
        """Typical seconds from a to b for a train starting that stretch at `at` (None: not in the model)."""
        hours = self.segments.get(route, {}).get(f"{a}>{b}")
        if hours is None:
            return None
        local = at.astimezone(CTA_TZ)
        return hours[day_type(local)][local.hour % HOURS]

    def path(
        self, route: str, a: str, b: str, destination_stop_id: str, next_stop_id: str
    ) -> tuple[Pattern, int] | None:
        """The pattern this train is on and the index of a in it (docs/design.md C5 "Path to the target").
        Among the patterns holding a->b: prefer the one ending at the train's destination station, then the
        one whose platform at b is the platform the train reports heading to, then the most common."""
        options = self.steps.get((route, a, b))
        if not options:
            return None
        dest = self.stop_stations.get(destination_stop_id)

        def score(o: tuple[Pattern, int]) -> tuple[bool, bool]:
            p, i = o
            return (p.last_station_id == dest, p.stops[i + 1] == next_stop_id)

        return max(options, key=score)  # max keeps the first (most common) among equals


def _check_shape(doc: dict[str, Any]) -> None:
    """Refuse a malformed file here, so the store keeps the previous model, instead of failing mid-batch."""
    try:
        for route, segs in doc["segments"].items():
            for name, by_day in segs.items():
                for d in DAY_TYPES:
                    hours = by_day[d]
                    if len(hours) != HOURS or not all(isinstance(h, int | float) and h >= 0 for h in hours):
                        raise ModelRejected(f"{route} {name} {d}: expected {HOURS} non-negative times")
        for p in doc["patterns"]:
            if len(p["stations"]) != len(p["stops"]) or len(p["stations"]) < 2:
                raise ModelRejected(f"pattern {p['route']}/{p['pattern_id']}: stations and stops don't line up")
        if not isinstance(doc["stop_stations"], dict):
            raise ModelRejected("stop_stations must be a map")
    except (KeyError, TypeError, AttributeError) as e:
        raise ModelRejected(f"malformed model file: {type(e).__name__}: {e}") from None


def predict(
    model: Model, s: TrainState, reading: TrainPosition, scored: frozenset[str], horizon: timedelta
) -> tuple[list[Prediction], str | None]:
    """ETAs to the scored stations ahead of this train, within the horizon.
    Returns (predictions, reason): the reason says why there are none (None when the path was found)."""
    s0, s1, passed_at = s.last_passed_station_id, s.next_station_id, s.last_passed_at
    if s0 is None or passed_at is None:
        return [], "no_last_passage"  # just appeared, or the last passage was skipped (gap rule)
    found = model.path(s.route, s0, s1, reading.destination_stop_id, reading.next_stop_id)
    if found is None:
        return [], "no_path"  # a->b isn't a step of any pattern (missed station, turnaround, quirk)
    pattern, i = found
    first = model.travel_s(s.route, s0, s1, passed_at)
    if first is None:
        return [], "no_time"  # the timetable has this step but the model doesn't (timetable changed)

    t = reading.predicted_at
    eta = t + max(timedelta(seconds=first) - (t - passed_at), MIN_REMAINING)
    out: list[Prediction] = []
    for j in range(i + 1, len(pattern.stations)):
        station = pattern.stations[j]
        if eta - reading.polled_at > horizon:  # measured from made_at, like scoring's horizons (C4)
            break
        if station in scored:
            # The next station's platform: what the train itself reports, when it does (GTFS may list another).
            platform = reading.next_stop_id if j == i + 1 and reading.next_stop_id else pattern.stops[j]
            out.append(Prediction(station, platform, eta))
        if j + 1 == len(pattern.stations):
            break
        step = model.travel_s(s.route, station, pattern.stations[j + 1], eta)
        if step is None:
            break
        eta += timedelta(seconds=step)
    return out, None


def prediction_rows(
    model: Model, s: TrainState, reading: TrainPosition, preds: list[Prediction], now: datetime
) -> list[dict[str, Any]]:
    """Rows for raw.model_predictions (tables.py). made_at = when this information was available: the
    poll that brought the reading. Scoring pairs it with CTA's prediction from the same moment (C4)."""
    return [
        {
            # Deterministic: the same poll processed twice (a restart re-reads Kinesis) gives the same id.
            "event_id": hashlib.sha256(
                f"{s.source}|{s.route}|{s.run_number}|{p.stop_id}|{reading.polled_at.isoformat()}".encode()
            ).hexdigest(),
            "source": s.source,
            "made_at": reading.polled_at,
            "reading_at": reading.predicted_at,
            "route": s.route,
            "run_number": s.run_number,
            "direction_code": s.direction_code,
            "station_id": p.station_id,
            "stop_id": p.stop_id,
            "eta": p.eta,
            "model_version": model.version,
            "from_station_id": s.last_passed_station_id,
            "from_passed_at": s.last_passed_at,
            "written_at": now,
        }
        for p in preds
    ]


def check(model: Model, data_source: str, now: datetime) -> None:
    """Second line of defence after the publisher (docs/design.md C5): never use the other source's model, a model
    dated after today, or a preview (built before its own date). Raises ModelRejected."""
    if not is_from_source(model.version, data_source):
        raise ModelRejected(f"{model.version} is not a {data_source} model")
    if model.model_date > chicago_today(now).isoformat():
        raise ModelRejected(f"{model.version} is dated after today (look-ahead)")
    if chicago_today(model.built_at).isoformat() < model.model_date:
        raise ModelRejected(f"{model.version} is a preview (built before its date)")


class ModelStore:
    """Loads the published model and checks the pointer for a new one every refresh interval.
    Any problem keeps the current model (or none: then the processor runs without predicting)."""

    def __init__(self, s3: S3Client, bucket: str, data_source: str, refresh: timedelta) -> None:
        self.s3, self.bucket, self.data_source, self.refresh_every = s3, bucket, data_source, refresh
        self.model: Model | None = None
        self.checked_at: datetime | None = None

    def refresh(self, now: datetime) -> Model | None:
        if self.checked_at is not None and now - self.checked_at < self.refresh_every:
            return self.model
        # Until this attempt succeeds, try again in a minute rather than a whole refresh interval.
        self.checked_at = now - self.refresh_every + min(RETRY_AFTER, self.refresh_every)
        try:
            pointer = json.loads(self._get(pointer_key(self.data_source)))
            # Same version and same publish: nothing new. A same-day rebuild republished under the same version
            # (e.g. a retry after a fix) has a new published_at, so it is loaded.
            if (
                self.model is not None
                and pointer["model_version"] == self.model.version
                and pointer.get("published_at") == self.model.published_at
            ):
                self.checked_at = now
                return self.model
            model = Model(json.loads(self._get(pointer["key"])))
            check(model, self.data_source, now)
        except self.s3.exceptions.NoSuchKey:
            log.warning("no model published yet; not predicting", extra={"pointer": pointer_key(self.data_source)})
            return self.model
        except Exception as e:  # unreadable, malformed or rejected: keep what we have
            log.error("model not loaded; keeping the current one", extra={"error": f"{type(e).__name__}: {e}"})
            return self.model
        old = self.model.version if self.model else None
        self.model, self.checked_at = model, now
        log.info("model loaded", extra={"model_version": model.version, "previous": old})
        return model

    def _get(self, key: str) -> bytes:
        return self.s3.get_object(Bucket=self.bucket, Key=key)["Body"].read()
