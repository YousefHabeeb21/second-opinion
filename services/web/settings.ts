// The dashboard's settings (docs/design.md C8), read by vite.config.ts when the dev server or a build starts.
// Like every service, it refuses bad config at startup and prints one line saying what it will use.
// Nothing here is a secret: the dashboard only reads public JSON files.

export interface WebSettings {
  appEnv: string;
  dataBaseUrl: string; // where /data/* is forwarded: the serving bucket (Floci in dev, S3/CloudFront later)
  mapStyleUrl: string; // the map's look and tiles (OpenFreeMap: free, no key; MapLibre adds the credit line)
  refreshSeconds: number; // how often to re-read live/*.json: the processor's LIVE_SNAPSHOT_SECONDS
  modelRefreshMinutes: number; // how often the processor looks for a new model: its MODEL_REFRESH_MINUTES
}

/**
 * The only /data paths the dev server forwards: plain-named JSON files under live/ or stats/, the two public
 * prefixes of the serving bucket (docs/design.md C6.7). No "..", no listing, no model/ files.
 */
export const PUBLIC_DATA_PATTERN = "^/data/(live|stats)/[A-Za-z0-9_-]+\\.json$";

function requireUrl(env: Record<string, string | undefined>, name: string, errors: string[]): string {
  const value = (env[name] ?? "").trim();
  if (!value) {
    errors.push(`${name} is not set`);
    return "";
  }
  try {
    const url = new URL(value);
    if (url.protocol !== "http:" && url.protocol !== "https:") errors.push(`${name} must be http(s): ${value}`);
  } catch {
    errors.push(`${name} is not a URL: ${value}`);
  }
  return value.replace(/\/+$/, "");
}

/** Read and check the settings. Throws one error listing every problem, so you can fix them all at once. */
export function loadSettings(env: Record<string, string | undefined>): WebSettings {
  const errors: string[] = [];
  const dataBaseUrl = requireUrl(env, "DATA_BASE_URL", errors);
  const mapStyleUrl = requireUrl(env, "MAP_STYLE_URL", errors);
  const rawRefresh = (env.LIVE_SNAPSHOT_SECONDS ?? "").trim();
  const refreshSeconds = Number(rawRefresh);
  if (!Number.isInteger(refreshSeconds) || refreshSeconds < 5 || refreshSeconds > 300) {
    errors.push(`LIVE_SNAPSHOT_SECONDS must be a whole number from 5 to 300, got "${rawRefresh}"`);
  }
  const rawModel = (env.MODEL_REFRESH_MINUTES ?? "").trim();
  const modelRefreshMinutes = Number(rawModel);
  if (!Number.isInteger(modelRefreshMinutes) || modelRefreshMinutes < 1 || modelRefreshMinutes > 1440) {
    errors.push(`MODEL_REFRESH_MINUTES must be a whole number from 1 to 1440, got "${rawModel}"`);
  }
  if (errors.length) throw new Error(`[web] bad config:\n  - ${errors.join("\n  - ")}`);
  return { appEnv: (env.APP_ENV ?? "dev").trim() || "dev", dataBaseUrl, mapStyleUrl, refreshSeconds, modelRefreshMinutes };
}

export function banner(s: WebSettings): string {
  return `[web] APP_ENV=${s.appEnv} | /data -> ${s.dataBaseUrl} | map=${s.mapStyleUrl} | live refresh ${s.refreshSeconds}s | model check ${s.modelRefreshMinutes} min`;
}
