import { afterEach, describe, expect, it, vi } from "vitest";
import { submitFarmOrder } from "@/lib/dashboard-orders.server";
import { ProviderRefusal } from "@/lib/dashboard-provider.server";
import { rampServices } from "@/lib/dashboard-ramp";
afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });
const svc = (id: string) => { const s = rampServices.find((s) => s.id === id); if (!s) throw new Error(id); return s; };
const keys = () => { for (const k of ["TELEKART_API_KEY", "SOC_PROOF_API_KEY", "SMMMAIN_API_KEY", "SMMFOLLOWS_API_KEY"]) vi.stubEnv(k, "test-credential"); };
describe("same-cycle paid fallback", () => {
  it("295 rejection goes immediately to 598 with the identical quantity", async () => {
    keys(); const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ error: "already active" })).mockResolvedValueOnce(Response.json({ order: 8 })); vi.stubGlobal("fetch", fetcher);
    expect(await submitFarmOrder(svc("295"), "https://t.me/channel", 800)).toMatchObject({ provider: "soc-proof", service: "598", order: "8", fallback: true });
    expect(fetcher.mock.calls[0]?.[1].body.get("service")).toBe("295");
    expect(fetcher.mock.calls[1]?.[1].body.get("quantity")).toBe("800");
  });
  it("two explicit rejections preserve the full unsent amount", async () => {
    keys(); const fetcher = vi.fn().mockImplementation(async () => Response.json({ error: "balance" })); vi.stubGlobal("fetch", fetcher);
    await expect(submitFarmOrder(svc("295"), "https://t.me/channel", 800)).rejects.toBeInstanceOf(ProviderRefusal); expect(fetcher).toHaveBeenCalledTimes(2);
  });
  it("540 falls through 1053 to global 17997 in the same cycle", async () => {
    keys(); const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ error: "limit" })).mockResolvedValueOnce(Response.json({ error: "limit" })).mockResolvedValueOnce(Response.json({ order: 9 })); vi.stubGlobal("fetch", fetcher);
    expect(await submitFarmOrder(svc("540"), "https://t.me/channel", 500)).toMatchObject({ provider: "smmfollows", service: "17997" });
    expect(fetcher.mock.calls.map((r) => r[1].body.get("service"))).toEqual(["540", "1053", "17997"]);
  });
  it("ambiguous timeout never sends a second potentially duplicate order", async () => {
    keys(); const fetcher = vi.fn().mockRejectedValue(new Error("timeout")); vi.stubGlobal("fetch", fetcher);
    await expect(submitFarmOrder(svc("295"), "https://t.me/channel", 800)).rejects.toThrow("timeout"); expect(fetcher).toHaveBeenCalledTimes(1);
  });
  it("Premium 1000+ packets are refused before any paid request", async () => {
    keys(); const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher);
    await expect(submitFarmOrder(svc("1451"), "https://t.me/channel", 1000)).rejects.toBeInstanceOf(ProviderRefusal);
    expect(fetcher).not.toHaveBeenCalled();
  });
  it("17997 rejection uses compatible 1053 immediately for a 500 packet", async () => {
    keys(); const fetcher = vi.fn().mockResolvedValueOnce(Response.json({ error: "balance" })).mockResolvedValueOnce(Response.json({ order: 10 })); vi.stubGlobal("fetch", fetcher);
    expect(await submitFarmOrder(svc("17997"), "https://t.me/channel", 500)).toMatchObject({ provider: "smmmain", service: "1053", order: "10", fallback: true });
    expect(fetcher.mock.calls[1]?.[1].body.get("quantity")).toBe("500");
  });
  it("expired cycle budget retains unsent quantity without making a paid call", async () => {
    keys(); const fetcher = vi.fn(); vi.stubGlobal("fetch", fetcher);
    await expect(submitFarmOrder(svc("1451"), "https://t.me/channel", 500, Date.now() - 1)).rejects.toBeInstanceOf(ProviderRefusal);
    expect(fetcher).not.toHaveBeenCalled();
  });
});