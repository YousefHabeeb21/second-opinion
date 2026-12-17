// Health: is every part of the pipeline alive? Reads live/health.json every refresh.
import { api } from "../api";
import type { Ctx } from "../context";
import { h, replace } from "../dom";
import { chicagoTime } from "../format";
import { poll } from "../poll";
import { type Check, healthChecks } from "../shape/health";
import { errorBox } from "./common";

export function healthView(root: HTMLElement, ctx: Ctx): () => void {
  const body = h("div", {}, h("p", { class: "muted" }, "Loading…"));
  replace(root, h("div", { class: "page" }, h("h1", {}, "Pipeline health"), h("p", { class: "muted" }, "Each part of the pipeline reports in; the processor collects it into live/health.json."), body));

  const stop = poll(ctx.refreshSeconds, async () => {
    try {
      const { data } = await api.health();
      const checks = healthChecks(data, Date.now(), ctx.refreshSeconds, ctx.modelRefreshMinutes);
      const p = ctx.stations;
      replace(
        body,
        h("ul", { class: "checks" }, ...checks.map(checkItem)),
        h(
          "section",
          { class: "card" },
          h("h2", {}, "Versions"),
          h(
            "dl",
            { class: "kv" },
            h("dt", {}, "Live model"), h("dd", {}, data.model_version ?? "—", h("span", { class: "muted" }, ` built ${chicagoTime(data.model_built_at)}`)),
            h("dt", {}, "Last nightly build"), h("dd", {}, data.last_nightly_build?.model_version ?? "—"),
            h("dt", {}, "Scores as of"), h("dd", {}, p ? `${p.as_of} (code ${p.code_version}, ${p.source} data)` : "not published yet"),
          ),
        ),
      );
    } catch (err) {
      replace(body, errorBox(err));
    }
  });
  return stop;
}

function checkItem(c: Check): HTMLElement {
  return h(
    "li",
    { class: `check ${c.level}` },
    h("span", { class: `light ${c.level}`, "aria-label": c.level }),
    h("div", {}, h("div", {}, h("strong", {}, c.name), " ", h("span", {}, c.value)), h("div", { class: "muted small" }, c.detail)),
  );
}
