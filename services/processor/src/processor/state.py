"""Per-train state: what the processor must remember between readings to detect passages.

Kept in memory while running and saved to DynamoDB `live_trains` every flush (with the Kinesis
checkpoint), so a restart picks up exactly where the last flush left off.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

if TYPE_CHECKING:
    from mypy_boto3_dynamodb import DynamoDBClient

# (source, route, run_number). Source is part of the key so a replay run during the live run
# never touches live trains' state (docs/design.md C7 `source`).
TrainKey = tuple[str, str, str]

# How long DynamoDB keeps a train's row after its last save. Matches Kinesis retention (24 h), so
# after any outage the processor can re-read the backlog and still have each train's last station.
# Whether old state is still *usable* is decided in CTA time by MAX_PASSAGE_GAP (core.py), not here.
STATE_TTL = timedelta(hours=24)

# Trains with no reading for this long (in CTA time) are dropped from memory: they can't produce a
# passage any more (the gap rule would skip it), and they'd inflate the live train count.
IDLE_IN_MEMORY = timedelta(minutes=15)


@dataclass
class TrainState:
    route: str
    run_number: str
    direction_code: str
    source: str  # live | replay
    next_station_id: str
    next_station_name: str
    last_predicted_at: datetime  # CTA reading time of the newest reading we accepted
    next_station_since: datetime  # newest reading time that still showed next_station_id
    lat: float | None = None
    lon: float | None = None
    heading: int | None = None
    last_passed_station_id: str | None = None
    last_passed_at: datetime | None = None

    @property
    def key(self) -> TrainKey:
        return (self.source, self.route, self.run_number)


@dataclass
class States:
    """All trains, plus which ones changed since the last save."""

    trains: dict[TrainKey, TrainState] = field(default_factory=dict)
    dirty: set[TrainKey] = field(default_factory=set)

    def put(self, s: TrainState) -> None:
        self.trains[s.key] = s
        self.dirty.add(s.key)

    def prune(self) -> int:
        """Drop trains idle for IDLE_IN_MEMORY, measured against the newest reading of the same source
        (CTA time, so replaying old data doesn't prune everything). Call after saving."""
        newest: dict[str, datetime] = {}
        for s in self.trains.values():
            if s.source not in newest or s.last_predicted_at > newest[s.source]:
                newest[s.source] = s.last_predicted_at
        idle = [k for k, s in self.trains.items() if s.last_predicted_at < newest[s.source] - IDLE_IN_MEMORY]
        for k in idle:
            del self.trains[k]
            self.dirty.discard(k)
        return len(idle)


def dynamo_run_key(source: str, run_number: str) -> str:
    """The table's sort key. Live trains keep their plain run number (readable in the console);
    other sources get a suffix so they can never overwrite a live train's row."""
    return run_number if source == "live" else f"{run_number}@{source}"


# ── DynamoDB ─────────────────────────────────────────────────────────────

_ser, _de = TypeSerializer(), TypeDeserializer()


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat() if t else None


def _dt(s: Any) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


def to_item(s: TrainState, now: datetime) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "route": s.route,
        "run_number": dynamo_run_key(s.source, s.run_number),
        "run": s.run_number,
        "source": s.source,
        "direction_code": s.direction_code,
        "next_station_id": s.next_station_id,
        "next_station_name": s.next_station_name,
        "last_predicted_at": _iso(s.last_predicted_at),
        "next_station_since": _iso(s.next_station_since),
        "last_passed_station_id": s.last_passed_station_id,
        "last_passed_at": _iso(s.last_passed_at),
        "lat": Decimal(str(s.lat)) if s.lat is not None else None,
        "lon": Decimal(str(s.lon)) if s.lon is not None else None,
        "heading": s.heading,
        "updated_at": _iso(now),
        "expires_at": int((now + STATE_TTL).timestamp()),  # the TTL attribute (Terraform: ttl.attribute_name)
    }
    return {k: _ser.serialize(v) for k, v in doc.items() if v is not None}


def from_item(item: dict[str, Any]) -> TrainState:
    d = {k: _de.deserialize(v) for k, v in item.items()}
    last = _dt(d["last_predicted_at"])
    since = _dt(d.get("next_station_since")) or last
    assert last is not None and since is not None
    return TrainState(
        route=d["route"],
        run_number=d.get("run", d["run_number"]),
        source=d.get("source", "live"),
        direction_code=d.get("direction_code", ""),
        next_station_id=d["next_station_id"],
        next_station_name=d.get("next_station_name", ""),
        last_predicted_at=last,
        next_station_since=since,
        lat=float(d["lat"]) if "lat" in d else None,
        lon=float(d["lon"]) if "lon" in d else None,
        heading=int(d["heading"]) if "heading" in d else None,
        last_passed_station_id=d.get("last_passed_station_id"),
        last_passed_at=_dt(d.get("last_passed_at")),
    )


class StateStore:
    """Loads all trains at startup; saves the changed ones in batches of 25 (BatchWriteItem's limit)."""

    def __init__(self, client: DynamoDBClient, table: str) -> None:
        self.client, self.table = client, table

    def load(self, now: datetime) -> States:
        states = States()
        pages = self.client.get_paginator("scan").paginate(TableName=self.table)
        for page in pages:
            for item in page.get("Items", []):
                # DynamoDB deletes expired rows lazily (within ~48 h), so skip them ourselves.
                if int(_de.deserialize(item.get("expires_at", {"N": "0"}))) < now.timestamp():
                    continue
                s = from_item(item)
                states.trains[s.key] = s
        return states

    def save_dirty(self, states: States, now: datetime) -> int:
        keys = list(states.dirty)
        for i in range(0, len(keys), 25):
            requests: list[Any] = [{"PutRequest": {"Item": to_item(states.trains[k], now)}} for k in keys[i : i + 25]]
            pending = {self.table: requests}
            for _attempt in range(5):  # DynamoDB may hand back items it couldn't write yet
                resp = self.client.batch_write_item(RequestItems=pending)
                pending = resp.get("UnprocessedItems") or {}
                if not pending:
                    break
            else:
                raise RuntimeError(f"DynamoDB left {len(pending.get(self.table, []))} state rows unwritten")
        states.dirty.clear()
        return len(keys)
