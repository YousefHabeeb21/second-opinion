"""GTFS loader: CTA's published timetable -> Iceberg ref.gtfs_* tables (docs/design.md C3, C6.4, C11 P3).

GTFS ("General Transit Feed Specification") is the standard zip of CSV files every transit agency
publishes: routes, stops, trips, and the scheduled time of every trip at every stop. We keep only the
L (rail) part: CTA's rail routes have route_type 1, and their route_id is the same code the Train
Tracker API uses (Red, Blue, Brn, G, Org, P, Pink, Y).

dbt reads these tables to build the station list and the order of stations on each line (P3).

    download -> content hash -> already loaded? stop : parse + validate -> write 5 tables -> write gtfs_feeds

Which feed is "current" (for dbt): the one with the latest first_loaded_at. A --force reload keeps a
version's first_loaded_at, so reloading an old zip never makes it current again by accident.

Safe to re-run:
- The feed version is a hash of the *contents* of the timetable files, so the same timetable always
  gets the same version, even if CTA re-zips it (a new zip has new file dates inside, so hashing the
  zip itself would make every re-zip look like a new timetable).
- Each table's rows for that version are *replaced* (Iceberg overwrite), never appended twice.
- gtfs_feeds is written last, as the "this version is complete" marker. A crash half-way leaves no
  marker, so the next run loads the version again from scratch.

Usage:  python -m processor.gtfs [--file google_transit.zip] [--force]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import sys
import urllib.error
import urllib.request
import warnings
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
from pydantic import ValidationError
from pyiceberg.expressions import BooleanExpression, EqualTo
from pyiceberg.partitioning import PartitionField, PartitionSpec
from pyiceberg.schema import Schema
from pyiceberg.table import Table
from pyiceberg.transforms import IdentityTransform
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    NestedField,
    StringType,
    TimestamptzType,
)

from processor.catalog import ensure_tables, make_catalog
from processor.config import GtfsSettings
from processor.tables import TableDef

RAIL_ROUTE_TYPE = "1"  # GTFS route_type 1 = subway/metro: CTA's L lines
DOWNLOAD_TIMEOUT_S = 120
# calendar_dates.txt (holiday exceptions) isn't loaded: the model sorts days into weekday/Sat/Sun from the
# real date itself (docs/design.md C5), and station order doesn't change on holidays.
REQUIRED_FILES = ("routes.txt", "trips.txt", "stops.txt", "stop_times.txt", "calendar.txt")

S, B, D, I_, DT, T = StringType(), BooleanType(), DoubleType(), IntegerType(), DateType(), TimestamptzType()


def _f(i: int, name: str, typ: Any, required: bool = False) -> NestedField:
    return NestedField(field_id=i, name=name, field_type=typ, required=required)


def _table(name: str, *fields: NestedField) -> TableDef:
    # Field 1 is always feed_version, and each version is its own partition, so replacing one
    # version only rewrites that version's files.
    schema = Schema(_f(1, "feed_version", S, True), *fields)
    spec = PartitionSpec(PartitionField(source_id=1, field_id=1000, transform=IdentityTransform(), name="feed_version"))
    return TableDef(name, schema, spec)


ROUTES = _table(
    "gtfs_routes",
    _f(2, "route_id", S, True),
    _f(3, "route_long_name", S),
    _f(4, "route_color", S),
    _f(5, "route_text_color", S),
)
STOPS = _table(
    "gtfs_stops",
    _f(2, "stop_id", S, True),
    _f(3, "stop_name", S, True),
    _f(4, "stop_desc", S),
    _f(5, "stop_lat", D, True),
    _f(6, "stop_lon", D, True),
    _f(7, "location_type", I_, True),  # 0 = a platform (CTA "stop", 3xxxx), 1 = a station (CTA "mapid", 4xxxx)
    _f(8, "parent_station", S),  # a platform's station
    _f(9, "wheelchair_boarding", I_),
)
TRIPS = _table(
    "gtfs_trips",
    _f(2, "trip_id", S, True),
    _f(3, "route_id", S, True),
    _f(4, "service_id", S, True),
    _f(5, "direction_id", I_, True),
    _f(6, "direction", S),  # CTA's own label: North, South, East, West
    _f(7, "shape_id", S),
    _f(8, "schd_trip_id", S),
)
STOP_TIMES = _table(
    "gtfs_stop_times",
    _f(2, "trip_id", S, True),
    _f(3, "stop_sequence", I_, True),
    _f(4, "stop_id", S, True),
    # Seconds after midnight of the service day. GTFS writes late trips as "25:10:00" (past midnight,
    # same service day), so this can exceed 86,400; a plain time-of-day type couldn't hold it.
    _f(5, "arrival_s", I_, True),
    _f(6, "departure_s", I_, True),
    _f(7, "stop_headsign", S),
)
CALENDAR = _table(
    "gtfs_calendar",
    _f(2, "service_id", S, True),
    *(_f(3 + i, d, B, True) for i, d in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday"))),
    _f(8, "saturday", B, True),
    _f(9, "sunday", B, True),
    _f(10, "start_date", DT, True),
    _f(11, "end_date", DT, True),
)
FEEDS = _table(
    "gtfs_feeds",
    _f(2, "zip_sha256", S, True),  # the downloaded file itself, for tracing back to it
    _f(3, "source_url", S, True),
    _f(4, "first_loaded_at", T, True),  # when this version first arrived; kept on --force reloads
    _f(5, "loaded_at", T, True),  # the latest (re)load
    _f(6, "service_start_date", DT, True),  # the dates the timetable covers (calendar.txt)
    _f(7, "service_end_date", DT, True),
    _f(8, "routes", I_, True),
    _f(9, "stops", I_, True),
    _f(10, "trips", I_, True),
    _f(11, "stop_times", I_, True),
)
DATA_TABLES = (ROUTES, STOPS, TRIPS, STOP_TIMES, CALENDAR)
ALL = (*DATA_TABLES, FEEDS)


class FeedInvalid(Exception):
    """The zip is not a usable GTFS feed. Nothing is written."""


@dataclass
class Feed:
    version: str
    zip_sha256: str
    rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def open_zip(data: bytes) -> zipfile.ZipFile:
    """Open the download as a GTFS zip, or raise FeedInvalid (e.g. CTA served an error page)."""
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise FeedInvalid(f"not a zip file: {e}") from e
    missing = [n for n in REQUIRED_FILES if n not in z.namelist()]
    if missing:
        raise FeedInvalid(f"missing files: {', '.join(missing)}")
    return z


def feed_version(z: zipfile.ZipFile) -> str:
    """The first 12 hex characters of a hash over the timetable files' contents, in a fixed order.
    Same timetable -> same version, however it was zipped."""
    h = hashlib.sha256()
    for name in REQUIRED_FILES:
        h.update(name.encode() + b"\0")
        with z.open(name) as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        h.update(b"\0")
    return h.hexdigest()[:12]


def gtfs_seconds(hms: str) -> int:
    """'25:10:30' -> 90630. GTFS hours go past 24 for trips that run after midnight."""
    h, m, s = (int(p) for p in hms.strip().split(":"))
    return h * 3600 + m * 60 + s


def _csv(z: zipfile.ZipFile, name: str) -> Iterator[dict[str, str]]:
    # utf-8-sig drops the byte-order mark some agencies put at the start of each file.
    with z.open(name) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig", newline=""))


def _opt(v: str | None) -> str | None:
    v = (v or "").strip()
    return v or None


def _opt_int(v: str | None) -> int | None:
    v = (v or "").strip()
    return int(v) if v else None


def _date(v: str) -> date:
    return datetime.strptime(v.strip(), "%Y%m%d").date()


def parse(data: bytes, version: str | None = None) -> Feed:
    """Read the zip, keep the rail part, and check it hangs together. Raises FeedInvalid."""
    z = open_zip(data)
    version = version or feed_version(z)  # main() already hashed it; hashing ~200 MB twice is waste

    try:
        routes = [
            {
                "route_id": r["route_id"].strip(),
                "route_long_name": _opt(r.get("route_long_name")),
                "route_color": _opt(r.get("route_color")),
                "route_text_color": _opt(r.get("route_text_color")),
            }
            for r in _csv(z, "routes.txt")
            if r["route_type"].strip() == RAIL_ROUTE_TYPE
        ]
        if not routes:
            raise FeedInvalid("no rail routes (route_type 1)")
        route_ids = {r["route_id"] for r in routes}

        trips = [
            {
                "trip_id": t["trip_id"].strip(),
                "route_id": t["route_id"].strip(),
                "service_id": t["service_id"].strip(),
                "direction_id": int(t["direction_id"]),
                "direction": _opt(t.get("direction")),
                "shape_id": _opt(t.get("shape_id")),
                "schd_trip_id": _opt(t.get("schd_trip_id")),
            }
            for t in _csv(z, "trips.txt")
            if t["route_id"].strip() in route_ids
        ]
        trip_ids = {t["trip_id"] for t in trips}
        service_ids = {t["service_id"] for t in trips}

        # stop_times is by far the biggest file (~195 MB, mostly buses), so it's streamed row by row.
        stop_times: list[dict[str, Any]] = [
            {
                "trip_id": st["trip_id"].strip(),
                "stop_sequence": int(st["stop_sequence"]),
                "stop_id": st["stop_id"].strip(),
                # GTFS allows a blank time on stops that aren't timepoints. CTA rail fills every one today;
                # if that ever changes, the feed is refused as "unreadable row" (safe, and easy to spot).
                "arrival_s": gtfs_seconds(st["arrival_time"]),
                "departure_s": gtfs_seconds(st["departure_time"]),
                "stop_headsign": _opt(st.get("stop_headsign")),
            }
            for st in _csv(z, "stop_times.txt")
            if st["trip_id"].strip() in trip_ids
        ]
        used_stops = {st["stop_id"] for st in stop_times}

        all_stops = {s["stop_id"].strip(): s for s in _csv(z, "stops.txt")}
        # Keep the platforms rail trips use, plus their parent stations.
        keep = set(used_stops)
        keep |= {p for sid in used_stops if (p := _opt(all_stops.get(sid, {}).get("parent_station")))}
        stops = [
            {
                "stop_id": sid,
                "stop_name": s["stop_name"].strip(),
                "stop_desc": _opt(s.get("stop_desc")),
                "stop_lat": float(s["stop_lat"]),
                "stop_lon": float(s["stop_lon"]),
                "location_type": _opt_int(s.get("location_type")) or 0,
                "parent_station": _opt(s.get("parent_station")),
                "wheelchair_boarding": _opt_int(s.get("wheelchair_boarding")),
            }
            for sid, s in all_stops.items()
            if sid in keep
        ]

        calendar = [
            {
                "service_id": c["service_id"].strip(),
                **{d: c[d].strip() == "1" for d in ("monday", "tuesday", "wednesday", "thursday", "friday")},
                "saturday": c["saturday"].strip() == "1",
                "sunday": c["sunday"].strip() == "1",
                "start_date": _date(c["start_date"]),
                "end_date": _date(c["end_date"]),
            }
            for c in _csv(z, "calendar.txt")
            if c["service_id"].strip() in service_ids
        ]
    except (KeyError, ValueError) as e:
        # A missing column or an unreadable number/time: the feed's format isn't what we expect.
        raise FeedInvalid(f"unreadable row: {e!r}") from e

    _validate(routes, trips, stop_times, stops, used_stops, calendar)
    return Feed(
        version,
        hashlib.sha256(data).hexdigest(),
        {
            ROUTES.name: routes,
            STOPS.name: stops,
            TRIPS.name: trips,
            STOP_TIMES.name: stop_times,
            CALENDAR.name: calendar,
        },
    )


def _validate(
    routes: list[dict[str, Any]],
    trips: list[dict[str, Any]],
    stop_times: list[dict[str, Any]],
    stops: list[dict[str, Any]],
    used_stops: set[str],
    calendar: list[dict[str, Any]],
) -> None:
    """Refuse a feed that doesn't hang together, rather than load half a timetable."""
    problems = []
    trips_per_route = {r["route_id"]: 0 for r in routes}
    for t in trips:
        trips_per_route[t["route_id"]] += 1
    if empty := sorted(r for r, n in trips_per_route.items() if n == 0):
        problems.append(f"rail routes with no trips: {', '.join(empty)}")
    if not stop_times:
        problems.append("no stop times for rail trips")
    known = {s["stop_id"] for s in stops}
    if unknown := sorted(used_stops - known):
        problems.append(f"{len(unknown)} stop_ids used by rail trips but not in stops.txt, e.g. {unknown[0]}")
    # A platform's parent is the station ID the live feed and SCORED_STATIONS use, so it must exist.
    parents = {s["parent_station"] for s in stops if s["parent_station"]}
    if orphans := sorted(parents - known):
        problems.append(f"{len(orphans)} parent stations not in stops.txt, e.g. {orphans[0]}")
    services = {t["service_id"] for t in trips}
    if undated := sorted(services - {c["service_id"] for c in calendar}):
        problems.append(f"{len(undated)} service_ids used by rail trips but not in calendar.txt, e.g. {undated[0]}")
    if problems:
        raise FeedInvalid("; ".join(problems))


