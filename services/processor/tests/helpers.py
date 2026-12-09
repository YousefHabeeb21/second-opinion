"""Builders for test events, shaped exactly like what the Go ingest service emits."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Any

T0 = datetime(2026, 12, 8, 23, 0, 0, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def iso(t: datetime) -> str:
    return t.isoformat().replace("+00:00", "Z")


def position(run: str, next_station: str, t: float, *, route: str = "Red", direction: str = "1", **extra: Any) -> bytes:
    """A train_position whose CTA reading time is T0 + t seconds."""
    predicted = at(t)
    doc = {
        "type": "train_position",
        "schema_version": 1,
        "source": "live",
        "event_id": hashlib.sha256(f"{route}|{run}|{iso(predicted)}".encode()).hexdigest(),
        "emitted_at": iso(at(t + 1)),
        "polled_at": iso(at(t + 5)),
        "route": route,
        "run_number": run,
        "direction_code": direction,
        "destination_stop_id": "30173",
        "destination_name": "Howard",
        "next_station_id": next_station,
        "next_stop_id": "30000",
        "next_station_name": f"Station {next_station}",
        "predicted_at": iso(predicted),
        "arrival_at": iso(at(t + 60)),
        "is_approaching": False,
        "is_delayed": False,
        "lat": 41.88,
        "lon": -87.63,
        "heading": 0,
    }
    doc.update(extra)
    return json.dumps(doc).encode()


def prediction(run: str, station: str, t: float, arrival_in: float = 240) -> bytes:
    predicted = at(t)
    arrival = at(t + arrival_in)
    doc = {
        "type": "cta_prediction",
        "schema_version": 1,
        "source": "live",
        "event_id": hashlib.sha256(f"{station}|{run}|{iso(predicted)}|{iso(arrival)}".encode()).hexdigest(),
        "emitted_at": iso(at(t + 1)),
        "polled_at": iso(at(t + 5)),
        "station_id": station,
        "stop_id": "30000",
        "route": "Red",
        "run_number": run,
        "direction_code": "1",
        "destination_name": "Howard",
        "predicted_at": iso(predicted),
        "arrival_at": iso(arrival),
        "is_approaching": False,
        "is_scheduled": False,
        "is_delayed": False,
        "is_fault": False,
    }
    return json.dumps(doc).encode()
