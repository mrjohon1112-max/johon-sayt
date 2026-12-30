import { parsePostsHtml } from "./dashboard-domain";
import type { DashboardProvider } from "./dashboard-providers";

export class ProviderRefusal extends Error {}

// External SMM provider calls are intentionally disabled for this monitoring deployment.
export async function providerRequest(
  _provider: DashboardProvider,
  _action: "balance" | "services" | "status" | "add" | "refill",
  _params: Record<string, string> = {},
  _deadline = Number.POSITIVE_INFINITY,
): Promise<any> {
  throw new ProviderRefusal("SMM provayder ulanishi bu monitoring paketida o‘chirilgan.");
}
// Guruh/kanalga hech narsa joylanmaydi: xabar faqat shaxsiy chatga (musbat ID) ketadi.
const isPrivateChat = (id: string | undefined) => /^[1-9]\d*$/.test(id?.trim() ?? "");
/** Channel post via the bot; returns the new message_id. */
export async function telegramPost(chatId: string, text: string) {
  if (!isPrivateChat(chatId)) throw new Error("Guruh/kanalga post yuborish o‘chirilgan.");
  const token = process.env["TELEGRAM_BOT_TOKEN"] ?? process.env["BOT_TOKEN"];
  if (!token) throw new Error("Telegram bot tokeni sozlanmagan.");
  const response = await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
    method: "POST",
    body: new URLSearchParams({ chat_id: chatId, text }),
    signal: AbortSignal.timeout(5000),
  });
  const r = (await response.json()) as { ok: boolean; result?: { message_id: number }; description?: string };
  if (!r.ok || !r.result) throw new Error(`Post joylanmadi${r.description ? `: ${r.description}` : "."}`);
  return r.result.message_id;
}
export async function telegramCall(
  method: "sendMessage" | "getChatMemberCount" | "deleteMessage",
  params: Record<string, string>,
) {
  const token = process.env["TELEGRAM_BOT_TOKEN"] ?? process.env["BOT_TOKEN"];
  const ids = [process.env["TELEGRAM_CHAT_ID"], process.env["ADMIN_ID"]];
  const chat = method === "sendMessage" ? ids.find(isPrivateChat) : (ids[0] ?? ids[1]);
  if (!token || !chat) throw new Error("Telegram bot tokeni va chat ID sozlanmagan.");
  const response = await fetch(`https://api.telegram.org/bot${token}/${method}`, {
    method: "POST",
    body: new URLSearchParams({ chat_id: chat, ...params }),
    signal: AbortSignal.timeout(method === "getChatMemberCount" ? 3000 : 5000),
  });
  const result = (await response.json()) as { ok: boolean; result: number; description?: string };
  if (!result.ok) throw new Error(`Telegram so‘rovni qabul qilmadi${result.description ? `: ${result.description}` : "."}`);
  return result.result;
}
export async function readPosts(channel: string) {
  if (!/^[A-Za-z][A-Za-z0-9_]{3,31}$/.test(channel))
    throw new Error("Avval ochiq kanal username’ini saqlang.");
  const response = await fetch(`https://t.me/s/${channel}`, {
    redirect: "manual",
    signal: AbortSignal.timeout(3000),
  });
  if (!response.ok) throw new Error("Kanal sahifasini olib bo‘lmadi.");
  const html = await response.text();
  if (html.length > 3 * 1024 * 1024) throw new Error("Kanal sahifasi juda katta.");
  const posts = parsePostsHtml(html, channel);
  if (!posts.length) throw new Error("Ochiq sahifada post ko‘rishlari topilmadi.");
  return posts;
}