def download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "second-opinion-gtfs-loader"})
    with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_S) as resp:
        data: bytes = resp.read()
        return data


def version_filter(version: str) -> BooleanExpression:
    """Rows of one feed version. (pyiceberg's typing describes EqualTo's fields, not its constructor,
    which takes the column and the value positionally.)"""
    return EqualTo("feed_version", version)  # type: ignore[call-arg]


def first_loaded_at(feeds: Table, version: str) -> datetime | None:
    """When this version was first loaded, or None if it never was."""
    rows = feeds.scan(row_filter=version_filter(version), selected_fields=("first_loaded_at",)).to_arrow()
    return rows.column("first_loaded_at")[0].as_py() if len(rows) else None


def write(
    tables: dict[str, Table], feed: Feed, source_url: str, now: datetime, first_loaded: datetime | None = None
) -> dict[str, int]:
    """Replace this version's rows in every table, then write the completion marker last."""
    counts = {}
    only_this_version = version_filter(feed.version)
    with warnings.catch_warnings():
        # On a first load there is nothing to replace, and pyiceberg warns about it. That's expected here.
        warnings.filterwarnings("ignore", message="Delete operation did not match any records")
        for t in DATA_TABLES:
            rows = [{"feed_version": feed.version, **r} for r in feed.rows[t.name]]
            table = tables[t.name]
            table.overwrite(
                pa.Table.from_pylist(rows, schema=table.schema().as_arrow()), overwrite_filter=only_this_version
            )
            counts[t.name] = len(rows)
    calendar = feed.rows[CALENDAR.name]
    marker = {
        "feed_version": feed.version,
        "zip_sha256": feed.zip_sha256,
        "source_url": source_url,
        "first_loaded_at": first_loaded or now,
        "loaded_at": now,
        "service_start_date": min(c["start_date"] for c in calendar),
        "service_end_date": max(c["end_date"] for c in calendar),
        "routes": counts[ROUTES.name],
        "stops": counts[STOPS.name],
        "trips": counts[TRIPS.name],
        "stop_times": counts[STOP_TIMES.name],
    }
    feeds = tables[FEEDS.name]
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message="Delete operation did not match any records")
        feeds.overwrite(
            pa.Table.from_pylist([marker], schema=feeds.schema().as_arrow()), overwrite_filter=only_this_version
        )
    return counts


