import { describe, expect, it } from "vitest";
import { pooledSettled } from "@/lib/async-pool";
describe("bounded parallel work", () => {
  it("never exceeds three simultaneous tasks and preserves failures and order", async () => {
    let active = 0, peak = 0;
    const result = await pooledSettled([1, 2, 3, 4, 5, 6, 7], async (n) => {
      active++; peak = Math.max(peak, active);
      await new Promise((resolve) => setTimeout(resolve, 2));
      active--;
      if (n === 4) throw new Error("refused");
      return n;
    });
    expect(peak).toBe(3);
    expect(result[0]).toEqual({ status: "fulfilled", value: 1 });
    expect(result[3]?.status).toBe("rejected");
    expect(result[6]).toEqual({ status: "fulfilled", value: 7 });
  });
});