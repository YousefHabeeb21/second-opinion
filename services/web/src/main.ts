// Second Opinion dashboard: loads the station list once, then shows whichever screen the URL's #hash names.
import "./style.css";
import { api } from "./api";
import type { Ctx, View } from "./context";
import { h, replace } from "./dom";
import { poll } from "./poll";
import { href, type Route, startRouter } from "./router";
import { healthChecks, worst } from "./shape/health";
import { healthView } from "./views/health";
import { liveView } from "./views/live";
import { scoreboardView } from "./views/scoreboard";
import { stationView } from "./views/station";

const NAV: { route: Route; label: string }[] = [
  { route: { name: "live" }, label: "Live map" },
  { route: { name: "scoreboard" }, label: "Scoreboard" },
  { route: { name: "health" }, label: "Health" },
];

function viewFor(route: Route): View {
  switch (route.name) {
    case "live":
      return liveView;
    case "station":
      return stationView(route.id);
    case "scoreboard":
      return scoreboardView;
    case "health":
      return healthView;
    case "notfound":
      return (root) => {
        replace(root, h("div", { class: "page" }, h("h1", {}, "Not found"), h("a", { href: href({ name: "live" }) }, "Back to the map")));
        return () => {};
      };
  }
}

async function start(): Promise<void> {
  const app = document.getElementById("app");
  if (!app) throw new Error("#app is missing from index.html");

  const ctx: Ctx = { stations: null, refreshSeconds: __REFRESH_SECONDS__, modelRefreshMinutes: __MODEL_REFRESH_MINUTES__ };
  try {
    ctx.stations = (await api.stations()).data;
  } catch {
    // Before the first nightly publish there's no station list; the screens say so where it matters.
  }

  const dot = h("a", { class: "statusdot", href: href({ name: "health" }), title: "Pipeline health" });
  const links = NAV.map((n) => h("a", { href: href(n.route), "data-route": n.route.name }, n.label));
  const main = h("main", {});
  replace(
    app,
    h("header", {}, h("a", { class: "brand", href: href({ name: "live" }) }, "Second Opinion", h("span", { class: "tag" }, "vs CTA Train Tracker")), h("nav", {}, ...links, dot)),
    main,
    // Required by CTA's developer terms (docs/design.md C12, III.1): credit the data, claim no affiliation.
    h("footer", {}, "Data provided by CTA · not affiliated with CTA · map © OpenMapTiles, data from OpenStreetMap"),
  );

  // The header's dot: the worst health check, re-read on the same cadence as the live files.
  poll(ctx.refreshSeconds, async () => {
    try {
      const { data } = await api.health();
      const level = worst(healthChecks(data, Date.now(), ctx.refreshSeconds, ctx.modelRefreshMinutes));
      dot.className = `statusdot ${level}`;
      dot.title = `Pipeline health: ${level}`;
    } catch {
      dot.className = "statusdot bad";
      dot.title = "Pipeline health: can't read live/health.json";
    }
  });

  let cleanup: () => void = () => {};
  startRouter((route) => {
    cleanup();
    for (const a of links) a.classList.toggle("on", a.dataset.route === (route.name === "station" ? "live" : route.name));
    main.className = route.name === "live" ? "full" : "";
    cleanup = viewFor(route)(main, ctx);
  });
}

void start();
