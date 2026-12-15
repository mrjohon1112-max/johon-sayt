// Conveyor plan modes (pure, tested). A mode replaces the whole daily plan:
// listed services get an exact daily amount spread over 24 hours, every other service stops.
import { topOneDailyTargets } from "./top-one";
export const ECONOMY_MODES = ["off", "minimal", "sniper", "giant"] as const;
export type EconomyMode = (typeof ECONOMY_MODES)[number];
export type PlanMode = Exclude<EconomyMode, "off">;
export const economyLabels: Record<EconomyMode, string> = {
  off: "O‘chiq · 1–5 kunlik to‘liq jadval",
  minimal: "Minimal Uyg‘otish",
  sniper: "Tejamkor Snayper",
  giant: "Gigantlarni Yengish · #1 gacha to‘liq tezlik",
};
export const ECONOMY_PLANS: Record<PlanMode, Record<string, number>> = {
  minimal: { "1451": 1500, "5433": 1000, "751": 3000, "8312": 2000 },
  sniper: { "540": 1500, "1451": 2500, "5433": 1000, "751": 4000, "752": 1500, "8312": 2500 },
  giant: { "1451": 3500, "5433": 3500, "540": 2500, "17997": 2500, "78": 5000, "751": 6000, "752": 3000, "8312": 6000 },
};
export type ModeContext = { rankOne: boolean; rivalDaily: number | null };
export function economyMode(value: unknown): EconomyMode {
  return ECONOMY_MODES.includes(value as EconomyMode) ? (value as EconomyMode) : "off";
}
/** null = no mode (normal plan applies); 0 = service is stopped by the mode. */
export function economyDaily(mode: EconomyMode, serviceId: string): number | null {
  if (mode === "off") return null;
  return ECONOMY_PLANS[mode][serviceId] ?? 0;
}
/**
 * Daily amount under a mode. Only "giant" reacts to rank: at #1 its UZ Premium and Search groups
 * rise to at least 1.25x of the rival's daily growth; the plan itself is never lowered.
 */
export function modeDaily(mode: EconomyMode, serviceId: string, ctx: ModeContext): number | null {
  if (mode !== "giant" || !ctx.rankOne) return economyDaily(mode, serviceId);
  return topOneDailyTargets(ECONOMY_PLANS.giant, ctx.rivalDaily)[serviceId] ?? 0;
}
/** In a plan mode an unsent backlog is kept for about three hours only, so a refusal streak never becomes one spike. */
export function carryCap(daily: number, threshold: number) {
  return Math.max(threshold, daily / 8);
}
export function economyLine(mode: PlanMode) {
  const plan = Object.entries(ECONOMY_PLANS[mode]).map(([id, daily]) => `${id}: ${daily}`).join(" · ");
  const tail = mode === "giant" ? "Qolgan oqimlar to‘xtatilgan." : "Qolgan oqimlar va kuchaytirishlar to‘xtatilgan.";
  return `${mode === "giant" ? "⚔️" : "💡"} ${economyLabels[mode]}: ${plan} (kuniga, 24 soatga teng). ${tail}`;
}
export function modeLines(mode: PlanMode, ctx: ModeContext & { rank: number }) {
  if (mode !== "giant") return [economyLine(mode)];
  return [
    economyLine(mode),
    ctx.rankOne
      ? `🏆 YIRIK MONOPOLIYA: #1 o‘rin · raqib kunlik o‘sishi ${ctx.rivalDaily ?? "—"} → UZ Premium va UZ Search kamida 1.25x.`
      : `🎯 Global o‘rin: ${ctx.rank > 0 ? `#${ctx.rank}` : "Top-10 da ko‘rinmadi"} — #1 ga chiqmaguncha to‘liq tezlik saqlanadi.`,
  ];
}
