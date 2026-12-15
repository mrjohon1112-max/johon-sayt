import { describe, expect, it } from "vitest";
import { isFrozen, premiumSplit } from "@/lib/premium-pool";
const H = 3600000, now = 1000 * H;
describe("premium maturity and freeze", () => {
  it("splits premium at 48 hours", () => {
    const ev = [
      { at: now - 49 * H, order_id: "a", service: "1451", quantity: 500, status: "Completed" },
      { at: now - 10 * H, order_id: "b", service: "798", quantity: 300, status: "In progress" },
      { at: now - 10 * H, order_id: "c", service: "295", quantity: 900, status: "Completed" },
    ];
    expect(premiumSplit(ev, now)).toEqual({ mature: 500, maturing: 300 });
  });
  it("freezes subscriber and premium services only, for 12h", () => {
    const until = now + 12 * H;
    for (const id of ["201", "295", "798", "1451"]) expect(isFrozen(id, until, now)).toBe(true);
    expect(isFrozen("751", until, now)).toBe(false);
    expect(isFrozen("752", until, now)).toBe(false);
    expect(isFrozen("201", until, until)).toBe(false);
  });
});
