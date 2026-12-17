import { describe, expect, it } from "vitest";
import { feedNow, shapeBoard } from "../src/shape/board";
import type { BoardRow } from "../src/types";

const NOW = Date.parse("2026-12-17T02:00:00Z");
const station = {
  platforms: [
    { stop_id: "30032", label: "to Loop" },
    { stop_id: "30033", label: "to Harlem/Lake" },
  ],
};
const row = (over: Partial<BoardRow>): BoardRow => ({
  route: "G",
  run: "001",
  stop_id: "30032",
  destination: "Harlem/Lake",
  cta_eta: null,
  so_eta: null,
  cta_is_scheduled: false,
  cta_is_delayed: false,
  ...over,
});

describe("feedNow", () => {
  const file = { as_of: "2026-12-17T02:00:00Z", generated_at: "2026-12-17T02:00:00Z" };
  it("counts from as_of plus the time since it was fetched, whatever the viewer's clock says", () => {
    const fetched = Date.parse("2026-12-17T10:00:00Z"); // the viewer's clock is 8 h off
    expect(feedNow(file, fetched, null, fetched + 5000)).toBe(NOW + 5000);
  });
  it("adds how old the file already was when the server sent it (server clock)", () => {
    const served = Date.parse("2026-12-17T02:00:12Z"); // fetched 12 s after it was written
    expect(feedNow(file, 0, served, 3000)).toBe(NOW + 12_000 + 3000);
  });
  it("never moves backwards on a server clock behind the writer, and caps a silly age at a minute", () => {
    expect(feedNow(file, 0, NOW - 5000, 0)).toBe(NOW);
    expect(feedNow(file, 0, NOW + 3_600_000, 0)).toBe(NOW + 60_000);
  });
  it("falls back to the viewer's clock on a bad as_of", () => {
    expect(feedNow({ as_of: "nope", generated_at: "nope" }, 0, null, NOW)).toBe(NOW);
  });
});

describe("shapeBoard", () => {
  it("groups by platform in the station's order, soonest first, keeping empty platforms", () => {
    const rows = [
      row({ run: "late", cta_eta: "2026-12-17T02:09:00Z", so_eta: "2026-12-17T02:10:00Z" }),
      row({ run: "soon", cta_eta: "2026-12-17T02:02:00Z", so_eta: "2026-12-17T02:01:30Z" }),
    ];
    const out = shapeBoard(rows, station, NOW);
    expect(out.map((p) => p.label)).toEqual(["to Loop", "to Harlem/Lake"]);
    expect(out[0]?.lines.map((l) => l.run)).toEqual(["soon", "late"]);
    expect(out[0]?.lines[0]).toMatchObject({ ctaSeconds: 120, soSeconds: 90, gapSeconds: -30 });
    expect(out[1]?.lines).toEqual([]);
  });
  it("keeps a row with only one side's ETA, with no gap", () => {
    const [p] = shapeBoard([row({ cta_eta: "2026-12-17T02:05:00Z", cta_is_scheduled: true })], station, NOW);
    expect(p?.lines[0]).toMatchObject({ soSeconds: null, gapSeconds: null, scheduled: true });
  });
  it("drops a row once both ETAs are over a minute gone", () => {
    const rows = [
      row({ run: "gone", cta_eta: "2026-12-17T01:58:00Z", so_eta: "2026-12-17T01:58:30Z" }),
      row({ run: "justdue", cta_eta: "2026-12-17T01:59:30Z" }),
      row({ run: "nothing" }),
    ];
    expect(shapeBoard(rows, station, NOW)[0]?.lines.map((l) => l.run)).toEqual(["justdue"]);
  });
  it("shows an unexpected platform rather than losing its trains", () => {
    const out = shapeBoard([row({ stop_id: "39999", cta_eta: "2026-12-17T02:05:00Z" })], station, NOW);
    expect(out.at(-1)).toMatchObject({ stopId: "39999", label: "Platform 39999" });
  });
});
