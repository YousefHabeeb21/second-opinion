"""Publish the dashboard's history files, stats/scoreboard.json and stats/stations.json (docs/design.md C7).

dbt computes every number (models/stats/: the stats_* tables, from the scored pairs). This only reads those
small tables and writes them as JSON in the shape the dashboard wants. The publish DAG runs it after
tonight's build passed its tests.

Honesty rule (C4): a cell with fewer than min_cell_pairs pairs (enough_pairs = false) keeps its counts, but
its rates and errors are written as null, so no screen can show a number that small a sample can't support.

Provenance: dbt's stats_meta row says which day, DATA_SOURCE, code and model the tables came from. Nothing is
published if it doesn't match: another source's numbers, a build from uncommitted SQL (live, unless
--allow-dirty), a model other than the one Airflow just tested (--version), or tables from different builds.
The same facts go into both files, so every public number says where it came from.

Usage:  python -m processor.publish_stats [--version <model_version>] [--allow-dirty] [--dry-run]
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING, Any

import boto3
from pydantic import ValidationError

from processor.catalog import make_catalog
from processor.config import StatsSettings
from processor.modelfile import chicago_today
from processor.publish_model import is_reproducible

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from pyiceberg.catalog import Catalog

FORMAT_VERSION = 1
SCOREBOARD_KEY = "stats/scoreboard.json"
STATIONS_KEY = "stats/stations.json"
# Rebuilt once a night, so browsers and a CDN can keep a copy for a few minutes.
STATS_CACHE_CONTROL = "public, max-age=300"

COUNTS = ("pairs", "enough_pairs", "bias_corrected_pairs", "so_wins", "cta_wins", "ties")
# Shown only when the cell has enough pairs (null otherwise).
MEASURES = (
    "so_win_rate",
    "cta_win_rate",
    "so_mae_s",
    "cta_mae_s",
    "so_mae_raw_s",
    "cta_mae_raw_s",
    "so_p90_s",
    "cta_p90_s",
    "so_median_bias_s",
    "cta_median_bias_s",
    "so_within_1min_rate",
    "cta_within_1min_rate",
)
Row = dict[str, Any]


def _num(v: Any, name: str) -> float | None:
    if v is None:
        return None
    return round(float(v), 3 if name.endswith("_rate") else 1)


def metrics(r: Row) -> Row:
    """One scoreboard cell: counts always, rates and errors only with enough pairs."""
    enough = bool(r.get("enough_pairs"))
    out: Row = {k: (bool(r[k]) if k == "enough_pairs" else int(r[k] or 0)) for k in COUNTS}
    out.update({k: (_num(r.get(k), k) if enough else None) for k in MEASURES})
    return out


def _day(v: Any) -> str | None:
    return v.isoformat() if isinstance(v, date) else v


class StatsRefused(Exception):
    """The stats tables can't be published as they are (see check_meta)."""


THRESHOLDS = (
    "min_cell_pairs",
    "tie_seconds",
    "leader_tie_seconds",
    "horizon_max_minutes",
    "pairing_window_seconds",
    "truth_wait_minutes",
    "bias_days",
    "min_bias_pairs",
)


def check_meta(
    meta_rows: list[Row],
    tables: dict[str, list[Row]],
    data_source: str,
    version: str | None,
    allow_dirty: bool,
    today: date,
) -> Row:
    """The one stats_meta row, if these tables may be published; otherwise StatsRefused says why."""
    if len(meta_rows) != 1:
        raise StatsRefused(f"stats_meta has {len(meta_rows)} rows, expected 1")
    meta = meta_rows[0]
    yesterday = today - timedelta(days=1)
    if meta["as_of"] >= today:  # a preview build (allow_future_model_date): today hasn't finished
        raise StatsRefused(f"the stats are as of {meta['as_of']}, which includes today's unfinished day")
    # By hand, e.g. after a manual dbt build with an old model_date (tonight's build fixes it). Airflow's
    # --version already pins them to tonight's build, which may have finished just after midnight.
    if version is None and meta["as_of"] < yesterday:
        raise StatsRefused(
            f"the stats are as of {meta['as_of']}, older than yesterday ({yesterday}); run tonight's build"
        )
    if meta["source"] != data_source:
        raise StatsRefused(f"the stats were built from {meta['source']} data, but DATA_SOURCE={data_source}")
    if version is not None and meta["model_version"] != version:
        raise StatsRefused(f"the stats were built with {meta['model_version']}, not the tested {version}")
    if data_source == "live" and not allow_dirty and not is_reproducible(str(meta["code_version"])):
        raise StatsRefused(f"built from uncommitted SQL ({meta['code_version']}); --allow-dirty to publish anyway")
    for name, rows in tables.items():
        days = {r["as_of"] for r in rows}
        if days - {meta["as_of"]}:
            raise StatsRefused(f"{name} is from another build (as of {sorted(map(str, days))}, not {meta['as_of']})")
    return meta