def load_tables(cfg: GtfsSettings) -> dict[str, Table]:
    return ensure_tables(make_catalog(cfg), cfg.ref_namespace, ALL)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Load CTA's GTFS rail timetable into the lake (ref.gtfs_*)")
    ap.add_argument("--file", help="read this zip instead of downloading GTFS_STATIC_URL")
    ap.add_argument("--force", action="store_true", help="load even if this feed version is already loaded")
    args = ap.parse_args(argv)

    try:
        cfg = GtfsSettings()
    except ValidationError as e:
        print(f"[gtfs] invalid config:\n{e}", file=sys.stderr)
        return 2
    print(cfg.banner(), flush=True)

    source = args.file or cfg.gtfs_static_url
    try:
        data = Path(args.file).read_bytes() if args.file else download(cfg.gtfs_static_url)
    except (OSError, urllib.error.URLError) as e:  # covers HTTP errors, timeouts and a missing --file
        print(f"[gtfs] download failed, nothing written: {e}", file=sys.stderr)
        return 1
    try:
        version = feed_version(open_zip(data))
    except FeedInvalid as e:
        print(f"[gtfs] feed rejected, nothing written: {e}", file=sys.stderr)
        return 1
    print(f"[gtfs] {len(data) / 1e6:.1f} MB, feed_version={version}", flush=True)

    try:
        tables = load_tables(cfg)
        first_loaded = first_loaded_at(tables[FEEDS.name], version)
    except Exception as e:  # the catalog or lake storage is unreachable or refused us
        print(f"[gtfs] lake unreachable, nothing written: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if first_loaded and not args.force:
        print(f"[gtfs] feed {version} is already loaded; nothing to do (use --force to reload)")
        return 0

    try:
        feed = parse(data, version)
    except FeedInvalid as e:
        print(f"[gtfs] feed rejected, nothing written: {e}", file=sys.stderr)
        return 1
    counts = write(tables, feed, source, datetime.now(UTC), first_loaded)
    print(f"[gtfs] loaded feed {version}: " + ", ".join(f"{n}={c}" for n, c in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
