// Station board: for one scored station, every upcoming train with CTA's countdown and ours side by side.
// Re-reads live/boards.json every refresh; the countdowns tick every second in between.
import { api, type Fetched } from "../api";
import { type Ctx, lineOf, stationOf } from "../context";
import { h, lineChip, replace } from "../dom";
import { ago, countdown, duration, percent, signedGap } from "../format";
import { poll } from "../poll";
import { href } from "../router";
import { feedNow, type PlatformBoard, shapeBoard } from "../shape/board";
import type { BoardsFile, Station } from "../types";
import { errorBox, leaderBadge, winBar } from "./common";

export function stationView(id: string) {
  return (root: HTMLElement, ctx: Ctx): (() => void) => {
    const station = stationOf(ctx, id);
    if (!station) {
      const why = ctx.stations
        ? "That isn't one of the scored stations."
        : "The station list (stats/stations.json) hasn't been published yet: it's written by the first nightly run.";
      replace(root, h("div", { class: "page" }, h("h1", {}, `Station ${id}`), h("p", {}, why), h("a", { href: href({ name: "live" }) }, "Back to the map")));
      return () => {};
    }

    const boardEl = h("div", { class: "boards" }, h("p", { class: "muted" }, "Loading…"));
    const updated = h("span", { class: "muted small" });
    replace(
      root,
      h(
        "div",
        { class: "page" },
        header(ctx, station),
        lately(station),
        h("div", { class: "boardhead" }, h("h2", {}, "Arriving"), updated),
        boardEl,
        legend(),
      ),
    );

    let latest: Fetched<BoardsFile> | null = null;
    let error: unknown = null;
    const draw = () => {
      if (error && !latest) return replace(boardEl, errorBox(error));
      if (!latest) return;
      const now = feedNow(latest.data, latest.fetchedAt, latest.serverDate, Date.now());
      const rows = latest.data.stations[id] ?? [];
      replace(boardEl, ...shapeBoard(rows, station, now).map((p) => platformTable(ctx, p)));
      replace(updated, error ? "can't refresh; showing the last data" : `updated ${ago(latest.data.generated_at, Date.now())}`);
    };

    const stop = poll(ctx.refreshSeconds, async () => {
      try {
        latest = await api.boards();
        error = null;
      } catch (err) {
        error = err;
      }
      draw();
    });
    const ticker = window.setInterval(draw, 1000);
    return () => {
      stop();
      window.clearInterval(ticker);
    };
  };
}

function header(ctx: Ctx, s: Station): HTMLElement {
  const others = ctx.stations?.stations ?? [];
  const picker = h(
    "select",
    {
      "aria-label": "Pick a station",
      onchange: (e: Event) => (window.location.hash = href({ name: "station", id: (e.target as HTMLSelectElement).value })),
    },
    ...others.map((o) => {
      const opt = h("option", { value: o.station_id }, o.name);
      opt.selected = o.station_id === s.station_id;
      return opt;
    }),
  );
  return h(
    "div",
    { class: "stationhead" },
    h(
      "div",
      {},
      h("h1", {}, s.name),
      h("div", { class: "chips" }, ...s.lines.map((r) => { const l = lineOf(ctx, r); return lineChip(r, l.color, l.text_color, l.name); }), s.accessible ? h("span", { class: "muted small", title: "Accessible station" }, " ♿ accessible") : null),
    ),
    picker,
  );
}

function lately(s: Station): HTMLElement {
  const d = s.last_7_days;
  return h(
    "section",
    { class: "card lately" },
    h("div", { class: "row" }, h("h2", {}, "Lately at this station"), leaderBadge(d.leader, d.enough_pairs)),
    d.enough_pairs
      ? h(
          "div",
          {},
          winBar(d.so_win_rate, d.cta_win_rate),
          h(
            "div",
            { class: "split" },
            h("div", {}, h("span", { class: "dot so" }), "Second Opinion: closer ", h("strong", {}, percent(d.so_win_rate)), " of the time, typically off by ", h("strong", {}, duration(d.so_mae_s))),
            h("div", {}, h("span", { class: "dot cta" }), "CTA: closer ", h("strong", {}, percent(d.cta_win_rate)), " of the time, typically off by ", h("strong", {}, duration(d.cta_mae_s))),
          ),
          h("p", { class: "muted small" }, `${d.pairs.toLocaleString("en-US")} head-to-head predictions in the last 7 days. "Leader" = smaller average error.`),
        )
      : h("p", { class: "muted" }, `Only ${d.pairs.toLocaleString("en-US")} scored predictions here so far; a result needs more before it means anything.`),
  );
}

function platformTable(ctx: Ctx, p: PlatformBoard): HTMLElement {
  return h(
    "section",
    { class: "card platform" },
    h("h3", {}, p.label),
    p.lines.length
      ? h(
          "table",
          { class: "board" },
          h("thead", {}, h("tr", {}, h("th", {}, "Line"), h("th", {}, "To"), h("th", { class: "num" }, "CTA says"), h("th", { class: "num" }, "We say"), h("th", { class: "num" }, "Gap"))),
          h(
            "tbody",
            {},
            ...p.lines.map((r) => {
              const l = lineOf(ctx, r.route);
              return h(
                "tr",
                {},
                h("td", {}, lineChip(r.route, l.color, l.text_color), h("span", { class: "muted small" }, ` #${r.run}`)),
                h("td", {}, r.destination, r.delayed ? h("span", { class: "flag" }, " delayed") : null),
                h("td", { class: "num cta" }, r.scheduled ? h("span", { title: "CTA schedule-only guess: this train isn't being tracked yet (not scored)" }, "🕒 ") : null, countdown(r.ctaSeconds)),
                h("td", { class: "num so" }, countdown(r.soSeconds)),
                h("td", { class: "num muted" }, signedGap(r.gapSeconds)),
              );
            }),
          ),
        )
      : h("p", { class: "muted small" }, "No trains predicted in the next 30 minutes."),
  );
}

function legend(): HTMLElement {
  return h(
    "p",
    { class: "muted small legend" },
    "Gap = our time minus CTA's (+ means we expect the train later). — = no fresh prediction. ",
    "🕒 = CTA is quoting the timetable for a train it isn't tracking yet; those are left out of the scoring.",
  );
}
