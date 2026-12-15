import { z } from "zod";
import { supabaseAdmin as db } from "@/integrations/supabase/client.server";
import { telegramCall } from "./dashboard-provider.server";
import { AD_CHANNEL, cabinetCpa, adsConfigSchema, memberTransition, stalled, tonPerSubscriber, trafficStats, type AdEvent, type AdsConfig, type Cabinet } from "./ads";
import { adsApiConfigured, readCabinet } from "./telegram-ads.server";
import { botRankStateSchema, buildGlobalBotReport } from "./global-bot-report";
import { searchSnapshotSchema } from "./search-radar-schema";
import { readOrderHistory } from "./dashboard-events.server";
import { masterAudit, masterAuditLines, tashkentDayStart } from "./master-audit";

// Telegram must reach a stable public address; previews sit behind sign-in.
const DEFAULT_WEBHOOK_URL = "https://tayyor-hamma-narsa.lovable.app/api/public/telegram/webhook";
function webhookUrl() {
  const url = new URL(process.env["TELEGRAM_WEBHOOK_URL"] || DEFAULT_WEBHOOK_URL);
  if (url.protocol !== "https:" || url.pathname !== "/api/public/telegram/webhook" || url.username || url.password || url.search || url.hash)
    throw new Error("Telegram webhook uchun aniq HTTPS manzil kerak.");
  return url.toString();
}
const CHAT = `@${AD_CHANNEL}`;
const CHANNEL_KEY = AD_CHANNEL.toLowerCase();

