// Official Telegram Ads only (pure, tested): live joins and leaves of the main channel, stall alert, TON cost per subscriber, compact hourly report.
import { z } from "zod";

/** The SMM order conveyor is retired; no automatic provider orders are sent while this is true. */
export const SMM_RETIRED = true;
export const AD_CHANNEL = "Kunlik_Analizlar";
export const STALL_MS = 2 * 3600000;
export const STALL_ALERT_TEXT = "⚠️ TELEGRAM ADS TO‘XTADI: Yangi obunachi kirishi 0 ga tushdi! Monopoliyani ushlash uchun CPM stavkani +0.1 TON ga oshiring!";

/** spentTon is typed in by the admin; since is when the current counting period began. */
export const adsConfigSchema = z.object({ spentTon: z.number().min(0).max(100000000), since: z.number().min(0) });
export type AdsConfig = z.infer<typeof adsConfigSchema>;

export type AdEvent = { kind: "ad_join" | "ad_leave"; user: number; at: number };

const inChannel = (m: { status: string; is_member?: boolean | undefined }) =>
  ["member", "administrator", "creator"].includes(m.status) || (m.status === "restricted" && m.is_member === true);
/** A chat_member update is a join or a leave only when membership really flips. */
export function memberTransition(
  before: { status: string; is_member?: boolean | undefined },
  after: { status: string; is_member?: boolean | undefined },
): "join" | "leave" | null {
  const was = inChannel(before), is = inChannel(after);
  return was === is ? null : is ? "join" : "leave";
}
export function tashkentDayStart(now: number) {
  const shift = 5 * 3600000;
  return Math.floor((now + shift) / 86400000) * 86400000 - shift;
}
/** Live subscribers joined and have not left since; whoever joined and left again counts only as a leave. */
export function trafficStats(events: AdEvent[], since: number, now: number) {
  const current = new Map<number, number>();
  const day = tashkentDayStart(now), hourAgo = now - 3600000;
  let lastJoin: number | null = null, hourLeft = 0, todayLeft = 0;
  for (const e of [...events].sort((a, b) => a.at - b.at)) {
    if (e.kind === "ad_join") {
      current.set(e.user, e.at);
      lastJoin = e.at;
    } else {
      current.delete(e.user);
      if (e.at >= day) todayLeft++;
      if (e.at > hourAgo) hourLeft++;
    }
  }
  let live = 0, today = 0, hour = 0;
  for (const at of current.values()) {
    if (at >= since) live++;
    if (at >= day) today++;
    if (at > hourAgo) hour++;
  }
  const hours = Math.max(1, (now - Math.max(day, since)) / 3600000);
  return { live, today, hour, hourLeft, todayLeft, lastJoin, perHour: today / hours };
}
/** Net price of one live subscriber: TON spent / live subscribers of the counting period. */
export function tonPerSubscriber(spentTon: number, live: number) {
  return live > 0 && spentTon > 0 ? spentTon / live : null;
}
/** Traffic stopped: no new subscriber for two hours in a row (counted from the period start at first). */
export function stalled(lastJoinAt: number | null, since: number, now: number) {
  return now - Math.max(lastJoinAt ?? 0, since) >= STALL_MS;
}
export const CPM_ALERT_TEXT = "⚠️ CPM stavkani +0.05 TON ga oshiring!";
/** Read from the official Telegram Ads cabinet: balance now, views of active ads, TON spent and joins of the counting period. */
export type Cabinet = { budget: number; views: number; spent: number; joins: number; activeAds: number };
/** One active ad over the last two hours. */
export type AdWindow = { id: string; title: string; views: number; joins: number };
/** An ad is stuck when its views or its new subscribers stayed at zero for the whole two hours. */
export function adStuck(ad: AdWindow) {
  return ad.views <= 0 || ad.joins <= 0;
}
export function adStallText(ad: AdWindow) {
  const what = ad.views <= 0 ? "ko‘rishlar" : "yangi obunachilar kirishi";
  return `📣 «${ad.title}» e’loni: 2 soatdan beri ${what} to‘xtab qoldi.\n${CPM_ALERT_TEXT}`;
}
/** Real CPA: cabinet TON spent / new subscribers (the cabinet's own join count, else the live joins the bot counted). */
export function cabinetCpa(cabinet: Cabinet, live: number) {
  return tonPerSubscriber(cabinet.spent, cabinet.joins > 0 ? cabinet.joins : live);
}
const n = (v: number, d = 2) => v.toLocaleString("en-US", { maximumFractionDigits: d });

/** The single hourly message: exactly these three lines; the third comes from the cabinet when it answers, else from the typed-in spend. */
export function adsReport(config: AdsConfig, stats: ReturnType<typeof trafficStats>, members: number | null, cabinet: Cabinet | null = null) {
  const cost = cabinet ? cabinetCpa(cabinet, stats.live) : tonPerSubscriber(config.spentTon, stats.live);
  const price = cost === null ? "—" : `${n(cost, 3)} TON`;
  return [
    `• 📣 Kanal: @${AD_CHANNEL} (Jami a'zolar: ${members === null ? "o‘lchanmadi" : n(members, 0)})`,
    `• 📈 Telegram Ads Trafik: So‘nggi 1 soatda (+${stats.hour}) | Bugun jami (+${stats.today}) | Soatlik o‘rtacha tezlik: ${n(stats.perHour, 1)}/soat | Chiqib ketganlar: soatda −${stats.hourLeft}, bugun −${stats.todayLeft}`,
    cabinet
      ? `• 💰 Kabinet: Balans ${n(cabinet.budget)} TON | Ko‘rishlar ${n(cabinet.views, 0)} | Sarflangan ${n(cabinet.spent)} TON | CPA: 1 ta obunachi (${price})`
      : `• 💰 Xarajat va CPA: Kiritilgan ${n(config.spentTon)} TON | 1 ta obunachi narxi (${price})`,
  ].join("\n");
}
