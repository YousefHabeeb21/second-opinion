// Scoreboard: who's been closer, overall and by line, by how far ahead, by day; plus CTA's "within a minute"
// claim and how much of CTA's output could be scored. Reads stats/scoreboard.json once (it changes nightly).
import { CategoryScale, Chart, Legend, LinearScale, LineController, LineElement, PointElement, Tooltip } from "chart.js";
import { api } from "../api";
import { type Ctx, stationOf } from "../context";
import { h, lineChip, replace } from "../dom";
import { count, duration, percent, serviceDay } from "../format";
import { dailySeries, headline, horizonRows, hourRows, lineRows, modelRows, type Verdict, verdict } from "../shape/scoreboard";
import type { Cell, Period, ScoreboardFile } from "../types";
import { errorBox, winBar } from "./common";

Chart.register(LineController, LineElement, PointElement, LinearScale, CategoryScale, Legend, Tooltip);

const SO_COLOR = "#c2410c";
const CTA_COLOR = "#1e3a8a";

type PeriodKey = "last_7_days" | "all_time";

export function scoreboardView(root: HTMLElement, ctx: Ctx): () => void {
  const body = h("div", {}, h("p", { class: "muted" }, "Loading…"));
  replace(root, h("div", { class: "page" }, body));
  let chart: Chart | null = null;
  let alive = true;

  void api
    .scoreboard()
    .then(({ data }) => {
      if (!alive) return;
      let period: PeriodKey = "last_7_days";
      const draw = () => {
        chart?.destroy();
        const canvas = h("canvas", { "aria-label": "Win rate by day" });
        replace(body, ...page(ctx, data, period, (p) => ((period = p), draw()), canvas));
        chart = dailyChart(canvas, data);
      };
      draw();
    })
    .catch((err) => alive && replace(body, h("h1", {}, "Scoreboard"), errorBox(err)));

  return () => {
    alive = false;
    chart?.destroy();
  };
}

function page(ctx: Ctx, f: ScoreboardFile, key: PeriodKey, setPeriod: (p: PeriodKey) => void, canvas: HTMLCanvasElement): (HTMLElement | null)[] {
  const p = f.periods[key];
  const t = f.thresholds;
  const toggle = h(
    "div",
    { class: "toggle", role: "group", "aria-label": "Period" },
    ...(["last_7_days", "all_time"] as const).map((k) =>
      h("button", { type: "button", class: k === key ? "on" : "", "aria-pressed": String(k === key), onclick: () => setPeriod(k) }, k === "last_7_days" ? "Last 7 days" : "All time"),
    ),
  );
  return [
    h("div", { class: "row" }, h("h1", {}, "Scoreboard"), toggle),
    h(
      "p",
      { class: "muted" },
      `Scored through ${serviceDay(f.as_of)}. Days with results: ${p.from ? `${serviceDay(p.from)} – ${serviceDay(p.to)}` : "none yet"}. `,
      `Model ${f.model_version}, code ${f.code_version}.`,
    ),
    headlineCard(p, t.min_cell_pairs),
    p.overall ? claimCard(p.overall) : null,
    h("section", { class: "card" }, h("h2", {}, "By line"), cellTable(lineRows(p, ctx.stations?.lines ?? []).map((r) => ({ label: lineChip(r.route, r.color, r.textColor, r.name), cell: r.cell })))),
    h("section", { class: "card" }, h("h2", {}, "By how far ahead"), h("p", { class: "muted small" }, "Minutes between the prediction and the train actually arriving. Further ahead is harder for everyone."), cellTable(horizonRows(p).map((r) => ({ label: `${r.bucket} min`, cell: r.cell })))),
    p.by_hour
      ? h("section", { class: "card" }, h("h2", {}, "By time of day"), h("p", { class: "muted small" }, "Chicago time, by when CTA's countdown was read."), cellTable(hourRows(p).map((r) => ({ label: r.label, cell: r.cell }))))
      : null,
    h("section", { class: "card" }, h("h2", {}, "Day by day"), h("p", { class: "muted small" }, "Share of predictions each side got closer (all lines). Gaps are days with too few pairs."), h("div", { class: "chartbox" }, canvas)),
    h("section", { class: "card" }, h("h2", {}, "By station"), cellTable(stationRows(ctx, p))),
    h("section", { class: "card" }, h("h2", {}, "By model version"), cellTable(modelRows(p).map((r) => ({ label: h("code", {}, r.version), cell: r.cell })))),
    coverageCard(f),
    footnotes(f),
  ];
}

