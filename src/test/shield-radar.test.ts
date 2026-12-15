import { describe, expect, it } from "vitest";
import { calmShield, corridorFactor, detectAttack, shieldStep, SHIELD_HOLD_MS } from "@/lib/shield-radar";
import { buildGlobalBotReport } from "@/lib/global-bot-report";

const base = { members: 1000, prevMembers: 1000, expectedGain: 0, rank: null, prevRank: 0 };
describe("shield radar", () => {
  it("200K corridor slows only between 180K and 235K", () => {
    expect(corridorFactor(179999)).toEqual({ factor: 1, inZone: false });
    expect(corridorFactor(207500)).toEqual({ factor: 0.78, inZone: true });
    expect(corridorFactor(180000).factor).toBe(1);
    expect(corridorFactor(235001).inZone).toBe(false);
  });
  it("more than 800 unexpected joins is a foreign bot wave (1.25x)", () => {
    expect(detectAttack({ ...base, members: 1800 }).attack).toBe(false);
    expect(detectAttack({ ...base, members: 1801 })).toMatchObject({ attack: true, mult: 1.25 });
  });
  it("a drop of more than 250 members is a drop strike (1.30x)", () => {
    expect(detectAttack({ ...base, members: 750 }).attack).toBe(false);
    expect(detectAttack({ ...base, members: 749 })).toMatchObject({ attack: true, mult: 1.3 });
  });
  it("a worse search position is 1.35x; unknown values never attack", () => {
    expect(detectAttack({ ...base, rank: 3, prevRank: 1 })).toMatchObject({ attack: true, mult: 1.35 });
    expect(detectAttack({ ...base, members: null }).attack).toBe(false);
    expect(detectAttack({ ...base, prevMembers: 0, members: 50000 }).attack).toBe(false);
  });
  it("shield holds 12 hours, then calms", () => {
    const up = shieldStep(calmShield, detectAttack({ ...base, members: 700 }), 1000);
    expect(up.until).toBe(1000 + SHIELD_HOLD_MS);
    const quiet = detectAttack(base);
    expect(shieldStep(up, quiet, 2000)).toEqual(up);
    expect(shieldStep(up, quiet, up.until + 1)).toEqual(calmShield);
  });
  it("hourly report shows the shield and keeps it in the saved state", () => {
    const now = Date.UTC(2026, 11, 15, 6, 0);
    const saved = { channel: "Kunlik_Analizlar", currentRank: 0, rank1Reached: false, lastMembers: 1000, boostUntil: 0 };
    const hit = buildGlobalBotReport({ channel: "Kunlik_Analizlar", now, members: 600, saved, snapshot: null });
    expect(hit.text).toContain("QALQON RADARI FAOL (1.30x)");
    expect(hit.state.shield?.until).toBe(now + SHIELD_HOLD_MS);
    const calm = buildGlobalBotReport({ channel: "Kunlik_Analizlar", now, members: 1000, saved, snapshot: null });
    expect(calm.text).toContain("QALQON RADARI: Tinch");
    expect(calm.text).toContain("Standart O‘sish Koridori");
    expect(calm.text).toContain("SMM o‘chiq");
  });
});
