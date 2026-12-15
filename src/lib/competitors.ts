// Competitor tracker rules (pure, tested).
export const COMPETITORS = [
  "xbet_melbet_1khbets",
  "melbet_winwin_1xbet_xbets",
] as const;
export const LEADER = COMPETITORS[0];
export const LEADER_DAILY_LIMIT = 4000;
export const SHARP_HOURLY_SHARE = 0.01; // 1% in an hour counts as a sharp move
export const MAX_SPEED_FACTOR = 2;

export type Sample = { channel: string; count: number; at: number };
export type CompetitorRow = { channel: string; count: number; delta1h: number | null; delta24h: number | null };

function deltaSince(history: Sample[], channel: string, count: number, since: number) {
  const old = history.filter((h) => h.channel === channel && h.at <= since).sort((a, b) => b.at - a.at)[0]
    ?? history.filter((h) => h.channel === channel).sort((a, b) => a.at - b.at)[0];
  return old ? count - old.count : null;
}
export function competitorRows(current: { channel: string; count: number }[], history: Sample[], now: number): CompetitorRow[] {
  return current.map(({ channel, count }) => ({
    channel,
    count,
    delta1h: deltaSince(history, channel, count, now - 3600000),
    delta24h: deltaSince(history, channel, count, now - 86400000),
  }));
}
export function globalRotation(rows: CompetitorRow[]) {
  const leader = rows.find((r) => r.channel === LEADER);
  const leaderFast = (leader?.delta24h ?? 0) > LEADER_DAILY_LIMIT;
  const measured = rows.filter((r) => r.delta1h !== null && r.count > 0);
  const allSharp = measured.length === COMPETITORS.length && measured.length === rows.length &&
    measured.every((r) => r.delta1h !== null && Math.abs(r.delta1h) >= r.count * SHARP_HOURLY_SHARE);
  return { rotating: leaderFast || allSharp, leaderFast, allSharp };
}
/** Rank-1 monopoly: at least 1.15x, or 20% faster than the leader's daily growth (capped). */
export function monopolyFactor(leaderDaily: number | null, ourDaily: number) {
  if (!leaderDaily || leaderDaily <= 0 || ourDaily <= 0) return 1.15;
  return Math.min(MAX_SPEED_FACTOR, Math.max(1.15, (leaderDaily * 1.2) / ourDaily));
}
const sign = (v: number | null) => (v === null ? "—" : v > 0 ? `+${v}` : String(v));
export function competitorReport(rows: CompetitorRow[], rotating: boolean) {
  const l = rows.find((r) => r.channel === LEADER);
  return [
    "🕵️ Raqobatchi Monitoringi",
    ...rows.map((r) => `@${r.channel}: ${r.count} a’zo · 1s ${sign(r.delta1h)} · 24s ${sign(r.delta24h)}`),
    ...(!l ? [`@${LEADER}: ochiq sahifada a’zolar soni ko‘rinmadi`] : []),
    `Global aylanma holati: ${rotating ? "AYLANMOQDA — 1.35x 48 soat" : "BARQAROR"}`,
  ];
}
