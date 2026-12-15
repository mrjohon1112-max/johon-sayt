// Global search diagnostic: 4 checks explaining why the channel did not rise (pure, tested).
export const DIAG_BOOST_MS = 48 * 3600000;
export const CLICK_SHARE = 0.15;
export const MATURING_SHARE = 0.5;
export const RISKY_CONTENT = 5;
export type DiagInput = {
  mature: number;
  maturing: number;
  clicks7d: number;
  subscribers: number;
  leaderDaily: number | null;
  ourDaily: number;
  apkFiles: number;
  externalLinks: number;
};
export type DiagFinding = { key: "premium" | "clicks" | "competitor" | "content"; text: string };
export function diagnose(i: DiagInput) {
  const f: DiagFinding[] = [];
  const total = i.mature + i.maturing;
  if (total > 0 && i.maturing / total > MATURING_SHARE)
    f.push({ key: "premium", text: "Sabab: Premiumlar hali 48 soatlik tekshiruvdan to‘liq o‘tmagan, keyingi aylanmada hisobga o‘tadi" });
  if (i.subscribers > 0 && i.clicks7d < i.subscribers * CLICK_SHARE)
    f.push({ key: "clicks", text: "Sabab: O‘zbekiston qidiruv kliklari (Search Click) kamlik qildi, Search tezligi 1.35x ga oshirildi" });
  if (i.leaderDaily !== null && i.leaderDaily > i.ourDaily)
    f.push({ key: "competitor", text: "Sabab: Raqobatchi hajmi yuqori, kunlik Premium konveyeri avtomatik kuchaytirildi" });
  if (i.apkFiles + i.externalLinks >= RISKY_CONTENT)
    f.push({ key: "content", text: "Ogohlantirish: Kanaldagi .apk fayl yoki havolalar qidiruv filtriga ta'sir qilgan bo‘lishi mumkin" });
  return {
    findings: f,
    boostSearch: f.some((x) => x.key === "clicks"),
    boostPremium: f.some((x) => x.key === "competitor"),
  };
}
export function countContent(html: string) {
  const apk = (html.match(/\.apk\b/gi) ?? []).length;
  const links = (html.match(/<a[^>]+href="https?:\/\/(?!t\.me|telegram\.(?:org|me))[^"]+"/gi) ?? []).length;
  return { apk, links };
}
export function diagnosticText(i: DiagInput, findings: DiagFinding[]) {
  return [
    "🩺 GLOBAL QIDIRUV DIAGNOSTIKASI",
    `• Pishgan Premium: ${i.mature} | pishmoqda: ${i.maturing}`,
    `• 7 kunlik UZ Search Click: ${i.clicks7d} / ${Math.round(i.subscribers * CLICK_SHARE)} (15%)`,
    `• Raqobatchi 24s: ${i.leaderDaily ?? "?"} | bizniki: ${i.ourDaily}`,
    `• .apk: ${i.apkFiles} | tashqi havola: ${i.externalLinks}`,
    "",
    ...(findings.length ? findings.map((f, n) => `${n + 1}. ${f.text}`) : ["✅ Zaif nuqta topilmadi."]),
  ].join("\n");
}
