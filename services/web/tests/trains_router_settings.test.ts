import { describe, expect, it } from "vitest";
import { banner, loadSettings, PUBLIC_DATA_PATTERN } from "../settings";
import { href, parseRoute } from "../src/router";
import { bounds, trainsGeoJson, UNKNOWN_LINE_COLOR } from "../src/shape/trains";
import type { Train } from "../src/types";

const train = (over: Partial<Train>): Train => ({
  route: "Blue",
  run: "131",
  lat: 41.91,
  lon: -87.68,
  heading: 303,
  next_station: "40670",
  next_station_name: "Western",
  destination: "O'Hare",
  is_delayed: false,
  reading_at: "2026-12-17T01:59:57Z",
  ...over,
});

describe("trains on the map", () => {
  it("colours by line from the stations file; unknown lines grey; drops 0,0 positions", () => {
    const fc = trainsGeoJson([train({}), train({ route: "Zzz" }), train({ lat: 0, lon: 0 })], [{ route: "Blue", name: "Blue Line", color: "#00A1DE", text_color: "#FFFFFF" }]);
    expect(fc.features.map((f) => f.properties.color)).toEqual(["#00A1DE", UNKNOWN_LINE_COLOR]);
    expect(fc.features[0]?.geometry.coordinates).toEqual([-87.68, 41.91]); // GeoJSON is [lon, lat]
  });
  it("frames the map around the points it's given", () => {
    expect(bounds([{ lat: 41.8, lon: -87.7 }, { lat: 42.0, lon: -87.6 }])).toEqual([[-87.7, 41.8], [-87.6, 42.0]]);
    expect(bounds([])).toBeNull();
  });
});

describe("router", () => {
  it("parses every screen and round-trips through href", () => {
    for (const hash of ["", "#/", "#/station/40380", "#/scoreboard", "#/health/"]) {
      const r = parseRoute(hash);
      expect(r.name).not.toBe("notfound");
      expect(parseRoute(href(r))).toEqual(r);
    }
    expect(parseRoute("#/station/abc").name).toBe("notfound");
    expect(parseRoute("#/nope").name).toBe("notfound");
  });
});

describe("dev server forwards only the public files", () => {
  const re = new RegExp(PUBLIC_DATA_PATTERN);
  it("live/ and stats/ JSON files pass", () => {
    for (const p of ["/data/live/trains.json", "/data/live/boards.json", "/data/stats/scoreboard.json"]) expect(re.test(p)).toBe(true);
  });
  it("private files, listings and path tricks don't", () => {
    for (const p of ["/data/", "/data/model/current-live.json", "/data/live/", "/data/live/../model/x.json", "/data/live/%2e%2e/x.json", "/data/stats/x.json?x=1/../../y", "/data/livex/a.json"]) {
      expect(re.test(p)).toBe(false);
    }
  });
});

describe("settings", () => {
  const good = { DATA_BASE_URL: "http://floci:4566/so-serving-dev/", MAP_STYLE_URL: "https://tiles.openfreemap.org/styles/positron", LIVE_SNAPSHOT_SECONDS: "15", MODEL_REFRESH_MINUTES: "60" };
  it("accepts good config and prints a one-line banner", () => {
    const s = loadSettings(good);
    expect(s.dataBaseUrl).toBe("http://floci:4566/so-serving-dev");
    expect(banner(s)).toMatch(/^\[web\] APP_ENV=dev \| \/data -> http:\/\/floci:4566\/so-serving-dev .* live refresh 15s \| model check 60 min$/);
  });
  it("lists every problem at once", () => {
    expect(() => loadSettings({ MAP_STYLE_URL: "ftp://x", LIVE_SNAPSHOT_SECONDS: "2" })).toThrow(/DATA_BASE_URL is not set[\s\S]*MAP_STYLE_URL must be http[\s\S]*LIVE_SNAPSHOT_SECONDS/);
  });
});
