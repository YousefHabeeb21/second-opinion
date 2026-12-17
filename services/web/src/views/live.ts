// Live map: every train (live/trains.json, every 15 s) plus the 20 scored stations; and beside it, the list of
// scored stations with who has been more accurate at each lately. Click a station to open its board.
import * as maplibregl from "maplibre-gl";
import "maplibre-gl/dist/maplibre-gl.css";
// MapLibre draws in a background worker and finds that file next to its own. Vite bundles MapLibre into a
// different folder, so point it at the worker explicitly (Vite serves/emits the file and gives us its URL).
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?url";
import { api } from "../api";
import { type Ctx, lineOf } from "../context";
import { h, lineChip, replace } from "../dom";
import { ago } from "../format";
import { poll } from "../poll";
import { href } from "../router";
import { bounds, stationsGeoJson, trainsGeoJson } from "../shape/trains";
import type { Train } from "../types";
import { errorBox, leaderBadge } from "./common";

maplibregl.setWorkerUrl(workerUrl);

export function liveView(root: HTMLElement, ctx: Ctx): () => void {
  const mapEl = h("div", { class: "map", role: "region", "aria-label": "Map of trains" });
  const status = h("div", { class: "muted small" }, "Loading trains…");
  const side = h("aside", { class: "side" });
  replace(root, h("div", { class: "live" }, h("div", { class: "mapwrap" }, mapEl, h("div", { class: "mapstatus" }, status)), side));

  // ── Side panel: scored stations ──
  const stations = ctx.stations?.stations ?? [];
  replace(
    side,
    h("h2", {}, "Scored stations"),
    h("p", { class: "muted small" }, "Who has been more accurate at each station over the last 7 days. Pick one to see both countdowns live."),
    stations.length
      ? h(
          "ul",
          { class: "stationlist" },
          ...stations.map((s) =>
            h(
              "li",
              {},
              h(
                "a",
                { href: href({ name: "station", id: s.station_id }) },
                h("span", { class: "sname" }, s.name),
                h("span", { class: "chips" }, ...s.lines.map((r) => { const l = lineOf(ctx, r); return lineChip(r, l.color, l.text_color); })),
                leaderBadge(s.last_7_days.leader, s.last_7_days.enough_pairs),
              ),
            ),
          ),
        )
      : h("p", { class: "muted" }, "The station list appears after the first nightly run publishes stats/stations.json."),
  );

  // ── Map ──
  const map = new maplibregl.Map({ container: mapEl, style: __MAP_STYLE_URL__, attributionControl: { compact: true } });
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
  let fitted = false;
  const fit = (pts: { lat: number; lon: number }[]) => {
    const b = bounds(pts);
    if (b && !fitted) {
      map.fitBounds(b, { padding: 40, duration: 0 });
      fitted = true;
    }
  };
  fit(stations);

  // The trains keep updating (and the status line keeps telling the truth) even if the map itself never loads,
  // e.g. the tile service is down: the latest data is kept and drawn once the map is ready.
  let loaded = false;
  let latestTrains: Train[] = [];
  let mapProblem = "";
  map.on("error", (e) => {
    if (!loaded) mapProblem = " · map tiles unavailable";
    console.warn("map:", e.error?.message);
  });
  const draw = () => {
    if (!loaded) return;
    const src = map.getSource("trains") as maplibregl.GeoJSONSource | undefined;
    src?.setData(trainsGeoJson(latestTrains, ctx.stations?.lines ?? []));
  };
  map.on("load", () => {
    loaded = true;
    mapProblem = "";
    map.addSource("stations", { type: "geojson", data: stationsGeoJson(stations) });
    map.addSource("trains", { type: "geojson", data: trainsGeoJson([], []) });
    map.addLayer({
      id: "stations",
      type: "circle",
      source: "stations",
      paint: { "circle-radius": 7, "circle-color": "#ffffff", "circle-stroke-color": "#111827", "circle-stroke-width": 2.5 },
    });
    map.addLayer({
      id: "trains",
      type: "circle",
      source: "trains",
      paint: {
        "circle-radius": 5.5,
        "circle-color": ["get", "color"],
        "circle-stroke-color": "#ffffff",
        "circle-stroke-width": 1.5,
      },
    });
    map.on("click", "stations", (e) => {
      const id = e.features?.[0]?.properties?.id;
      if (typeof id === "string") window.location.hash = href({ name: "station", id });
    });
    map.on("click", "trains", (e) => {
      const f = e.features?.[0];
      if (!f || f.geometry.type !== "Point") return;
      const p = f.properties as Record<string, string | boolean>;
      const l = lineOf(ctx, String(p.route));
      const body = h(
        "div",
        { class: "popup" },
        h("div", {}, lineChip(l.route, l.color, l.text_color, l.name), " run ", String(p.run)),
        h("div", {}, "to ", h("strong", {}, String(p.destination))),
        h("div", { class: "muted" }, "next: ", String(p.next), p.delayed === true ? " · delayed" : ""),
      );
      new maplibregl.Popup({ closeButton: false }).setLngLat(f.geometry.coordinates as [number, number]).setDOMContent(body).addTo(map);
    });
    for (const layer of ["stations", "trains"]) {
      map.on("mouseenter", layer, () => (map.getCanvas().style.cursor = "pointer"));
      map.on("mouseleave", layer, () => (map.getCanvas().style.cursor = ""));
    }
    draw();
  });

  const stop = poll(ctx.refreshSeconds, async () => {
    try {
      const { data } = await api.trains();
      latestTrains = data.trains;
      draw();
      fit(data.trains);
      replace(status, `${data.trains.length} trains · updated ${ago(data.generated_at, Date.now())}${mapProblem}`);
    } catch (err) {
      replace(status, errorBox(err));
    }
  });

  return () => {
    stop();
    map.remove();
  };
}
