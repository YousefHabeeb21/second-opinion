// Vite: the dev server (with /data forwarded to the serving bucket) and the production build.
import { defineConfig } from "vitest/config";
import { banner, loadSettings, PUBLIC_DATA_PATTERN, type WebSettings } from "./settings.ts";

export default defineConfig(({ mode }) => {
  // Tests don't need the real settings (and CI has no .env loaded into them).
  const settings: WebSettings =
    mode === "test"
      ? { appEnv: "test", dataBaseUrl: "http://test.invalid", mapStyleUrl: "http://test.invalid/style", refreshSeconds: 15, modelRefreshMinutes: 60 }
      : loadSettings(process.env);
  if (mode !== "test") console.log(banner(settings));

  return {
    // Baked into the page at build time. The page itself always reads /data/..., never the bucket address.
    define: {
      __MAP_STYLE_URL__: JSON.stringify(settings.mapStyleUrl),
      __REFRESH_SECONDS__: JSON.stringify(settings.refreshSeconds),
      __MODEL_REFRESH_MINUTES__: JSON.stringify(settings.modelRefreshMinutes),
    },
    server: {
      host: "0.0.0.0", // inside the container only; docker-compose publishes it on 127.0.0.1:3000 (this Mac only)
      port: 3000,
      strictPort: true,
      proxy: {
        // /data/live/trains.json -> <DATA_BASE_URL>/live/trains.json (docs/design.md C6.3). Only the public files
        // (live/ and stats/, plain names, no "..") are forwarded, so the dev server can never reach the bucket's
        // private model/ files or another bucket, matching the bucket policy on AWS. Anything else: not forwarded.
        [PUBLIC_DATA_PATTERN]: {
          target: settings.dataBaseUrl,
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/data/, ""),
        },
      },
    },
    build: { chunkSizeWarningLimit: 1500 }, // MapLibre alone is ~1 MB; it's one file, cached by the browser
    test: { environment: "node", include: ["tests/**/*.test.ts"] },
  };
});
