// Monopoly Engine rules (pure, tested).
export const PACE_EDGE = 1.2; // stay 20% ahead of the leader
export const PACE_MAX_DAILY = 20000; // safety ceiling per paced service per day
export const VIEW_FLOOR_SHARE = 0.15; // daily views >= 15% of subscribers
export const LOCK_MULTIPLIER = 1.15;
export const LOCK_BOOST = 1.35;

/** Service 201 (base) and 751 (UZ Search views) chase the leader's daily growth +20%. */
export function pacedDaily(planDaily: number, leaderDaily: number | null) {
  if (!leaderDaily || leaderDaily <= planDaily) return { daily: planDaily, paced: false };
  return { daily: Math.min(PACE_MAX_DAILY, Math.ceil(leaderDaily * PACE_EDGE)), paced: true };
}
/** 751 + 752 together keep at least 15% of subscribers per day; the gap goes to 751. */
export function viewFloorDaily(daily751: number, daily752: number, subscribers: number) {
  const floor = Math.ceil(subscribers * VIEW_FLOOR_SHARE);
  return Math.max(daily751, floor - daily752);
}
export function lockMultiplier(lock: boolean, current: number, rotating: boolean) {
  if (!lock) return current;
  return Math.max(current, rotating ? LOCK_BOOST : LOCK_MULTIPLIER);
}
export function monopolyStatusLine(ourDaily: number, leaderDaily: number | null) {
  const lead = leaderDaily && leaderDaily > 0 ? Math.round((ourDaily / leaderDaily - 1) * 100) : null;
  return `Monopoliya Holati | Bizning kunlik tezlik ${ourDaily} vs Raqobatchi tezligi ${leaderDaily ?? "—"}${lead === null ? "" : ` (${lead >= 0 ? "+" : ""}${lead}% ustunlik)`}`;
}
