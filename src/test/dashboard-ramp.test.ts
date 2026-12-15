import { describe, expect, it } from "vitest";
import {
  conveyorGateOpen,
  conveyorOrderLink,
  dailyTarget,
  hourStep,
  rampDay,
  rampServices,
  selectPostLinks,
} from "@/lib/dashboard-ramp";
const svc = (id: string) => { const found = rampServices.find((s) => s.id === id); if (!found) throw new Error(`Missing service ${id}`); return found; };

describe("auto ramp-up", () => {
  it("day 1 TK 365d is 2400 and day 7 uses the 5+ plan of 15000", () => {
    expect(dailyTarget(svc("295"), 1)).toBe(2400);
    expect(dailyTarget(svc("295"), 7)).toBe(15000);
  });
  it("day counts from the start date", () => {
    expect(rampDay("2026-11-18", "2026-11-20")).toBe(3);
  });
  it("UZ Baza under Min 500 accumulates instead of ordering", () => {
    const r = hourStep(svc("201"), 1, { acc: 0, total: 0 });
    expect(r.quantity).toBe(0);
    expect(r.acc).toBeCloseTo(500 / 24);
  });
  it("sends once the accumulator reaches 500", () => {
    const r = hourStep(svc("201"), 1, { acc: 490, total: 0 });
    expect(r.quantity).toBe(510);
  });
  it("ID 201 restarts at 45000", () => {
    const r = hourStep(svc("201"), 5, { acc: 500, total: 44800 });
    expect(r.reset).toBe(true);
    expect(r.total).toBe(0);
  });
  it("ID 295 restarts at 120000", () => {
    expect(hourStep(svc("295"), 5, { acc: 0, total: 119900 }).total).toBe(0);
  });
  it("subscriber drop boosts by 1.35x and view shield by 3x", () => {
    expect(hourStep(svc("295"), 1, { acc: 0, total: 0 }, { boost: true }).quantity).toBe(135);
    expect(hourStep(svc("751"), 1, { acc: 0, total: 0 }, { shield: true }).quantity).toBe(125);
  });
  it("stays closed before 2026-11-19 09:00 Tashkent and opens at 09:00", () => {
    const start = "2026-11-19T04:00:00.000Z";
    expect(conveyorGateOpen(start, new Date("2026-11-19T03:59:59.000Z"))).toBe(false);
    expect(conveyorGateOpen(start, new Date("2026-11-19T04:00:00.000Z"))).toBe(true);
  });
  it("keeps existing posts until two newer public posts are detected", () => {
    const current = { post1: "https://t.me/channel/2", post2: "https://t.me/channel/3" };
    expect(selectPostLinks(current, [])).toBe(current);
    expect(selectPostLinks(current, ["https://t.me/channel/4"])).toBe(current);
    expect(selectPostLinks(current, ["https://t.me/channel/5", "https://t.me/channel/4"])).toEqual({
      post1: "https://t.me/channel/5",
      post2: "https://t.me/channel/4",
    });
  });
  it("uses the channel for members and separate posts for IDs 751 and 752", () => {
    const links = {
      channel: "https://t.me/Xbet_spinbetter_melbet_mostbet",
      post1: "https://t.me/Xbet_spinbetter_melbet_mostbet/2",
      post2: "https://t.me/Xbet_spinbetter_melbet_mostbet/3",
    };
    expect(conveyorOrderLink(svc("201"), links)).toBe(links.channel);
    expect(conveyorOrderLink(svc("751"), links)).toBe(links.post1);
    expect(conveyorOrderLink(svc("752"), links)).toBe(links.post2);
  });
});
describe("ID 751 minimum", () => {
  it("sends every hour without waiting for 500 (min 10)", () => {
    const r = hourStep(svc("751"), 1, { acc: 0, total: 0 });
    expect(r.quantity).toBe(41); // 1000/24
  });
});
describe("798 moved into 1451", () => {
  it("1451 plan is 500/1500/2000/3500/3500 and 798 is 0 on every day", () => {
    expect([1, 2, 3, 4, 5, 9].map((d) => dailyTarget(svc("1451"), d))).toEqual([500, 1500, 2000, 3500, 3500, 3500]);
    expect([1, 2, 3, 4, 5].map((d) => dailyTarget(svc("798"), d))).toEqual([0, 0, 0, 0, 0]);
  });
});
import { FALLBACKS } from "@/lib/dashboard-ramp";
import { COMPETITORS as C2 } from "@/lib/competitors";
describe("dual fallback", () => {
  it("TK 365d 295 falls back to soc-proof 598 with min 100", () => {
    expect(FALLBACKS["295"]).toMatchObject({ provider: "soc-proof", service: "598", min: 100 });
  });
   it("only the two selected public competitor usernames are tracked", () => {
    expect([...C2]).toEqual(["xbet_melbet_1khbets", "melbet_winwin_1xbet_xbets"]);
  });
});
