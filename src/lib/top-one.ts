import type { RampService } from "./dashboard-ramp";

export const SEARCH_WORDS = ["xbet", "melbet", "mostbet"] as const;
export const SEARCH_INTERVAL_MS = 30 * 60 * 1000;
export const SEARCH_STALE_MS = 45 * 60 * 1000;
export const PREMIUM_PACKAGE_MIN = 250;
export const PREMIUM_PACKAGE_MAX = 500;
export const TOP_ONE_EDGE = 1.25;
export const TOP_ONE_PREMIUM = ["540", "5433", "1451"];
export const TOP_ONE_VIEWS = ["751", "752", "8312"];
export type SearchRow = { username: string; title: string };
export type SearchList = { keyword: string; rows: SearchRow[] };
export type SearchSnapshot = { observedAt: string; lists: SearchList[] };

export function observedRank(snapshot: SearchSnapshot | null, channel: string, now: number): number | null {
  if (!snapshot || !Number.isFinite(Date.parse(snapshot.observedAt)) || now - Date.parse(snapshot.observedAt) > SEARCH_STALE_MS || Date.parse(snapshot.observedAt) > now + 60000) return null;
  const normalized = channel.replace(/^@/, "").toLowerCase();
  const ranks = snapshot.lists.map((list) => list.rows.findIndex((r) => r.username.toLowerCase() === normalized) + 1).filter((r) => r > 0);
  return ranks.length ? Math.min(...ranks) : null;
}
export function searchChanged(previous: SearchSnapshot | null, next: SearchSnapshot): boolean {
  if (!previous) return false;
  return next.lists.some((list) => {
    const old = previous.lists.find((p) => p.keyword === list.keyword);
    return !!old && old.rows.map((r) => r.username.toLowerCase()).join("|") !== list.rows.map((r) => r.username.toLowerCase()).join("|");
  });
}

/** Split only Premium: every provider request stays within its actual minimum and 500. */
export function premiumPackages(service: RampService, quantity: number) {
  const whole = Math.max(0, Math.floor(quantity));
  if (!service.premiumDays) return { packages: whole > 0 ? [whole] : [], remainder: 0 };
  const minimum = Math.max(PREMIUM_PACKAGE_MIN, service.min);
  if (minimum > PREMIUM_PACKAGE_MAX) return { packages: [], remainder: whole };
  const packages: number[] = [];
  let remainder = whole;
  // One packet per service/hour: backlogs must not become a burst of many packets.
  if (remainder >= minimum) {
    const size = Math.min(PREMIUM_PACKAGE_MAX, remainder);
    packages.push(size);
    remainder -= size;
  }
  return { packages, remainder };
}

/** Allocate the aggregate Premium/Search advantage, not a full rival target to each farm. */
export function topOneDailyTargets(plans: Record<string, number>, leaderDaily: number | null) {
  const result = { ...plans };
  if (leaderDaily === null || leaderDaily <= 0) return result;
  for (const group of [TOP_ONE_PREMIUM, TOP_ONE_VIEWS]) {
    const eligible = group.filter((id) => (plans[id] ?? 0) > 0);
    const total = eligible.reduce((sum, id) => sum + (plans[id] ?? 0), 0);
    if (!total) continue;
    const target = Math.max(total, Math.ceil(leaderDaily * TOP_ONE_EDGE));
    let allocated = 0;
    for (const [i, id] of eligible.entries()) {
      const daily = i === eligible.length - 1 ? target - allocated : Math.floor(target * (plans[id] ?? 0) / total);
      result[id] = daily;
      allocated += daily;
    }
  }
  return result;
}