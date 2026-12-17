// Pieces several screens share.
import { DataError } from "../api";
import { h } from "../dom";
import { percent } from "../format";
import type { Leader } from "../types";

export function errorBox(err: unknown): HTMLElement {
  const msg = err instanceof DataError ? err.message : "Something went wrong reading the data.";
  const hint =
    err instanceof DataError && err.path.startsWith("stats/")
      ? "Stats are written by the nightly Airflow run (or make stats-publish)."
      : err instanceof DataError
        ? "Live files are written by the processor every few seconds (make processor)."
        : "";
  if (!(err instanceof DataError)) console.error(err);
  return h("div", { class: "notice bad" }, h("strong", {}, msg), hint ? h("div", { class: "muted" }, hint) : null);
}

/** "Second Opinion" / "CTA" / "Tie" badge for a station's recent leader. */
export function leaderBadge(leader: Leader, enough: boolean): HTMLElement {
  if (!enough || leader === null) return h("span", { class: "badge none" }, "not enough data");
  if (leader === "tie") return h("span", { class: "badge tie" }, "even");
  return h("span", { class: `badge ${leader}` }, leader === "so" ? "Second Opinion" : "CTA");
}

/** A split bar: Second Opinion's share of wins | ties | CTA's share. */
export function winBar(so: number | null, cta: number | null): HTMLElement {
  if (so === null || cta === null) return h("div", { class: "winbar empty" });
  const tie = Math.max(0, 1 - so - cta);
  return h(
    "div",
    { class: "winbar", title: `Second Opinion ${percent(so)} · ties ${percent(tie)} · CTA ${percent(cta)}` },
    h("span", { class: "so", style: `width:${so * 100}%` }),
    h("span", { class: "tie", style: `width:${tie * 100}%` }),
    h("span", { class: "cta", style: `width:${cta * 100}%` }),
  );
}
