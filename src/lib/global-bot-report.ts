import { z } from "zod";
import { evaluateRank, initialRankState } from "./global-rank";
import { calmShield, detectAttack, shieldLines, shieldStateSchema, shieldStep } from "./shield-radar";
import { observedRank, SEARCH_STALE_MS, type SearchSnapshot } from "./top-one";

export const botRankStateSchema = z.object({
  channel: z.string(),
  currentRank: z.number().int().nonnegative(),
  rank1Reached: z.boolean(),
  boostUntil: z.number().nonnegative(),
  lastMembers: z.number().int().nonnegative(),
  shield: shieldStateSchema.optional(),
});
export type BotRankState = z.infer<typeof botRankStateSchema>;

/** Only fresh, channel-scoped observations inform a signal; never place orders. */
export function buildGlobalBotReport(input: {
  channel: string;
  now: number;
  members: number | null;
  saved: BotRankState | null;
  snapshot: SearchSnapshot | null;
}) {
  const { channel, now, members, snapshot } = input;
  const previous = input.saved?.channel.toLowerCase() === channel.toLowerCase() ? input.saved : null;
  const fresh = !!snapshot && Date.parse(snapshot.observedAt) <= now + 60000 && now - Date.parse(snapshot.observedAt) <= SEARCH_STALE_MS;
  const rank = fresh ? observedRank(snapshot, channel, now) : null;
  const base = previous ?? initialRankState;
  const evaluated = evaluateRank(
    { ...base, currentRank: rank === null ? 0 : base.currentRank, rank1Reached: rank !== null && base.rank1Reached },
    { members: members ?? base.lastMembers, statuses: [], ...(rank === null ? {} : { detectedRank: rank }) },
    now,
  );
  const info = evaluated.info;
  // No paid orders run, so the expected gain is zero and every large jump is foreign.
  const shield = shieldStep(previous?.shield ?? calmShield,
    detectAttack({ members, prevMembers: previous?.lastMembers ?? 0, expectedGain: 0, rank, prevRank: previous?.currentRank ?? 0 }), now);
  const state: BotRankState = { ...evaluated.state, channel, shield };
  const stamp = (time: number) => new Date(time).toISOString().slice(0, 19).replace("T", " ");
  const rankText = rank !== null ? `#${rank} (akkaunt kuzatuvi; umumiy Telegram o‘rni emas)`
    : fresh ? "Kuzatilgan Top-10 da topilmadi" : "Noma’lum — yangi qidiruv o‘lchovi yo‘q";
  const delta = members === null || !previous || previous.lastMembers === 0 ? "o‘lchanmadi" : `${info.memberDelta > 0 ? "+" : ""}${info.memberDelta}`;
  const signal = info.boostActive ? info.modeLabel : rank === null ? "O‘rin o‘lchanmagani uchun aniqlanmadi" : info.modeLabel;
  const lines = [
    "📡 TELEGRAM GLOBAL QIDIRUV VA AVTOPILOT HISOBOTI",
    `🕒 Vaqt: ${stamp(now + 5 * 3600000)} (Toshkent)`,
    `🌐 UTC: ${stamp(now)} UTC`,
    `📢 Kanal / Guruh: @${channel}`,
    `👥 A’zolar: ${members ?? "o‘lchanmadi"} (${delta}) | Maqsad: 2M+ kanal/guruhdan o‘tish`,
    `🏆 Joriy global o‘rin: ${rankText}`,
    `🔄 Global aylanma holati: ${members === null && rank === null ? "O‘lchov yetarli emas" : info.rotating ? "AYLANMOQDA / YANGILANMOQDA (a’zolar/o‘rin tebranishi signali; indeks tasdiqlanmagan)" : info.boostActive ? info.stateText : rank === null ? "Global indeks holati tasdiqlanmagan" : info.stateText}`,
    `⚡ Rejim va koeffitsiyent: ${signal} — faqat axborot signali`,
    ...(info.boostActive ? [`🛡️ 1.35x Himoya qolgan vaqti: ${info.boostRemainingHours} soat`] : []),
    ...shieldLines(shield, members, now),
    "📦 Shu siklda yuborilgan / hisoblangan buyurtmalar:",
    "• Yangi SMM buyurtma yuborilmadi — SMM o‘chiq",
  ];
  return { state, text: lines.join("\n") };
}