import { describe, expect, it } from "vitest";
import { dailyTarget, hourStep, rampServices, scheduledTarget, fallbackChain } from "@/lib/dashboard-ramp";
import { allocateViews, elapsedScheduledHours, counterShieldNeeded, COUNTER_QUANTITY, sentViewsByPost } from "@/lib/multi-farm";
import { farmPremiumTotals, isFrozen } from "@/lib/premium-pool";
const svc = (id: string) => { const s = rampServices.find((s) => s.id === id); if (!s) throw new Error(id); return s; };
describe("November 23 multi-farm schedule", () => {
  for (const id of ["540", "1023", "5433", "17997", "78"]) {
    it(`${id} adds exactly 2000 per day from day five`, () => {
      expect([1, 2, 3, 4, 5, 9].map((d) => dailyTarget(svc(id), d))).toEqual([0, 0, 0, 0, 2000, 2000]);
      expect(scheduledTarget(svc(id), 5, Date.parse("2026-11-22T23:59:59+05:00"))).toBe(0);
      expect(scheduledTarget(svc(id), 5, Date.parse("2026-11-23T00:00:00+05:00"))).toBe(2000);
      let state = { acc: 0, total: 0 }, sent = 0;
      for (let h = 0; h < 24; h++) { const next = hourStep(svc(id), 5, state); sent += next.quantity; state = next; }
      expect(sent).toBe(2000);
    });
  }
  for (const [id, batch, hour] of [["540", 500, 6], ["1023", 500, 6], ["78", 500, 6], ["5433", 250, 3], ["17997", 250, 3]] as const) {
    it(`${id} waits for its ${batch}-unit batch`, () => {
      let state = { acc: 0, total: 0 };
      for (let h = 1; h < hour; h++) { const next = hourStep(svc(id), 5, state); expect(next.quantity).toBe(0); state = next; }
      expect(hourStep(svc(id), 5, state).quantity).toBe(batch);
    });
  }
  it("8312 sends 166/167 hourly, exactly 4000/day, equally to /3 and /4", () => {
    let state = { acc: 0, total: 0 }, total = 0;
    const sent: Record<string, number> = {};
    for (let h = 0; h < 24; h++) {
      const next = hourStep(svc("8312"), 5, state); expect([166, 167]).toContain(next.quantity);
      for (const t of allocateViews(next.quantity, "/3", "/4", sent, 10)) sent[t.link] = (sent[t.link] ?? 0) + t.quantity;
      total += next.quantity; state = next;
    }
    expect(total).toBe(4000); expect(sent).toEqual({ "/3": 2000, "/4": 2000 });
  });
  it("does not catch up hours before new farms' start date", () => {
    const hour = Date.parse("2026-11-23T00:00:00+05:00") / 3600000;
    expect(elapsedScheduledHours(svc("540"), hour - 12, hour - 1)).toBe(0);
    expect(elapsedScheduledHours(svc("540"), hour - 12, hour)).toBe(1);
  });
  it("main Premium uses 1053 before global 17997; base uses 78 only", () => {
    expect(fallbackChain(svc("540")).map((s) => s.service)).toEqual(["1053", "17997"]);
    expect(fallbackChain(svc("1023")).map((s) => s.service)).toEqual(["1053", "17997"]);
    expect(fallbackChain(svc("5433")).map((s) => s.service)).toEqual(["17997", "1053"]);
    expect(fallbackChain(svc("201")).map((s) => s.service)).toEqual(["78"]);
    expect(fallbackChain(svc("8312"))).toEqual([]);
  });
  it("TK always attempts 295 before 598 and carries both-refused quantity", () => {
    expect(fallbackChain(svc("295")).map((s) => s.service)).toEqual(["598"]);
    const next = hourStep(svc("295"), 5, { acc: 800, total: 0 }, { daily: 0 });
    expect(next.quantity).toBe(800); expect(next.acc).toBe(0);
    expect(hourStep(svc("295"), 5, { acc: next.acc + next.quantity, total: 0 }).quantity).toBe(1425);
  });
  it("counter shield queues 2000 for each view service only above 300 excess views", () => {
    expect(counterShieldNeeded(300)).toBe(false); expect(counterShieldNeeded(301)).toBe(true); expect(COUNTER_QUANTITY).toBe(2000);
  });
  it("new Premium farms freeze but 8312 views remain active", () => {
    for (const id of ["540", "1023", "5433", "17997", "78"]) expect(isFrozen(id, 100, 50)).toBe(true);
    expect(isFrozen("8312", 100, 50)).toBe(false);
  });
  it("order identities never conflate farms and maturity starts at 48 hours", () => {
    const now = Date.parse("2026-11-23T00:00:00Z"), H = 3600000;
    const events = [
      { provider: "smmmain", order_id: "1", service: "540", quantity: 500, at: now - 48 * H },
      { provider: "1xpanel", order_id: "1", service: "5433", quantity: 250, at: now - H },
      { provider: "smmfollows", order_id: "2", service: "17997", quantity: 250, at: now - H },
      { provider: "smmfollows", order_id: "2", status: "Canceled", at: now },
      { provider: "smmmain", order_id: "3", service: "1023", quantity: 500, at: now - 31 * 24 * H },
    ];
    expect(farmPremiumTotals(events, now)).toEqual({ sent: 1250, mature: 500, maturing: 250 });
  });
  it("all three view services use deduplicated provider-aware order totals", () => {
    expect(sentViewsByPost([
      { provider: "soc-proof", order_id: "1", service: "751", quantity: 50, link: "/3", at: 0 },
      { provider: "1xpanel", order_id: "1", service: "8312", quantity: 100, link: "/4", at: 0 },
      { provider: "soc-proof", order_id: "1", service: "751", quantity: 50, link: "/3", at: 1 },
    ])).toEqual({ "/3": 50, "/4": 100 });
  });
});