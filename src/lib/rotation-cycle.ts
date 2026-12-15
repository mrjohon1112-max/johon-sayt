// Major 35–40 day rotation cycle, paired second wave, and premium floor (pure, tested).
const H = 3600000, D = 24 * H;
/** Last confirmed global rotation: 2026-11-28 22:05 Tashkent (UTC+5). */
export const MAJOR_ANCHOR = Date.UTC(2026, 10, 28, 17, 5);
export const MAJOR_FROM_DAYS = 34;
export const MAJOR_TO_DAYS = 41; // exclusive: window covers day 34 through day 40
export const PREBAKE_MS = 72 * H;
export const PREMIUM_FLOOR = 60000;
export const PREMIUM_FLOOR_FACTOR = 1.25;
export const CYCLE_FACTOR = 1.35;
export function majorWindow(anchor: number) {
  return { start: anchor + MAJOR_FROM_DAYS * D, end: anchor + MAJOR_TO_DAYS * D };
}
/** 1.35x from 72h before the big window until it closes. */
export function majorPrebake(anchor: number, now: number) {
  const w = majorWindow(anchor);
  return now >= w.start - PREBAKE_MS && now < w.end;
}
/** After a first rotation: hold 1.35x readiness from the end of the 3h freeze to 57h (second wave at 50–57h). */
export function secondWaveReady(lastRotationAt: number, now: number) {
  if (!lastRotationAt) return false;
  const h = (now - lastRotationAt) / H;
  return h >= 3 && h < 57;
}
export function premiumFloorFactor(activePremium: number) {
  return activePremium < PREMIUM_FLOOR ? PREMIUM_FLOOR_FACTOR : 1;
}
const MONTHS = ["yanvar", "fevral", "mart", "aprel", "may", "iyun", "iyul", "avgust", "sentabr", "oktabr", "noyabr", "dekabr"];
const tk = (t: number) => new Date(t + 5 * H);
export function cycleLine(anchor: number, now: number) {
  const a = tk(anchor), w = majorWindow(anchor), s = tk(w.start), e = tk(w.end - D);
  const days = Math.max(0, Math.floor((now - anchor) / D));
  const win = s.getUTCMonth() === e.getUTCMonth()
    ? `${s.getUTCDate()}–${e.getUTCDate()} ${MONTHS[s.getUTCMonth()]}`
    : `${s.getUTCDate()} ${MONTHS[s.getUTCMonth()]} – ${e.getUTCDate()} ${MONTHS[e.getUTCMonth()]}`;
  return `📅 Oxirgi aylanma: ${a.getUTCDate()}-${MONTHS[a.getUTCMonth()]} (${days}+ kun o'tdi) | 🎯 Navbatdagi katta oyna: ${win}`;
}
