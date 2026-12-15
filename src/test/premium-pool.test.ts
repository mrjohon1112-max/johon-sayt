import { describe, expect, it } from "vitest";
import { activePremium, premiumPercent, rotationLabel, shouldSendRotationAlert, hoursSinceStart } from "@/lib/premium-pool";
const now = 200 * 86400000;
describe("premium pool", () => {
  it("sums 1451 and 798 within 45 days, skips other services, old and canceled", () => {
    const ev = [
      { at: now - 86400000, order_id: "a", service: "1451", quantity: 500, status: "Pending" },
      { at: now - 2 * 86400000, order_id: "b", service: "798", quantity: 300, status: "Pending" },
      { at: now - 46 * 86400000, order_id: "c", service: "1451", quantity: 900, status: "Pending" },
      { at: now - 86400000, order_id: "d", service: "201", quantity: 700, status: "Pending" },
      { at: now - 86400000, order_id: "e", service: "798", quantity: 400, status: "Pending" },
      { at: now - 3600000, order_id: "e", status: "Canceled" },
    ];
    expect(activePremium(ev, now)).toBe(800);
  });
  it("percent of 80000", () => expect(premiumPercent(8000)).toBe(10));
  it("rotation labels", () => {
    expect(rotationLabel(true, 0, now)).toBe("Aylanmoqda");
    expect(rotationLabel(false, now - 3600000, now)).toBe("Yangilandi");
    expect(rotationLabel(false, now - 49 * 3600000, now)).toBe("Kutilmoqda");
  });
  it("alerts only on new rotation", () => {
    expect(shouldSendRotationAlert(true, false)).toBe(true);
    expect(shouldSendRotationAlert(true, true)).toBe(false);
  });
  it("hours since start", () => expect(hoursSinceStart(new Date(now - 30 * 3600000).toISOString(), now)).toBe(30));
});
