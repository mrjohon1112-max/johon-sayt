// Channel activity check + 5/10-day pre-rotation shield (pure, tested).
export const LOSS_SHARE = 0.3;
export const SHIELD_FACTOR = 1.35;
export const REFILL_SERVICES = ["751", "752", "1451"];
export const PREP_SERVICES = ["1451", "798", "751", "752"];
const H = 3600000;

export function activityCheck(i: { sentSubs: number; gainedSubs: number; sentViews: number; gainedViews: number }) {
  const subsLost = Math.max(0, i.sentSubs - Math.max(0, i.gainedSubs));
  const viewsLost = Math.max(0, i.sentViews - Math.max(0, i.gainedViews));
  const stalled = i.sentViews > 0 && i.gainedViews <= 0;
  const low =
    stalled ||
    (i.sentSubs > 0 && subsLost / i.sentSubs > LOSS_SHARE) ||
    (i.sentViews > 0 && viewsLost / i.sentViews > LOSS_SHARE);
  return { low, lost: subsLost + viewsLost, stalled };
}
export function activityAlertText(lost: number) {
  return `⚠️ DIQQAT: KANAL FAOLLIGI PASAYDI! Faol bo‘lmagan/tushgan ulush: ${lost} ta. O‘rnini to‘ldirish uchun avtomatik kuchaytirish yoqildi!`;
}
/** Prep window opens 24h before each expected 5-day and 10-day rotation. */
export function preRotation(lastRotationAt: number, now: number) {
  if (!lastRotationAt || now < lastRotationAt) return { active: false, premiumBake: false, hoursLeft: null as number | null, cycle: null as 5 | 10 | null };
  const h = (now - lastRotationAt) / H;
  const active = (h >= 96 && h < 120) || (h >= 216 && h < 240);
  // 72h pre-bake: premium 1.35x from 72h to 12h before each rotation.
  const premiumBake = (h >= 48 && h < 108) || (h >= 168 && h < 228);
  if (h < 120) return { active, premiumBake, hoursLeft: Math.ceil(120 - h), cycle: 5 as const };
  if (h < 240) return { active, premiumBake, hoursLeft: Math.ceil(240 - h), cycle: 10 as const };
  return { active: false, premiumBake: false, hoursLeft: 0, cycle: 10 as const };
}
export const SEARCH_PREP = ["751", "752"];
export const PREMIUM_BAKE = ["1451", "798"];
export function shieldQuantity(qty: number, serviceId: string, opts: { refilling: boolean; prep: boolean; bake?: boolean }) {
  const on =
    (opts.refilling && REFILL_SERVICES.includes(serviceId)) ||
    (opts.prep && SEARCH_PREP.includes(serviceId)) ||
    (Boolean(opts.bake) && PREMIUM_BAKE.includes(serviceId));
  return on && qty > 0 ? Math.round(qty * SHIELD_FACTOR) : qty;
}
export function shieldLines(refilling: boolean, p: ReturnType<typeof preRotation>) {
  const eta =
    p.hoursLeft === null ? "noma’lum (aylanma hali qayd etilmagan)"
    : p.hoursLeft === 0 ? "10 kunlik muddat o‘tdi, aylanma har soatda kutilmoqda"
    : `${p.cycle}-kunlik aylanmagacha ${p.hoursLeft} soat (~${Math.round(p.hoursLeft / 2.4) / 10} kun)`;
  const lines = [
    `📊 Kanal faollik holati: ${refilling ? "To'ldirilmoqda" : "Faol"}`,
    `⏱ Keyingi 5–10 kunlik global aylanma taxmini: ${eta}`,
  ];
  if (p.premiumBake) lines.push("🔥 72 soatlik pishirish: Premium (1451, 798) 1.35x");
  if (p.active) lines.push("⏳ GLOBAL AYLANMAGA TAYYORGARLIK BOSHLANDI (24 SOAT QOLDI) · UZ Search 1.35x");
  return lines;
}
