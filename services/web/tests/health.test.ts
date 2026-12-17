import { describe, expect, it } from "vitest";
import { healthChecks, worst } from "../src/shape/health";
import type { HealthFile } from "../src/types";
import healthJson from "./fixtures/health.json";

const base = healthJson as unknown as HealthFile;
const NOW = Date.parse(base.generated_at) + 5_000;
const byName = (h: HealthFile, now = NOW) => Object.fromEntries(healthChecks(h, now, 15, 60).map((c) => [c.name, c]));

describe("healthChecks", () => {
  it("a fresh, running pipeline is green except the model mismatch it really has", () => {
    const c = byName({ ...base, last_nightly_build: { ...base.last_nightly_build!, model_version: base.model_version! } });
    expect(Object.values(c).every((x) => x.level === "ok")).toBe(true);
  });
  it("a just-built model the processor hasn't loaded yet is normal: pick-up pending", () => {
    // The real file: build ok for 2026-12-16 (finished ~1 min before), processor still on 2026-12-10.
    const c = byName(base)["Live model"]!;
    expect(c.level).toBe("ok");
    expect(c.detail).toContain("picks it up within 60 min");
  });
  it("flags it once the processor should have loaded it (the P5 publish gap)", () => {
    const later = Date.parse(base.last_nightly_build!.finished_at) + 71 * 60_000;
    const c = byName({ ...base, generated_at: new Date(later).toISOString(), ingest_last_poll: new Date(later).toISOString() }, later)["Live model"]!;
    expect(c.level).toBe("warn");
    expect(c.detail).toContain(base.last_nightly_build!.model_version!);
  });
  it("live files stop being rewritten -> warn, then bad", () => {
    const t = Date.parse(base.generated_at);
    expect(byName(base, t + 60_000)["Live files"]!.level).toBe("warn");
    expect(byName(base, t + 600_000)["Live files"]!.level).toBe("bad");
  });
  it("a failed build is bad; no build yet is a warning", () => {
    expect(byName({ ...base, last_nightly_build: { ...base.last_nightly_build!, state: "failed" } })["Nightly build"]!.level).toBe("bad");
    expect(byName({ ...base, last_nightly_build: null })["Nightly build"]!.level).toBe("warn");
  });
  it("budget: warn at 80%, bad at the guard's 90%", () => {
    expect(byName({ ...base, calls_today: 85_000 })["CTA calls today"]!.level).toBe("warn");
    expect(byName({ ...base, calls_today: 90_000 })["CTA calls today"]!.level).toBe("bad");
  });
  it("stopped ingest is bad", () => {
    const c = byName({ ...base, ingest_state: "stopped", ingest_last_poll: "2026-12-16T00:00:00Z" });
    expect(c["Ingest (Go)"]!.level).toBe("bad");
    expect(worst(healthChecks({ ...base, ingest_state: "stopped", ingest_last_poll: null }, NOW, 15, 60))).toBe("bad");
  });
});
