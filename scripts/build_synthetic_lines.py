"""Build fixtures/synthetic/lines.json from CTA's GTFS schedule.

The synthetic replay generator (services/ingest/cmd/synth) needs each L line's stations in order and a
typical travel time between them, so fake trains move like real ones and use real station IDs.

For each rail route and direction it takes the most common stop pattern on weekday trips, maps each
stop to its station (GTFS parent_station = CTA "mapid"), and the median scheduled seconds between stops.

Usage: python3 scripts/build_synthetic_lines.py <google_transit.zip> fixtures/synthetic/lines.json
Standard library only.
"""

from __future__ import annotations

import csv
import io
import json
import statistics
import sys
import zipfile
from collections import Counter, defaultdict

ROUTES = ["Red", "Blue", "Brn", "G", "Org", "P", "Pink", "Y"]

# CTA trDr "1" terminal for each route (Train Tracker API docs). The other direction is "5".
DIRECTION_1_TERMINAL = {
    "Red": "Howard",
    "Blue": "O'Hare",
    "Brn": "Kimball",
    "G": "Harlem/Lake",
    "Org": "Loop",
    "P": "Linden",
    "Pink": "Loop",
    "Y": "Skokie",
}


# Routes that run around the downtown Loop. Their trains are labelled "Loop" heading in, and this
# trDr is used for that leg (Train Tracker API docs).
LOOP_BOUND_TRDR = {"Brn": "5", "Org": "1", "Pink": "1"}
OUTER_TERMINALS = {"Brn": "Kimball", "Org": "Midway", "Pink": "54th/Cermak"}


def is_outer_terminal(route: str, name: str) -> bool:
    return OUTER_TERMINALS[route].lower() in name.lower()


def build_stations(pattern, times, stops) -> list[dict]:
    stations = []
    for i, stop_id in enumerate(pattern):
        stop = stops[stop_id]
        station_id = stop.get("parent_station") or stop_id
        station = stops.get(station_id, stop)
        secs_to_next = None
        if i + 1 < len(pattern):
            gaps = [t[i + 1] - t[i] for t in times if t[i + 1] >= t[i]]
            secs_to_next = max(int(statistics.median(gaps)), 30) if gaps else 90
        stations.append(
            {
                "station_id": station_id,
                "stop_id": stop_id,
                "name": station["stop_name"],
                "lat": round(float(stop["stop_lat"]), 5),
                "lon": round(float(stop["stop_lon"]), 5),
                "secs_to_next": secs_to_next,
            }
        )
    return stations


def split_round_trip(stations: list[dict]) -> list[list[dict]]:
    """A trip that starts and ends at the same station is split at the station farthest from the start."""
    if stations[0]["station_id"] != stations[-1]["station_id"]:
        return [stations]
    start = stations[0]
    far = max(range(len(stations)), key=lambda i: (stations[i]["lat"] - start["lat"]) ** 2 + (stations[i]["lon"] - start["lon"]) ** 2)
    return [stations[: far + 1], stations[far:]]


def reverse_leg(stations: list[dict]) -> list[dict]:
    rev = list(reversed(stations))
    gaps = [s["secs_to_next"] for s in stations[:-1]][::-1]
    return [{**s, "secs_to_next": gaps[i] if i < len(gaps) else None} for i, s in enumerate(rev)]


def read_csv(z: zipfile.ZipFile, name: str):
    with z.open(name) as f:
        yield from csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig"))


def to_secs(hms: str) -> int:
    h, m, s = (int(x) for x in hms.split(":"))
    return h * 3600 + m * 60 + s


def main(zip_path: str, out_path: str) -> None:
    z = zipfile.ZipFile(zip_path)

    weekday_services = {
        r["service_id"] for r in read_csv(z, "calendar.txt") if r["monday"] == "1" and r["friday"] == "1"
    }
    trips = {
        r["trip_id"]: (r["route_id"], r["direction_id"])
        for r in read_csv(z, "trips.txt")
        if r["route_id"] in ROUTES and r["service_id"] in weekday_services
    }
    stops = {r["stop_id"]: r for r in read_csv(z, "stops.txt")}

    # stop_times.txt is ~200 MB: stream it and keep rail trips only.
    trip_stops: dict[str, list[tuple[int, str, int]]] = defaultdict(list)
    for r in read_csv(z, "stop_times.txt"):
        if r["trip_id"] in trips:
            trip_stops[r["trip_id"]].append((int(r["stop_sequence"]), r["stop_id"], to_secs(r["arrival_time"])))

    patterns: dict[tuple[str, str], Counter] = defaultdict(Counter)
    pattern_trips: dict[tuple[str, str, tuple[str, ...]], list[list[int]]] = defaultdict(list)
    for trip_id, rows in trip_stops.items():
        rows.sort()
        key = trips[trip_id]
        pattern = tuple(stop_id for _, stop_id, _ in rows)
        patterns[key][pattern] += 1
        pattern_trips[(*key, pattern)].append([t for _, _, t in rows])

    lines = []
    for route in ROUTES:
        legs = []
        for direction_id in ("0", "1"):
            if not patterns[(route, direction_id)]:
                continue
            pattern, _ = patterns[(route, direction_id)].most_common(1)[0]
            times = pattern_trips[(route, direction_id, pattern)]
            stations = build_stations(pattern, times, stops)
            legs.extend(split_round_trip(stations))
        if len(legs) == 1:  # one-way only in GTFS: the other direction is the same stations reversed
            legs.append(reverse_leg(legs[0]))
        for leg in legs:
            terminal = leg[-1]["name"]
            is_dir1 = DIRECTION_1_TERMINAL[route].lower() in terminal.lower()
            if route in LOOP_BOUND_TRDR and not is_outer_terminal(route, terminal):
                tr_dr, terminal = LOOP_BOUND_TRDR[route], "Loop"
            else:
                tr_dr = "1" if is_dir1 else "5"
            leg[-1] = {**leg[-1], "secs_to_next": None}
            lines.append(
                {
                    "route": route,
                    "tr_dr": tr_dr,
                    "destination_name": terminal,
                    "destination_station_id": leg[-1]["station_id"],
                    "stations": leg,
                }
            )
            print(f"{route:5} trDr={tr_dr} {leg[0]['name']:>22} -> {terminal:22} {len(leg):3} stations", file=sys.stderr)

    with open(out_path, "w") as f:
        json.dump({"source": "CTA GTFS static feed (weekday, most common pattern)", "lines": lines}, f, indent=1)
        f.write("\n")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
