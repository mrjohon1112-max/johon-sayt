import { describe, expect, it } from "vitest";
import { competitorRows, globalRotation, monopolyFactor, LEADER, COMPETITORS } from "@/lib/competitors";
const now = 100 * 86400000;
describe("competitors", () => {
  it("leader daily growth above +4000 triggers rotation", () => {
    const rows = competitorRows([{ channel: LEADER, count: 2_084_001 }], [{ channel: LEADER, count: 2_080_000, at: now - 86400000 }], now);
    expect(rows[0]?.delta24h).toBe(4001);
    expect(globalRotation(rows).rotating).toBe(true);
  });
  it("+4000 exactly does not trigger", () => {
    const rows = competitorRows([{ channel: LEADER, count: 2_084_000 }], [{ channel: LEADER, count: 2_080_000, at: now - 86400000 }], now);
    expect(globalRotation(rows).rotating).toBe(false);
  });
  it("both public competitors moving sharply in one hour triggers rotation", () => {
    const cur = COMPETITORS.map((channel) => ({ channel, count: 980 }));
    const hist = COMPETITORS.map((channel) => ({ channel, count: 1000, at: now - 3600000 }));
    expect(globalRotation(competitorRows(cur, hist, now)).allSharp).toBe(true);
  });
  it("missing competitors do not count as a simultaneous global rotation", () => {
    const cur = COMPETITORS.slice(1).map((channel) => ({ channel, count: 980 }));
    const hist = cur.map((r) => ({ channel: r.channel, count: 1000, at: now - 3600000 }));
    expect(globalRotation(competitorRows(cur, hist, now)).allSharp).toBe(false);
  });
  it("rank-1 speed: 1.15x minimum, leader +20%, capped at 2x", () => {
    expect(monopolyFactor(null, 1000)).toBe(1.15);
    expect(monopolyFactor(1000, 1000)).toBeCloseTo(1.2);
    expect(monopolyFactor(10000, 1000)).toBe(2);
  });
});
