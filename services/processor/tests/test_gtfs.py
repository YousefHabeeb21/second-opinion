"""GTFS loader: keeps only the L, reads GTFS times, refuses broken feeds, writes safely (processor.gtfs)."""

from __future__ import annotations

import io
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pyarrow as pa
import pytest
from pyiceberg.expressions import BooleanExpression
from pyiceberg.schema import Schema

from processor import gtfs

ROUTES = """route_id,route_short_name,route_long_name,route_type,route_color,route_text_color
Red,,Red Line,1,c60c30,ffffff
22,22,Clark,3,565a5c,ffffff
"""
TRIPS = """route_id,service_id,trip_id,direction_id,block_id,shape_id,direction,wheelchair_accessible,schd_trip_id
Red,W1,T1,0,B1,S1,North,1,R1
Red,W1,T2,1,B2,S2,South,1,R2
22,W1,BUS1,0,B3,S3,North,1,X1
"""
STOPS = """stop_id,stop_code,stop_name,stop_desc,stop_lat,stop_lon,location_type,parent_station,wheelchair_boarding
40380,,Clark/Lake,,41.885737,-87.630886,1,,1
30074,,Clark/Lake (Red-bound),,41.885737,-87.630886,0,40380,1
41450,,Chicago/State,,41.896671,-87.628176,1,,1
30280,,Chicago (Red-bound),,41.896671,-87.628176,0,41450,1
1001,,Clark & Lake (bus),,41.8857,-87.6308,0,,1
"""
STOP_TIMES = """trip_id,arrival_time,departure_time,stop_id,stop_sequence,stop_headsign,pickup_type,shape_dist_traveled
T1,23:58:00,23:58:30,30074,1,Howard,0,0
T1,25:01:15,25:01:15,30280,2,Howard,0,100
T2,08:00:00,08:00:00,30280,1,95th,0,0
BUS1,08:00:00,08:00:00,1001,1,North,0,0
"""
CALENDAR = """service_id,monday,tuesday,wednesday,thursday,friday,saturday,sunday,start_date,end_date
W1,1,1,1,1,1,0,0,20261101,20270131
"""


def make_zip(**overrides: Any) -> bytes:
    # date_time sets the file dates inside the zip (a re-zip of the same timetable changes only these).
    date_time = overrides.pop("date_time", (2026, 1, 1, 0, 0, 0))
    files = {
        "routes.txt": ROUTES,
        "trips.txt": TRIPS,
        "stops.txt": STOPS,
        "stop_times.txt": STOP_TIMES,
        "calendar.txt": CALENDAR,
    }
    for name, body in overrides.items():
        files[f"{name}.txt"] = body
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            if body is not None:
                # A byte-order mark at the start, like some agencies' exports.
                z.writestr(zipfile.ZipInfo(name, date_time=date_time), "\ufeff" + body)
    return buf.getvalue()


def test_keeps_only_rail() -> None:
    feed = gtfs.parse(make_zip())
    assert [r["route_id"] for r in feed.rows["gtfs_routes"]] == ["Red"]
    assert {t["trip_id"] for t in feed.rows["gtfs_trips"]} == {"T1", "T2"}
    assert {st["trip_id"] for st in feed.rows["gtfs_stop_times"]} == {"T1", "T2"}
    # Rail platforms plus their parent stations; the bus stop is dropped.
    assert {s["stop_id"] for s in feed.rows["gtfs_stops"]} == {"40380", "30074", "41450", "30280"}


def test_reads_gtfs_fields() -> None:
    feed = gtfs.parse(make_zip())
    t1 = sorted((st for st in feed.rows["gtfs_stop_times"] if st["trip_id"] == "T1"), key=lambda r: r["stop_sequence"])
    assert t1[0]["arrival_s"] == 23 * 3600 + 58 * 60
    assert t1[0]["departure_s"] == 23 * 3600 + 58 * 60 + 30
    assert t1[1]["arrival_s"] == 25 * 3600 + 75  # past midnight, same service day
    platform = next(s for s in feed.rows["gtfs_stops"] if s["stop_id"] == "30074")
    assert platform["parent_station"] == "40380"
    assert platform["location_type"] == 0
    assert platform["stop_desc"] is None
    cal = feed.rows["gtfs_calendar"][0]
    assert cal["monday"] is True and cal["saturday"] is False
    assert cal["start_date"] == date(2026, 11, 1)


def test_gtfs_seconds() -> None:
    assert gtfs.gtfs_seconds("00:00:00") == 0
    assert gtfs.gtfs_seconds("8:05:09") == 8 * 3600 + 5 * 60 + 9
    assert gtfs.gtfs_seconds("26:00:00") == 26 * 3600


def test_version_follows_the_timetable_not_the_zip() -> None:
    a = make_zip()
    rezipped = make_zip(date_time=(2026, 12, 9, 4, 0, 0))  # same contents, new file dates inside
    assert a != rezipped
    assert gtfs.parse(a).version == gtfs.parse(rezipped).version
    assert gtfs.parse(a).zip_sha256 != gtfs.parse(rezipped).zip_sha256
    assert gtfs.parse(make_zip(calendar=CALENDAR.replace("20270131", "20270228"))).version != gtfs.parse(a).version
    assert len(gtfs.parse(a).version) == 12


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"stop_times": None}, "missing files: stop_times.txt"),
        ({"routes": ROUTES.replace("Red,,Red Line,1", "Red,,Red Line,3")}, "no rail routes"),
        ({"stops": STOPS.replace("30280,", "39999,")}, "used by rail trips but not in stops.txt"),
        ({"trips": TRIPS.replace("Red,W1,T1", "Blue,W1,T1").replace("Red,W1,T2", "Blue,W1,T2")}, "no trips: Red"),
        ({"stop_times": STOP_TIMES.replace("23:58:00", "late")}, "unreadable row"),
        ({"stops": STOPS.replace("40380,,Clark/Lake,,41.885737,-87.630886,1,,1\n", "")}, "parent stations not in"),
        ({"calendar": CALENDAR.replace("W1,", "SAT,")}, "not in calendar.txt"),
    ],
)
def test_refuses_broken_feeds(overrides: dict[str, str | None], message: str) -> None:
    with pytest.raises(gtfs.FeedInvalid, match=message):
        gtfs.parse(make_zip(**overrides))


