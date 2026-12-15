import { describe, expect, it } from "vitest";
import { CPM_ALERT_TEXT, adStallText, adStuck, cabinetCpa, AD_CHANNEL, STALL_ALERT_TEXT, SMM_RETIRED, adsReport, memberTransition, stalled, tonPerSubscriber, trafficStats, type AdEvent } from "@/lib/ads";
const now = Date.UTC(2026, 11, 7, 12, 0, 0); // 17:00 Tashkent
const h = 3600000;
describe("official Telegram Ads rules", () => {
  it("SMM conveyor is retired", () => expect(SMM_RETIRED).toBe(true));
  it("tracks the main channel", () => expect(AD_CHANNEL).toBe("Kunlik_Analizlar"));
  it("alerts after 2 hours in a row without a new subscriber", () => {
    expect(stalled(now - 2 * h, 0, now)).toBe(true);
    expect(stalled(now - 2 * h + 1, 0, now)).toBe(false);
    expect(stalled(null, now - h, now)).toBe(false);
    expect(stalled(null, now - 2 * h, now)).toBe(true);
  });
  it("uses the exact alert text", () => {
    expect(STALL_ALERT_TEXT).toBe("⚠️ TELEGRAM ADS TO‘XTADI: Yangi obunachi kirishi 0 ga tushdi! Monopoliyani ushlash uchun CPM stavkani +0.1 TON ga oshiring!");
  });
  it("counts hourly and daily live joins and those who left", () => {
    const events: AdEvent[] = [
      { kind: "ad_join", user: 1, at: now - 30 * h },
      { kind: "ad_join", user: 2, at: now - 30 * 60000 },
      { kind: "ad_join", user: 3, at: now - 3 * h },
      { kind: "ad_join", user: 4, at: now - 4 * h },
      { kind: "ad_leave", user: 3, at: now - 20 * 60000 },
      { kind: "ad_leave", user: 1, at: now - 5 * h },
    ];
    const s = trafficStats(events, now - 10 * h, now);
    expect(s).toMatchObject({ hour: 1, today: 2, hourLeft: 1, todayLeft: 2, live: 2, lastJoin: now - 30 * 60000 });
    expect(s.perHour).toBeCloseTo(2 / 10);
  });
  it("price of one subscriber = TON spent / live subscribers", () => {
    expect(tonPerSubscriber(10, 4)).toBe(2.5);
    expect(tonPerSubscriber(10, 0)).toBeNull();
  });
  it("detects joins and leaves, ignores role changes", () => {
    expect(memberTransition({ status: "left" }, { status: "member" })).toBe("join");
    expect(memberTransition({ status: "member" }, { status: "kicked" })).toBe("leave");
    expect(memberTransition({ status: "member" }, { status: "administrator" })).toBeNull();
  });
  it("hourly report is exactly the three requested lines", () => {
    const stats = trafficStats([{ kind: "ad_join", user: 1, at: now - 60000 }], now - 5 * h, now);
    const lines = adsReport({ spentTon: 3, since: now - 5 * h }, stats, 29605).split("\n");
    expect(lines).toHaveLength(3);
    expect(lines[0]).toBe("• 📣 Kanal: @Kunlik_Analizlar (Jami a'zolar: 29,605)");
    expect(lines[1]).toContain("So‘nggi 1 soatda (+1) | Bugun jami (+1) | Soatlik o‘rtacha tezlik: 0.2/soat");
    expect(lines[2]).toBe("• 💰 Xarajat va CPA: Kiritilgan 3 TON | 1 ta obunachi narxi (3 TON)");
  });
  it("names an ad whose views or new subscribers stopped for 2 hours", () => {
    expect(CPM_ALERT_TEXT).toBe("⚠️ CPM stavkani +0.05 TON ga oshiring!");
    expect(adStuck({ id: "1", title: "A", views: 0, joins: 0 })).toBe(true);
    expect(adStuck({ id: "1", title: "A", views: 900, joins: 0 })).toBe(true);
    expect(adStuck({ id: "1", title: "A", views: 900, joins: 3 })).toBe(false);
    const text = adStallText({ id: "1", title: "Bonus e’lon", views: 900, joins: 0 });
    expect(text).toContain("«Bonus e’lon»");
    expect(text.endsWith(CPM_ALERT_TEXT)).toBe(true);
  });
  it("cabinet CPA = spent TON / new subscribers, shown in the hourly report", () => {
    const cabinet = { budget: 12.5, views: 40000, spent: 6, joins: 12, activeAds: 2 };
    expect(cabinetCpa(cabinet, 99)).toBe(0.5);
    expect(cabinetCpa({ ...cabinet, joins: 0 }, 3)).toBe(2);
    const stats = trafficStats([], now - 5 * h, now);
    const lines = adsReport({ spentTon: 3, since: now - 5 * h }, stats, 100, cabinet).split("\n");
    expect(lines).toHaveLength(3);
    expect(lines[2]).toBe("• 💰 Kabinet: Balans 12.5 TON | Ko‘rishlar 40,000 | Sarflangan 6 TON | CPA: 1 ta obunachi (0.5 TON)");
  });
});
