import { Api, TelegramClient } from "telegram";
import { StringSession } from "telegram/sessions";
import { ConnectionTCPObfuscated } from "telegram/network/connection/TCPObfuscated";
import { Logger, LogLevel } from "telegram/extensions/Logger";
import { computeCheck } from "telegram/Password";
import { supabaseAdmin as db } from "@/integrations/supabase/client.server";
import { InternalTelegramSocket, telegramDcHost } from "./telegram-transport.server";
import { sealTelegramValue, openTelegramValue } from "./telegram-account-crypto.server";
import { accountSchema, challengeSchema, validateChallenge, telegramAccountError, normalizeTelegramCredentials, type AccountChallenge } from "./telegram-account-security";
import { SEARCH_WORDS, type SearchSnapshot } from "./top-one";

export type TelegramAccountConfig = { apiId: string; apiHash: string; encryptionKey: string };
const ACCOUNT_KEY = "userbot_account_encrypted";
class InternalTelegramClient extends TelegramClient {
  override async getDC(dcId: number, downloadDC = false) { return super.getDC(dcId, downloadDC, true); }
}
export async function withTelegramClient<T>(sessionValue: string, config: TelegramAccountConfig, action: (client: TelegramClient, session: StringSession) => Promise<T>): Promise<T> {
  const { apiId, apiHash } = normalizeTelegramCredentials(config.apiId, config.apiHash);
  if (config.encryptionKey.length < 32) throw new Error("Telegram sessiya himoyasi sozlanmagan.");
  const session = new StringSession(sessionValue);
  const dc = session.dcId || 4;
  session.setDC(dc, telegramDcHost(dc), 443);
  const client = new InternalTelegramClient(session, apiId, apiHash, {
    connection: ConnectionTCPObfuscated, networkSocket: InternalTelegramSocket,
    useWSS: true, deviceModel: "Johon Search Radar", systemVersion: "Lovable Cloud",
    appVersion: "1.0", baseLogger: new Logger(LogLevel.NONE), connectionRetries: 1,
    // GramJS consumes one attempt on PHONE_MIGRATE before resending at the correct DC.
    requestRetries: 2, autoReconnect: false, floodSleepThreshold: 0,
  });
  client.onError = async () => {}; // never log account content or Telegram credentials
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    return await Promise.race([
      (async () => { await client.connect(); return action(client, session); })(),
      new Promise<never>((_, reject) => { timer = setTimeout(() => reject(new Error("Telegram request timed out")), 20000); }),
    ]);
  } finally { if (timer) clearTimeout(timer); await client.destroy(); }
}
async function encryptedRead(key: string) {
  const { data, error } = await db.from("radar_state").select("value").eq("key", key).maybeSingle();
  if (error) throw new Error("Telegram ulanishi o‘qilmadi.");
  return typeof data?.value === "string" ? data.value : null;
}
async function encryptedWrite(key: string, value: unknown, config: TelegramAccountConfig) {
  const ciphertext = sealTelegramValue(value, config.encryptionKey, key);
  const { error } = await db.from("radar_state").upsert({ key, value: ciphertext });
  if (error) throw new Error("Telegram ulanishi saqlanmadi.");
}
export async function readInternalAccount(config: TelegramAccountConfig) {
  const encrypted = await encryptedRead(ACCOUNT_KEY);
  if (!encrypted) return null;
  return accountSchema.parse(openTelegramValue(encrypted, config.encryptionKey, ACCOUNT_KEY));
}
export async function readPendingTelegramChallenge(owner: string, config: TelegramAccountConfig) {
  const key = `userbot_challenge:${owner}`;
  const encrypted = await encryptedRead(key);
  if (!encrypted) return null;
  const challenge = challengeSchema.parse(openTelegramValue(encrypted, config.encryptionKey, key));
  if (challenge.owner !== owner || challenge.expiresAt <= Date.now()) return null;
  return { challengeId: challenge.id, step: challenge.step, expiresAt: challenge.expiresAt };
}
export async function beginTelegramConnection(owner: string, phone: string, config: TelegramAccountConfig) {
  const key = `userbot_challenge:${owner}`;
  try {
    const credentials = normalizeTelegramCredentials(config.apiId, config.apiHash);
    return await withTelegramClient("", config, async (client, session) => {
      const sent = await client.invoke(new Api.auth.SendCode({ phoneNumber: phone, ...credentials, settings: new Api.CodeSettings({}) }));
      if (!(sent instanceof Api.auth.SentCode)) throw new Error("Telegram code flow unavailable");
      const challenge: AccountChallenge = { id: crypto.randomUUID(), owner, phone, hash: sent.phoneCodeHash, session: session.save(), expiresAt: Date.now() + 10 * 60000, step: "code" };
      await encryptedWrite(key, challenge, config);
      return { challengeId: challenge.id, step: "code" as const, expiresAt: challenge.expiresAt, message: sent.type instanceof Api.auth.SentCodeTypeApp ? "Kod Telegram ilovangizga yuborildi." : "Kod Telegram belgilagan usulda yuborildi. Telegram va SMS xabarlarini tekshiring." };
    });
  } catch (error) { throw new Error(telegramAccountError(error)); }
}
async function takeChallenge(owner: string, id: string, step: AccountChallenge["step"], config: TelegramAccountConfig) {
  const key = `userbot_challenge:${owner}`;
  const encrypted = await encryptedRead(key);
  if (!encrypted) throw new Error("Ulanish topilmadi yoki foydalanilgan. Qaytadan boshlang.");
  const value = validateChallenge(challengeSchema.parse(openTelegramValue(encrypted, config.encryptionKey, key)), owner, id, step);
  // Atomic consume prevents simultaneous verification/replay of one challenge.
  const { data, error } = await db.from("radar_state").delete().eq("key", key).eq("value", JSON.stringify(encrypted)).select("key");
  if (error || !data?.length) throw new Error("Bu ulanish hozir tekshirilmoqda. Qaytadan boshlang.");
  return value;
}
async function restoreChallenge(value: AccountChallenge, config: TelegramAccountConfig) {
  if (value.expiresAt <= Date.now()) return;
  const key = `userbot_challenge:${value.owner}`;
  // Do not overwrite a newer phone-code request.
  await db.from("radar_state").upsert({ key, value: sealTelegramValue(value, config.encryptionKey, key) }, { onConflict: "key", ignoreDuplicates: true });
}
async function saveAuthorizedAccount(client: TelegramClient, session: StringSession, phone: string, config: TelegramAccountConfig) {
  const user = await client.getMe();
  if (!(user instanceof Api.User) || user.bot || !(await client.checkAuthorization())) throw new Error("Telegram authorization failed");
  await encryptedWrite(ACCOUNT_KEY, { session: session.save(), accountId: user.id.toString(), maskedPhone: `${phone.slice(0, 4)}••••${phone.slice(-2)}`, verifiedAt: new Date().toISOString() }, config);
  // An old account's ranking must not drive a new account's automation.
  await db.from("radar_state").delete().in("key", ["search_snapshot", "search_last_scan_at"]);
  return { step: "connected" as const, message: "Telegram akkaunt ulandi. Qidiruvni tekshirishingiz mumkin." };
}
export async function confirmTelegramCode(owner: string, id: string, code: string, config: TelegramAccountConfig) {
  const challenge = await takeChallenge(owner, id, "code", config);
  try {
    return await withTelegramClient(challenge.session, config, async (client, session) => {
      try {
        const result = await client.invoke(new Api.auth.SignIn({ phoneNumber: challenge.phone, phoneCodeHash: challenge.hash, phoneCode: code }));
        if (!(result instanceof Api.auth.Authorization)) throw new Error("Existing account required");
      } catch (error) {
        if (error instanceof Error && /SESSION_PASSWORD_NEEDED/.test(error.message)) {
          challenge.step = "password"; challenge.session = session.save();
          await restoreChallenge(challenge, config);
          return { step: "password" as const, message: "Telegram ikki bosqichli parolini kiriting." };
        }
        throw error;
      }
      return saveAuthorizedAccount(client, session, challenge.phone, config);
    });
  } catch (error) { await restoreChallenge(challenge, config); throw new Error(telegramAccountError(error)); }
}
export async function confirmTelegramPassword(owner: string, id: string, password: string, config: TelegramAccountConfig) {
  const challenge = await takeChallenge(owner, id, "password", config);
  try {
    return await withTelegramClient(challenge.session, config, async (client, session) => {
      const settings = await client.invoke(new Api.account.GetPassword());
      const check = await computeCheck(settings, password);
      await client.invoke(new Api.auth.CheckPassword({ password: check }));
      return saveAuthorizedAccount(client, session, challenge.phone, config);
    });
  } catch (error) { await restoreChallenge(challenge, config); throw new Error(telegramAccountError(error)); }
}
export async function disconnectTelegramAccount(owner: string, config: TelegramAccountConfig) {
  const account = await readInternalAccount(config);
  let revoked = false;
  if (account) {
    try { await withTelegramClient(account.session, config, async (client) => { await client.invoke(new Api.auth.LogOut()); revoked = true; }); } catch { /* delete local credential even if Telegram is unreachable */ }
  }
  const { error } = await db.from("radar_state").delete().in("key", [ACCOUNT_KEY, `userbot_challenge:${owner}`, "search_snapshot", "search_last_scan_at"]);
  if (error) throw new Error("Ulanish o‘chirilmadi.");
  return { message: revoked ? "Telegram ulanishi uzildi." : "Saytdagi ulanish o‘chirildi. Telegram → Qurilmalar bo‘limidan ham sessiyani tugating." };
}
export async function internalSearchSnapshot(config: TelegramAccountConfig): Promise<SearchSnapshot | null> {
  const account = await readInternalAccount(config);
  if (!account) return null;
  return withTelegramClient(account.session, config, async (client, session) => {
    if (!(await client.checkAuthorization())) throw new Error("AUTH_KEY_UNREGISTERED");
    const lists: SearchSnapshot["lists"] = [];
    for (const keyword of SEARCH_WORDS) {
      const result = await client.invoke(new Api.contacts.Search({ q: keyword, limit: 10 }));
      const channels = new Map(result.chats.filter((chat): chat is Api.Channel => chat instanceof Api.Channel).map((chat) => [chat.id.toString(), chat]));
      const rows: SearchSnapshot["lists"][number]["rows"] = [];
      for (const peer of result.results) {
        if (!(peer instanceof Api.PeerChannel)) continue;
        const channel = channels.get(peer.channelId.toString());
        if (!channel?.username || (!channel.broadcast && !channel.megagroup) || rows.some((row) => row.username.toLowerCase() === channel.username?.toLowerCase())) continue;
        rows.push({ username: channel.username, title: channel.title.slice(0, 200) });
        if (rows.length === 10) break;
      }
      lists.push({ keyword, rows });
    }
    const updated = session.save();
    if (updated !== account.session) await encryptedWrite(ACCOUNT_KEY, { ...account, session: updated }, config);
    return { observedAt: new Date().toISOString(), lists };
  });
}