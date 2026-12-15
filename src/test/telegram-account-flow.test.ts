import { beforeEach, describe, expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({ rows: new Map<string, string>(), mode: "code" as "code" | "password" | "authorized" | "badCode", calls: [] as string[], requestRetries: 0 }));
vi.mock("telegram", async (importOriginal) => {
  const original = await importOriginal<typeof import("telegram")>();
  const { Api } = original;
  class FakeClient {
    onError: unknown;
    constructor(public session: unknown, _id: number, _hash: string, options: { requestRetries: number }) { mocks.requestRetries = options.requestRetries; }
    async connect() {}
    async destroy() {}
    async getDC() { return { id: 4, ipAddress: "vesta.web.telegram.org", port: 443 }; }
    async checkAuthorization() { return mocks.mode === "authorized"; }
    async getMe() { return new Api.User({ id: (await import("big-integer")).default(1234), bot: false }); }
    async invoke(request: { className: string }) {
      mocks.calls.push(request.className);
      if (request.className === "auth.SendCode") return new Api.auth.SentCode({ type: new Api.auth.SentCodeTypeApp({ length: 5 }), phoneCodeHash: "private-hash" });
      if (request.className === "auth.SignIn") {
        if (mocks.mode === "password") throw new Error("SESSION_PASSWORD_NEEDED");
        if (mocks.mode === "badCode") throw new Error("PHONE_CODE_INVALID");
        mocks.mode = "authorized";
        return new Api.auth.Authorization({ user: await this.getMe() });
      }
      if (request.className === "account.GetPassword") return {};
      if (request.className === "auth.CheckPassword") { mocks.mode = "authorized"; return new Api.auth.Authorization({ user: await this.getMe() }); }
      throw new Error("Unexpected request");
    }
  }
  return { ...original, TelegramClient: FakeClient };
});
vi.mock("telegram/sessions", () => ({ StringSession: class { dcId = 4; setDC() {} save() { return "test-private-session"; } } }));
vi.mock("telegram/Password", () => ({ computeCheck: async () => ({}) }));
vi.mock("@/lib/telegram-transport.server", () => ({ InternalTelegramSocket: class {}, telegramDcHost: () => "vesta.web.telegram.org" }));
vi.mock("@/integrations/supabase/client.server", () => ({ supabaseAdmin: { from: () => {
  let key = ""; let value: unknown; let deleting = false;
  const query = {
    select: () => deleting ? Promise.resolve({ data: consume(), error: null }) : query,
    eq: (field: string, input: unknown) => { if (field === "key") key = String(input); else value = input; return query; },
    maybeSingle: async () => ({ data: mocks.rows.has(key) ? { value: mocks.rows.get(key) } : null, error: null }),
    delete: () => { deleting = true; return query; },
    in: async (_field: string, keys: string[]) => { keys.forEach((item) => mocks.rows.delete(item)); return { error: null }; },
    upsert: async (row: { key: string; value: string }, options?: { ignoreDuplicates?: boolean }) => {
      if (!options?.ignoreDuplicates || !mocks.rows.has(row.key)) mocks.rows.set(row.key, row.value);
      return { error: null };
    },
  };
  function consume() {
    if (mocks.rows.has(key) && JSON.stringify(mocks.rows.get(key)) === value) { mocks.rows.delete(key); return [{ key }]; }
    return [];
  }
  return query;
} } }));
import { beginTelegramConnection, confirmTelegramCode, confirmTelegramPassword, readInternalAccount, readPendingTelegramChallenge } from "@/lib/telegram-account.server";
const config = { apiId: "1", apiHash: "abcdef0123456789abcdef0123456789", encryptionKey: "test-long-encryption-secret-with-thirty-two-characters" };
const owner = "00000000-0000-4000-8000-000000000001";
beforeEach(() => { mocks.rows.clear(); mocks.mode = "code"; mocks.calls = []; });
describe("internal Telegram authorization flow", () => {
  it("resumes a pending code request without returning phone, hash or session", async () => {
    const sent = await beginTelegramConnection(owner, "+998901234567", config);
    expect(await readPendingTelegramChallenge(owner, config)).toEqual({ challengeId: sent.challengeId, step: "code", expiresAt: sent.expiresAt });
    expect(await readPendingTelegramChallenge("00000000-0000-4000-8000-000000000002", config)).toBeNull();
  });
  it("does not resume a challenge after the ten-minute expiry", async () => {
    const sent = await beginTelegramConnection(owner, "+998901234567", config);
    const clock = vi.spyOn(Date, "now").mockReturnValue(sent.expiresAt);
    try { expect(await readPendingTelegramChallenge(owner, config)).toBeNull(); }
    finally { clock.mockRestore(); }
  });
  it("leaves a second GramJS attempt for resending after Telegram data-center migration", async () => {
    await beginTelegramConnection(owner, "+998901234567", config);
    expect(mocks.requestRetries).toBe(2);
  });
  it("saves only ciphertext after requesting a code, not an authorized account", async () => {
    await beginTelegramConnection(owner, "+998901234567", config);
    expect(await readInternalAccount(config)).toBeNull();
    const saved = mocks.rows.get(`userbot_challenge:${owner}`);
    expect(saved).toBeDefined();
    expect(saved).not.toContain("private-hash");
    expect(saved).not.toContain("+998901234567");
    expect(mocks.calls).toEqual(["auth.SendCode"]);
  });
  it("a valid code stores a verified account and cannot be replayed", async () => {
    const result = await beginTelegramConnection(owner, "+998901234567", config);
    expect((await confirmTelegramCode(owner, result.challengeId, "12345", config)).step).toBe("connected");
    expect((await readInternalAccount(config))?.maskedPhone).toBe("+998••••67");
    await expect(confirmTelegramCode(owner, result.challengeId, "12345", config)).rejects.toThrow();
  });
  it("requires a two-factor password before saving an account when Telegram requests it", async () => {
    const result = await beginTelegramConnection(owner, "+998901234567", config);
    mocks.mode = "password";
    expect((await confirmTelegramCode(owner, result.challengeId, "12345", config)).step).toBe("password");
    expect(await readInternalAccount(config)).toBeNull();
    expect((await confirmTelegramPassword(owner, result.challengeId, "test-password", config)).step).toBe("connected");
    expect(mocks.calls).toContain("auth.CheckPassword");
    for (const value of mocks.rows.values()) expect(value).not.toContain("test-password");
  });
  it("a rejected code restores the same owner challenge without authorizing the account", async () => {
    const result = await beginTelegramConnection(owner, "+998901234567", config);
    mocks.mode = "badCode";
    await expect(confirmTelegramCode(owner, result.challengeId, "99999", config)).rejects.toThrow("Kod noto‘g‘ri");
    expect(await readInternalAccount(config)).toBeNull();
    expect(mocks.rows.has(`userbot_challenge:${owner}`)).toBe(true);
    mocks.mode = "code";
    expect((await confirmTelegramCode(owner, result.challengeId, "12345", config)).step).toBe("connected");
  });
});