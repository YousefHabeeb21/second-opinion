"""Publish the live model for the processor (PLAN.md C5, C6.6 `publish`).

dbt builds one model version per day in model.segment_times. This picks the version that should be
live today, joins it with the station order (marts.dim_station_sequences), and writes one JSON file the
processor loads. Like a nightly "export to file" job: the processor never queries the lake itself.

    s3://<serving>/model/<model_version>.json   the model (private: only live/ and stats/ are public)
    s3://<serving>/model/current-<source>.json  the pointer (live or replay), written LAST, so it never names a
                                                half-written file

Run: `make model-publish` now; the P5 `publish` DAG runs the same command nightly.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import boto3
from pydantic import ValidationError
from pyiceberg.expressions import EqualTo, GreaterThanOrEqual

from processor.catalog import make_catalog
from processor.config import PublishSettings

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from pyiceberg.catalog import Catalog

# CTA's clock: "today" and day types are Chicago dates (same as the dbt var cta_timezone and Go's model.Chicago).
CTA_TZ = ZoneInfo("America/Chicago")
DAY_TYPES = ("weekday", "saturday", "sunday")
HOURS = 24
FORMAT_VERSION = 1  # bump when the file's shape changes; the processor refuses a format it doesn't know
# How far back to look for versions: the table keeps every night's model, and only recent ones can be live.
# Each version is its own partition, so older files are skipped without being read.
VERSION_LOOKBACK_DAYS = 14


def model_key(model_version: str) -> str:
    return f"model/{model_version}.json"


def pointer_key(data_source: str) -> str:
    """One pointer per source, so a replay publish can never re-point the live processor."""
    return f"model/current-{data_source}.json"


def chicago_today(now: datetime) -> date:
    """The CTA calendar date. A nightly publish at 03:00 UTC is still the previous day in Chicago."""
    return now.astimezone(CTA_TZ).date()


def as_utc(t: datetime) -> datetime:
    """Timestamps from the lake are UTC; one without a zone (some engines drop it) is treated as UTC, not local."""
    return t.replace(tzinfo=UTC) if t.tzinfo is None else t.astimezone(UTC)


class ModelInvalid(Exception):
    """The chosen version can't be published (missing hours, empty, ...). Nothing is written."""


@dataclass(frozen=True)
class Version:
    model_version: str
    model_date: date
    built_at: datetime


def is_from_source(model_version: str, data_source: str) -> bool:
    """dbt adds "-replay" to versions trained on replay data (macros/model_version.sql), so a live
    publish can never pick a practice model, and the other way round."""
    return model_version.endswith("-replay") == (data_source == "replay")


def is_reproducible(model_version: str) -> bool:
    """Built from committed SQL: the version names a commit you can check out. "-dirty" (uncommitted
    changes) and "nogit" builds can't be rebuilt, so the scoreboard couldn't say which SQL made them."""
    parts = model_version.removesuffix("-replay").split("-")
    return parts[-1] not in ("dirty", "nogit")


def is_preview(v: Version) -> bool:
    """Built before its own date (dbt's allow_future_model_date). It saw only part of the day before
    its date, so it is never published, not even once its date arrives."""
    return chicago_today(v.built_at) < v.model_date


def pick_live_version(
    versions: list[Version], today: date, data_source: str, *, allow_dirty: bool = False
) -> Version | None:
    """The newest model_date that is not after today, ties broken by the latest build (PLAN.md C5).
    Never a future version or a preview (look-ahead), never the other source's model, and for live data
    only reproducible builds unless allow_dirty (dev experiments)."""
    ok = [
        v
        for v in versions
        if v.model_date <= today
        and not is_preview(v)
        and is_from_source(v.model_version, data_source)
        and (allow_dirty or data_source == "replay" or is_reproducible(v.model_version))
    ]
    return max(ok, key=lambda v: (v.model_date, v.built_at), default=None)


