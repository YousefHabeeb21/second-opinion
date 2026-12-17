// Station board: live/boards.json rows for one station -> one table per platform, with countdowns.
import type { BoardRow, Station } from "../types";
import { secondsUntil } from "../format";

export interface BoardLine {
  route: string;
  run: string;
  destination: string;
  ctaSeconds: number | null;
  soSeconds: number | null;
  gapSeconds: number | null; // ours minus CTA's: + = we expect it later than CTA does
  scheduled: boolean;
  delayed: boolean;
}
export interface PlatformBoard {
  stopId: string;
  label: string;
  lines: BoardLine[];
}

/**
 * The "now" to count down from, without trusting the viewer's clock (C7). Three pieces:
 *   as_of                      the processor's "now" when it wrote the file
 * + (serverDate - generatedAt) how old the file already was when the server sent it (0-15 s: we poll on our own
 *                              timer, not the instant it's rewritten). Both are server clocks, NTP-synced.
 * + (now - fetchedAt)          how long ago it arrived, measured on the viewer's clock (a difference, so an
 *                              offset in that clock cancels out)
 * Behind a CDN (prod), a cached copy's Date is when the origin sent it, so the age can read up to the cache time
 * (max-age=5) too small: countdowns at most ~5 s late. Accepted; dev has no cache.
 * In replay as_of is the recording's time, so this counts at 1x between refreshes and jumps at each one.
 */
export function feedNow(
  file: { as_of: string; generated_at: string },
  fetchedAtMs: number,
  serverDateMs: number | null,
  nowMs: number,
): number {
  const asOf = Date.parse(file.as_of);
  if (Number.isNaN(asOf)) return nowMs;
  const written = Date.parse(file.generated_at);
  // The Date header has 1 s resolution; cap at a minute so a bad header can't wreck the board.
  const age = serverDateMs === null || Number.isNaN(written) ? 0 : Math.min(60_000, Math.max(0, serverDateMs - written));
  return asOf + age + Math.max(0, nowMs - fetchedAtMs);
}

/** A row stays until both of its ETAs are more than a minute gone (the processor applies the same rule). */
const GONE_AFTER_S = -60;

export function shapeBoard(rows: BoardRow[], station: Pick<Station, "platforms">, nowMs: number): PlatformBoard[] {
  const labels = new Map(station.platforms.map((p) => [p.stop_id, p.label]));
  const byStop = new Map<string, BoardLine[]>();
  for (const r of rows) {
    const cta = secondsUntil(r.cta_eta, nowMs);
    const so = secondsUntil(r.so_eta, nowMs);
    const latest = Math.max(cta ?? -Infinity, so ?? -Infinity);
    if (latest < GONE_AFTER_S) continue;
    const line: BoardLine = {
      route: r.route,
      run: r.run,
      destination: r.destination,
      ctaSeconds: cta,
      soSeconds: so,
      gapSeconds: cta !== null && so !== null ? so - cta : null,
      scheduled: r.cta_is_scheduled,
      delayed: r.cta_is_delayed,
    };
    const list = byStop.get(r.stop_id) ?? [];
    list.push(line);
    byStop.set(r.stop_id, list);
  }
  const soonest = (l: BoardLine) => Math.min(l.ctaSeconds ?? Infinity, l.soSeconds ?? Infinity);
  // Known platforms in the station's own order (every one shown, even when empty), then any unexpected stop.
  const order = [...station.platforms.map((p) => p.stop_id), ...[...byStop.keys()].filter((s) => !labels.has(s))];
  return order.map((stopId) => ({
    stopId,
    label: labels.get(stopId) ?? `Platform ${stopId}`,
    lines: (byStop.get(stopId) ?? []).sort((a, b) => soonest(a) - soonest(b)),
  }));
}
