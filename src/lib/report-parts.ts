/** Hourly radar work is split into parts that are saved as soon as each finishes. */
export const REPORT_PARTS = ["members", "competitors", "rotation", "activity", "providers", "news", "demo"] as const;
export type PartName = (typeof REPORT_PARTS)[number];
export type StoredPart = { at: number; lines: string[]; data?: Record<string, unknown> };

const H = 3600000;
export const PART_LABELS: Record<PartName, string> = {
  members: "Kanal a’zolari",
  competitors: "Raqobatchi Monitoringi",
  rotation: "Global aylanma va Premium",
  activity: "Faollik va aylanma tayyorgarligi",
  providers: "Provayder holati",
  news: "Telegram yangiliklari",
  demo: "Demo reja",
};
/** Parts the owner must always see in the hourly message, in this order. */
export const REPORTED_PARTS: PartName[] = ["members", "rotation", "competitors", "activity", "providers"];

export function parsePart(raw: string | undefined | null): StoredPart | null {
  if (!raw) return null;
  try {
    const p = JSON.parse(raw) as StoredPart;
    if (!Number.isFinite(p.at) || !Array.isArray(p.lines)) return null;
    return { at: p.at, lines: p.lines.map(String), ...(p.data ? { data: p.data } : {}) };
  } catch {
    return null;
  }
}
export function doneThisHour(part: StoredPart | null | undefined, now: number) {
  return !!part && Math.floor(part.at / H) === Math.floor(now / H);
}
function tashkentTime(at: number) {
  return new Intl.DateTimeFormat("en-GB", { timeZone: "Asia/Tashkent", hour: "2-digit", minute: "2-digit", day: "2-digit", month: "2-digit" }).format(new Date(at));
}
/** Every reported part always appears: fresh lines, last saved lines with their time, or an explicit gap. */
export function reportBody(parts: Partial<Record<PartName, StoredPart | null>>, now: number): string[] {
  const out: string[] = [];
  for (const name of REPORTED_PARTS) {
    const part = parts[name];
    if (name === "providers" && (!part || !part.lines.length)) continue; // balances are shown in the header
    if (!part) {
      out.push(`${PART_LABELS[name]}: o‘lchov hali bajarilmagan (keyingi 15 daqiqalik tekshiruvda qayta uriniladi).`);
      continue;
    }
    if (!doneThisHour(part, now)) out.push(`⏱ ${PART_LABELS[name]}: oxirgi o‘lchov ${tashkentTime(part.at)} (Toshkent)`);
    out.push(...part.lines);
  }
  return out;
}