const VERDICT_TEXT: Record<Verdict, string> = {
  so: "Second Opinion is ahead",
  cta: "CTA is ahead",
  even: "Dead even",
  thin: "Not enough data yet",
  empty: "No scored predictions yet",
};

function headlineCard(p: Period, minPairs: number): HTMLElement {
  const hl = headline(p, minPairs);
  return h(
    "section",
    { class: `card headline v-${hl.verdict}` },
    h("div", { class: "verdict" }, VERDICT_TEXT[hl.verdict]),
    hl.soWinRate !== null
      ? h(
          "div",
          {},
          winBar(hl.soWinRate, hl.ctaWinRate),
          h(
            "div",
            { class: "split big" },
            h("div", {}, h("span", { class: "dot so" }), "Second Opinion closer ", h("strong", {}, percent(hl.soWinRate))),
            h("div", { class: "muted" }, "ties ", percent(hl.tieRate)),
            h("div", {}, h("span", { class: "dot cta" }), "CTA closer ", h("strong", {}, percent(hl.ctaWinRate))),
          ),
        )
      : null,
    h("p", { class: "muted small" }, hl.verdict === "thin" ? `${count(hl.pairs)} pairs so far; results show from ${count(hl.needed)}.` : `${count(hl.pairs)} head-to-head pairs, judged against when each train actually arrived.`),
    p.overall && p.overall.pairs > 0
      ? h("p", { class: "muted small" }, `Bias correction applied to ${count(p.overall.bias_corrected_pairs)} of ${count(p.overall.pairs)} pairs (a station needs enough earlier history first).`)
      : null,
  );
}

/** CTA's published claim: its predictions are within ±1 minute on average. Raw errors, as a rider sees them. */
function claimCard(c: Cell): HTMLElement {
  const ok = c.enough_pairs && c.cta_mae_raw_s !== null;
  return h(
    "section",
    { class: "card" },
    h("h2", {}, "Checking CTA's claim"),
    h("p", { class: "muted small" }, "CTA says its countdowns are within ±1 minute on average. Raw errors (no bias correction), as a rider would see them."),
    ok
      ? h(
          "dl",
          { class: "kv" },
          h("dt", {}, "CTA's average error"), h("dd", {}, h("strong", {}, duration(c.cta_mae_raw_s)), (c.cta_mae_raw_s ?? 0) <= 60 ? " — claim holds" : " — over a minute"),
          h("dt", {}, "Our average error"), h("dd", {}, duration(c.so_mae_raw_s)),
          h("dt", {}, "Within ±1 minute"), h("dd", {}, `CTA ${percent(c.cta_within_1min_rate)} · Second Opinion ${percent(c.so_within_1min_rate)}`),
          h("dt", {}, "Typical lean"), h("dd", {}, `CTA ${lean(c.cta_median_bias_s)} · Second Opinion ${lean(c.so_median_bias_s)}`),
        )
      : h("p", { class: "muted" }, "Not enough pairs yet."),
  );
}

function lean(bias: number | null): string {
  if (bias === null) return "—";
  if (Math.abs(bias) < 5) return "on time";
  return bias > 0 ? `${duration(bias)} late` : `${duration(-bias)} early`;
}

function stationRows(ctx: Ctx, p: Period): { label: string; cell: Cell }[] {
  return Object.entries(p.by_station)
    .map(([id, cell]) => ({ label: stationOf(ctx, id)?.name ?? id, cell }))
    .sort((a, b) => b.cell.pairs - a.cell.pairs);
}

