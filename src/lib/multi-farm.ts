import { orderIdentity } from "./dashboard-providers";
import type { RampService } from "./dashboard-ramp";

export type SentEvent = { provider?: string; order_id?: string; quantity?: number; link?: string; service?: string; status?: string; at: number };
export function sentViewsByPost(events: SentEvent[]) {
  const totals: Record<string, number> = {};
  const seen = new Set<string>();
  for (const e of events) {
    const key = orderIdentity(e);
    if (!e.order_id || !e.link || !e.quantity || !["751", "752", "8312"].includes(e.service ?? "") || seen.has(key)) continue;
    seen.add(key);
    totals[e.link] = (totals[e.link] ?? 0) + e.quantity;
  }
  return totals;
}
/** Equalize delivered order quantities, with at most one unit rounding difference. */
export function allocateViews(quantity: number, post1: string, post2: string, sent: Record<string, number>, min: number) {
  if (post1 === post2) return [{ link: post1, quantity }];
  const first = Math.max(0, Math.min(quantity, Math.round((quantity + (sent[post2] ?? 0) - (sent[post1] ?? 0)) / 2)));
  const second = quantity - first;
  if (first > 0 && first < min || second > 0 && second < min) {
    return [{ link: (sent[post1] ?? 0) < (sent[post2] ?? 0) ? post1 : post2, quantity }];
  }
  return [{ link: post1, quantity: first }, { link: post2, quantity: second }].filter((r) => r.quantity > 0);
}
export function elapsedScheduledHours(service: RampService, lastHour: number, nowHour: number) {
  const startHour = service.startsAt ? Math.ceil(Date.parse(service.startsAt) / 3600000) : 0;
  if (startHour > nowHour) return 0;
  const previous = lastHour > 0 ? lastHour : nowHour - 1;
  return Math.min(24, Math.max(0, nowHour - Math.max(previous, startHour - 1)));
}
export const COUNTER_QUANTITY = 2000;
export function counterShieldNeeded(foreign1h: number) { return foreign1h > 300; }
export function compactReport(lines: string[], max = 4000) {
  const clean = lines.filter(Boolean).map((s) => s.trim());
  if (clean.join("\n").length <= max) return clean.join("\n");
  // Keep mandatory header and footer whole. Drop optional diagnostic details, never slice text.
  const essential = clean.filter((s) => /^(Johon|⭐|✅|💰|🌐|📅|🚚|Soatlik|.*ID .*:|.*yuboril|.*rad etdi)/u.test(s));
  const omitted = clean.length - essential.length;
  const footer = `Batafsil: panel jurnali (${omitted} qo‘shimcha qator).`;
  const output = [...essential, footer];
  if (output.join("\n").length <= max) return output.join("\n");
  const header = clean.slice(0, 8);
  const rest = clean.slice(8).filter((s) => /yuboril|rad etdi|ID /u.test(s));
  return [...header, `🚚 Konveyer: ${rest.length} ta xizmat holati panel jurnalida.`, clean.at(-1) ?? ""].join("\n");
}