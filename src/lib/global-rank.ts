// Global search rank controller (ported from global_rank_reporter.py). Pure, tested.
export type RankState = {
  currentRank: number;
  rank1Reached: boolean;
  boostUntil: number; // ms epoch
  lastMembers: number;
};
export type RankInfo = {
  currentRank: number;
  rank1Reached: boolean;
  rotating: boolean;
  stateText: string;
  modeLabel: string;
  multiplier: number;
  boostActive: boolean;
  boostRemainingHours: number;
  memberDelta: number;
  badOrders: number;
};
export const initialRankState: RankState = { currentRank: 0, rank1Reached: false, boostUntil: 0, lastMembers: 0 };
const BAD = ["cancel", "partial", "fail", "error", "refund"];

export function evaluateRank(
  st: RankState,
  input: { members: number; statuses: string[]; detectedRank?: number },
  now: number,
): { state: RankState; info: RankInfo } {
  const badOrders = input.statuses.filter((s) => BAD.some((k) => s.toLowerCase().includes(k))).length;
  const rank = input.detectedRank && input.detectedRank > 0 ? input.detectedRank : st.currentRank;
  const memberDelta = st.lastMembers > 0 ? input.members - st.lastMembers : 0;
  const dropped = (st.currentRank === 1 && rank > 1) || (st.currentRank > 0 && rank > st.currentRank);
  const rotating = badOrders > 0 || dropped || (st.lastMembers > 0 && Math.abs(memberDelta) >= 5000);
  const boostUntil = rotating ? Math.max(st.boostUntil, now + 48 * 3600000) : st.boostUntil;
  const boostActive = boostUntil > now;
  const rank1Reached = rank === 1 || (st.rank1Reached && !dropped);
  const [multiplier, modeLabel] = boostActive
    ? [1.35, "48 SOATLIK HIMOYA (1.35x)"]
    : rank1Reached
      ? [1.15, "1-O'RINNI USHLAB TURISH (1.15x)"]
      : [1, "1-O'RINGA TEZROQ CHIQISH (1.0x)"];
  const stateText = rotating
    ? "AYLANMOQDA / YANGILANMOQDA"
    : boostActive
      ? "YANGILANISH KESHIDA FAOL (1.35x)"
      : "BARQAROR AYLANMADA";
  return {
    state: { currentRank: rank, rank1Reached, boostUntil, lastMembers: input.members },
    info: {
      currentRank: rank, rank1Reached, rotating, stateText, modeLabel, multiplier, boostActive,
      boostRemainingHours: Math.round(Math.max(0, (boostUntil - now) / 3600000) * 10) / 10,
      memberDelta, badOrders,
    },
  };
}
export function scaleQuantity(base: number, info: Pick<RankInfo, "multiplier">, minQty = 10) {
  if (base <= 0) return 0;
  return Math.max(minQty, Math.round(base * info.multiplier));
}
export function rankReportLines(info: RankInfo, members: number) {
  const d = info.memberDelta > 0 ? `+${info.memberDelta}` : String(info.memberDelta);
  const lines = [
    `🏆 Global o'rin: ${info.currentRank > 0 ? `#${info.currentRank}` : "Noma'lum"} · A'zolar: ${members} (${d})`,
    `🔄 Global holat: ${info.stateText}`,
    `⚡ Rejim: ${info.modeLabel} -> ${info.multiplier}x`,
  ];
  if (info.boostActive) lines.push(`🛡️ 1.35x himoya qolgan vaqti: ${info.boostRemainingHours} soat`);
  return lines;
}
