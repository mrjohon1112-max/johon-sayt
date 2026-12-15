import { describe, expect, it } from "vitest";
import { observedRank, searchChanged, premiumPackages, topOneDailyTargets, SEARCH_WORDS, type SearchSnapshot } from "@/lib/top-one";
import { rampServices } from "@/lib/dashboard-ramp";
import { searchSnapshotSchema } from "@/lib/search-radar-schema";
const now = Date.parse("2026-11-23T00:00:00Z");
const snapshot = (username = "our_channel"): SearchSnapshot => ({ observedAt: new Date(now).toISOString(), lists: SEARCH_WORDS.map((keyword) => ({ keyword, rows: [{ username, title: "Channel" }] })) });
const service = (id: string) => { const s = rampServices.find((r) => r.id === id); if (!s) throw new Error(id); return s; };
describe("account scoped Top-1", () => {
  it("scans exactly xbet, melbet, mostbet and finds #1", () => {
    expect(SEARCH_WORDS).toEqual(["xbet", "melbet", "mostbet"]);
    expect(observedRank(snapshot(), "our_channel", now)).toBe(1);
  });
  it("absent or older than 45 minutes is unknown, never a fake rank", () => {
    expect(observedRank(snapshot("other_channel"), "our_channel", now)).toBeNull();
    expect(observedRank(snapshot(), "our_channel", now + 46 * 60000)).toBeNull();
  });
  it("alerts on changed lists, not initial or identical observations", () => {
    expect(searchChanged(null, snapshot())).toBe(false);
    expect(searchChanged(snapshot(), snapshot())).toBe(false);
    expect(searchChanged(snapshot(), snapshot("other_channel"))).toBe(true);
  });
  it("rejects more than ten results and duplicate query lists", () => {
    const s = snapshot();
    const first = s.lists[0];
    if (!first) throw new Error("missing list");
    first.rows = Array.from({ length: 11 }, (_, i) => ({ username: `channel_${i}`, title: "" }));
    expect(searchSnapshotSchema.safeParse(s).success).toBe(false);
    expect(searchSnapshotSchema.safeParse({ ...snapshot(), lists: [first, first, first] }).success).toBe(false);
  });
});
describe("anti-spike packages", () => {
  for (const id of ["1451", "540", "1023", "5433", "17997"]) {
    it(`${id} never sends 1000+ and retains the entire large backlog`, () => {
      const result = premiumPackages(service(id), 1700);
      expect(result).toEqual({ packages: [500], remainder: 1200 });
      expect(result.packages.reduce((a, b) => a + b, 0) + result.remainder).toBe(1700);
    });
  }
  it("respects 500 provider minimum and releases 250 where supported", () => {
    expect(premiumPackages(service("540"), 499)).toEqual({ packages: [], remainder: 499 });
    expect(premiumPackages(service("5433"), 250)).toEqual({ packages: [250], remainder: 0 });
  });
});
describe("rank-one pace", () => {
  it("allocates 1.25x of rival +4000 across UZ Premium and Search without multiplying per farm", () => {
    const result = topOneDailyTargets({ "540": 1000, "5433": 1000, "1451": 1000, "751": 1000, "752": 1000, "8312": 1000, "201": 3000 }, 4000);
    expect((result["540"] ?? 0) + (result["5433"] ?? 0) + (result["1451"] ?? 0)).toBe(5000);
    expect((result["751"] ?? 0) + (result["752"] ?? 0) + (result["8312"] ?? 0)).toBe(5000);
    expect(result["201"]).toBe(3000);
  });
  it("never lowers an existing plan or opens a scheduled-zero farm", () => {
    expect(topOneDailyTargets({ "540": 0, "1451": 3500, "751": 6000 }, 2000)).toEqual({ "540": 0, "1451": 3500, "751": 6000 });
  });
});