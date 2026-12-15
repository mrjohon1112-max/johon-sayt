import { describe, expect, it } from "vitest";
import { evaluateRank, initialRankState, scaleQuantity } from "@/lib/global-rank";
const now = Date.UTC(2026, 10, 19, 12);
describe("global rank", () => {
  it("canceled/partial order starts 48h 1.35x protection", () => {
    const r = evaluateRank({ ...initialRankState, lastMembers: 855 }, { members: 855, statuses: ["Partial"] }, now);
    expect(r.info.multiplier).toBe(1.35);
    expect(r.state.boostUntil).toBe(now + 48 * 3600000);
  });
  it("holding rank 1 uses 1.15x", () => {
    const r = evaluateRank(initialRankState, { members: 855, statuses: ["in progress"], detectedRank: 1 }, now);
    expect(r.info.multiplier).toBe(1.15);
  });
  it("no rank yet uses 1.0x", () => {
    expect(evaluateRank(initialRankState, { members: 855, statuses: ["in progress"] }, now).info.multiplier).toBe(1);
  });
  it("scales with 10 minimum", () => {
    expect(scaleQuantity(100, { multiplier: 1.35 })).toBe(135);
    expect(scaleQuantity(5, { multiplier: 1 })).toBe(10);
    expect(scaleQuantity(0, { multiplier: 1.35 })).toBe(0);
  });
});
