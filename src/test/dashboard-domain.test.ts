import { describe, it, expect } from "vitest";
import {
  initialSettings,
  simulation,
  priceCents,
  orderSchema,
  settingsSchema,
  alertLevel,
  viewRange,
  parsePostsHtml,
} from "@/lib/dashboard-domain";
describe("Source dashboard business rules", () => {
  it("caps simulation at the remaining daily allowance", () => {
    expect(
      simulation({ ...initialSettings, max_cap: 100, min_subscribers: 1000 }, 80).quantity,
    ).toBe(20);
  });
  it("splits 100 demo members into 30 premium and 70 ordinary", () => {
    expect(simulation({ ...initialSettings, min_subscribers: 1000 }, 0)).toEqual({
      quantity: 100,
      premium: 30,
      ordinary: 70,
    });
  });
  it("prices 1000 ordinary members at 450 cents", () => {
    expect(priceCents(1000, 450)).toBe(450);
  });
  it("rejects more than one million demo units", () => {
    expect(
      orderSchema.safeParse({ service: "members", quantity: 1000001, link: "https://t.me/example" })
        .success,
    ).toBe(false);
  });
  it("rejects non-Telegram order destinations", () => {
    expect(
      orderSchema.safeParse({ service: "members", quantity: 1, link: "https://example.com/test" })
        .success,
    ).toBe(false);
  });
  it("requires a channel and keyword before autopilot is enabled", () => {
    expect(settingsSchema.safeParse({ ...initialSettings, enabled: true }).success).toBe(false);
  });
  it("alerts only above 2000 views and critically at 10000", () => {
    expect([2000, 2001, 10000].map(alertLevel)).toEqual([0, 1, 2]);
  });
  it("keeps uncertainty around abbreviated public views", () => {
    expect(viewRange("2.5K")).toEqual([2400, 2600]);
  });
  it("reads the latest two Telegram posts without a server HTML dependency", () => {
    const html = `
      <div data-post="Xbet_spinbetter_melbet_mostbet/2"><span class="tgme_widget_message_views">1.2K</span></div>
      <div data-post="Xbet_spinbetter_melbet_mostbet/3"><span class="tgme_widget_message_views">2.5K</span></div>
      <div data-post="Xbet_spinbetter_melbet_mostbet/4"><span class="tgme_widget_message_views">300</span></div>`;
    expect(parsePostsHtml(html, "Xbet_spinbetter_melbet_mostbet")).toEqual([
      { post_id: "4", display: "300", lower: 300, upper: 300 },
      { post_id: "3", display: "2.5K", lower: 2400, upper: 2600 },
    ]);
  });
});
