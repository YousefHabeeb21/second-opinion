// Reading the JSON files. The page only ever asks for /data/...; Vite (dev) or CloudFront (prod) maps that
// to the serving bucket, so no address is baked into the code (docs/design.md C6.3).
import type { BoardsFile, HealthFile, ScoreboardFile, StationsFile, TrainsFile } from "./types";

export class DataError extends Error {
  constructor(
    public readonly path: string,
    public readonly status: number | null,
    message: string,
  ) {
    super(message);
  }
}

export interface Fetched<T> {
  data: T;
  fetchedAt: number; // the viewer's clock when it arrived (for countdowns: see shape/board.ts feedNow)
  serverDate: number | null; // the HTTP Date header: the server's clock when it sent the file (ms)
}

async function getJson<T>(path: string): Promise<Fetched<T>> {
  let res: Response;
  try {
    // no-store: the files change every 15 s; the bucket's short cache header (max-age=5) is for CDNs.
    res = await fetch(`/data/${path}`, { cache: "no-store" });
  } catch {
    throw new DataError(path, null, `Can't reach /data/${path}. Is the dev server running?`);
  }
  if (res.status === 404 || res.status === 403) {
    throw new DataError(path, res.status, `/data/${path} doesn't exist yet.`);
  }
  if (!res.ok) throw new DataError(path, res.status, `/data/${path} answered ${res.status}.`);
  const data: unknown = await res.json().catch(() => null);
  if (typeof data !== "object" || data === null) throw new DataError(path, res.status, `/data/${path} isn't JSON.`);
  const date = Date.parse(res.headers.get("date") ?? "");
  return { data: data as T, fetchedAt: Date.now(), serverDate: Number.isNaN(date) ? null : date };
}

export const api = {
  trains: () => getJson<TrainsFile>("live/trains.json"),
  boards: () => getJson<BoardsFile>("live/boards.json"),
  health: () => getJson<HealthFile>("live/health.json"),
  scoreboard: () => getJson<ScoreboardFile>("stats/scoreboard.json"),
  stations: () => getJson<StationsFile>("stats/stations.json"),
};
