import { describe, expect, it } from "vitest";
import { doneThisHour, parsePart, reportBody } from "@/lib/report-parts";

const H = 3600000;
const now = Date.parse("2026-11-22T08:05:00Z");

describe("hourly report parts", () => {
  it("includes fresh part lines without an age tag", () => {
    const body = reportBody({ members: { at: now - 60000, lines: ["👥 @x: 29084 a’zo."] } }, now);
    expect(body).toContain("👥 @x: 29084 a’zo.");
    expect(body.some((l) => l.startsWith("⏱ Kanal"))).toBe(false);
  });
  it("keeps an older measurement and marks its time instead of dropping it", () => {
    const body = reportBody({ competitors: { at: now - 2 * H, lines: ["@a: 2109299"] } }, now);
    expect(body).toContain("@a: 2109299");
    expect(body.some((l) => l.startsWith("⏱ Raqobatchi Monitoringi: oxirgi o‘lchov"))).toBe(true);
  });
  it("names every missing mandatory block instead of a vague notice", () => {
    const body = reportBody({}, now);
    expect(body.filter((l) => l.includes("o‘lchov hali bajarilmagan"))).toHaveLength(4);
  });
  it("treats a part from the previous hour as due again", () => {
    expect(doneThisHour({ at: now - H, lines: [] }, now)).toBe(false);
    expect(doneThisHour({ at: now - 60000, lines: [] }, now)).toBe(true);
    expect(parsePart("not json")).toBeNull();
  });
});
