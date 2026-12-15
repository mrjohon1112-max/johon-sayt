import { describe, expect, it } from "vitest";
import { isLow, shouldSendBalanceAlert } from "@/lib/balance-alert";
const now = 1_000_000_000_000;
describe("balance alert", () => {
  it("thresholds: Telekart 5 USD, Soc-proof 500 RUB", () => {
    expect(isLow("telekart", 4.99)).toBe(true);
    expect(isLow("telekart", 5)).toBe(false);
    expect(isLow("soc-proof", 499.99)).toBe(true);
    expect(isLow("soc-proof", 500)).toBe(false);
  });
  it("sends immediately on first drop", () => {
    expect(shouldSendBalanceAlert(true, { wasLow: false, lastSentAt: now - 60000 }, now)).toBe(true);
  });
  it("waits 4 hours while still low", () => {
    expect(shouldSendBalanceAlert(true, { wasLow: true, lastSentAt: now - 3 * 3600000 }, now)).toBe(false);
    expect(shouldSendBalanceAlert(true, { wasLow: true, lastSentAt: now - 4 * 3600000 }, now)).toBe(true);
  });
  it("no alert when balance is fine", () => {
    expect(shouldSendBalanceAlert(false, { wasLow: true, lastSentAt: 0 }, now)).toBe(false);
  });
});
