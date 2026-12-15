import { describe, expect, it, vi } from "vitest";
import { parsePublicMemberCount, readPublicCompetitorCount } from "@/lib/competitor-page";

describe("public competitor membership", () => {
  it("reads members from the public membership block, not online count", () => {
    expect(parsePublicMemberCount('<div class="tgme_page_extra">1 831 395 members, 30 314 online</div>')).toBe(1831395);
  });
  it("reads subscriber counts with Telegram space entities", () => {
    expect(parsePublicMemberCount('<div class="tgme_page_extra">2&nbsp;080&#160;001 subscribers</div>')).toBe(2080001);
  });
  it("does not fabricate membership for a contact page or unrelated text", () => {
    expect(parsePublicMemberCount('<div>Send Message</div><p>2 000 000 members</p>')).toBeNull();
    expect(parsePublicMemberCount('<div class="tgme_page_extra">30 314 online</div>')).toBeNull();
  });
  it("requests only the selected public username URL", async () => {
    const request = vi.fn<typeof fetch>().mockResolvedValue(new Response('<div class="tgme_page_extra">1 831 395 members, 30 314 online</div>'));
    expect(await readPublicCompetitorCount("apk_xbetn_1khbeta", request)).toBe(1831395);
    expect(request).toHaveBeenCalledWith("https://t.me/apk_xbetn_1khbeta", expect.objectContaining({ redirect: "manual", signal: expect.any(AbortSignal) }));
  });
  it("never requests private group IDs or invite links", async () => {
    const request = vi.fn<typeof fetch>();
    expect(await readPublicCompetitorCount("-1001439588089", request)).toBeNull();
    expect(await readPublicCompetitorCount("+privateInvite", request)).toBeNull();
    expect(request).not.toHaveBeenCalled();
  });
  it("unavailable pages and timeouts stay unknown without throwing", async () => {
    const unavailable = vi.fn<typeof fetch>().mockResolvedValue(new Response("", { status: 503 }));
    const timeout = vi.fn<typeof fetch>().mockRejectedValue(new Error("timeout"));
    expect(await readPublicCompetitorCount("apk_xbetn_1khbeta", unavailable)).toBeNull();
    expect(await readPublicCompetitorCount("apk_xbetn_1khbeta", timeout)).toBeNull();
  });
});