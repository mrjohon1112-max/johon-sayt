import type { DashboardProvider } from "./dashboard-providers";
export type RampProvider = DashboardProvider;
export type RampService = {
  id: string;
  name: string;
  provider: RampProvider;
  min: number;
  batch?: number;
  startsAt?: string;
  premiumDays?: number;
  cap?: number;
  views?: boolean;
  plan: [number, number, number, number, number];
};
export const rampServices: RampService[] = [
  { id: "201", name: "UZ Baza", provider: "soc-proof", min: 500, cap: 45000, plan: [500, 1000, 2000, 3000, 3000] },
  { id: "295", name: "TK 365d", provider: "telekart", min: 100, cap: 120000, plan: [2400, 4800, 7200, 12000, 15000] },
  { id: "798", name: "UZ Prem", provider: "soc-proof", min: 500, premiumDays: 45, plan: [0, 0, 0, 0, 0] }, // fallback only when 1451 fails
  { id: "1451", name: "Qidiruv Prem", provider: "soc-proof", min: 500, premiumDays: 45, plan: [500, 1500, 2000, 3500, 3500] },
  { id: "751", name: "UZ Search", provider: "soc-proof", min: 10, views: true, plan: [1000, 2000, 3500, 4500, 6000] },
  { id: "752", name: "UZ Prem Search", provider: "soc-proof", min: 10, views: true, plan: [600, 1000, 1500, 2000, 2000] },
  { id: "540", name: "UZ Yillik Premium", provider: "smmmain", min: 500, batch: 500, premiumDays: 365, startsAt: "2026-11-23T00:00:00+05:00", plan: [0, 0, 0, 0, 2000] },
  { id: "1023", name: "UZ 30d Premium", provider: "smmmain", min: 500, batch: 500, premiumDays: 30, startsAt: "2026-11-23T00:00:00+05:00", plan: [0, 0, 0, 0, 2000] },
  { id: "5433", name: "UZ Search 30d Premium", provider: "1xpanel", min: 100, batch: 250, premiumDays: 30, startsAt: "2026-11-23T00:00:00+05:00", plan: [0, 0, 0, 0, 2000] },
  { id: "17997", name: "Global 30d Premium", provider: "smmfollows", min: 250, batch: 250, premiumDays: 30, startsAt: "2026-11-23T00:00:00+05:00", plan: [0, 0, 0, 0, 2000] },
  { id: "78", name: "UZ +998 Baza", provider: "smmmain", min: 500, batch: 500, startsAt: "2026-11-23T00:00:00+05:00", plan: [0, 0, 0, 0, 2000] },
  { id: "8312", name: "UZ Premium Post Views", provider: "1xpanel", min: 10, views: true, startsAt: "2026-11-23T00:00:00+05:00", plan: [0, 0, 0, 0, 4000] },
];
export const BOOST = 1.35;
export const SHIELD = 3;

/** A future start date keeps the live conveyor closed until that exact instant. */
export function conveyorGateOpen(startAt: string, now: Date) {
  if (!startAt) return true;
  const timestamp = Date.parse(startAt);
  return Number.isFinite(timestamp) && now.getTime() >= timestamp;
}

/** Subscriber services use the channel; each view service has its own post. */
export function conveyorOrderLink(
  service: RampService,
  links: { channel: string; post1: string; post2: string },
) {
  if (!service.views) return links.channel;
  return service.id === "751" ? links.post1 : links.post2;
}

export const DEFAULT_POST_1 = "https://t.me/Xbet_spinbetter_melbet_mostbet/3";
export const DEFAULT_POST_2 = "https://t.me/Xbet_spinbetter_melbet_mostbet/4";
/** 50/50 balance: send to the post that has received fewer views; ties favour post 2. */
export function pickViewPost(post1: string, post2: string, sent: Record<string, number>) {
  return (sent[post1] ?? 0) < (sent[post2] ?? 0) ? post1 : post2;
}

export function selectPostLinks(
  current: { post1: string; post2: string },
  detected: string[],
) {
  const [post1, post2] = detected;
  return post1 && post2 ? { post1, post2 } : current;
}

export function rampDay(start: string, today: string) {
  const days = Math.floor((Date.parse(today) - Date.parse(start)) / 86400000);
  return Math.max(1, days + 1);
}
export function dailyTarget(service: RampService, day: number) {
  return service.plan[Math.min(5, Math.max(1, day)) - 1] ?? 0;
}
export function scheduledTarget(service: RampService, day: number, now: number) {
  if (service.startsAt && now < Date.parse(service.startsAt)) return 0;
  return dailyTarget(service, day);
}
/** One hour of the conveyor for one service: returns the order to send and the new counters. */
/** Whole hours since the last conveyor run (1 when unknown), capped at 24. */
export function missedHours(lastHour: number, nowHour: number) {
  return lastHour > 0 ? Math.min(24, Math.max(1, nowHour - lastHour)) : 1;
}
export function hourStep(
  service: RampService,
  day: number,
  state: { acc: number; total: number },
  opts: { boost?: boolean; shield?: boolean; daily?: number | undefined; hours?: number } = {},
) {
  // hours > 1 catches up hourly runs that never fired, so the 24h plan stays exact.
  let share = ((opts.daily ?? dailyTarget(service, day)) / 24) * Math.min(24, Math.max(1, opts.hours ?? 1));
  if (opts.boost && !service.views) share *= BOOST;
  if (opts.shield && service.views) share *= SHIELD;
  let acc = state.acc + share;
  let quantity = 0;
  if (acc + 1e-8 >= (service.batch ?? service.min)) {
    quantity = Math.floor(acc + 1e-8);
    acc -= quantity;
  }
  let total = state.total + quantity;
  let reset = false;
  if (service.cap && total >= service.cap) {
    total = 0;
    reset = true;
  }
  return { quantity, acc, total, reset };
}
/** Same-hour fallback: when the primary order is refused, send the amount to this backup service. */
export const FALLBACKS: Record<string, { provider: RampProvider; service: string; min: number; name: string }> = {
  "1451": { provider: "soc-proof", service: "798", min: 500, name: "Soc-proof UZ Prem (ID 798)" },
  "295": { provider: "soc-proof", service: "598", min: 100, name: "Soc-proof 360d (ID 598)" },
  "540": { provider: "smmmain", service: "1053", min: 500, name: "SMMMain 30d Premium (ID 1053)" },
  "1023": { provider: "smmmain", service: "1053", min: 500, name: "SMMMain 30d Premium (ID 1053)" },
  "201": { provider: "smmmain", service: "78", min: 500, name: "SMMMain UZ +998 (ID 78)" },
};
export function fallbackChain(service: RampService) {
  const specific = FALLBACKS[service.id];
  const chain = specific ? [specific] : [];
  // Global Premium is a compatible fallback only for Premium, never for views/base members.
  if (service.premiumDays && service.provider !== "smmfollows")
    chain.push({ provider: "smmfollows", service: "17997", min: 250, name: "SMMFollows 30d Premium (ID 17997)" });
  if (service.premiumDays && service.id !== "1053" && !chain.some((c) => c.service === "1053"))
    chain.push({ provider: "smmmain", service: "1053", min: 500, name: "SMMMain 30d Premium (ID 1053)" });
  return chain;
}
