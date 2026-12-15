import { supabaseAdmin as db } from "@/integrations/supabase/client.server";
import { telegramCall } from "./dashboard-provider.server";
import { observedRank, searchChanged, type SearchSnapshot } from "./top-one";
import { FREEZE_MS } from "./premium-pool";

export const VICTORY_TEXT = "🏆 G‘ALABA! KANALIMIZ GLOBAL QIDIRUVDA #1 O‘RINGA CHIQDI! YIRIK MONOPOLIYA YOQILDI!";
import { searchSnapshotSchema } from "./search-radar-schema";
import { telegramAccountError } from "./telegram-account-security";
import type { TelegramAccountConfig } from "./telegram-account.server";

export async function readSearchSnapshot(): Promise<SearchSnapshot | null> {
  const { data, error } = await db.from("radar_state").select("value").eq("key", "search_snapshot").maybeSingle();
  if (error) throw new Error("Qidiruv tarixi o‘qilmadi.");
  try {
    const value = typeof data?.value === "string" ? JSON.parse(data.value) : data?.value;
    const result = searchSnapshotSchema.safeParse(value);
    return result.success ? result.data : null;
  } catch { return null; }
}

export async function runSearchRadar(config: TelegramAccountConfig) {
  const { internalSearchSnapshot } = await import("./telegram-account.server");
  let raw: SearchSnapshot | null;
  try {
    raw = await internalSearchSnapshot(config);
  } catch (error) { return { message: telegramAccountError(error), scanned: false }; }
  if (!raw) return { message: "Telegram akkauntni raqam va kod bilan ulang.", scanned: false };
  let snapshot: SearchSnapshot;
  try { snapshot = searchSnapshotSchema.parse(raw); }
  catch { throw new Error("Qidiruv natijasi noto‘g‘ri."); }
  const now = Date.now();
  if (now - Date.parse(snapshot.observedAt) > 45 * 60000 || Date.parse(snapshot.observedAt) > now + 60000)
    return { message: "Qidiruv natijasi eskirgan; yangi o‘rin sifatida qabul qilinmadi.", scanned: false };
  const [previous, settings] = await Promise.all([
    readSearchSnapshot(), db.from("dashboard_settings").select("channel").eq("id", 1).single(),
  ]);
  if (settings.error || !settings.data?.channel) throw new Error("Kanal sozlanmagan.");
  if (previous && Date.parse(snapshot.observedAt) <= Date.parse(previous.observedAt)) return { message: "Oxirgi qidiruv natijasi allaqachon saqlangan.", scanned: false };
  const channel = settings.data.channel;
  const rank = observedRank(snapshot, channel, now);
  const changed = searchChanged(previous, snapshot);
  const previousRank = previous ? observedRank(previous, channel, Date.parse(previous.observedAt)) : null;
  const victory = rank === 1 && previousRank !== 1;
  const { error } = await db.from("radar_state").upsert([
    { key: "search_snapshot", value: JSON.stringify(snapshot) },
    { key: "search_last_scan_at", value: snapshot.observedAt },
    ...(rank === 1 ? [{ key: "conveyor_monopoly", value: "true" }] : []),
  ]);
  if (error) throw new Error("Qidiruv natijasi saqlanmadi.");
  await db.from("dashboard_events").insert({ kind: "search_snapshot", payload: { ...snapshot, source: "mtproto_contacts_search", channel, observedRank: rank } });
  if (changed) {
    const text = `🚨 GLOBAL AYLANMA BOSHLANDI! ${rank ? `Kanalimiz #${rank} o‘ringa chiqdi!` : "Kanalimiz kuzatilgan Top-10 ro‘yxatda yo‘q."}\nTelegram akkauntimizdagi qidiruv natijasi o‘zgardi; umumiy Telegram indeksi tasdiqlanmagan.\n❄️ Obunachi va Premium 3 soatga pauza qilindi; UZ Search (751, 752, 8312) ishlab turadi.`;
    const sent = await Promise.allSettled([
      telegramCall("sendMessage", { text }),
      db.from("radar_state").upsert([
        { key: "search_rotation_observed_at", value: snapshot.observedAt },
        { key: "rotation_freeze_until", value: String(now + FREEZE_MS) },
      ]),
    ]);
    if (sent[0]?.status === "rejected") await db.from("dashboard_events").insert({ kind: "log", payload: { message: "Qidiruv o‘zgarishi saqlandi, Telegram ogohlantirishi yuborilmadi." } });
  }
  if (victory) {
    try { await telegramCall("sendMessage", { text: VICTORY_TEXT }); }
    catch { await db.from("dashboard_events").insert({ kind: "log", payload: { message: "#1 o‘rin saqlandi, g‘alaba xabari yuborilmadi." } }); }
  }
  return { message: `Qidiruv saqlandi: ${rank ? `#${rank}` : "Top-10 da topilmadi"}${rank === 1 ? " · Monopoliya qulfi yoqildi" : ""}.`, scanned: true };
}