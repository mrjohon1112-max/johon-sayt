import { describe, expect, it } from "vitest";
import { sealTelegramValue, openTelegramValue } from "@/lib/telegram-account-crypto.server";
import { validateChallenge, phoneSchema, codeSchema, normalizeTelegramCredentials, type AccountChallenge } from "@/lib/telegram-account-security";
const secret = "test-encryption-key-with-at-least-thirty-two-characters";
const owner = "00000000-0000-4000-8000-000000000001";
const id = "00000000-0000-4000-8000-000000000002";
const challenge: AccountChallenge = { id, owner, session: "private-session", phone: "+998901234567", hash: "private-code-hash", expiresAt: 600000, step: "code" };
describe("Telegram account security", () => {
  it("normalizes copied whitespace before Telegram initialization and code requests", () => {
    expect(normalizeTelegramCredentials(" 1234\n", " abcdef0123456789abcdef0123456789\n")).toEqual({ apiId: 1234, apiHash: "abcdef0123456789abcdef0123456789" });
  });
  it("rejects malformed application credentials without exposing their content", () => {
    for (const [id, hash] of [["123x", "abcdef0123456789abcdef0123456789"], ["0", "abcdef0123456789abcdef0123456789"], ["1", "private-invalid-value"]]) {
      try { normalizeTelegramCredentials(id ?? "", hash ?? ""); throw new Error("Unexpected acceptance"); }
      catch (error) { expect(error instanceof Error && !error.message.includes("private-invalid-value") && error.message === "API_ID_INVALID").toBe(true); }
    }
  });
  it("encrypts credentials and binds ciphertext to its row purpose", () => {
    const encrypted = sealTelegramValue(challenge, secret, `userbot_challenge:${owner}`);
    expect(encrypted).not.toContain(challenge.session);
    expect(encrypted).not.toContain(challenge.phone);
    expect(openTelegramValue(encrypted, secret, `userbot_challenge:${owner}`)).toEqual(challenge);
    expect(() => openTelegramValue(encrypted, secret, "userbot_account_encrypted")).toThrow();
  });
  it("uses fresh authenticated encryption and rejects the wrong key", () => {
    const first = sealTelegramValue(challenge, secret, "test");
    expect(sealTelegramValue(challenge, secret, "test")).not.toEqual(first);
    expect(() => openTelegramValue(first, `${secret}wrong`, "test")).toThrow();
  });
  it("rejects another administrator's challenge", () => {
    expect(() => validateChallenge(challenge, id, id, "code", 1000)).toThrow();
  });
  it("rejects another challenge identifier", () => {
    expect(() => validateChallenge(challenge, owner, owner, "code", 1000)).toThrow();
  });
  it("expires challenges at exactly ten minutes", () => {
    expect(validateChallenge(challenge, owner, id, "code", 599999)).toEqual(challenge);
    expect(() => validateChallenge(challenge, owner, id, "code", 600000)).toThrow();
  });
  it("does not accept a password before Telegram requests two-factor authentication", () => {
    expect(() => validateChallenge(challenge, owner, id, "password", 1000)).toThrow();
  });
  it("validates international phone numbers and numeric Telegram codes", () => {
    expect(phoneSchema.safeParse({ phone: "+998901234567" }).success).toBe(true);
    expect(phoneSchema.safeParse({ phone: "901234567" }).success).toBe(false);
    expect(codeSchema.safeParse({ challengeId: id, code: "12345" }).success).toBe(true);
    expect(codeSchema.safeParse({ challengeId: id, code: "abcde" }).success).toBe(false);
  });
});