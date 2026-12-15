import { describe, expect, it } from "vitest";
import { lockMultiplier, pacedDaily, viewFloorDaily } from "@/lib/monopoly";
describe("monopoly engine", () => {
  it("leader +5000/day → we go to +6000", () => {
    expect(pacedDaily(2000, 5000)).toEqual({ daily: 6000, paced: true });
  });
  it("keeps plan when leader is slower", () => {
    expect(pacedDaily(3000, 2500)).toEqual({ daily: 3000, paced: false });
  });
  it("caps paced daily at 20000", () => {
    expect(pacedDaily(3000, 50000).daily).toBe(20000);
  });
  it("views keep at least 15% of subscribers per day", () => {
    expect(viewFloorDaily(1000, 600, 20000)).toBe(2400);
    expect(viewFloorDaily(5000, 600, 20000)).toBe(5000);
  });
  it("lock: 1.15x normally, 1.35x on rotation, off leaves multiplier", () => {
    expect(lockMultiplier(true, 1, false)).toBe(1.15);
    expect(lockMultiplier(true, 1, true)).toBe(1.35);
    expect(lockMultiplier(false, 1, true)).toBe(1);
  });
});
