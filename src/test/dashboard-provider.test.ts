import { afterEach, describe, expect, it, vi } from "vitest";
import { providerRequest } from "../lib/dashboard-provider.server";

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("provider read-only integration", () => {
  it("reads Soc-proof catalog from its documented endpoint", async () => {
    vi.stubEnv("SOC_PROOF_API_KEY", "test-credential");
    const request = vi.fn().mockResolvedValue(new Response(JSON.stringify([{ service: 17 }])));
    vi.stubGlobal("fetch", request);
    expect(await providerRequest("soc-proof", "services")).toEqual([{ service: 17 }]);
    expect(request.mock.calls[0]?.[0]).toBe("https://soc-proof.su/api/v2");
    expect(request.mock.calls[0]?.[1].body.get("action")).toBe("services");
  });
  it("reads 1xpanel balance from its documented endpoint", async () => {
    vi.stubEnv("ONEXPANEL_API_KEY", "test-credential");
    const request = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ balance: "2.50", currency: "USD" })));
    vi.stubGlobal("fetch", request);
    expect(await providerRequest("1xpanel", "balance")).toEqual({
      balance: "2.50",
      currency: "USD",
    });
    expect(request.mock.calls[0]?.[0]).toBe("https://1xpanel.com/api/v2");
    expect(request.mock.calls[0]?.[1].body.get("action")).toBe("balance");
  });
  it("identifies a rejected credential instead of a connection outage", async () => {
    vi.stubEnv("ONEXPANEL_API_KEY", "test-credential");
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("{}", { status: 401 })));
    await expect(providerRequest("1xpanel", "services")).rejects.toThrow(
      "API kalitini qabul qilmadi",
    );
  });
});
