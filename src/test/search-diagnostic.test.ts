import { describe, expect, it } from "vitest";
import { countContent, diagnose } from "@/lib/search-diagnostic";
const base = { mature: 1000, maturing: 0, clicks7d: 500, subscribers: 1000, leaderDaily: 10, ourDaily: 100, apkFiles: 0, externalLinks: 0 };
describe("search diagnostic", () => {
  it("clean channel has no findings", () => expect(diagnose(base).findings).toEqual([]));
  it("most premium under 48h", () => expect(diagnose({ ...base, mature: 400, maturing: 600 }).findings[0]!.key).toBe("premium"));
  it("clicks below 15% of subscribers boost search", () => {
    expect(diagnose({ ...base, clicks7d: 149 }).boostSearch).toBe(true);
    expect(diagnose({ ...base, clicks7d: 150 }).boostSearch).toBe(false);
  });
  it("leader growing faster boosts premium", () => expect(diagnose({ ...base, leaderDaily: 4000 }).boostPremium).toBe(true));
  it("apk files and external links warn", () => {
    expect(countContent('x.apk <a href="https://bit.ly/a"> <a href="https://t.me/x">')).toEqual({ apk: 1, links: 1 });
    expect(diagnose({ ...base, apkFiles: 3, externalLinks: 2 }).findings[0]!.key).toBe("content");
  });
});
