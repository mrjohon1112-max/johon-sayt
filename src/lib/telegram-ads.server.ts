// Read-only client for the official Telegram Ads API; it must never create, edit or fund ads.
import { z } from "zod";
import { STALL_MS, type AdWindow, type Cabinet } from "./ads";

const API = "https://promoteapi.telegram.org";
const READ_METHODS = ["getCurrentAccount", "getAdsList", "getAccountStats", "getAdStats"] as const;

export function adsApiConfigured() {
  return Boolean(process.env["TELEGRAM_ADS_API_TOKEN"]);
}
async function adsApi(method: (typeof READ_METHODS)[number], params: Record<string, string | number> = {}, ms = 4000): Promise<unknown> {
  const token = process.env["TELEGRAM_ADS_API_TOKEN"];
  if (!token) throw new Error("Telegram Ads API kaliti sozlanmagan.");
  const query = new URLSearchParams(Object.entries(params).map(([k, v]) => [k, String(v)]));
  const response = await fetch(`${API}/${method}?${query}`, { headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(ms) });
  const body = (await response.json()) as { ok?: boolean; result?: unknown; error?: string };
  if (!body.ok) {
    console.error(`Telegram Ads ${method} failed [${response.status}]: ${body.error ?? "unknown"}`);
    throw new Error(`Telegram Ads kabineti so‘rovni rad etdi: ${body.error ?? response.status}`);
  }
  return body.result;
}
const num = z.number().catch(0);
const accountSchema = z.object({ remaining_budget: num });
const adSchema = z.object({ ad_id: z.union([z.number(), z.string()]), title: z.string().catch(""), status: z.string().catch(""), views: num });
const listSchema = z.object({ ads: z.array(z.unknown()), next_offset: z.union([z.string(), z.number()]).optional() });
const statSchema = z.array(z.object({ views: num, spent_budget: num, joins: z.number().optional(), actions: z.number().optional() }));

async function activeAds() {
  const out: z.infer<typeof adSchema>[] = [];
  let offset: string | number | undefined;
  for (let page = 0; page < 5; page++) {
    const list = listSchema.parse(await adsApi("getAdsList", offset === undefined ? { limit: 100 } : { limit: 100, offset }));
    for (const raw of list.ads) { const ad = adSchema.safeParse(raw); if (ad.success && ad.data.status === "active") out.push(ad.data); }
    if (list.next_offset === undefined || list.next_offset === "" || !list.ads.length) break;
    offset = list.next_offset;
  }
  return out;
}
function sumStats(raw: unknown) {
  let views = 0, spent = 0, joins = 0;
  for (const s of statSchema.parse(raw)) { views += s.views; spent += s.spent_budget; joins += s.joins ?? s.actions ?? 0; }
  return { views, spent, joins };
}
/** 5-minute buckets while the range fits the API cap of 1000 intervals, daily buckets beyond that. */
function range(fromMs: number, nowMs: number) {
  const interval = nowMs - fromMs <= 900 * 300000 ? 300 : 86400;
  const to = Math.ceil(nowMs / 1000 / interval) * interval;
  const from = Math.max(Math.floor(fromMs / 1000 / interval) * interval, to - 1000 * interval);
  return { from_time: from, to_time: to, interval };
}
/** Balance now, total views of the active ads, and TON spent and joins of the counting period. */
export async function readCabinet(since: number, now: number): Promise<Cabinet> {
  const [account, ads, stats] = await Promise.all([adsApi("getCurrentAccount"), activeAds(), adsApi("getAccountStats", range(since, now))]);
  const period = sumStats(stats);
  return { budget: accountSchema.parse(account).remaining_budget, views: ads.reduce((a, ad) => a + ad.views, 0), spent: period.spent, joins: period.joins, activeAds: ads.length };
}
/** Views and joins of every active ad over the last two hours. */
export async function readAdWindows(now: number): Promise<AdWindow[]> {
  const ads = (await activeAds()).slice(0, 15);
  const r = range(now - STALL_MS, now);
  return Promise.all(ads.map(async (ad) => {
    const s = sumStats(await adsApi("getAdStats", { ad_id: ad.ad_id, ...r }));
    return { id: String(ad.ad_id), title: ad.title || `#${ad.ad_id}`, views: s.views, joins: s.joins };
  }));
}
