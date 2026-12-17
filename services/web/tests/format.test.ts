import { describe, expect, it } from "vitest";
import { ago, countdown, duration, percent, secondsUntil, serviceDay, signedGap } from "../src/format";

const NOW = Date.parse("2026-12-17T02:00:00Z");

describe("countdowns", () => {
  it("measures from the given now, not the viewer's clock", () => {
    expect(secondsUntil("2026-12-17T02:03:05Z", NOW)).toBe(185);
    expect(secondsUntil(null, NOW)).toBeNull();
    expect(secondsUntil("garbage", NOW)).toBeNull();
  });
  it("reads like a platform sign", () => {
    expect(countdown(185)).toBe("3:05");
    expect(countdown(29)).toBe("Due");
    expect(countdown(-10)).toBe("Due");
    expect(countdown(null)).toBe("—");
  });
  it("shows the gap with a sign, and 'same' within 5 s", () => {
    expect(signedGap(65)).toBe("+1:05");
    expect(signedGap(-20)).toBe("−0:20");
    expect(signedGap(3)).toBe("same");
    expect(signedGap(null)).toBe("");
  });
});

describe("numbers", () => {
  it("formats durations, rates and ages", () => {
    expect(duration(54.1)).toBe("54 s");
    expect(duration(125)).toBe("2 min 5 s");
    expect(duration(-15)).toBe("−15 s");
    expect(duration(null)).toBe("—");
    expect(percent(0.4461)).toBe("44.6%");
    expect(percent(null)).toBe("—");
    expect(ago("2026-12-17T01:59:48Z", NOW)).toBe("12 s ago");
    expect(ago("2026-12-13T02:00:00Z", NOW)).toBe("4 days ago");
    expect(ago(null, NOW)).toBe("never");
  });
  it("shows a service day without shifting it across time zones", () => {
    expect(serviceDay("2026-12-10")).toBe("Thu, Dec 10");
  });
});
