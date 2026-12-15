import { describe, expect, it } from "vitest";
import { masterAudit, masterAuditLines, tashkentDayStart } from "@/lib/master-audit";

const now = Date.parse("2026-12-16T00:30:00+05:00");
const at = new Date(now - 1000).toISOString();
const row = (payload: unknown, created_at = at) => ({ payload, created_at });
const order = { provider: "telekart", order_id: "1", link: "https://t.me/Kunlik_Analizlar", quantity: 10, cost_usd: 2 };
describe("read-only master audit", () => {
  it("counts Tashkent days, distinct provider identities, latest status, no foreign channel", () => {
    expect(tashkentDayStart(now)).toBe("2026-12-15T19:00:00.000Z");
    const audit = masterAudit([
      row(order), row({ ...order, provider: "1xpanel" }),
      row({ provider: "telekart", order_id: "1", status: "Partial" }),
      row({ ...order, order_id: "2", link: "https://t.me/Other" }),
      row({ ...order, order_id: "3" }, "2026-12-15T18:59:59.000Z"),
    ], "Kunlik_Analizlar", now);
    expect(audit).toEqual({ count: 2, bad: 1, knownUsd: 4, unknownCostCount: 0 });
  });
  it("shows missing price as unknown, not a zero charge", () => {
    const audit = masterAudit([row({ ...order, cost_usd: undefined })], "Kunlik_Analizlar", now);
    expect(audit.unknownCostCount).toBe(1);
    expect(masterAuditLines(audit).join(" ")).toContain("narx noma'lum");
    expect(masterAuditLines(null).join(" ")).toContain("o‘lchov olinmadi");
  });
});