function botToken() {
  const token = process.env["TELEGRAM_BOT_TOKEN"] ?? process.env["BOT_TOKEN"];
  if (!token) throw new Error("Telegram bot tokeni sozlanmagan.");
  return token;
}
async function tg<T>(method: string, body: Record<string, unknown>, ms = 5000): Promise<T> {
  const response = await fetch(`https://api.telegram.org/bot${botToken()}/${method}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal: AbortSignal.timeout(ms),
  });
  const r = (await response.json()) as { ok: boolean; result?: T; description?: string };
  if (!r.ok || r.result === undefined) throw new Error(`Telegram so‘rovni qabul qilmadi${r.description ? `: ${r.description}` : "."}`);
  return r.result;
}
export async function webhookSecret() {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(`telegram-webhook:${botToken()}`));
  return btoa(String.fromCharCode(...new Uint8Array(digest))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}
async function readState<T>(key: string, parse: (v: unknown) => T | null): Promise<T | null> {
  const { data } = await db.from("radar_state").select("value").eq("key", key).maybeSingle();
  let v: unknown = data?.value;
  if (typeof v === "string") { try { v = JSON.parse(v); } catch { return null; } }
  return parse(v);
}
export async function saveAdsConfig(config: AdsConfig) {
  const { error } = await db.from("radar_state").upsert({ key: "tgads_config", value: config });
  if (error) throw new Error("Reklama sozlamalari saqlanmadi.");
}
/** The counting period starts the first time the config is read, so the stall guard never fires on an empty history. */
export async function readAdsConfig(): Promise<AdsConfig> {
  const saved = await readState("tgads_config", (v) => { const r = adsConfigSchema.safeParse(v); return r.success ? r.data : null; });
  if (saved) return saved;
  const fresh = { spentTon: 0, since: Date.now() };
  await saveAdsConfig(fresh);
  return fresh;
}
async function readAdEvents(): Promise<AdEvent[]> {
  const out: AdEvent[] = [];
  for (let page = 0; page < 50; page++) {
    const { data, error } = await db.from("dashboard_events").select("kind,payload").in("kind", ["ad_join", "ad_leave"])
      .eq("payload->>channel", CHANNEL_KEY).order("created_at", { ascending: true }).range(page * 1000, page * 1000 + 999);
    if (error) throw new Error("Reklama hodisalari o‘qilmadi.");
    for (const row of data ?? []) {
      const p = row.payload as Record<string, unknown>;
      const user = p["user"], at = p["at"];
      if (typeof user === "number" && typeof at === "number") out.push({ kind: row.kind === "ad_join" ? "ad_join" : "ad_leave", user, at });
    }
    if ((data?.length ?? 0) < 1000) break;
  }
  return out;
}
async function channelMembers() {
  try { return await tg<number>("getChatMemberCount", { chat_id: CHAT }, 3000); } catch { return null; }
}
/** Joins and leaves reach the bot only while it is an administrator of the channel. */
async function botIsAdmin() {
  try {
    const me = Number(botToken().split(":")[0]);
    const m = await tg<{ status: string }>("getChatMember", { chat_id: CHAT, user_id: me }, 3000);
    return m.status === "administrator" || m.status === "creator";
  } catch { return null; }
}
/** null when the cabinet is not connected or did not answer; numbers are never guessed. */
async function cabinetOrNull(since: number, now: number): Promise<Cabinet | null> {
  if (!adsApiConfigured()) return null;
  try { return await readCabinet(since, now); } catch (error) { console.error("Telegram Ads cabinet read failed", error); return null; }
}
export async function adsOverview() {
  const [config, events, members, botAdmin] = await Promise.all([readAdsConfig(), readAdEvents(), channelMembers(), botIsAdmin()]);
  const now = Date.now();
  const stats = trafficStats(events, config.since, now);
  const cabinet = await cabinetOrNull(config.since, now);
  return { channel: AD_CHANNEL, config, members, botAdmin, stats, cabinet, cabinetCpa: cabinet ? cabinetCpa(cabinet, stats.live) : null, tonPerSub: tonPerSubscriber(config.spentTon, stats.live), stalled: stalled(stats.lastJoin, config.since, now) };
}
/** Telegram tells the bot who joined or left only after this registration. */
export async function registerAdWebhook() {
  await tg<boolean>("setWebhook", { url: webhookUrl(), secret_token: await webhookSecret(), allowed_updates: ["chat_member"] });
}
const updateSchema = z.object({
  update_id: z.number(),
  chat_member: z.object({
    chat: z.object({ id: z.number(), username: z.string().optional() }),
    date: z.number(),
    old_chat_member: z.object({ status: z.string(), is_member: z.boolean().optional() }),
    new_chat_member: z.object({ status: z.string(), is_member: z.boolean().optional(), user: z.object({ id: z.number(), is_bot: z.boolean().optional() }) }),
  }),
});
export async function handleChatMember(raw: unknown) {
  const parsed = updateSchema.safeParse(raw);
  if (!parsed.success) return;
  const { update_id, chat_member: m } = parsed.data;
  if (m.chat.username?.toLowerCase() !== CHANNEL_KEY || m.new_chat_member.user.is_bot) return;
  const move = memberTransition(m.old_chat_member, m.new_chat_member);
  if (!move) return;
  const { data: seen } = await db.from("dashboard_events").select("id").in("kind", ["ad_join", "ad_leave"]).eq("payload->>update_id", String(update_id)).limit(1);
  if (seen?.length) return;
  const { error } = await db.from("dashboard_events").insert({ kind: move === "join" ? "ad_join" : "ad_leave", payload: { update_id, user: m.new_chat_member.user.id, channel: CHANNEL_KEY, at: m.date * 1000 } });
  if (error) throw new Error("Obunachi hodisasi saqlanmadi.");
}
/** Ads notifications are disabled by the owner; keep the scheduled entry safe. */
export async function runAdsGuard() {
  return { skipped: true };
}
export async function sendAdsReport() {
  const now = Date.now();
  const [members, saved, search, history] = await Promise.all([
    channelMembers(),
    readState("tgads_global_rank_state", (v) => { const r = botRankStateSchema.safeParse(v); return r.success ? r.data : null; }),
    db.from("dashboard_events").select("payload").eq("kind", "search_snapshot")
      .ilike("payload->>channel", AD_CHANNEL).order("created_at", { ascending: false }).limit(1),
    readOrderHistory(tashkentDayStart(now)).catch(() => null),
  ]);
  if (search.error) throw new Error("Qidiruv kuzatuvi o‘qilmadi.");
  const parsed = searchSnapshotSchema.safeParse(search.data?.[0]?.payload);
  const report = buildGlobalBotReport({ channel: AD_CHANNEL, now, members, saved,
    snapshot: parsed.success ? parsed.data : null });
  const { error } = await db.from("radar_state").upsert({ key: "tgads_global_rank_state", value: report.state });
  if (error) throw new Error("Yangi hisobot holati saqlanmadi.");
  const audit = history === null ? null : masterAudit(history, AD_CHANNEL, now);
  await telegramCall("sendMessage", { text: [report.text, ...masterAuditLines(audit)].join("\n") });
}
