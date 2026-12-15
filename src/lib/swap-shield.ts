// Foreign-view attack detection + auto-swap decision (pure, tested).
export const FOREIGN_SHIELD_THRESHOLD = 1500; // foreign views in 1h
export const FOREIGN_SWAP_THRESHOLD = 5000; // foreign views in 24h on one post
export const FOREIGN_SHIELD_MS = 6 * 3600000;
export const DEFAULT_BACKUP_POST_TEXT =
  "🔥 1XBET • SPINBETTER • MELBET • MOSTBET — Rasmiy hamkorlik va tezkor xizmatlar markazi!\n\n✅ UZCARD va HUMO orqali tezkor to‘lovlar\n🎁 Yangi ro‘yxatdan o‘tganlar uchun maxsus bonuslar\n🕒 24/7 tezkor yordam va qo‘llab-quvvatlash\n\n👇 Hoziroq qo‘shiling va imkoniyatdan foydalaning!";
/** Views beyond what our own orders could have delivered. */
export function foreignViews(realGrowth: number, sentByUs: number) {
  return Math.max(0, Math.round(realGrowth - sentByUs));
}
export function attackDecision(foreign1h: number, foreign24h: number) {
  return { shield: foreign1h > FOREIGN_SHIELD_THRESHOLD, swap: foreign24h > FOREIGN_SWAP_THRESHOLD };
}
export function postIdOf(link: string) {
  const id = Number(link.split("/").pop());
  return Number.isInteger(id) && id > 0 ? id : null;
}