def provenance(meta: Row) -> Row:
    return {
        "source": meta["source"],
        "as_of": _day(meta["as_of"]),
        "model_version": meta["model_version"],
        "code_version": meta["code_version"],
        "built_at": iso(meta["built_at"]),
    }


def build_scoreboard(scoreboard: list[Row], daily: list[Row], coverage: list[Row], meta: Row, now: datetime) -> Row:
    as_of: date = meta["as_of"]
    periods: Row = {}
    windows = {"last_7_days": (as_of - timedelta(days=6)).isoformat(), "all_time": None}
    for name in ("last_7_days", "all_time"):
        rows = [r for r in scoreboard if r["period"] == name]
        overall = next((r for r in rows if r["scope"] == "overall"), None)
        line_horizon: dict[str, Row] = {}
        for r in rows:
            if r["scope"] == "line_horizon":
                line_horizon.setdefault(r["route"], {})[r["horizon_bucket"]] = metrics(r)
        periods[name] = {
            # the window asked for, and the first and last day that actually had pairs in it
            "window": {"from": windows[name], "to": as_of.isoformat()},
            "from": _day(overall["from_date"]) if overall else None,
            "to": _day(overall["to_date"]) if overall else None,
            "overall": metrics(overall) if overall else None,
            "by_line": {r["route"]: metrics(r) for r in rows if r["scope"] == "line"},
            "by_horizon": {r["horizon_bucket"]: metrics(r) for r in rows if r["scope"] == "horizon"},
            "by_line_horizon": line_horizon,
            "by_station": {r["station_id"]: metrics(r) for r in rows if r["scope"] == "station"},
            "by_model_version": {r["model_version"]: metrics(r) for r in rows if r["scope"] == "model_version"},
            # Chicago hour of day ("0".."23", JSON keys are strings): when in the day each side does better
            "by_hour": {str(int(r["hour_of_day"])): metrics(r) for r in rows if r["scope"] == "hour"},
        }

    def cover(r: Row) -> Row:
        keys = (
            "cta_predictions",
            "paired",
            "scored",
            "unpaired_in_horizon",
            "beyond_horizon",
            "schedule_only",
            "ghosts",
        )
        out: Row = {k: int(r[k] or 0) for k in keys}
        out["answered_share"] = _num(r.get("answered_share"), "answered_share_rate")
        return out

    return {
        "format_version": FORMAT_VERSION,
        "generated_at": iso(now),
        **provenance(meta),
        "thresholds": {k: meta[k] for k in THRESHOLDS},
        "periods": periods,
        "daily": [
            {"service_date": _day(r["service_date"]), "route": "all" if r["route"] == "*" else r["route"], **metrics(r)}
            for r in sorted(daily, key=lambda r: (_day(r["service_date"]), r["route"]))
        ],
        "coverage": {
            "all": next((cover(r) for r in coverage if r["route"] == "*"), None),
            "by_line": {r["route"]: cover(r) for r in coverage if r["route"] != "*"},
        },
    }


