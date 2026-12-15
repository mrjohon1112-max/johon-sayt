import { beforeEach, describe, expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({ snapshot: null as unknown, incoming: null as unknown, failSearch: false, channel: "our_channel", writes: [] as unknown[], alerts: [] as string[], failAlert: false }));
vi.mock("@/lib/telegram-account.server", () => ({ internalSearchSnapshot: async () => { if (mocks.failSearch) throw new Error("FLOOD_WAIT_30"); return mocks.incoming; } }));
vi.mock("@/integrations/supabase/client.server", () => ({ supabaseAdmin: {
  from: (table: string) => {
    const query = {
      select: () => query, eq: () => query,
      maybeSingle: async () => ({ data: { value: mocks.snapshot }, error: null }),
      single: async () => ({ data: { channel: mocks.channel }, error: null }),
      upsert: async (rows: unknown) => { mocks.writes.push({ table, rows }); return { error: null }; },
      insert: async (rows: unknown) => { mocks.writes.push({ table, rows }); return { error: null }; },
    };
    return query;
  },
} }));
vi.mock("@/lib/dashboard-provider.server", () => ({ telegramCall: async (_method: string, params: { text: string }) => {
  if (mocks.failAlert) throw new Error("failed");
  mocks.alerts.push(params.text);
} }));
import { runSearchRadar } from "@/lib/search-radar.server";
import { SEARCH_WORDS } from "@/lib/top-one";
const config = { apiId: "1", apiHash: "test-value", encryptionKey: "test-encryption-value" };
const snapshot = (username: string, at = Date.now()) => ({ observedAt: new Date(at).toISOString(), lists: SEARCH_WORDS.map((keyword) => ({ keyword, rows: [{ username, title: "Channel" }] })) });
beforeEach(() => {
  vi.unstubAllGlobals(); mocks.snapshot = null; mocks.incoming = null; mocks.failSearch = false; mocks.writes = []; mocks.alerts = []; mocks.failAlert = false;
});
describe("internal account snapshots", () => {
  it("initial rank-one observation stores snapshot, enables monopoly and sends only the victory message", async () => {
    mocks.incoming = snapshot("our_channel");
    expect((await runSearchRadar(config)).scanned).toBe(true);
    expect(mocks.writes).toContainEqual(expect.objectContaining({ rows: expect.arrayContaining([{ key: "conveyor_monopoly", value: "true" }]) }));
    expect(mocks.alerts).toEqual(["🏆 G‘ALABA! KANALIMIZ GLOBAL QIDIRUVDA #1 O‘RINGA CHIQDI! YIRIK MONOPOLIYA YOQILDI!"]);
  });
  it("staying at #1 does not repeat the victory message", async () => {
    mocks.snapshot = JSON.stringify(snapshot("our_channel", Date.now() - 1800000));
    mocks.incoming = snapshot("our_channel");
    await runSearchRadar(config);
    expect(mocks.alerts).toEqual([]);
  });
  it("changed successful Top-10 sends an immediate observation alert", async () => {
    mocks.snapshot = JSON.stringify(snapshot("other_channel", Date.now() - 1800000));
    mocks.incoming = snapshot("our_channel");
    await runSearchRadar(config);
    expect(mocks.alerts).toHaveLength(2);
    expect(mocks.alerts[0]).toContain("#1");
    expect(mocks.alerts[0]).toContain("3 soatga pauza");
    expect(mocks.alerts[1]).toContain("G‘ALABA");
    const freeze = (mocks.writes as { rows: unknown }[]).flatMap((w) => Array.isArray(w.rows) ? w.rows as { key: string; value: string }[] : []).find((r) => r.key === "rotation_freeze_until");
    expect(Math.round((Number(freeze?.value) - Date.now()) / 3600000)).toBe(3);
  });
  it("outage never writes a fake zero rank", async () => {
    mocks.failSearch = true;
    expect((await runSearchRadar(config)).scanned).toBe(false);
    expect(mocks.writes).toEqual([]);
  });
  it("stale snapshots cannot activate spending rules", async () => {
    mocks.incoming = snapshot("our_channel", Date.now() - 46 * 60000);
    expect((await runSearchRadar(config)).scanned).toBe(false);
    expect(mocks.writes).toEqual([]);
  });
  it("unchanged timestamp cannot duplicate an alert", async () => {
    const same = snapshot("our_channel", Date.now() - 1000);
    mocks.snapshot = JSON.stringify(same);
    mocks.incoming = same;
    expect((await runSearchRadar(config)).scanned).toBe(false);
    expect(mocks.alerts).toEqual([]);
  });
  it("an unconnected account never calls an external runner or stores a zero rank", async () => {
    const fetchSpy = vi.fn(); vi.stubGlobal("fetch", fetchSpy);
    expect((await runSearchRadar(config)).scanned).toBe(false);
    expect(fetchSpy).not.toHaveBeenCalled();
    expect(mocks.writes).toEqual([]);
  });
});