import { describe, expect, it } from "vitest";
import { MAJOR_ANCHOR, cycleLine, majorPrebake, premiumFloorFactor, secondWaveReady } from "@/lib/rotation-cycle";
const H = 3600000;
describe("rotation cycle", () => {
  it("last rotation is 28 November 22:05 Tashkent", () => {
    expect(MAJOR_ANCHOR).toBe(Date.parse("2026-11-28T22:05:00+05:00"));
  });
  it("big window is 1–7 January; pre-bake starts 72h before", () => {
    expect(majorPrebake(MAJOR_ANCHOR, Date.UTC(2026, 11, 29, 12))).toBe(false);
    expect(majorPrebake(MAJOR_ANCHOR, Date.UTC(2026, 11, 29, 18))).toBe(true);
    expect(majorPrebake(MAJOR_ANCHOR, Date.UTC(2027, 0, 8, 12))).toBe(true);
    expect(majorPrebake(MAJOR_ANCHOR, Date.UTC(2027, 0, 8, 18))).toBe(false);
  });
  it("second wave readiness from the end of the 3h pause to 57h after a rotation", () => {
    expect(secondWaveReady(1000 * H, 1002 * H)).toBe(false);
    expect(secondWaveReady(1000 * H, 1003 * H)).toBe(true);
    expect(secondWaveReady(1000 * H, 1056 * H)).toBe(true);
    expect(secondWaveReady(1000 * H, 1057 * H)).toBe(false);
  });
  it("premium below 60000 gets 1.25x", () => {
    expect(premiumFloorFactor(59999)).toBe(1.25);
    expect(premiumFloorFactor(60000)).toBe(1);
  });
  it("report line", () => {
    expect(cycleLine(MAJOR_ANCHOR, Date.UTC(2026, 11, 7, 16))).toBe(
      "📅 Oxirgi aylanma: 28-noyabr (8+ kun o'tdi) | 🎯 Navbatdagi katta oyna: 1–7 yanvar");
  });
});
