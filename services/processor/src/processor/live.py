"""What the dashboard shows right now (docs/design.md C6.2 step 5, C7 live JSON). Pure: no AWS calls.

LiveView keeps, in memory:
- each train's latest reading (for the map)
- each station board row: one train's next visit to one platform, with CTA's latest ETA and ours side by side

Every LIVE_SNAPSHOT_SECONDS the processor turns it into live/trains.json and live/boards.json
(sinks.LiveSnapshotSink). Like a React component's state: the batches update it, the snapshot renders it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from processor.core import BatchResult

# A train not heard from for this long is left off the map (the feed dropped it, or it went out of service).
TRAIN_STALE = timedelta(minutes=5)
# An ETA is shown only while fresh: CTA's arrivals are polled every 60 s, positions (and so ours) every 15 s.
CTA_STALE = timedelta(minutes=3)
SO_STALE = timedelta(minutes=1)
# Keep a row this long past its ETA (a train running a little late is still "due"), unless it has passed.
PAST_GRACE = timedelta(minutes=1)
# A passage clears that train's rows at that station due up to this long after it (the visit just made),
# not a second visit later in a round trip (docs/design.md C5 "Two visits").
VISIT_WINDOW = timedelta(minutes=5)

BoardKey = tuple[str, str, str, str]  # (station_id, stop_id, route, run_number)


def iso(t: datetime | None) -> str | None:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z") if t else None


@dataclass
class BoardRow:
    station_id: str
    stop_id: str
    route: str
    run_number: str
    destination: str = ""
    cta_eta: datetime | None = None
    cta_at: datetime | None = None  # when CTA said it (poll time)
    cta_scheduled: bool = False  # schedule-only (no live train behind it)
    cta_delayed: bool = False
    so_eta: datetime | None = None
    so_at: datetime | None = None
    model_version: str | None = None

    def fresh_cta(self, now: datetime) -> datetime | None:
        return self.cta_eta if self.cta_at and now - self.cta_at <= CTA_STALE else None

    def fresh_so(self, now: datetime) -> datetime | None:
        return self.so_eta if self.so_at and now - self.so_at <= SO_STALE else None


class LiveView:
    def __init__(self, data_source: str) -> None:
        self.data_source = data_source
        self.trains: dict[tuple[str, str], dict[str, Any]] = {}
        self.board: dict[BoardKey, BoardRow] = {}
        # (station, route, run) -> when it passed: a CTA poll just after a passage can still list the train
        # as "Due"; this stops that visit coming back as a ghost row.
        self.passed: dict[tuple[str, str, str], datetime] = {}
        self.newest: datetime | None = None  # the newest poll time seen (replay's clock)

    def clock(self, now: datetime) -> datetime:
        """What "now" means for freshness. Live: the wall clock, so during a backlog or an ingest outage old
        ETAs vanish instead of freezing on the board. Replay keeps a recording's original times, so its
        "now" is the newest poll seen; otherwise every replayed row would look stale and the board stay empty."""
        if self.data_source == "live" or self.newest is None:
            return now
        return self.newest

    def _seen(self, t: datetime) -> None:
        if self.newest is None or t > self.newest:
            self.newest = t

    def _ours(self, row: dict[str, Any]) -> bool:
        return (row.get("source") or "live") == self.data_source

    def add(self, res: BatchResult) -> None:
        for p in res.positions:
            if not self._ours(p):
                continue
            self._seen(p["polled_at"])
            k = (p["route"], p["run_number"])
            if k not in self.trains or p["predicted_at"] >= self.trains[k]["predicted_at"]:
                self.trains[k] = p

        for c in res.predictions:  # CTA's
            if not self._ours(c):
                continue
            self._seen(c["polled_at"])
            gone = self.passed.get((c["station_id"], c["route"], c["run_number"]))
            if gone is not None and c["arrival_at"] <= gone + VISIT_WINDOW:
                continue  # the visit that train already made
            row = self._row(c["station_id"], c["stop_id"], c["route"], c["run_number"])
            if row.cta_at is None or c["polled_at"] >= row.cta_at:
                row.cta_eta, row.cta_at = c["arrival_at"], c["polled_at"]
                row.cta_scheduled, row.cta_delayed = c["is_scheduled"], c["is_delayed"]
                row.destination = c["destination_name"] or row.destination

        for m in res.model_predictions:  # ours
            if not self._ours(m):
                continue
            row = self._row(m["station_id"], m["stop_id"], m["route"], m["run_number"])
            if row.so_at is None or m["made_at"] >= row.so_at:
                row.so_eta, row.so_at, row.model_version = m["eta"], m["made_at"], m["model_version"]

        for ps in res.passages:  # the train has been and gone: clear that visit
            if not self._ours(ps):
                continue
            visit = (ps["station_id"], ps["route"], ps["run_number"])
            self.passed[visit] = max(ps["passed_at"], self.passed.get(visit, ps["passed_at"]))
            done = ps["passed_at"] + VISIT_WINDOW
            # A scan of the whole board per passage: fine at a few hundred rows.
            for bk, row in list(self.board.items()):
                if (row.station_id, row.route, row.run_number) == (ps["station_id"], ps["route"], ps["run_number"]):
                    etas = [e for e in (row.cta_eta, row.so_eta) if e is not None]
                    if etas and min(etas) <= done:
                        del self.board[bk]

    def _row(self, station: str, stop: str, route: str, run: str) -> BoardRow:
        k = (station, stop, route, run)
        if k not in self.board:
            self.board[k] = BoardRow(station, stop, route, run)
        return self.board[k]

    def prune(self, now: datetime) -> None:
        """Forget what the snapshot would no longer show, so memory stays flat."""
        now = self.clock(now)
        for visit, passed_at in list(self.passed.items()):
            if now - passed_at > 2 * VISIT_WINDOW:
                del self.passed[visit]
        for bk, row in list(self.board.items()):
            if not _showable(row, now):
                del self.board[bk]
        for tk, t in list(self.trains.items()):
            if now - t["polled_at"] > TRAIN_STALE:
                del self.trains[tk]

    def trains_doc(self, now: datetime) -> dict[str, Any]:
        generated, now = now, self.clock(now)
        trains = [
            {
                "route": t["route"],
                "run": t["run_number"],
                "lat": t["lat"],
                "lon": t["lon"],
                "heading": t["heading"],
                "next_station": t["next_station_id"],
                "next_station_name": t["next_station_name"],
                "destination": t["destination_name"],
                "is_delayed": t["is_delayed"],
                "reading_at": iso(t["predicted_at"]),
            }
            for t in sorted(self.trains.values(), key=lambda t: (t["route"], t["run_number"]))
            if now - t["polled_at"] <= TRAIN_STALE and t["lat"] is not None and t["lon"] is not None
        ]
        return {"generated_at": iso(generated), "as_of": iso(now), "trains": trains}

    def boards_doc(self, now: datetime) -> dict[str, Any]:
        generated, now = now, self.clock(now)
        stations: dict[str, list[dict[str, Any]]] = {}
        rows = [r for r in self.board.values() if _showable(r, now)]
        for r in sorted(rows, key=lambda r: (r.station_id, _soonest(r, now))):
            stations.setdefault(r.station_id, []).append(
                {
                    "route": r.route,
                    "run": r.run_number,
                    "stop_id": r.stop_id,
                    "destination": r.destination or self._destination(r),
                    "cta_eta": iso(r.fresh_cta(now)),
                    "so_eta": iso(r.fresh_so(now)),
                    "cta_is_scheduled": r.cta_scheduled,
                    "cta_is_delayed": r.cta_delayed,
                }
            )
        return {"generated_at": iso(generated), "as_of": iso(now), "stations": stations}

    def _destination(self, r: BoardRow) -> str:
        t = self.trains.get((r.route, r.run_number))
        return str(t["destination_name"]) if t else ""


def _soonest(r: BoardRow, now: datetime) -> datetime:
    etas = [e for e in (r.fresh_cta(now), r.fresh_so(now)) if e is not None]
    return min(etas) if etas else now


def _showable(r: BoardRow, now: datetime) -> bool:
    """At least one fresh ETA, and the train isn't long overdue by every ETA we have."""
    etas = [e for e in (r.fresh_cta(now), r.fresh_so(now)) if e is not None]
    return bool(etas) and max(etas) >= now - PAST_GRACE


def health_doc(
    now: datetime,
    ingest: dict[str, Any] | None,
    lag_ms: int | None,
    model_version: str | None,
    model_built_at: str | None,
    nightly: dict[str, Any] | None = None,
    gtfs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """live/health.json (C7). ingest = its pipeline_status row; nightly and gtfs = Airflow's nightly_build and
    gtfs_static_refresh rows (written by processor.mark_run). Each is None if missing or unreadable."""
    ingest = ingest or {}

    def job(row: dict[str, Any] | None, *fields: str) -> dict[str, Any] | None:
        return {k: row.get(k) for k in ("state", "service_date", "finished_at", *fields)} if row else None

    return {
        "generated_at": iso(now),
        "ingest_last_poll": ingest.get("last_poll_at"),
        "ingest_state": ingest.get("state"),
        "calls_today": ingest.get("calls_today"),
        "budget": ingest.get("call_budget"),
        "processor_lag_s": None if lag_ms is None else round(lag_ms / 1000, 1),
        "model_version": model_version,
        "model_built_at": model_built_at,
        "last_nightly_build": job(nightly, "model_version"),
        "last_gtfs_refresh": job(gtfs),
    }
