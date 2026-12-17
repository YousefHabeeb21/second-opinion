// Scoreboard: stats/scoreboard.json -> what the scoreboard screen shows. No maths that belongs in SQL
// happens here (docs/design.md B1): rates, medians and the honesty rule all come from dbt. This only picks and orders.
import type { Cell, Line, Period, ScoreboardFile } from "../types";

export type Verdict = "so" | "cta" | "even" | "thin" | "empty";

export interface Headline {
  verdict: Verdict;
  pairs: number;
  needed: number; // min_cell_pairs
  soWinRate: number | null;
  ctaWinRate: number | null;
  tieRate: number | null;
}

/**
 * Who's ahead on win rate. "even" when the gap is under one percentage point: with tens of thousands of pairs
 * that's still a coin toss for a headline, and claiming a winner on it would overstate the result.
 */
export const EVEN_WITHIN = 0.01;

export function verdict(cell: Cell | undefined): Verdict {
  if (!cell || cell.pairs === 0) return "empty";
  if (!cell.enough_pairs || cell.so_win_rate === null || cell.cta_win_rate === null) return "thin";
  const gap = cell.so_win_rate - cell.cta_win_rate;
  if (Math.abs(gap) < EVEN_WITHIN) return "even";
  return gap > 0 ? "so" : "cta";
}

export function headline(period: Period, minPairs: number): Headline {
  const c = period.overall;
  if (!c) return { verdict: "empty", pairs: 0, needed: minPairs, soWinRate: null, ctaWinRate: null, tieRate: null };
  const ok = c.enough_pairs && c.pairs > 0;
  return {
    verdict: verdict(c),
    pairs: c.pairs,
    needed: minPairs,
    soWinRate: ok ? c.so_win_rate : null,
    ctaWinRate: ok ? c.cta_win_rate : null,
    tieRate: ok ? c.ties / c.pairs : null,
  };
}

export interface LineRow {
  route: string;
  name: string;
  color: string;
  textColor: string;
  cell: Cell;
  verdict: Verdict;
}

/** One row per line that had pairs, busiest first. Unknown routes still show (grey), never silently vanish. */
export function lineRows(period: Period, lines: Line[]): LineRow[] {
  const meta = new Map(lines.map((l) => [l.route, l]));
  return Object.entries(period.by_line)
    .map(([route, cell]) => {
      const l = meta.get(route);
      return {
        route,
        name: l?.name ?? route,
        color: l?.color ?? "#888888",
        textColor: l?.text_color ?? "#FFFFFF",
        cell,
        verdict: verdict(cell),
      };
    })
    .sort((a, b) => b.cell.pairs - a.cell.pairs);
}

/** "0-2", "2-5", ... in numeric order, whatever order the file lists them in. */
export function horizonRows(period: Period): { bucket: string; cell: Cell }[] {
  const start = (b: string) => Number(b.split("-")[0]);
  return Object.entries(period.by_horizon)
    .map(([bucket, cell]) => ({ bucket, cell }))
    .sort((a, b) => start(a.bucket) - start(b.bucket));
}

export interface DailyPoint {
  date: string;
  pairs: number;
  soWinRate: number | null;
  ctaWinRate: number | null;
}

/** The chart's points for one line (or "all"), oldest first. Days under the threshold plot as gaps. */
export function dailySeries(file: ScoreboardFile, route = "all"): DailyPoint[] {
  return file.daily
    .filter((d) => d.route === route)
    .map((d) => ({
      date: d.service_date,
      pairs: d.pairs,
      soWinRate: d.enough_pairs ? d.so_win_rate : null,
      ctaWinRate: d.enough_pairs ? d.cta_win_rate : null,
    }))
    .sort((a, b) => a.date.localeCompare(b.date));
}

/** Hours of the day in order, labelled the way people say them ("5 PM"). Empty for files without by_hour. */
export function hourRows(period: Period): { hour: number; label: string; cell: Cell }[] {
  return Object.entries(period.by_hour ?? {})
    .map(([h, cell]) => ({ hour: Number(h), cell }))
    .filter((r) => Number.isInteger(r.hour) && r.hour >= 0 && r.hour < 24)
    .sort((a, b) => a.hour - b.hour)
    .map(({ hour, cell }) => ({ hour, label: `${hour % 12 === 0 ? 12 : hour % 12} ${hour < 12 ? "AM" : "PM"}`, cell }));
}

/** Model versions, newest first (a version starts with its build date). */
export function modelRows(period: Period): { version: string; cell: Cell }[] {
  return Object.entries(period.by_model_version)
    .map(([version, cell]) => ({ version, cell }))
    .sort((a, b) => b.version.localeCompare(a.version));
}
