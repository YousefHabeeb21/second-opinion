// Health: live/health.json -> a list of plain-English checks, each ok / warn / bad.
import type { HealthFile } from "../types";
import { ago, count, duration, percent } from "../format";

export type Level = "ok" | "warn" | "bad";
export interface Check {
  name: string;
  level: Level;
  value: string;
  detail: string;
}

const MIN = 60_000;
const HOUR = 60 * MIN;

function age(iso: string | null | undefined, nowMs: number): number {
  if (!iso) return Infinity;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? Infinity : nowMs - t;
}

/**
 * @param refreshSeconds how often the processor rewrites the live files (LIVE_SNAPSHOT_SECONDS)
 * @param modelRefreshMinutes how often the processor looks for a new model (MODEL_REFRESH_MINUTES)
 */
export function healthChecks(h: HealthFile, nowMs: number, refreshSeconds: number, modelRefreshMinutes: number): Check[] {
  const checks: Check[] = [];
  const refresh = refreshSeconds * 1000;

  // 1. Are the live files being rewritten? Missing 3 rewrites in a row = something is wrong.
  const fileAge = age(h.generated_at, nowMs);
  checks.push({
    name: "Live files",
    level: fileAge < 3 * refresh ? "ok" : fileAge < 10 * refresh ? "warn" : "bad",
    value: `written ${ago(h.generated_at, nowMs)}`,
    detail: `The processor rewrites them every ${refreshSeconds} s.`,
  });

  // 2. Is the Go ingest polling CTA?
  const pollAge = age(h.ingest_last_poll, nowMs);
  checks.push({
    name: "Ingest (Go)",
    level: h.ingest_state === "running" && pollAge < 2 * MIN ? "ok" : pollAge < 10 * MIN ? "warn" : "bad",
    value: `${h.ingest_state ?? "unknown"}, last poll ${ago(h.ingest_last_poll, nowMs)}`,
    detail: "Polls train positions every few seconds and CTA's predictions every minute.",
  });

  // 3. CTA's daily API budget (the budget guard stops at the limit; this shows how close we are).
  const used = h.calls_today !== null && h.budget ? h.calls_today / h.budget : null;
  checks.push({
    name: "CTA calls today",
    // bad at the guard's own line (docs/design.md C3: ingest refuses to plan above 90% of CTA's limit)
    level: used === null ? "warn" : used < 0.8 ? "ok" : used < 0.9 ? "warn" : "bad",
    value: `${count(h.calls_today)} of ${count(h.budget)} (${percent(used, 0)})`,
    detail: "The budget guard stops polling before CTA's daily limit.",
  });

  // 4. Is the processor keeping up with the stream?
  const lag = h.processor_lag_s;
  checks.push({
    name: "Processor lag",
    level: lag === null ? "warn" : lag < 120 ? "ok" : lag < 600 ? "warn" : "bad",
    value: duration(lag),
    detail: "How far behind the newest event in the stream the processor is.",
  });

  // 5. The nightly build (Airflow -> dbt). Runs at 4 am; more than 30 h old means a night was missed.
  const b = h.last_nightly_build;
  checks.push({
    name: "Nightly build",
    level: !b ? "warn" : b.state === "failed" ? "bad" : age(b.finished_at, nowMs) < 30 * HOUR ? "ok" : "warn",
    value: b ? `${b.state} for ${b.service_date}, ${ago(b.finished_at, nowMs)}` : "never ran",
    detail: "Rebuilds the model and the scores from the lake, and runs every dbt test.",
  });

  // 6. Is the processor using the model that was just built? (P5 left this gap: publish can refuse a model,
  //    e.g. one built from uncommitted SQL, while the build itself says "ok". Show both so a mismatch is visible.)
  //    The processor only looks for a new model every MODEL_REFRESH_MINUTES, so a mismatch right after a build is
  //    normal ("pick-up pending"); it's a warning once that time (plus 10 min of slack) has passed.
  const built = b?.state === "ok" ? b.model_version : undefined;
  const live = h.model_version;
  const pending = !!built && built !== live && age(b?.finished_at, nowMs) < (modelRefreshMinutes + 10) * MIN;
  checks.push({
    name: "Live model",
    level: !live ? "bad" : !built || built === live || pending ? "ok" : "warn",
    value: live ?? "none loaded",
    detail:
      !built || built === live
        ? "The model the processor is predicting with right now."
        : pending
          ? `Last night's build made ${built}; the processor picks it up within ${modelRefreshMinutes} min.`
          : `Last build made ${built}, but the processor is still on ${live}. It checks every ${modelRefreshMinutes} ` +
            "min, so publish most likely refused the new model (see the publish run in Airflow).",
  });

  // 7. The timetable refresh (runs before the build; a failure doesn't block the build).
  const g = h.last_gtfs_refresh;
  checks.push({
    name: "Timetable (GTFS)",
    level: !g ? "warn" : g.state === "failed" ? "warn" : "ok",
    value: g ? `${g.state} for ${g.service_date}` : "never ran",
    detail: "CTA's published timetable. If a download fails, the model is built from the last one.",
  });

  return checks;
}

/** The worst level in a list: what the header's status dot shows. */
export function worst(checks: Check[]): Level {
  if (checks.some((c) => c.level === "bad")) return "bad";
  if (checks.some((c) => c.level === "warn")) return "warn";
  return "ok";
}
