import { describe, expect, it } from "vitest";
import { hourStep, missedHours, pickViewPost, rampServices } from "@/lib/dashboard-ramp";
describe("view balance and strict schedule", () => {
  it("sends to the post that is behind, ties to post 2", () => {
    expect(pickViewPost("a", "b", {})).toBe("b");
    expect(pickViewPost("a", "b", { a: 100, b: 500 })).toBe("a");
    expect(pickViewPost("a", "b", { a: 500, b: 100 })).toBe("b");
  });
  it("missed hours carry into the next hour so the 24h plan is exact", () => {
    const svc = rampServices.find((s) => s.id === "295")!; // day 1: 2400/day, min 100
    let state = { acc: 0, total: 0 };
    let sent = 0;
    for (let h = 0; h < 24; h++) {
      const step = hourStep(svc, 1, state);
      if (h === 5 || h === 6) { state = { acc: step.acc + step.quantity, total: state.total }; continue; } // provider down: carried
      sent += step.quantity;
      state = { acc: step.acc, total: step.total };
    }
    expect(sent + Math.floor(state.acc)).toBe(2400);
  });
  it("catches up hourly runs that never fired", () => {
    expect(missedHours(100, 103)).toBe(3);
    expect(missedHours(0, 103)).toBe(1);
    expect(missedHours(1, 500)).toBe(24);
    const svc = rampServices.find((s) => s.id === "295")!;
    expect(hourStep(svc, 1, { acc: 0, total: 0 }, { hours: 3 }).quantity).toBe(300);
  });
});
