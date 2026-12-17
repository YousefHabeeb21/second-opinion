// What every screen gets: the station list (loaded once per page load; it changes nightly at most) and settings.
import type { Line, Station, StationsFile } from "./types";

export interface Ctx {
  stations: StationsFile | null; // null until the first nightly publish has written stats/stations.json
  refreshSeconds: number;
  modelRefreshMinutes: number;
}

export function lineOf(ctx: Ctx, route: string): Line {
  return ctx.stations?.lines.find((l) => l.route === route) ?? { route, name: route, color: "#888888", text_color: "#FFFFFF" };
}

export function stationOf(ctx: Ctx, id: string): Station | undefined {
  return ctx.stations?.stations.find((s) => s.station_id === id);
}

/** A screen draws into `root` and returns a function that stops its timers and frees what it made. */
export type View = (root: HTMLElement, ctx: Ctx) => () => void;
