// A ~30-line hash router (docs/design.md C6.3). URLs look like #/station/40380, so the page works from any static host
// (S3, CloudFront, or the Vite dev server) with no server-side routing.

export type Route =
  | { name: "live" }
  | { name: "station"; id: string }
  | { name: "scoreboard" }
  | { name: "health" }
  | { name: "notfound"; path: string };

export function parseRoute(hash: string): Route {
  const path = hash.replace(/^#\/?/, "").replace(/\/+$/, "");
  const parts = path.split("/").filter(Boolean);
  if (parts.length === 0) return { name: "live" };
  if (parts[0] === "station" && parts.length === 2 && /^\d+$/.test(parts[1] ?? "")) {
    return { name: "station", id: parts[1] as string };
  }
  if (parts.length === 1 && parts[0] === "scoreboard") return { name: "scoreboard" };
  if (parts.length === 1 && parts[0] === "health") return { name: "health" };
  return { name: "notfound", path };
}

export function href(route: Route): string {
  switch (route.name) {
    case "live":
      return "#/";
    case "station":
      return `#/station/${route.id}`;
    case "scoreboard":
      return "#/scoreboard";
    case "health":
      return "#/health";
    case "notfound":
      return `#/${route.path}`;
  }
}

/** Calls `onChange` now and on every hash change. Returns a function that stops listening. */
export function startRouter(onChange: (r: Route) => void): () => void {
  const fire = () => onChange(parseRoute(window.location.hash));
  window.addEventListener("hashchange", fire);
  fire();
  return () => window.removeEventListener("hashchange", fire);
}