/** One table layout for every breakdown. A row under the threshold keeps its count and hides its rates (C4). */
function cellTable(rows: { label: Node | string; cell: Cell }[]): HTMLElement {
  if (!rows.length) return h("p", { class: "muted" }, "Nothing scored yet.");
  return h(
    "table",
    { class: "cells" },
    h(
      "thead",
      {},
      h("tr", {}, h("th", {}, ""), h("th", { class: "num" }, "Pairs"), h("th", {}, "Who was closer"), h("th", { class: "num" }, "Ours"), h("th", { class: "num" }, "CTA"), h("th", { class: "num", title: "Average error after subtracting each side's usual early/late lean at that station" }, "Avg error, corrected (ours / CTA)"), h("th", { class: "num", title: "Average error as a rider sees it" }, "Raw (ours / CTA)")),
    ),
    h(
      "tbody",
      {},
      ...rows.map(({ label, cell }) => {
        const v = verdict(cell);
        const shown = v !== "thin" && v !== "empty";
        return h(
          "tr",
          { class: shown ? "" : "thin" },
          h("td", {}, label),
          h("td", { class: "num" }, count(cell.pairs)),
          h("td", { class: "barcell" }, shown ? winBar(cell.so_win_rate, cell.cta_win_rate) : h("span", { class: "muted small" }, "too few to call")),
          h("td", { class: "num so" }, shown ? percent(cell.so_win_rate) : ""),
          h("td", { class: "num cta" }, shown ? percent(cell.cta_win_rate) : ""),
          h("td", { class: "num" }, shown ? `${duration(cell.so_mae_s)} / ${duration(cell.cta_mae_s)}` : ""),
          h("td", { class: "num muted" }, shown ? `${duration(cell.so_mae_raw_s)} / ${duration(cell.cta_mae_raw_s)}` : ""),
        );
      }),
    ),
  );
}

function coverageCard(f: ScoreboardFile): HTMLElement {
  const c = f.coverage.all;
  return h(
    "section",
    { class: "card" },
    h("h2", {}, "What could be scored"),
    h("p", { class: "muted small" }, "Not every CTA countdown gets a fair head-to-head. These are the totals, so nothing is hidden."),
    h(
      "dl",
      { class: "kv" },
      h("dt", {}, "CTA countdowns seen"), h("dd", {}, count(c.cta_predictions)),
      h("dt", {}, "Scored head-to-head"), h("dd", {}, count(c.scored), h("span", { class: "muted" }, ` (${percent(c.answered_share)} of those in range)`)),
      h("dt", {}, "No matching prediction of ours"), h("dd", {}, count(c.unpaired_in_horizon)),
      h("dt", {}, `More than ${f.thresholds.horizon_max_minutes} min out`), h("dd", {}, count(c.beyond_horizon)),
      h("dt", {}, "CTA timetable guesses (🕒)"), h("dd", {}, count(c.schedule_only), h("span", { class: "muted" }, ` — ${count(c.ghosts)} never matched a real train`)),
    ),
  );
}

function footnotes(f: ScoreboardFile): HTMLElement {
  const t = f.thresholds;
  return h(
    "section",
    { class: "footnotes muted small" },
    h("h2", {}, "How it's scored"),
    h(
      "ul",
      {},
      h("li", {}, `Each CTA countdown is paired with our latest prediction for the same train and platform made up to ${t.pairing_window_seconds} s before it. Both are judged against when the train actually arrived.`),
      h("li", {}, `A tie is within ${t.tie_seconds} s. Results are hidden for any group under ${count(t.min_cell_pairs)} pairs.`),
      h("li", {}, `Each side's usual lean at each station (from the previous ${t.bias_days} days, once there are ${t.min_bias_pairs}+ pairs) is subtracted before judging, so a steady early/late habit isn't counted as error.`),
      h("li", {}, `Predictions are scored up to ${t.horizon_max_minutes} minutes ahead, and only ${t.truth_wait_minutes} minutes after the fact.`),
    ),
  );
}

function dailyChart(canvas: HTMLCanvasElement, f: ScoreboardFile): Chart {
  const pts = dailySeries(f);
  return new Chart(canvas, {
    type: "line",
    data: {
      labels: pts.map((p) => serviceDay(p.date)),
      datasets: [
        { label: "Second Opinion", data: pts.map((p) => p.soWinRate), borderColor: SO_COLOR, backgroundColor: SO_COLOR, spanGaps: false, tension: 0.2 },
        { label: "CTA", data: pts.map((p) => p.ctaWinRate), borderColor: CTA_COLOR, backgroundColor: CTA_COLOR, spanGaps: false, tension: 0.2 },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: false,
      scales: { y: { min: 0, max: 1, ticks: { callback: (v) => `${Math.round(Number(v) * 100)}%` } } },
      plugins: {
        tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${percent(c.parsed.y)} (${count(pts[c.dataIndex]?.pairs ?? 0)} pairs)` } },
      },
    },
  });
}
