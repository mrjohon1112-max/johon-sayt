// Active 45-day premium pool + global rotation summary (pure, tested).
import { orderIdentity } from "./dashboard-providers";
export const PREMIUM_SERVICES = ["1451", "798"];
export const PREMIUM_TARGET = 80000;
export const PREMIUM_WINDOW_MS = 45 * 86400000;
export type OrderEvent = { at: number; provider?: string; order_id?: string; service?: string; quantity?: number; status?: string };

export function activePremium(events: OrderEvent[], now: number) {
  const latest = new Map<string, string>();
  for (const e of [...events].sort((a, b) => a.at - b.at))
    if (e.order_id && e.status) latest.set(orderIdentity(e), e.status.toLowerCase());
  let total = 0;
  const seen = new Set<string>();
  for (const e of events) {
    if (!e.service || !PREMIUM_SERVICES.includes(e.service) || !e.quantity) continue;
    if (now - e.at > PREMIUM_WINDOW_MS) continue;
    if (latest.get(orderIdentity(e))?.includes("cancel")) continue;
    if (e.order_id && seen.has(orderIdentity(e))) continue;
    if (e.order_id) seen.add(orderIdentity(e));
    total += e.quantity;
  }
  return total;
}
export function premiumPercent(count: number) {
  return Math.round((count / PREMIUM_TARGET) * 1000) / 10;
}
export type RotationLabel = "Kutilmoqda" | "Aylanmoqda" | "Yangilandi";
export function rotationLabel(rotatingNow: boolean, lastRotationAt: number, now: number): RotationLabel {
  if (rotatingNow) return "Aylanmoqda";
  if (lastRotationAt && now - lastRotationAt < 48 * 3600000) return "Yangilandi";
  return "Kutilmoqda";
}
/** Urgent alert only on the transition into a rotation. */
export function shouldSendRotationAlert(rotatingNow: boolean, wasRotating: boolean) {
  return rotatingNow && !wasRotating;
}
export function hoursSinceStart(startAt: string, now: number) {
  const t = Date.parse(startAt);
  return Number.isFinite(t) && now > t ? Math.floor((now - t) / 3600000) : 0;
}
export function summaryLines(label: RotationLabel, premium: number, hours: number) {
  return [
    `🌐 Global aylanma holati: ${label}`,
    `⭐️ Kanalda faol Premium: ${premium.toLocaleString("en-US")} / 80,000 ta (${premiumPercent(premium)}%)`,
    `📅 Startdan o‘tgan vaqt: ${hours} soat (1-indeks oynasi: 7–12 kun)`,
  ];
}
export function rotationAlertText(premium: number, change: string) {
  return `🔄 GLOBAL AYLANMA SODIR BO‘LDI! Telegram qidiruv indeksi yangilandi. Faol Premium hisobga olindi: ${premium} ta. Joriy holat: ${change}.`;
}
export const MATURE_MS = 48 * 3600000;
/** Age-based estimate from recorded orders, not Telegram's private ranking metrics. */
export function premiumSplit(events: OrderEvent[], now: number) {
  const total = activePremium(events, now);
  const maturing = activePremium(events.map((e) => (now - e.at < MATURE_MS ? e : { ...e, quantity: 0 })), now);
  return { mature: total - maturing, maturing };
}
export function premiumSplitLine(s: { mature: number; maturing: number }) {
  return `✅ 48s+ Premium (buyurtma hisobi): ${s.mature} ta | ⏳ Pishmoqda (<48s): ${s.maturing} ta`;
}
export const FREEZE_MS = 3 * 3600000;
export const FROZEN_SERVICES = ["201", "295", "798", "1451", "540", "1023", "5433", "17997", "78", "1053", "598"];
export function isFrozen(serviceId: string, freezeUntil: number, now: number) {
  return freezeUntil > now && FROZEN_SERVICES.includes(serviceId);
}
const PREMIUM_DAYS: Record<string, number> = { "1451": 45, "798": 45, "540": 365, "1023": 30, "1053": 30, "5433": 30, "17997": 30 };
export function farmPremiumTotals(events: OrderEvent[], now: number) {
  const statuses = new Map<string, string>();
  for (const e of [...events].sort((a, b) => a.at - b.at))
    if (e.order_id && e.status) statuses.set(orderIdentity(e), e.status.toLowerCase());
  const seen = new Set<string>();
  let sent = 0, mature = 0, maturing = 0;
  for (const e of events) {
    const days = PREMIUM_DAYS[e.service ?? ""];
    const key = orderIdentity(e);
    if (!days || !e.order_id || !e.quantity || seen.has(key) || statuses.get(key)?.includes("cancel")) continue;
    seen.add(key);
    sent += e.quantity;
    const age = now - e.at;
    if (age < 0 || age > days * 86400000) continue;
    if (age >= MATURE_MS) mature += e.quantity;
    else maturing += e.quantity;
  }
  return { sent, mature, maturing };
}
