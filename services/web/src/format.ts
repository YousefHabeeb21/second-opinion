// Small, pure formatting helpers. Tested in tests/format.test.ts.

const CHICAGO = "America/Chicago";

/** Seconds until `iso`, measured from `now` (ms). Negative = already passed. Null in, null out. */
export function secondsUntil(iso: string | null, nowMs: number): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? null : Math.round((t - nowMs) / 1000);
}

/** A countdown the way a rider reads it: "Due" under 30 s, else m:ss. */
export function countdown(seconds: number | null): string {
  if (seconds === null) return "—";
  if (seconds < 30) return "Due";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

/** A signed gap in seconds, e.g. +1:05 / −0:20 (ours minus CTA's). */
export function signedGap(seconds: number | null): string {
  if (seconds === null) return "";
  if (Math.abs(seconds) < 5) return "same";
  const sign = seconds > 0 ? "+" : "−";
  const a = Math.abs(seconds);
  return `${sign}${Math.floor(a / 60)}:${String(a % 60).padStart(2, "0")}`;
}

/** Seconds as "54 s" or "2 min 5 s". */
export function duration(seconds: number | null): string {
  if (seconds === null) return "—";
  const a = Math.round(Math.abs(seconds));
  const sign = seconds < 0 ? "−" : "";
  if (a < 60) return `${sign}${a} s`;
  const m = Math.floor(a / 60);
  const s = a % 60;
  return s ? `${sign}${m} min ${s} s` : `${sign}${m} min`;
}

/** 0.4461 -> "44.6%". */
export function percent(rate: number | null, digits = 1): string {
  return rate === null ? "—" : `${(rate * 100).toFixed(digits)}%`;
}

export function count(n: number | null): string {
  return n === null ? "—" : n.toLocaleString("en-US");
}

/** How long ago, e.g. "12 s ago", "3 min ago", "2 h ago", "4 days ago". */
export function ago(iso: string | null, nowMs: number): string {
  if (!iso) return "never";
  const s = Math.round((nowMs - Date.parse(iso)) / 1000);
  if (Number.isNaN(s)) return "unknown";
  if (s < 60) return `${Math.max(0, s)} s ago`;
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} days ago`;
}

/** "2026-12-10" -> "Thu Dec 10". A date-only string is a Chicago service day, so no time-zone shift. */
export function serviceDay(date: string | null): string {
  if (!date) return "—";
  const d = new Date(`${date}T12:00:00Z`);
  return d.toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", timeZone: "UTC" });
}

/** A UTC instant shown in Chicago time, e.g. "Dec 16, 7:15 PM". */
export function chicagoTime(iso: string | null): string {
  if (!iso) return "—";
  return new Date(iso).toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZone: CHICAGO,
  });
}
