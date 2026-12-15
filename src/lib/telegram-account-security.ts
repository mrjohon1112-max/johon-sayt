import { z } from "zod";

export const phoneSchema = z.object({ phone: z.string().trim().regex(/^\+[1-9]\d{7,14}$/, "Raqamni xalqaro formatda kiriting, masalan +998901234567.") });
export const codeSchema = z.object({ challengeId: z.string().uuid(), code: z.string().trim().regex(/^\d{5,8}$/, "Telegram yuborgan kodni kiriting.") });
export const passwordSchema = z.object({ challengeId: z.string().uuid(), password: z.string().min(1).max(256) });
export const challengeSchema = z.object({
  id: z.string().uuid(), owner: z.string().uuid(), phone: z.string(), hash: z.string(),
  session: z.string(), expiresAt: z.number(), step: z.enum(["code", "password"]),
});
export const accountSchema = z.object({ session: z.string().min(1), accountId: z.string(), maskedPhone: z.string(), verifiedAt: z.string() });
export type AccountChallenge = z.infer<typeof challengeSchema>;

export function normalizeTelegramCredentials(apiId: string, apiHash: string) {
  const id = apiId.trim();
  const hash = apiHash.trim();
  if (!/^\d+$/.test(id) || !Number.isSafeInteger(Number(id)) || Number(id) < 1 || !/^[a-fA-F0-9]{32}$/.test(hash))
    throw new Error("API_ID_INVALID");
  return { apiId: Number(id), apiHash: hash };
}

export function validateChallenge(challenge: AccountChallenge, owner: string, id: string, step: AccountChallenge["step"], now = Date.now()) {
  if (challenge.owner !== owner || challenge.id !== id || challenge.step !== step || challenge.expiresAt <= now)
    throw new Error("Ulanish muddati tugagan yoki bu ulanish sizga tegishli emas. Qaytadan boshlang.");
  return challenge;
}
export function telegramAccountError(error: unknown) {
  const message = error instanceof Error ? error.message : "";
  if (/FLOOD|WAIT/.test(message)) return "Telegram kutishni talab qildi. Keyinroq qayta urinib ko‘ring.";
  if (/PHONE_NUMBER_INVALID/.test(message)) return "Telegram raqamni qabul qilmadi. Xalqaro formatni tekshiring.";
  if (/PHONE_CODE_INVALID/.test(message)) return "Kod noto‘g‘ri. Telegram yuborgan kodni qayta kiriting.";
  if (/PHONE_CODE_EXPIRED/.test(message)) return "Kodning muddati tugadi. Yangi kod so‘rang.";
  if (/PASSWORD_HASH_INVALID/.test(message)) return "Telegram ikki bosqichli paroli noto‘g‘ri.";
  if (/API_ID_INVALID/.test(message)) return "Telegram API ID yoki API Hash qabul qilinmadi; saqlangan ma’lumotlarni tekshirish kerak.";
  if (/AUTH_KEY_UNREGISTERED|SESSION_REVOKED|SESSION_EXPIRED|USER_DEACTIVATED/.test(message)) return "Telegram akkaunt ulanishi bekor qilingan. Raqam va kod bilan qayta ulang.";
  if (/timed out|Request was unsuccessful|WebSocket|ulanishi yopildi/.test(message)) return "Telegramdan javob olish uzildi. Kod kelgan bo‘lsa, uni tekshiring; kelmagan bo‘lsa, birozdan so‘ng qayta urinib ko‘ring.";
  if (message === "Telegram ulanishi saqlanmadi.") return "Telegram javob berdi, ammo ulanish saqlanmadi. Qayta kod so‘rashdan oldin xabarlaringizni tekshiring.";
  return "Telegram ulanishi tasdiqlanmadi. Keyinroq qayta urinib ko‘ring; qayta kod so‘rashdan oldin Telegramni tekshiring.";
}