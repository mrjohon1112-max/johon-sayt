import { describe, expect, it, vi } from "vitest";

vi.mock("@/integrations/supabase/client.server", () => ({ supabaseAdmin: { from: vi.fn() } }));
vi.mock("@/lib/dashboard-provider.server", () => ({ telegramCall: vi.fn() }));
import { runAdsGuard } from "@/lib/ads.server";
import { telegramCall } from "@/lib/dashboard-provider.server";
import { supabaseAdmin } from "@/integrations/supabase/client.server";

describe("disabled Ads notifications", () => {
  it("never reads Ads alert state or sends Telegram alerts", async () => {
    expect(await runAdsGuard()).toEqual({ skipped: true });
    expect(telegramCall).not.toHaveBeenCalled();
    expect(supabaseAdmin.from).not.toHaveBeenCalled();
  });
});