def build_stations(stations: list[Row], platforms: list[Row], lines: list[Row], meta: Row, now: datetime) -> Row:
    by_station: dict[str, list[Row]] = {}
    for p in sorted(platforms, key=lambda p: p["stop_id"]):
        by_station.setdefault(p["station_id"], []).append({"stop_id": p["stop_id"], "label": p["platform_label"]})
    out = []
    for s in sorted(stations, key=lambda s: s["station_name"]):
        enough = bool(s.get("enough_pairs"))
        out.append(
            {
                "station_id": s["station_id"],
                "name": s["station_name"],
                "lines": (s.get("routes") or "").split(",") if s.get("routes") else [],
                "lat": s["lat"],
                "lon": s["lon"],
                "accessible": bool(s.get("is_accessible")),
                "platforms": by_station.get(s["station_id"], []),
                "last_7_days": {
                    "pairs": int(s.get("pairs") or 0),
                    "enough_pairs": enough,
                    "so_win_rate": _num(s.get("so_win_rate"), "so_win_rate") if enough else None,
                    "cta_win_rate": _num(s.get("cta_win_rate"), "cta_win_rate") if enough else None,
                    "so_mae_s": _num(s.get("so_mae_s"), "so_mae_s") if enough else None,
                    "cta_mae_s": _num(s.get("cta_mae_s"), "cta_mae_s") if enough else None,
                    "leader": s.get("leader") if enough else None,
                },
            }
        )
    return {
        "format_version": FORMAT_VERSION,
        "generated_at": iso(now),
        **provenance(meta),
        # the dashboard's line names and colours come from CTA's timetable, never hard-coded in the UI
        "lines": [
            {"route": r["route"], "name": r["line_name"], "color": r["color"], "text_color": r["text_color"]}
            for r in sorted(lines, key=lambda r: r["route"])
        ],
        "stations": out,
    }


def iso(t: datetime) -> str:
    return t.astimezone(UTC).isoformat().replace("+00:00", "Z")


def read(catalog: Catalog, namespace: str, table: str) -> list[Row]:
    """A whole stats table (they are small). dbt already filtered them to DATA_SOURCE where that applies."""
    rows: list[Row] = catalog.load_table(f"{namespace}.{table}").scan().to_arrow().to_pylist()
    return rows


def write(s3: S3Client, bucket: str, key: str, doc: Row) -> None:
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=json.dumps(doc, separators=(",", ":")).encode(),
        ContentType="application/json",
        CacheControl=STATS_CACHE_CONTROL,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Publish stats/scoreboard.json and stats/stations.json")
    ap.add_argument("--version", help="the model version Airflow just tested; refuse stats built with another")
    ap.add_argument("--allow-dirty", action="store_true", help="dev only: publish stats built from uncommitted SQL")
    ap.add_argument("--dry-run", action="store_true", help="read and build the files, but write nothing")
    args = ap.parse_args(argv)
    try:
        cfg = StatsSettings()  # read from the environment
    except ValidationError as e:
        print(f"[publish-stats] invalid config:\n{e}", file=sys.stderr)
        return 2
    print(cfg.banner(), flush=True)

    now = datetime.now(UTC)
    ns = cfg.marts_namespace
    try:
        catalog = make_catalog(cfg)
        tables = {
            t: read(catalog, ns, t) for t in ("stats_scoreboard", "stats_daily", "stats_coverage", "stats_stations")
        }
        meta_rows, platforms, lines = (read(catalog, ns, t) for t in ("stats_meta", "dim_platforms", "dim_lines"))
    except Exception as e:  # the catalog or lake storage is unreachable, or dbt hasn't built the tables yet
        print(
            f"[publish-stats] couldn't read the stats tables, nothing written: {type(e).__name__}: {e}", file=sys.stderr
        )
        return 1
    try:
        meta = check_meta(meta_rows, tables, cfg.data_source, args.version, args.allow_dirty, chicago_today(now))
    except StatsRefused as e:
        print(f"[publish-stats] refused, nothing written: {e}", file=sys.stderr)
        return 1
    scoreboard = build_scoreboard(
        tables["stats_scoreboard"], tables["stats_daily"], tables["stats_coverage"], meta, now
    )
    stations = build_stations(tables["stats_stations"], platforms, lines, meta, now)

    week = scoreboard["periods"]["last_7_days"]["overall"]
    summary = (
        f"{meta['source']} as of {_day(meta['as_of'])} ({meta['model_version']}): {week['pairs'] if week else 0} "
        f"pairs in the last 7 days, {len(scoreboard['daily'])} daily points, {len(stations['stations'])} stations"
    )
    if args.dry_run:
        print(f"[publish-stats] dry run, would publish {summary}")
        return 0
    try:
        s3 = boto3.session.Session(region_name=cfg.aws_region).client("s3")
        write(s3, cfg.serving_bucket, STATIONS_KEY, stations)  # first: the scoreboard refers to its station IDs
        write(s3, cfg.serving_bucket, SCOREBOARD_KEY, scoreboard)
    except Exception as e:
        print(f"[publish-stats] write failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print(f"[publish-stats] published {summary} -> s3://{cfg.serving_bucket}/stats/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
