import { describe, expect, it } from "vitest";
import { buildGlobalBotReport } from "@/lib/global-bot-report";

const now = Date.UTC(2026, 11, 15, 5, 43);
const input = { channel: "Kunlik_Analizlar", now, members: 10, saved: null,
  snapshot: null };
const saved = { channel: "Kunlik_Analizlar", currentRank: 1, rank1Reached: true, lastMembers: 10, boostUntil: 0 };
const snapshot = { observedAt: new Date(now).toISOString(), lists: [{ keyword: "xbet", rows: [{ username: "Kunlik_Analizlar", title: "Kanal" }] }] };
describe("new global bot report", () => {
  it("keeps unknown rank unknown, even when a saved rank was first", () => {
    const r = buildGlobalBotReport({ ...input, saved });
    expect(r.state.currentRank).toBe(0);
    expect(r.state.rank1Reached).toBe(false);
    expect(r.text).toContain("Noma’lum — yangi qidiruv o‘lchovi yo‘q");
  });
  it("rejects stale observations", () => {
    expect(buildGlobalBotReport({ ...input, snapshot: { ...snapshot, observedAt: new Date(now - 3600000).toISOString() } }).state.currentRank).toBe(0);
  });
  it("does not reuse another channel’s state", () => {
    const r = buildGlobalBotReport({ ...input, saved: { ...saved, channel: "OldChannel", boostUntil: now + 3600000, lastMembers: 10000 } });
    expect(r.state.boostUntil).toBe(0);
  });
  it("signals 1.15x only for a measured first place", () => {
    const r = buildGlobalBotReport({ ...input, snapshot });
    expect(r.state.currentRank).toBe(1);
    expect(r.text).toContain("1.15x");
    expect(r.text).toContain("faqat axborot signali");
  });
  it("member swing of 5000 starts 48-hour protection", () => {
    const r = buildGlobalBotReport({ ...input, saved, members: 5010 });
    expect(r.state.boostUntil).toBe(now + 48 * 3600000);
  });
  it("rank dropping starts 48-hour protection", () => {
    const r = buildGlobalBotReport({ ...input, saved, snapshot: { ...snapshot, lists: [{ keyword: "xbet", rows: [{ username: "Rival", title: "Rival" }, { username: "Kunlik_Analizlar", title: "Kanal" }] }] } });
    expect(r.state.boostUntil).toBe(now + 48 * 3600000);
  });
  it("missing membership does not create a false drop", () => {
    expect(buildGlobalBotReport({ ...input, saved, members: null }).state.lastMembers).toBe(10);
    expect(buildGlobalBotReport({ ...input, saved, members: null }).state.boostUntil).toBe(0);
  });
  it("keeps only global information when Ads messages are disabled", () => {
    const r = buildGlobalBotReport(input);
    expect(r.text).toContain("GLOBAL QIDIRUV");
    expect(r.text).toContain("SMM o‘chiq");
    expect(r.text).not.toMatch(/Telegram Ads|CPA|TON|CPM|Kabinet/);
  });
});
