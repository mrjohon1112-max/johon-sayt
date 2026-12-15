import { createServerFn } from "@tanstack/react-start";
import { z } from "zod";
import { requireSupabaseAuth } from "@/integrations/supabase/auth-middleware";
import { adsConfigSchema } from "./ads";

export const adsState = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data: admin } = await context.supabase.rpc("is_dashboard_admin");
    if (!admin) throw new Error("Admin huquqi kerak.");
    const { adsOverview } = await import("./ads.server");
    return adsOverview();
  });
export const saveAds = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator(z.object({ spentTon: adsConfigSchema.shape.spentTon, restart: z.boolean() }))
  .handler(async ({ context, data }) => {
    const { data: admin } = await context.supabase.rpc("is_dashboard_admin");
    if (!admin) throw new Error("Admin huquqi kerak.");
    const { readAdsConfig, saveAdsConfig, registerAdWebhook } = await import("./ads.server");
    const current = await readAdsConfig();
    await saveAdsConfig(data.restart ? { spentTon: 0, since: Date.now() } : { spentTon: data.spentTon, since: current.since });
    try { await registerAdWebhook(); } catch { return "Saqlandi, lekin bot obunachilarni kuzatishga ulanmadi. Qayta saqlab ko‘ring."; }
    return data.restart ? "Yangi hisob davri boshlandi: sarf va obunachilar noldan sanaladi." : "Saqlandi.";
  });
