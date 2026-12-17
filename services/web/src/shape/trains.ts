// Map data: live/trains.json -> GeoJSON points, coloured by line from stats/stations.json (never hard-coded).
import type { Line, Station, Train } from "../types";

export const UNKNOWN_LINE_COLOR = "#888888";

export interface TrainProps {
  route: string;
  run: string;
  color: string;
  destination: string;
  next: string;
  delayed: boolean;
  heading: number;
}

export function trainsGeoJson(trains: Train[], lines: Line[]): GeoJSON.FeatureCollection<GeoJSON.Point, TrainProps> {
  const colors = new Map(lines.map((l) => [l.route, l.color]));
  return {
    type: "FeatureCollection",
    features: trains
      .filter((t) => Number.isFinite(t.lat) && Number.isFinite(t.lon) && (t.lat !== 0 || t.lon !== 0))
      .map((t) => ({
        type: "Feature",
        geometry: { type: "Point", coordinates: [t.lon, t.lat] },
        properties: {
          route: t.route,
          run: t.run,
          color: colors.get(t.route) ?? UNKNOWN_LINE_COLOR,
          destination: t.destination,
          next: t.next_station_name,
          delayed: t.is_delayed,
          heading: t.heading,
        },
      })),
  };
}

export function stationsGeoJson(stations: Station[]): GeoJSON.FeatureCollection<GeoJSON.Point, { id: string; name: string; leader: string }> {
  return {
    type: "FeatureCollection",
    features: stations.map((s) => ({
      type: "Feature",
      geometry: { type: "Point", coordinates: [s.lon, s.lat] },
      properties: { id: s.station_id, name: s.name, leader: s.last_7_days.leader ?? "none" },
    })),
  };
}

/** [[west, south], [east, north]] around the points, so the map opens on the system without hard-coded coordinates. */
export function bounds(points: { lat: number; lon: number }[]): [[number, number], [number, number]] | null {
  const ok = points.filter((p) => Number.isFinite(p.lat) && Number.isFinite(p.lon) && (p.lat !== 0 || p.lon !== 0));
  if (!ok.length) return null;
  const lats = ok.map((p) => p.lat);
  const lons = ok.map((p) => p.lon);
  return [
    [Math.min(...lons), Math.min(...lats)],
    [Math.max(...lons), Math.max(...lats)],
  ];
}
