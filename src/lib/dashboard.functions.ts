import { createServerFn } from "@tanstack/react-start";
import { requireSupabaseAuth } from "@/integrations/supabase/auth-middleware";
import { orderSchema, settingsSchema, services, priceCents } from "./dashboard-domain";
import { PROVIDERS } from "./dashboard-providers";
import { z } from "zod";
import { ECONOMY_MODES } from "./economy-mode";
import { SMM_RETIRED } from "./ads";

export const dashboardState = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data: admin, error } = await context.supabase.rpc("is_dashboard_admin");
    if (error) throw new Error("Huquqni tekshirib bo‘lmadi.");
    if (!admin) return { admin: false, settings: null, events: [] };
    const [settings, events] = await Promise.all([
      context.supabase.from("dashboard_settings").select("*").eq("id", 1).single(),
      context.supabase
        .from("dashboard_events")
        .select("*")
        .order("created_at", { ascending: false })
        .limit(500),
    ]);
    if (settings.error || events.error) throw new Error("Ma’lumotlarni olib bo‘lmadi.");
    return { admin: true, settings: settings.data, events: events.data ?? [] };
  });
export const saveDashboard = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator(settingsSchema)
  .handler(async ({ context, data }) => {
    const { error } = await context.supabase
      .from("dashboard_settings")
      .update(data)
      .eq("id", 1)
      .select()
      .single();
    if (error) throw new Error("Sozlamalar saqlanmadi. Admin huquqini tekshiring.");
    await context.supabase
      .from("dashboard_events")
      .insert({ kind: "log", payload: { message: "Avtopilot sozlamalari saqlandi." } });
    return "Sozlamalar saqlandi.";
  });
export const addDemoOrder = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator(orderSchema)
  .handler(async ({ context, data }) => {
    const service = services.find((s) => s.id === data.service);
    if (!service) throw new Error("Xizmat topilmadi.");
    const { error } = await context.supabase.from("dashboard_events").insert({
      kind: "demo_order",
      payload: {
        ...data,
        service_name: service.name,
        cents: priceCents(data.quantity, service.rate),
      },
    });
    if (error) throw new Error("Buyurtma saqlanmadi.");
    return "Demo buyurtma saqlandi.";
  });
export const removeDemoOrder = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator(z.object({ id: z.string().uuid() }))
  .handler(async ({ context, data }) => {
    const { data: rows, error } = await context.supabase
      .from("dashboard_events")
      .delete()
      .eq("id", data.id)
      .eq("kind", "demo_order")
      .select("id");
    if (error || !rows?.length) throw new Error("Buyurtma topilmadi.");
    return "Demo buyurtma o‘chirildi.";
  });
export const recordRank = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator(
    z.object({
      keyword: z.string().trim().min(1).max(120),
      rank: z.number().int().min(1).max(10000).nullable(),
    }),
  )
  .handler(async ({ context, data }) => {
    const { data: s } = await context.supabase
      .from("dashboard_settings")
      .select("channel,keyword")
      .eq("id", 1)
      .single();
    if (
      !s?.channel ||
      !s.keyword.split(",").some((w) => w.trim().toLowerCase() === data.keyword.toLowerCase())
    )
      throw new Error("Saqlangan kanal va kalit so‘zni tanlang.");
    const { error } = await context.supabase
      .from("dashboard_events")
      .insert({ kind: "rank", payload: { ...data, channel: s.channel } });
    if (error) throw new Error("O‘rin saqlanmadi.");
    return "O‘rin saqlandi.";
  });
export const runSimulation = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data, error } = await context.supabase.rpc("simulate_dashboard");
    if (error) throw new Error(error.message);
    return data;
  });
export const providerAction = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator(
    z.object({
      action: z.enum(["balance", "services", "status", "alert", "posts"]),
      provider: z.enum(PROVIDERS).default("telekart"),
      order_id: z
        .string()
        .regex(/^[1-9][0-9]{0,19}$/)
        .optional(),
    }),
  )
  .handler(async ({ context, data }) => {
    const { data: admin } = await context.supabase.rpc("is_dashboard_admin");
    if (!admin) throw new Error("Admin huquqi kerak.");
    const api = await import("./dashboard-provider.server");
    if (data.action === "alert") {
      const { data: last } = await context.supabase
        .from("dashboard_events")
        .select("created_at")
        .eq("kind", "alert_test")
        .order("created_at", { ascending: false })
        .limit(1)
        .maybeSingle();
      if (last && Date.now() - Date.parse(last.created_at) < 30000)
        throw new Error("30 soniya kuting.");
      await context.supabase.from("dashboard_events").insert({ kind: "alert_test", payload: {} });
      await api.telegramCall("sendMessage", { text: "Johon Sayt · Sinov xabari" });
      return { message: "Sinov xabari yuborildi." };
    }
    if (data.action === "posts") {
      const { data: s } = await context.supabase
        .from("dashboard_settings")
        .select("channel")
        .eq("id", 1)
        .single();
      const posts = await api.readPosts(s?.channel ?? "");
      await context.supabase
        .from("dashboard_events")
        .insert(
          posts.map((p) => ({ kind: "post_view", payload: { ...p, channel: s?.channel ?? "" } })),
        );
      return { message: "Postlar tekshirildi.", posts };
    }
    if (data.action === "status" && !data.order_id) throw new Error("Buyurtma ID sini kiriting.");
    const result = await api.providerRequest(
      data.provider,
      data.action,
      data.order_id ? { order: data.order_id } : {},
    );
    if (data.action === "balance") {
      const amount = Number(result.balance);
      if (
        !Number.isFinite(amount) ||
        Math.abs(amount) > 1000000000 ||
        !/^[A-Z]{3}$/.test(result.currency ?? "")
      )
        throw new Error("Balans javobi noto‘g‘ri.");
      await context.supabase.from("dashboard_events").insert({
        kind: "balance",
        payload: { provider: data.provider, amount, currency: String(result.currency) },
      });
      return { message: `${amount.toFixed(2)} ${result.currency}` };
    }
    if (data.action === "status") {
      if (typeof result.status !== "string") throw new Error("Holat aniqlanmadi.");
      await context.supabase.from("dashboard_events").insert({
        kind: "provider_order",
        payload: {
          provider: data.provider,
          order_id: data.order_id ?? "",
          status: result.status,
        },
      });
      return { message: `#${data.order_id} · ${result.status}` };
    }
    if (!Array.isArray(result)) throw new Error("Katalog javobi noto‘g‘ri.");
    return {
      message: "Katalog yangilandi.",
      services: result.map((r) => ({
        id: String(r.service ?? ""),
        name: String(r.name ?? ""),
        category: String(r.category ?? ""),
        rate: String(r.rate ?? ""),
        min: String(r.min ?? ""),
        max: String(r.max ?? ""),
        type: String(r.type ?? ""),
      })),
    };
  });
