import { describe, expect, it } from "vitest";
import { dailySeries, EVEN_WITHIN, headline, horizonRows, hourRows, lineRows, modelRows, verdict } from "../src/shape/scoreboard";
import type { Cell, ScoreboardFile, StationsFile } from "../src/types";
import scoreboardJson from "./fixtures/scoreboard.json";
import stationsJson from "./fixtures/stations.json";

const file = scoreboardJson as unknown as ScoreboardFile;
const stations = stationsJson as unknown as StationsFile;
const week = file.periods.last_7_days;
const full = week.overall as Cell; // the real file's week has pairs

const cell = (over: Partial<Cell>): Cell => ({ ...full, ...over });

describe("verdict", () => {
  it("never names a winner under the pair threshold", () => {
    expect(verdict(cell({ pairs: 150, enough_pairs: false, so_win_rate: null, cta_win_rate: null }))).toBe("thin");
    expect(verdict(cell({ pairs: 0, enough_pairs: false }))).toBe("empty");
    expect(verdict(undefined)).toBe("empty");
  });
  it("calls it even inside one point, else names the leader", () => {
    expect(verdict(cell({ so_win_rate: 0.5, cta_win_rate: 0.5 - EVEN_WITHIN / 2 }))).toBe("even");
    expect(verdict(cell({ so_win_rate: 0.55, cta_win_rate: 0.4 }))).toBe("so");
    expect(verdict(cell({ so_win_rate: 0.4, cta_win_rate: 0.55 }))).toBe("cta");
  });
});

describe("from the real file (Dec 10, the first scored day)", () => {
  it("headline: a near-tie, with ties counted", () => {
    const hl = headline(week, file.thresholds.min_cell_pairs);
    expect(hl.verdict).toBe("even");
    expect(hl.pairs).toBe(23128);
    expect(hl.tieRate).toBeCloseTo(2337 / 23128);
  });
  it("an empty period (overall null in the file) is 'no scored predictions yet', not an error", () => {
    expect(headline({ ...week, overall: null }, 200)).toMatchObject({ verdict: "empty", pairs: 0, soWinRate: null });
  });
  it("lines carry GTFS names and colours, busiest first", () => {
    const rows = lineRows(week, stations.lines);
    expect(rows[0]?.cell.pairs).toBeGreaterThanOrEqual(rows.at(-1)?.cell.pairs ?? 0);
    const brown = rows.find((r) => r.route === "Brn");
    expect(brown).toMatchObject({ name: "Brown Line", color: "#62361B" });
  });
  it("an unknown line still shows, in grey", () => {
    const rows = lineRows({ ...week, by_line: { Xyz: full } }, stations.lines);
    expect(rows[0]).toMatchObject({ route: "Xyz", name: "Xyz", color: "#888888" });
  });
  it("horizon buckets in numeric order", () => {
    expect(horizonRows(week).map((r) => r.bucket)).toEqual(["0-2", "2-5", "5-10", "10-15"]);
  });
  it("daily series for all lines; thin days become gaps", () => {
    expect(dailySeries(file).map((d) => d.date)).toEqual(["2026-12-10"]);
    const thin = { ...file, daily: [{ ...file.daily[0]!, enough_pairs: false }] };
    expect(dailySeries(thin)[0]).toMatchObject({ soWinRate: null, ctaWinRate: null });
  });
  it("hours in clock order with readable labels; none for files from before by_hour", () => {
    const rows = hourRows({ ...week, by_hour: { "17": full, "0": full, "12": full, "9": full, x: full } });
    expect(rows.map((r) => r.label)).toEqual(["12 AM", "9 AM", "12 PM", "5 PM"]);
    expect(hourRows({ ...week, by_hour: undefined })).toEqual([]);
  });
  it("model versions newest first", () => {
    const v = modelRows(week).map((r) => r.version);
    expect(v).toEqual([...v].sort().reverse());
  });
});
