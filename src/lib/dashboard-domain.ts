import { z } from "zod";

export const services = [
  { id: "members", name: "Oddiy obunachilar", rate: 450 },
  { id: "premium_members", name: "Premium obunachilar", rate: 1200 },
  { id: "views", name: "Prosmotr", rate: 25 },
  { id: "reactions", name: "Reaksiyalar", rate: 150 },
  { id: "autoviews", name: "Avto prosmotr", rate: 40 },
  { id: "autoreactions", name: "Avto reaksiyalar", rate: 200 },
  { id: "online", name: "Online Members", rate: 100 },
  { id: "search_click", name: "Search Click", rate: 100 },
];
export const settingsSchema = z
  .object({
    channel: z
      .string()
      .trim()
      .transform((v) => v.replace(/^@/, ""))
      .pipe(z.string().regex(/^$|^[A-Za-z][A-Za-z0-9_]{3,31}$/, "Kanal username’ini tekshiring.")),
    keyword: z.string().trim().max(120),
    max_cap: z.number().int().min(0).max(1000000),
    multiplier: z.number().min(1).max(10),
    min_subscribers: z.number().int().min(0).max(100000000),
    current_subscribers: z.number().int().min(0).max(100000000),
    enabled: z.boolean(),
    threshold: z.number().min(0).max(1000000),
    secondary_threshold: z.number().min(0).max(1000000).nullable(),
    view_monitor_enabled: z.boolean(),
  })
  .refine(
    (v) => !v.enabled || Boolean(v.channel && v.keyword),
    "Avtopilot uchun kanal va kalit so‘z kerak.",
  );
export type Settings = z.infer<typeof settingsSchema>;
export const initialSettings: Settings = {
  channel: "",
  keyword: "",
  max_cap: 100,
  multiplier: 1.15,
  min_subscribers: 0,
  current_subscribers: 0,
  enabled: false,
  threshold: 1,
  secondary_threshold: null,
  view_monitor_enabled: false,
};
export const orderSchema = z.object({
  service: z.string().refine((v) => services.some((s) => s.id === v)),
  quantity: z.number().int().min(1).max(1000000),
  link: z
    .string()
    .trim()
    .max(500)
    .refine((v) => {
      if (/[\s\x00-\x1f\x7f\\]/.test(v)) return false;
      try {
        const u = new URL(v);
        return (
          u.protocol === "https:" &&
          ["t.me", "telegram.me"].includes(u.host.toLowerCase()) &&
          Boolean(u.pathname.replaceAll("/", ""))
        );
      } catch {
        return false;
      }
    }, "Telegram havolasini kiriting."),
});
export const priceCents = (quantity: number, rate: number) =>
  Math.floor((quantity * rate + 500) / 1000);
export function simulation(s: Settings, used: number) {
  const quantity = Math.min(
    Math.max(0, s.max_cap - used),
    Math.ceil(Math.max(0, s.min_subscribers - s.current_subscribers - used) * s.multiplier),
  );
  const premium = Math.floor((quantity * 3 + 5) / 10);
  return { quantity, premium, ordinary: quantity - premium };
}
export function viewRange(value: string): [number, number] | null {
  const text = value.replace(/\s/g, "").toUpperCase();
  if (/^\d{1,10}$|^\d{1,3}(,\d{3}){1,3}$/.test(text)) {
    const n = Number(text.replaceAll(",", ""));
    return [n, n];
  }
  const m = /^(\d{1,5})(?:[.,](\d{1,3}))?([KMB])$/.exec(text);
  if (!m) return null;
  const size = m[3] === "K" ? 1000 : m[3] === "M" ? 1000000 : 1000000000;
  const step = size / 10 ** (m[2]?.length ?? 0);
  const shown = Number(m[1]) * size + Number(m[2] ?? 0) * step;
  return [Math.max(0, shown - step), shown + step];
}
export const alertLevel = (delta: number) => (delta >= 10000 ? 2 : delta > 2000 ? 1 : 0);

const decodeHtml = (value: string) =>
  value
    .replace(/&nbsp;/g, " ")
    .replace(/&amp;/g, "&")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">")
    .replace(/&quot;/g, '"')
    .replace(/&#(\d+);/g, (_, code) => String.fromCodePoint(Number(code)));

/** Parse Telegram's public post markup without a Node-only HTML runtime. */
export function parsePostsHtml(html: string, channel: string) {
  const posts: { post_id: string; display: string; lower: number; upper: number }[] = [];
  for (const match of html.matchAll(/data-post="([^"]+)"([\s\S]*?)(?=data-post="|$)/g)) {
    const [name, id] = (match[1] ?? "").split("/");
    if (name?.toLowerCase() !== channel.toLowerCase() || !id || !/^\d+$/.test(id)) continue;
    const raw = match[2]?.match(/tgme_widget_message_views[^>]*>([\s\S]*?)</)?.[1] ?? "";
    const display = decodeHtml(raw.replace(/<[^>]*>/g, "")).trim();
    const range = viewRange(display);
    if (range) posts.push({ post_id: id, display, lower: range[0], upper: range[1] });
  }
  return posts.sort((a, b) => Number(b.post_id) - Number(a.post_id)).slice(0, 2);
}
