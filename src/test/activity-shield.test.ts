import { describe, expect, it } from "vitest";
import { activityCheck, preRotation, shieldQuantity } from "@/lib/activity-shield";
const H = 3600000;
describe("activity shield", () => {
  it("flags more than 30% lost subscribers", () => {
    expect(activityCheck({ sentSubs: 1000, gainedSubs: 650, sentViews: 0, gainedViews: 0 })).toMatchObject({ low: true, lost: 350 });
    expect(activityCheck({ sentSubs: 1000, gainedSubs: 750, sentViews: 0, gainedViews: 0 }).low).toBe(false);
  });
  it("flags stalled views", () => {
    expect(activityCheck({ sentSubs: 0, gainedSubs: 0, sentViews: 500, gainedViews: 0 }).low).toBe(true);
  });
  it("opens prep 96h and 216h after last rotation", () => {
    expect(preRotation(1, 1 + 95 * H).active).toBe(false);
    expect(preRotation(1, 1 + 96 * H).active).toBe(true);
    expect(preRotation(1, 1 + 130 * H).active).toBe(false);
    expect(preRotation(1, 1 + 216 * H)).toMatchObject({ active: true, hoursLeft: 24, cycle: 10 });
  });
  it("pre-bakes premium from 72h until 12h before each rotation", () => {
    expect(preRotation(1, 1 + 47 * H).premiumBake).toBe(false);
    expect(preRotation(1, 1 + 48 * H).premiumBake).toBe(true);
    expect(preRotation(1, 1 + 108 * H).premiumBake).toBe(false);
    expect(preRotation(1, 1 + 168 * H).premiumBake).toBe(true);
    expect(preRotation(1, 1 + 228 * H).premiumBake).toBe(false);
  });
  it("boosts only listed services by 1.35x", () => {
    expect(shieldQuantity(1000, "751", { refilling: true, prep: false })).toBe(1350);
    expect(shieldQuantity(1000, "798", { refilling: true, prep: false })).toBe(1000);
    expect(shieldQuantity(1000, "798", { refilling: false, prep: true })).toBe(1000);
    expect(shieldQuantity(1000, "798", { refilling: false, prep: false, bake: true })).toBe(1350);
    expect(shieldQuantity(1000, "295", { refilling: true, prep: true })).toBe(1000);
  });
});