export const conveyorState = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data: admin } = await context.supabase.rpc("is_dashboard_admin");
    if (!admin) throw new Error("Admin huquqi kerak.");
    const { readConveyor } = await import("./dashboard-conveyor.server");
    return readConveyor();
  });
export const saveConveyor = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .inputValidator(
    z.object({
      enabled: z.boolean(),
      live: z.boolean(),
      rampEnabled: z.boolean(),
      autoPosts: z.boolean(),
      monopoly: z.boolean().optional(),
      mode: z.enum(ECONOMY_MODES).optional(),
      backupPostText: z.string().trim().min(10).max(4000).optional(),
      link: z
        .string()
        .trim()
        .max(300)
        .regex(/^(https:\/\/t\.me\/[A-Za-z0-9_+/]+)?$/, "Kanal havolasi https://t.me/... bo‘lishi kerak."),
      postLink1: z
        .string()
        .trim()
        .max(300)
        .regex(/^(https:\/\/t\.me\/[A-Za-z0-9_]+\/[1-9][0-9]*)?$/, "1-post havolasi https://t.me/kanal/123 ko‘rinishida bo‘lishi kerak."),
      postLink2: z
        .string()
        .trim()
        .max(300)
        .regex(/^(https:\/\/t\.me\/[A-Za-z0-9_]+\/[1-9][0-9]*)?$/, "2-post havolasi https://t.me/kanal/123 ko‘rinishida bo‘lishi kerak."),
      startAt: z
        .string()
        .trim()
        .max(40)
        .refine((v) => !v || Number.isFinite(Date.parse(v)), "Boshlanish vaqtini tekshiring."),
    }),
  )
  .handler(async ({ context, data }) => {
    const { data: admin } = await context.supabase.rpc("is_dashboard_admin");
    if (!admin) throw new Error("Admin huquqi kerak.");
    if (data.enabled && SMM_RETIRED) throw new Error("SMM konveyeri to‘xtatilgan — tizim reklama boshqaruviga o‘tkazilgan.");
    if (data.enabled && (!data.link || !data.postLink1 || !data.postLink2))
      throw new Error("Avtopilot uchun kanal va ikkala post havolasini kiriting.");
    const { setConveyor } = await import("./dashboard-conveyor.server");
    await setConveyor(data);
    const scheduled = data.enabled && data.startAt && Date.parse(data.startAt) > Date.now();
    const message = scheduled
      ? "Konveyer belgilangan vaqtga rejalashtirildi."
      : data.enabled
        ? data.live
          ? "Konveyer yoqildi — keyingi soatlik tekshiruvda haqiqiy buyurtma yuboriladi."
          : "Konveyer demo rejimda yoqildi. Haqiqiy buyurtma yuborilmaydi."
        : "Konveyer to‘xtatildi.";
    await context.supabase.from("dashboard_events").insert({
      kind: "log",
      payload: { message },
    });
    return message;
  });
export const searchDiagnostic = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data: admin } = await context.supabase.rpc("is_dashboard_admin");
    if (!admin) throw new Error("Admin huquqi kerak.");
    const { data: s } = await context.supabase.from("dashboard_settings").select("channel").eq("id", 1).single();
    if (!s?.channel) throw new Error("Avval kanalni saqlang.");
    const { runSearchDiagnostic } = await import("./dashboard-radar.server");
    return runSearchDiagnostic(s.channel);
  });

export const drainTkBacklog = createServerFn({ method: "POST" })
  .middleware([requireSupabaseAuth])
  .handler(async ({ context }) => {
    const { data: admin } = await context.supabase.rpc("is_dashboard_admin");
    if (!admin) throw new Error("Admin huquqi kerak.");
    const { runConveyor } = await import("./dashboard-conveyor.server");
    const report: string[] = [];
    await runConveyor(report, true);
    await context.supabase.from("dashboard_events").insert({ kind: "log", payload: { message: report.join("\n") } });
    return report.join("\n") || "Yuboriladigan TK qoldig‘i yo‘q yoki konveyer o‘chiq.";
  });