def latest_builds(rows: list[dict[str, Any]]) -> list[Version]:
    """One Version per model_version, keeping its latest build (a rebuild of a label replaces it)."""
    latest: dict[str, Version] = {}
    for r in rows:
        v = Version(r["model_version"], r["model_date"], as_utc(r["built_at"]))
        if v.model_version not in latest or v.built_at > latest[v.model_version].built_at:
            latest[v.model_version] = v
    return list(latest.values())


def build_document(
    version: Version, segment_rows: list[dict[str, Any]], pattern_rows: list[dict[str, Any]], published_at: datetime
) -> dict[str, Any]:
    """Shape the rows into the file the processor reads, checking it is complete.

    segments: {route: {"<from>><to>": {"weekday": [24 p50 seconds], "saturday": [...], "sunday": [...]}}}
    patterns: each route's station lists in order, with the platform (stop_id) of every stop.
    """
    grid: dict[tuple[str, str, str], dict[str, list[float | None]]] = defaultdict(
        lambda: {d: [None] * HOURS for d in DAY_TYPES}
    )
    for r in segment_rows:
        if r["day_type"] not in DAY_TYPES or not 0 <= r["hour_of_day"] < HOURS:
            raise ModelInvalid(f"unexpected day_type/hour {r['day_type']}/{r['hour_of_day']}")
        if r["p50_s"] is None:
            raise ModelInvalid(f"null p50 for {r['route']} {r['from_station_id']}>{r['to_station_id']}")
        grid[(r["route"], r["from_station_id"], r["to_station_id"])][r["day_type"]][r["hour_of_day"]] = round(
            float(r["p50_s"]), 1
        )
    if not grid:
        raise ModelInvalid(f"version {version.model_version} has no rows")

    segments: dict[str, dict[str, dict[str, list[float | None]]]] = defaultdict(dict)
    for (route, a, b), by_day in sorted(grid.items()):
        if any(v is None for hours in by_day.values() for v in hours):
            raise ModelInvalid(f"{route} {a}>{b} is missing hours (expected 3 day types x 24)")
        segments[route][f"{a}>{b}"] = by_day

    stops: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in sorted(pattern_rows, key=lambda r: (r["route"], r["pattern_id"], r["seq"])):
        stops[(r["route"], r["pattern_id"])].append(r)
    patterns = []
    for (route, pattern_id), rows in sorted(stops.items()):
        if [r["seq"] for r in rows] != list(range(1, len(rows) + 1)):
            raise ModelInvalid(f"pattern {route}/{pattern_id} has gaps in seq")
        patterns.append(
            {
                "route": route,
                "pattern_id": pattern_id,
                "trip_count": rows[0]["trip_count"],
                "last_station_id": rows[0]["last_station_id"],
                "stations": [r["station_id"] for r in rows],
                "stops": [r["stop_id"] for r in rows],
            }
        )
    if not patterns:
        raise ModelInvalid("no station patterns")

    return {
        "format_version": FORMAT_VERSION,
        "model_version": version.model_version,
        "model_date": version.model_date.isoformat(),
        "built_at": as_utc(version.built_at).isoformat(),
        "published_at": published_at.astimezone(UTC).isoformat(),
        "day_types": list(DAY_TYPES),
        "segments": dict(segments),
        "patterns": patterns,
    }


def steps_without_times(doc: dict[str, Any]) -> int:
    """Pattern steps the model has no time for: the timetable changed after the model was built.
    The processor skips predictions across those; reported so a gap is visible."""
    missing = 0
    for p in doc["patterns"]:
        seg = doc["segments"].get(p["route"], {})
        missing += sum(f"{a}>{b}" not in seg for a, b in zip(p["stations"], p["stations"][1:], strict=False))
    return missing