def test_refuses_non_zip() -> None:
    with pytest.raises(gtfs.FeedInvalid, match="not a zip"):
        gtfs.parse(b"<html>maintenance</html>")


class FakeTable:
    """Records overwrite calls, in order, across all tables."""

    def __init__(self, name: str, schema: Schema, log: list[tuple[str, pa.Table, BooleanExpression]]) -> None:
        self.name, self._schema, self.log = name, schema, log

    def schema(self) -> Schema:
        return self._schema

    def overwrite(self, df: pa.Table, overwrite_filter: BooleanExpression) -> None:
        self.log.append((self.name, df, overwrite_filter))


def test_write_replaces_by_version_and_marks_complete_last() -> None:
    log: list[tuple[str, pa.Table, BooleanExpression]] = []
    tables: dict[str, Any] = {t.name: FakeTable(t.name, t.schema, log) for t in gtfs.ALL}
    feed = gtfs.parse(make_zip())
    now = datetime(2026, 12, 9, tzinfo=UTC)
    counts = gtfs.write(tables, feed, "https://example.test/gtfs.zip", now)

    assert [name for name, _, _ in log][-1] == "gtfs_feeds"  # the completion marker goes last
    assert {name for name, _, _ in log} == {t.name for t in gtfs.ALL}
    for _, df, flt in log:
        assert set(df.column("feed_version").to_pylist()) == {feed.version}
        assert str(flt) == str(gtfs.version_filter(feed.version))  # replace, never append twice
    marker = log[-1][1].to_pylist()[0]
    assert marker["stop_times"] == counts["gtfs_stop_times"] == 3
    assert marker["zip_sha256"] == feed.zip_sha256
    assert marker["first_loaded_at"] == marker["loaded_at"] == now  # a first load
    assert marker["service_start_date"] == date(2026, 11, 1)
    assert marker["service_end_date"] == date(2027, 1, 31)


def test_reload_keeps_first_loaded_at() -> None:
    # So a --force reload of an old timetable can't make it "current" again (current = latest first load).
    log: list[tuple[str, pa.Table, BooleanExpression]] = []
    tables: dict[str, Any] = {t.name: FakeTable(t.name, t.schema, log) for t in gtfs.ALL}
    first = datetime(2026, 11, 10, tzinfo=UTC)
    gtfs.write(tables, gtfs.parse(make_zip()), "u", datetime(2026, 12, 9, tzinfo=UTC), first)
    marker = log[-1][1].to_pylist()[0]
    assert marker["first_loaded_at"] == first
    assert marker["loaded_at"] == datetime(2026, 12, 9, tzinfo=UTC)


@pytest.fixture
def gtfs_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Path, list[datetime | None]]:
    """main() with real settings and a real zip on disk, but no lake: load_tables and write are faked."""
    for k, v in {
        "APP_ENV": "dev",
        "AWS_REGION": "us-east-2",
        "CATALOG_TYPE": "rest",
        "CATALOG_URI": "http://iceberg-rest:8181",
        "GTFS_STATIC_URL": "https://example.test/google_transit.zip",
        "REF_NAMESPACE": "ref",
    }.items():
        monkeypatch.setenv(k, v)
    zip_path = tmp_path / "feed.zip"
    zip_path.write_bytes(make_zip())
    writes: list[datetime | None] = []

    def fake_write(tables: Any, feed: Any, src: str, now: datetime, first: datetime | None = None) -> dict[str, int]:
        writes.append(first)
        return {}

    monkeypatch.setattr(gtfs, "load_tables", lambda cfg: {t.name: None for t in gtfs.ALL})
    monkeypatch.setattr(gtfs, "write", fake_write)
    return zip_path, writes


FIRST = datetime(2026, 11, 10, tzinfo=UTC)


def test_main_skips_a_loaded_version(gtfs_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path, writes = gtfs_env
    monkeypatch.setattr(gtfs, "first_loaded_at", lambda feeds, v: FIRST)
    assert gtfs.main(["--file", str(zip_path)]) == 0
    assert writes == []


def test_main_force_reloads_and_keeps_first_load(gtfs_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path, writes = gtfs_env
    monkeypatch.setattr(gtfs, "first_loaded_at", lambda feeds, v: FIRST)
    assert gtfs.main(["--file", str(zip_path), "--force"]) == 0
    assert writes == [FIRST]


def test_main_loads_a_new_version(gtfs_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path, writes = gtfs_env
    monkeypatch.setattr(gtfs, "first_loaded_at", lambda feeds, v: None)
    assert gtfs.main(["--file", str(zip_path)]) == 0
    assert writes == [None]


def test_main_reports_a_failed_download(gtfs_env: Any, capsys: pytest.CaptureFixture[str]) -> None:
    _, writes = gtfs_env
    assert gtfs.main(["--file", "/no/such/file.zip"]) == 1
    assert "download failed" in capsys.readouterr().err
    assert writes == []
