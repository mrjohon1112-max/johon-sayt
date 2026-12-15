import { describe, expect, it } from "vitest";
import { carryCap, economyDaily, economyMode, modeDaily } from "@/lib/economy-mode";
import { hourStep, rampServices } from "@/lib/dashboard-ramp";
import { allocateViews } from "@/lib/multi-farm";
const ALL = rampServices.map((s) => s.id);
const svc = (id: string) => { const s = rampServices.find((r) => r.id === id); if (!s) throw new Error(id); return s; };
const active = (mode: "minimal" | "sniper" | "giant") => Object.fromEntries(ALL.map((id) => [id, economyDaily(mode, id)]).filter(([, d]) => d !== 0));
describe("economy modes", () => {
  it("Minimal Uyg‘otish runs only 1451=1500, 5433=1000, 751=3000, 8312=2000", () => {
    expect(active("minimal")).toEqual({ "1451": 1500, "5433": 1000, "751": 3000, "8312": 2000 });
  });
  it("Tejamkor Snayper runs only 540=1500, 1451=2500, 5433=1000, 751=4000, 752=1500, 8312=2500", () => {
    expect(active("sniper")).toEqual({ "540": 1500, "1451": 2500, "5433": 1000, "751": 4000, "752": 1500, "8312": 2500 });
  });
  it("Snayper stops SMMFollows 17997, 1023, 78, 201 and TK 295", () => {
    for (const id of ["17997", "1023", "78", "201", "295"]) expect(economyDaily("sniper", id)).toBe(0);
  });
  it("Gigant runs 1451=3500, 5433=3500, 540=2500, 17997=2500, 78=5000, 751=6000, 752=3000, 8312=6000 and nothing else", () => {
    expect(active("giant")).toEqual({ "1451": 3500, "5433": 3500, "540": 2500, "17997": 2500, "78": 5000, "751": 6000, "752": 3000, "8312": 6000 });
  });
  it("Gigant below #1 keeps full speed whatever the rival does", () => {
    for (const id of ALL) expect(modeDaily("giant", id, { rankOne: false, rivalDaily: 50000 })).toBe(economyDaily("giant", id));
  });
  it("Gigant at #1 sends at least 1.25x of the rival's daily growth as UZ Premium and as Search, never less than the plan", () => {
    const at = (rival: number | null) => (ids: string[]) => ids.reduce((sum, id) => sum + (modeDaily("giant", id, { rankOne: true, rivalDaily: rival }) ?? 0), 0);
    expect(at(20000)(["540", "5433", "1451"])).toBe(25000);
    expect(at(20000)(["751", "752", "8312"])).toBe(25000);
    expect(at(1000)(["540", "5433", "1451"])).toBe(9500);
    expect(at(null)(["751", "752", "8312"])).toBe(15000);
    expect(modeDaily("giant", "78", { rankOne: true, rivalDaily: 20000 })).toBe(5000);
    expect(modeDaily("minimal", "1451", { rankOne: true, rivalDaily: 20000 })).toBe(1500);
  });
  it("an unsent backlog is capped near three hours instead of leaving as one spike", () => {
    expect(carryCap(6000, 10)).toBe(750);
    expect(carryCap(3500, 500)).toBe(500);
  });
  it("off or unknown mode leaves the normal plan in place", () => {
    expect(economyMode("garbage")).toBe("off");
    expect(economyDaily("off", "295")).toBeNull();
  });
  it("24 hourly runs release the daily amount; only a part below the provider minimum carries over", () => {
    for (const mode of ["minimal", "sniper", "giant"] as const) for (const [id, daily] of Object.entries(active(mode))) {
      let state = { acc: 0, total: 0 }, sent = 0;
      for (let h = 0; h < 24; h++) { const next = hourStep(svc(id), 5, state, { daily: daily as number }); sent += next.quantity; state = next; }
      expect(Math.round(sent + state.acc)).toBe(daily);
      expect(state.acc).toBeLessThan(svc(id).batch ?? svc(id).min);
    }
  });
  it("search views split 50/50 between the two posts", () => {
    expect(allocateViews(125, "/3", "/4", {}, 10).map((t) => t.quantity).sort()).toEqual([62, 63]);
  });
});