def read_model(
    catalog: Catalog, cfg: PublishSettings, today: date, *, allow_dirty: bool
) -> tuple[Version | None, list[dict[str, Any]], list[dict[str, Any]]]:
    """Pick the live version and read its rows. Both reads of segment_times use the same snapshot, so a
    rebuild landing in between can't mix one build's built_at with another's rows."""
    seg = catalog.load_table(f"{cfg.model_namespace}.segment_times")
    snapshot = seg.current_snapshot()
    if snapshot is None:
        return None, [], []
    recent = GreaterThanOrEqual("model_date", (today - timedelta(days=VERSION_LOOKBACK_DAYS)).isoformat())  # type: ignore[call-arg]  # see gtfs.version_filter
    builds = (
        seg.scan(
            row_filter=recent,
            selected_fields=("model_version", "model_date", "built_at"),
            snapshot_id=snapshot.snapshot_id,
        )
        .to_arrow()
        .group_by(["model_version", "model_date"])
        .aggregate([("built_at", "max")])
        .rename_columns(["model_version", "model_date", "built_at"])
    )
    chosen = pick_live_version(latest_builds(builds.to_pylist()), today, cfg.data_source, allow_dirty=allow_dirty)
    if chosen is None:
        return None, [], []
    segment_rows = (
        seg.scan(
            row_filter=EqualTo("model_version", chosen.model_version),  # type: ignore[call-arg]  # see gtfs.version_filter
            selected_fields=("route", "from_station_id", "to_station_id", "day_type", "hour_of_day", "p50_s"),
            snapshot_id=snapshot.snapshot_id,
        )
        .to_arrow()
        .to_pylist()
    )
    seq = catalog.load_table(f"{cfg.marts_namespace}.dim_station_sequences")
    pattern_rows = (
        seq.scan(
            selected_fields=("route", "pattern_id", "seq", "station_id", "stop_id", "trip_count", "last_station_id")
        )
        .to_arrow()
        .to_pylist()
    )
    return chosen, segment_rows, pattern_rows


def write(s3: S3Client, bucket: str, doc: dict[str, Any], data_source: str) -> None:
    """The model file first, then the pointer: a reader that sees the new pointer always finds the file."""
    key = model_key(doc["model_version"])
    body = json.dumps(doc, separators=(",", ":")).encode()
    s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")
    pointer = {"model_version": doc["model_version"], "key": key, "published_at": doc["published_at"]}
    s3.put_object(
        Bucket=bucket, Key=pointer_key(data_source), Body=json.dumps(pointer).encode(), ContentType="application/json"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Publish today's model (model.segment_times) as JSON for the processor")
    ap.add_argument("--dry-run", action="store_true", help="pick and check the version, but write nothing")
    ap.add_argument(
        "--allow-dirty", action="store_true", help="dev only: a live model built from uncommitted SQL may go live"
    )
    args = ap.parse_args(argv)

    try:
        cfg = PublishSettings()
    except ValidationError as e:
        print(f"[publish-model] invalid config:\n{e}", file=sys.stderr)
        return 2
    print(cfg.banner(), flush=True)

    now = datetime.now(UTC)
    today = chicago_today(now)
    try:
        chosen, segment_rows, pattern_rows = read_model(make_catalog(cfg), cfg, today, allow_dirty=args.allow_dirty)
    except Exception as e:  # the catalog or lake storage is unreachable or refused us
        print(f"[publish-model] lake unreachable, nothing written: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    if chosen is None:
        clean = "" if args.allow_dirty else " (built from committed SQL; --allow-dirty to accept others)"
        print(
            f"[publish-model] no {cfg.data_source} model dated {today} or earlier{clean}; nothing written",
            file=sys.stderr,
        )
        return 1

    try:
        doc = build_document(chosen, segment_rows, pattern_rows, now)
    except ModelInvalid as e:
        print(f"[publish-model] {chosen.model_version} rejected, nothing written: {e}", file=sys.stderr)
        return 1

    n_segments = sum(len(s) for s in doc["segments"].values())
    summary = (
        f"{chosen.model_version} (built {doc['built_at']}): {n_segments} segments, {len(doc['patterns'])} patterns, "
        f"{steps_without_times(doc)} steps without times"
    )
    if args.dry_run:
        print(f"[publish-model] dry run, would publish {summary}")
        return 0
    write(boto3.session.Session(region_name=cfg.aws_region).client("s3"), cfg.serving_bucket, doc, cfg.data_source)
    print(f"[publish-model] published {summary} -> s3://{cfg.serving_bucket}/{pointer_key(cfg.data_source)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
