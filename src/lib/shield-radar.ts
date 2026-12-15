// Shield radar + 200K corridor (ported from ShieldRadar200kEngine). Pure, tested; informational only.
import { z } from "zod";

export const SHIELD_HOLD_MS = 12 * 3600000;
export const shieldStateSchema = z.object({ until: z.number().nonnegative(), mult: z.number().positive(), reason: z.string() });
export type ShieldState = z.infer<typeof shieldStateSchema>;
export const calmShield: ShieldState = { until: 0, mult: 1, reason: "NORMAL" };

/** 180K–235K: cosine-smoothed pace (softest 0.78x mid-corridor), 1.0x outside. */
export function corridorFactor(members: number) {
  if (members < 180000 || members > 235000) return { factor: 1, inZone: false };
  const progress = (members - 180000) / 55000;
  return { factor: Math.round((0.78 + 0.22 * Math.abs(Math.cos(progress * Math.PI))) * 1000) / 1000, inZone: true };
}

const n = (v: number) => v.toLocaleString("en-US");

/** Unknown measurements (0 / null) never count as an attack. */
export function detectAttack(input: { members: number | null; prevMembers: number; expectedGain: number; rank: number | null; prevRank: number }) {
  const reasons: string[] = [];
  let mult = 1;
  if (input.members !== null && input.prevMembers > 0) {
    const delta = input.members - input.prevMembers;
    if (delta > Math.max(800, input.expectedGain * 2.5)) {
      reasons.push(`Begona bot oqimi aniqlandi (+${n(delta)} vs kutilgan +${n(input.expectedGain)})`);
      mult = Math.max(mult, 1.25);
    }
    if (delta < -250) {
      reasons.push(`Tez chiqish/Drop zarbasi (-${n(-delta)} a’zo)`);
      mult = Math.max(mult, 1.3);
    }
  }
  if (input.rank !== null && input.prevRank > 0 && input.rank > input.prevRank) {
    reasons.push(`O‘rin siljishi (#${input.prevRank} -> #${input.rank})`);
    mult = Math.max(mult, 1.35);
  }
  return { attack: reasons.length > 0, mult, reason: reasons.length ? reasons.join(" | ") : "NORMAL" };
}

/** A detected attack keeps the shield up for at least 12 hours; it calms only after that. */
export function shieldStep(saved: ShieldState, hit: ReturnType<typeof detectAttack>, now: number): ShieldState {
  if (hit.attack) return { until: Math.max(saved.until, now + SHIELD_HOLD_MS), mult: Math.max(saved.until > now ? saved.mult : 1, hit.mult), reason: hit.reason };
  return saved.until > now ? saved : calmShield;
}

export function shieldLines(shield: ShieldState, members: number | null, now: number) {
  const active = shield.until > now;
  const zone = members === null ? null : corridorFactor(members);
  return [
    active
      ? `🚨 QALQON RADARI FAOL (${shield.mult.toFixed(2)}x) — ${shield.reason} · ${Math.round(((shield.until - now) / 3600000) * 10) / 10} soat qoldi`
      : "🛡️ QALQON RADARI: Tinch (Hujum yo‘q, 24/7 kuzatuvda)",
    zone === null ? "🌊 200K+ koridor: a’zolar o‘lchanmadi"
      : zone.inZone ? `🌊 200K+ SILLIQ KORIDOR FAOL (${zone.factor.toFixed(2)}x S-egri o‘tish)` : "⚡ Standart O‘sish Koridori (1.0x)",
  ];
}
