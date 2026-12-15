import { supabaseAdmin as db } from "@/integrations/supabase/client.server";
import { providerRequest, readPosts, telegramCall } from "./dashboard-provider.server";
import { PROVIDERS, providerLabels, orderIdentity, type DashboardProvider } from "./dashboard-providers";
import { farmPremiumTotals } from "./premium-pool";
import { compactReport, counterShieldNeeded } from "./multi-farm";
import { readOrderHistory } from "./dashboard-events.server";
import { alertLevel } from "./dashboard-domain";
import { COMPETITORS, LEADER, competitorReport, competitorRows, globalRotation, monopolyFactor, type Sample } from "./competitors";
import { attackDecision, FOREIGN_SHIELD_MS, foreignViews, postIdOf } from "./swap-shield";
import { FREEZE_MS, premiumSplit, premiumSplitLine } from "./premium-pool";
import { activePremium, hoursSinceStart, rotationAlertText, rotationLabel, shouldSendRotationAlert, summaryLines } from "./premium-pool";
import { balanceAlertMarkup, balanceAlertText, isLow, shouldSendBalanceAlert } from "./balance-alert";
import { activityAlertText, activityCheck, preRotation, shieldLines } from "./activity-shield";
import { MAJOR_ANCHOR, cycleLine, majorPrebake, premiumFloorFactor, secondWaveReady } from "./rotation-cycle";
import { flagConveyor, refillRecent, syncConveyorPosts } from "./dashboard-conveyor.server";
import { readPublicCompetitorCount } from "./competitor-page";
import { readSearchSnapshot } from "./search-radar.server";
import { observedRank } from "./top-one";
import { pooledSettled } from "./async-pool";
import { REPORT_PARTS, doneThisHour, parsePart, reportBody, type PartName, type StoredPart } from "./report-parts";

type Data = {
  channel?: string;
  post_id?: string;
  upper?: number;
  order_id?: string;
  provider?: string;
  status?: string;
  count?: number;
};
async function log(message: string) {
  await db.from("dashboard_events").insert({ kind: "log", payload: { message } });
}
// radar_state.value is jsonb: the client encodes a plain string on its own, so pass it bare.
// Rows written earlier can come back wrapped in literal quotes, so strip those on read.
function clean(v: unknown): string {
  let s = String(v ?? "");
  while (s.length > 1 && s.startsWith('"') && s.endsWith('"')) {
    try {
      s = JSON.parse(s) as string;
    } catch {
      break;
    }
  }
  return s;
}
async function marker(key: string, value: string) {
  const { data } = await db.from("radar_state").select("value").eq("key", key).maybeSingle();
  const { error } = await db.from("radar_state").upsert({ key, value });
  if (error) throw new Error(`Holat saqlanmadi: ${error.message}`);
  return clean(data?.value);
}
async function putMarker(key: string, value: string) {
  const { error } = await db.from("radar_state").upsert({ key, value });
  if (error) throw new Error(`Holat saqlanmadi: ${error.message}`);
}
async function notify(message: string) {
  await log(message);
  try {
    await telegramCall("sendMessage", { text: message });
  } catch {
    await log("Telegram bildirishnomasi yuborilmadi.");
  }
}
export async function monitorPosts(channel: string) {
  const posts = await readPosts(channel);
  await syncConveyorPosts(channel, posts);
  const cutoff = new Date(Date.now() - 3600000).toISOString();
  for (const post of posts) {
    const { data: history } = await db
      .from("dashboard_events")
      .select("*")
      .eq("kind", "post_view")
      .gte("created_at", cutoff)
      .order("created_at", { ascending: true })
      .limit(500);
    const first = history?.find((e) => {
      const d = e.payload as Data;
      return d.channel === channel && d.post_id === post.post_id;
    });
    const delta = first ? Math.max(0, post.lower - Number((first.payload as Data).upper)) : 0;
    const level = alertLevel(delta);
    const key = `post_level:${channel}:${post.post_id}`;
    const previous = await marker(key, String(level));
    if (level > 0) await flagConveyor("shield");
    if (level > Number(previous ?? 0))
      await notify(
        `Qalqon · @${channel} · post #${post.post_id}: bir soatda kamida ${delta} ko‘rish o‘sishi.`,
      );
    await db.from("dashboard_events").insert({
      kind: "post_view",
      payload: { ...post, channel, delta_min: first ? delta : null, alert_level: level },
    });
  }
  await db
    .from("dashboard_events")
    .delete()
    .eq("kind", "post_view")
    .lt("created_at", new Date(Date.now() - 86400000).toISOString());
  return posts;
}
async function savePart(name: PartName, lines: string[], data?: Record<string, unknown>) {
  const part: StoredPart = { at: Date.now(), lines, ...(data ? { data } : {}) };
  await putMarker(`radar_part:${name}`, JSON.stringify(part));
  return part;
}
async function readParts() {
  const { data } = await db.from("radar_state").select("key,value").in("key", REPORT_PARTS.map((p) => `radar_part:${p}`));
  const parts: Partial<Record<PartName, StoredPart | null>> = {};
  for (const row of data ?? []) parts[row.key.slice("radar_part:".length) as PartName] = parsePart(clean(row.value));
  return parts;
}

export async function runRadar() {
  const now = Date.now();
  await putMarker("radar_last_run_at", new Date(now).toISOString());
  const { data: s } = await db.from("dashboard_settings").select("*").eq("id", 1).single();
  if (!s) return;
  const monitorTask = s.view_monitor_enabled
    ? (async () => {
        try {
          await monitorPosts(s.channel);
          try {
            await viewAttackShield(s.channel);
          } catch (e) {
            await log(e instanceof Error ? e.message : "Begona ko‘rish tekshiruvi bajarilmadi.");
          }
        } catch (e) {
          await log(e instanceof Error ? e.message : "Post kuzatuvi bajarilmadi.");
        }
      })()
    : Promise.resolve();
  // Each hourly part is saved the moment it finishes; any part cut off by the scheduler
  // is retried on the next 15-minute run instead of waiting a whole hour.
  const parts = await readParts();
  const due = (name: PartName) => !doneThisHour(parts[name], now);
  const phase1: Promise<unknown>[] = [monitorTask];
  if (due("providers")) phase1.push((async () => {
    const balances: Record<string, number> = {};
    const lines: string[] = [];
    await Promise.all(PROVIDERS.map(async (provider) => {
      try {
        const balance = await providerRequest(provider, "balance");
        const amount = Number(balance.balance);
        if (!Number.isFinite(amount) || !/^[A-Z]{3}$/.test(balance.currency ?? "")) throw new Error("Balans javobi noto‘g‘ri.");
        await db.from("dashboard_events").insert({ kind: "balance", payload: { provider, amount, currency: String(balance.currency) } });
        balances[provider] = amount;
      } catch (e) {
        lines.push(`${providerLabels[provider]}: ulanish tekshirilmadi.`);
        await log(e instanceof Error ? e.message : "Provayder tekshiruvi bajarilmadi.");
      }
    }));
    parts.providers = await savePart("providers", lines, { balances });
    await within(checkBalanceAlert(balances as Partial<Record<DashboardProvider, number>>), undefined, 1500).catch(() => undefined);
    await within(checkOrderStatuses(), undefined, 2000).catch(() => undefined);
  })());
  if (s.channel && due("members")) phase1.push((async () => {
    try {
      const count = await telegramCall("getChatMemberCount", { chat_id: `@${s.channel}` });
      const { data: history } = await db.from("dashboard_events").select("*").eq("kind", "member_count")
        .gte("created_at", new Date(now - 3600000).toISOString()).order("created_at", { ascending: true }).limit(10);
      const old = history?.find((e) => (e.payload as Data).channel === s.channel);
      const lost = old ? Number((old.payload as Data).count) - count : 0;
      await db.from("dashboard_events").insert({ kind: "member_count", payload: { channel: s.channel, count } });
      await db.from("dashboard_settings").update({ current_subscribers: count }).eq("id", 1);
      parts.members = await savePart("members", [`👥 @${s.channel}: ${count} a’zo.`]);
      if (lost >= 300) {
        await notify(`@${s.channel}: bir soatda ${lost} a’zo kamaydi.`);
        await flagConveyor("boost");
        await refillRecent();
      }
    } catch {
      await log("Kanal a’zolari o‘lchanmadi.");
    }
  })());
  if (due("news")) phase1.push((async () => {
    const lines: string[] = [];
    await Promise.all((["blog", "bot_api"] as const).map(async (kind) => {
      try {
        const url = kind === "blog" ? "https://telegram.org/blog/" : "https://core.telegram.org/bots/api-changelog";
        const response = await fetch(url, { signal: AbortSignal.timeout(2500) });
        if (!response.ok) throw new Error();
        const html = await response.text();
        const value = kind === "blog"
          ? [...html.matchAll(/<a\s[^>]*href="(\/blog\/[^"]+)"/g)].map((m) => m[1] ?? "").find((h) => h !== "/blog/" && h !== "/blog")
          : html.match(/Bot API (\d+\.\d+)/)?.[1];
        if (!value) return;
        const old = await marker(`official_${kind}`, value);
        if (old && old !== value) {
          await putMarker("competitor_boost_until", String(Date.now() + 48 * 3600000));
          await notify(`Telegram ${kind === "blog" ? "blogi" : "Bot API"} yangilandi: ${value}`);
        }
      } catch {
        lines.push(`Telegram ${kind === "blog" ? "blogi" : "Bot API"} tekshirilmadi.`);
      }
    }));
    parts.news = await savePart("news", lines);
  })());
  if (due("competitors")) phase1.push((async () => {
    try {
      const tracked = await trackCompetitors(s.channel);
      parts.competitors = await savePart("competitors", tracked.lines, { rotating: tracked.rotating, change: tracked.change });
    } catch (e) {
      await log(e instanceof Error ? e.message : "Raqobatchilar o‘lchanmadi.");
    }
  })());
  await Promise.allSettled(phase1);
  const phase2: Promise<unknown>[] = [];
  if (due("rotation")) phase2.push((async () => {
    const c = doneThisHour(parts.competitors, now) ? parts.competitors?.data : undefined;
    const lines = await rotationSummary(s.channel, c?.["rotating"] === true, String(c?.["change"] ?? ""));
    await savePart("rotation", lines);
  })().catch((e) => log(e instanceof Error ? e.message : "Aylanma hisobi bajarilmadi.")));
  if (due("activity")) phase2.push(activityShield(s.channel).then((lines) => savePart("activity", lines))
    .catch((e) => log(e instanceof Error ? e.message : "Faollik nazorati bajarilmadi.")));
  if (s.enabled && due("demo")) phase2.push(demoPlan(s).then(() => savePart("demo", []))
    .catch(() => log("Demo reja hisoblanmadi.")));
  await Promise.allSettled(phase2);
  const after = await readParts();
  if (REPORT_PARTS.every((p) => doneThisHour(after[p], now) || (p === "members" && !s.channel) || (p === "demo" && !s.enabled))) {
    await putMarker("radar_last_hourly_at", new Date().toISOString());
    await log("Soatlik radar tekshiruvi yakunlandi.");
  }
}

async function checkOrderStatuses() {
  const { data: orders } = await db.from("dashboard_events").select("*").eq("kind", "provider_order")
    .order("created_at", { ascending: false }).limit(100);
  await Promise.all(PROVIDERS.map(async (provider) => {
    const ids = [...new Set(orders?.filter((e) => (e.payload as Data).provider === provider)
      .map((e) => (e.payload as Data).order_id).filter((v): v is string => Boolean(v)))].slice(0, 6);
    const statuses = (await Promise.all(ids.map(async (id) => {
      try {
        const result = await providerRequest(provider, "status", { order: id });
        return { id, status: String(result.status ?? "Unknown") };
      } catch {
        return null;
      }
    }))).filter((x): x is { id: string; status: string } => !!x);
    const failed = statuses.filter((x) => ["canceled", "partial"].includes(x.status.toLowerCase())).length;
    if (statuses.length)
      await db.from("dashboard_events").insert(statuses.map(({ id, status }) => ({ kind: "provider_order", payload: { provider, order_id: id, status } })));
    const incident = await marker(`provider_incident:${provider}`, String(failed > 2));
    if (failed > 2 && incident !== "true") await notify(`${provider}: ${failed} ta buyurtmada Canceled / Partial holati.`);
  }));
}

async function demoPlan(s: { max_cap: number; min_subscribers: number; current_subscribers: number; multiplier: number }) {
  const date = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Tashkent", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
  await db.from("daily_demo").upsert({ date, quantity: 0 }, { onConflict: "date", ignoreDuplicates: true });
  const { data: usage } = await db.from("daily_demo").select("quantity").eq("date", date).single();
  const q = Math.min(
    Math.max(0, s.max_cap - (usage?.quantity ?? 0)),
    Math.ceil(Math.max(0, s.min_subscribers - s.current_subscribers - (usage?.quantity ?? 0)) * s.multiplier),
  );
  if (q > 0) {
    await db.from("daily_demo").update({ quantity: (usage?.quantity ?? 0) + q }).eq("date", date);
    await log(`Avtopilot demo rejasi: ${q} ta. Haqiqiy buyurtma yuborilmadi.`);
  }
}

export async function sendHourlyReport() {
  const started = Date.now();
  const hour = String(Math.floor(started / 3600000));
  const [{ data }, history, checks, search, parts] = await Promise.all([
    db.from("radar_state").select("key,value").in("key", ["conveyor_last_report", "conveyor_last_report_hour", "radar_last_sent_hour"]),
    within(readOrderHistory("1970-01-01T00:00:00.000Z"), null, 2500),
    pooledSettled(PROVIDERS, async (provider) => {
      const result = await providerRequest(provider, "balance");
      const amount = Number(result.balance);
      if (!Number.isFinite(amount) || !/^[A-Z]{3}$/.test(result.currency ?? "")) throw new Error("Balans noto‘g‘ri.");
      await db.from("dashboard_events").insert({ kind: "balance", payload: { provider, amount, currency: String(result.currency) } });
      return `${providerLabels[provider]} ${amount.toFixed(2)} ${result.currency}`;
    }),
    within((async () => {
      const snapshot = await readSearchSnapshot();
      const { data: settings } = await db.from("dashboard_settings").select("channel").eq("id", 1).maybeSingle();
      return { snapshot, rank: observedRank(snapshot, settings?.channel ?? "", started) };
    })(), null, 2500),
    within(readParts(), {} as Partial<Record<PartName, StoredPart | null>>, 2500),
  ]);
  const values = Object.fromEntries((data ?? []).map((row) => [row.key, clean(row.value)]));
  if (values["radar_last_sent_hour"] === hour) return;
  const totals = history ? farmPremiumTotals(history.map((o) => ({ ...(o.payload as object), at: Date.parse(o.created_at) })), started) : null;
  const header = ["Johon Sayt · Soatlik hisobot",
    `🌐 Global qidiruv: ${search?.rank ? `#${search.rank}` : "Top-10 o‘rni tasdiqlanmagan"} (akkaunt kuzatuvi)`,
    totals ? `⭐️ Jami yuborilgan Premium: ${totals.sent} | 48s+ pishgan: ${totals.mature} | Pishmoqda: ${totals.maturing} (buyurtma yoshi hisobi)` : "⭐️ Premium tarixi o‘qilmadi (0 deb hisoblanmadi).",
    `💰 ${checks.map((r, i) => r.status === "fulfilled" ? r.value : `${providerLabels[PROVIDERS[i] ?? "telekart"]}: tekshirilmadi`).join(" | ")}`,
  ];
  const conveyor = values["conveyor_last_report_hour"] === hour ? (values["conveyor_last_report"] ?? "").split("\n") : ["Konveyer: ushbu soat natijasi hali tayyor emas."];
  const text = compactReport([...header, ...reportBody(parts, started), "🚚 Konveyer", ...conveyor, "Soatlik Tizim Holati: hisobot tayyorlandi."]);
  await telegramCall("sendMessage", { text });
  await Promise.all([putMarker("radar_last_report_sent_at", new Date().toISOString()), putMarker("radar_last_sent_hour", hour)]);
}

async function checkBalanceAlert(balances: Partial<Record<DashboardProvider, number>>) {
  const known = Object.entries(balances).filter(([p]) => p === "telekart" || p === "soc-proof") as ["telekart" | "soc-proof", number][];
  if (!known.length) return;
  const low = known.some(([p, a]) => isLow(p, a));
  const { data } = await db.from("radar_state").select("key,value").in("key", ["balance_alert_low", "balance_alert_sent_at"]);
  const m = Object.fromEntries((data ?? []).map((r) => [r.key, clean(r.value)]));
  const send = shouldSendBalanceAlert(low, { wasLow: m["balance_alert_low"] === "true", lastSentAt: Number(m["balance_alert_sent_at"] ?? 0) }, Date.now());
  await putMarker("balance_alert_low", String(low));
  if (!send) return;
  const fmt = (v?: number) => (v === undefined ? "noma’lum" : v.toFixed(2));
  const text = balanceAlertText(fmt(balances.telekart), fmt(balances["soc-proof"]));
  await log(text);
  await telegramCall("sendMessage", { text, reply_markup: balanceAlertMarkup });
  await putMarker("balance_alert_sent_at", String(Date.now()));
}

async function trackCompetitors(ourChannel: string) {
  const now = Date.now();
  const measured = await Promise.all(COMPETITORS.map(async (channel) => {
    const count = await readPublicCompetitorCount(channel);
    return count === null ? null : { channel, count };
  }));
  const current = measured.filter((m): m is { channel: (typeof COMPETITORS)[number]; count: number } => !!m && m.count > 0);
  const { data: hist } = await db.from("dashboard_events").select("payload,created_at").in("kind", ["competitor_count", "member_count"])
    .gte("created_at", new Date(now - 26 * 3600000).toISOString()).order("created_at", { ascending: true }).limit(1000);
  const history: Sample[] = (hist ?? []).map((h) => {
    const p = h.payload as { channel?: string; count?: number };
    return { channel: String(p.channel ?? ""), count: Number(p.count ?? 0), at: Date.parse(h.created_at) };
  });
  const rows = competitorRows(current, history, now);
  const { rotating } = globalRotation(rows);
  if (rotating) await putMarker("competitor_boost_until", String(now + 48 * 3600000));
  const ours = history.filter((h) => h.channel === ourChannel);
  const ourDaily = ours.length > 1 ? (ours.at(-1)?.count ?? 0) - (ours[0]?.count ?? 0) : 0;
  const leaderDaily = rows.find((r) => r.channel === LEADER)?.delta24h ?? null;
  await putMarker("competitor_speed_factor", String(monopolyFactor(leaderDaily, ourDaily)));
  await db.from("dashboard_events").insert([
    ...current.map((c) => ({ kind: "competitor_count", payload: { ...c, source: "public_web" } })),
    { kind: "competitor_snapshot", payload: { rows, rotating, source: "public_web" } },
  ]);
  const missing = COMPETITORS.length - current.length;
  const leader = rows.find((r) => r.channel === LEADER);
  const change = leader ? `${LEADER} 24 soatda ${leader.delta24h ?? "—"}, 1 soatda ${leader.delta1h ?? "—"}` : "raqobatchilar soni keskin o‘zgardi";
  return { rotating, change, lines: [...competitorReport(rows, rotating), ...(missing ? [`${missing} ta raqobatchi o‘lchanmadi.`] : [])] };
}

async function rotationSummary(channel: string, competitorRotating: boolean, competitorChange: string) {
  const now = Date.now();
  const [{ data: orders }, { data: ranks }, { data: state }] = await Promise.all([
    readOrderHistory(new Date(now - 46 * 86400000).toISOString()).then((data) => ({ data })),
    db.from("dashboard_events").select("payload").eq("kind", "rank").order("created_at", { ascending: false }).limit(20),
    db.from("radar_state").select("key,value").in("key", ["rotation_active", "rotation_last_at", "conveyor_start_at", "rotation_freeze_until"]),
  ]);
  const m = Object.fromEntries((state ?? []).map((r) => [r.key, clean(r.value)]));
  const premium = activePremium((orders ?? []).map((o) => ({ ...(o.payload as object), at: Date.parse(o.created_at) })), now);
  const ours = (ranks ?? []).map((r) => r.payload as { channel?: string; rank?: number | null })
    .filter((r) => r.channel === channel && r.rank);
  const rankRose = ours.length >= 2 && Number(ours[0]?.rank) < Number(ours[1]?.rank);
  const rotating = competitorRotating || rankRose;
  const change = rankRose ? `qidiruvda #${ours[1]?.rank} → #${ours[0]?.rank}` : competitorChange || "o‘zgarish yo‘q";
  if (shouldSendRotationAlert(rotating, m["rotation_active"] === "true")) {
    const text = rotationAlertText(premium, change);
    await log(text);
    try {
      await telegramCall("sendMessage", { text });
    } catch {
      await log("Global aylanma xabari yuborilmadi.");
    }
  }
  const freezeUntil = Number(m["rotation_freeze_until"] ?? 0);
  if (shouldSendRotationAlert(rotating, m["rotation_active"] === "true")) {
    await putMarker("rotation_freeze_until", String(now + FREEZE_MS));
    await runSearchDiagnostic(channel).catch(() => log("Qidiruv diagnostikasi bajarilmadi."));
    await notify("❄️ AYLANMA PAUZASI: 3 soatga obunachi va Premium pauza. Faqat UZ Search (751, 752, 8312) ishlaydi.");
  } else if (freezeUntil && freezeUntil <= now) {
    await putMarker("rotation_freeze_until", "0");
    await notify("✅ Pauza tugadi: 3 soat o‘tdi, avtopilot avtomatik davom etmoqda.");
  }
  await putMarker("rotation_active", String(rotating));
  const last = rotating ? now : Number(m["rotation_last_at"] ?? 0);
  if (rotating) await putMarker("rotation_last_at", String(now));
  const events = (orders ?? []).map((o) => ({ ...(o.payload as object), at: Date.parse(o.created_at) }));
  const frozen = Number(clean((await db.from("radar_state").select("value").eq("key", "rotation_freeze_until").maybeSingle()).data?.value)) > now;
  return [
    ...summaryLines(rotationLabel(rotating, last, now), premium, hoursSinceStart(m["conveyor_start_at"] ?? "", now)),
    premiumSplitLine(premiumSplit(events, now)),
    ...(frozen ? ["❄️ Muzlatish faol: obunachi/Premium pauza, faqat UZ Search ishlayapti"] : []),
  ];
}

async function activityShield(channel: string) {
  const now = Date.now();
  const since = new Date(now - 24 * 3600000).toISOString();
  const [{ data: orders }, { data: members }, { data: views }, { data: st }] = await Promise.all([
    db.from("dashboard_events").select("payload").eq("kind", "provider_order").gte("created_at", since).limit(1000),
    db.from("dashboard_events").select("payload").eq("kind", "member_count").gte("created_at", since).order("created_at", { ascending: true }).limit(500),
    db.from("dashboard_events").select("payload").eq("kind", "post_view").gte("created_at", since).order("created_at", { ascending: true }).limit(1000),
    db.from("radar_state").select("key,value").in("key", ["activity_refilling", "rotation_last_at", "conveyor_start_at", "conveyor_post_1", "conveyor_post_2"]),
  ]);
  const m = Object.fromEntries((st ?? []).map((r) => [r.key, clean(r.value)]));
  // Orders older than ~2h have had time to deliver; count each order once.
  const seen = new Set<string>();
  let sentSubs = 0, sentViews = 0;
  for (const o of orders ?? []) {
    const p = o.payload as { provider?: string; order_id?: string; service?: string; quantity?: number; status?: string };
    if (!p.order_id || !p.quantity || seen.has(orderIdentity(p))) continue;
    seen.add(orderIdentity(p));
    if (String(p.status ?? "").toLowerCase().includes("cancel")) continue;
    if (["751", "752", "8312"].includes(p.service ?? "")) sentViews += p.quantity;
    else sentSubs += p.quantity;
  }
  const mine = (members ?? []).map((e) => e.payload as Data).filter((d) => d.channel === channel);
  const gainedSubs = mine.length > 1 ? Number(mine.at(-1)?.count) - Number(mine[0]?.count) : sentSubs;
  const ids = [m["conveyor_post_1"], m["conveyor_post_2"]].map((l) => String(l ?? "").split("/").pop());
  let gainedViews = 0;
  for (const id of ids) {
    const rows = (views ?? []).map((e) => e.payload as Data).filter((d) => d.channel === channel && String(d.post_id) === id);
    if (rows.length > 1) gainedViews += Math.max(0, Number((rows.at(-1) as Record<string, unknown>)["lower"]) - Number(rows[0]?.upper));
    else gainedViews += sentViews / 2; // not enough history yet: do not raise a false alarm
  }
  const check = activityCheck({ sentSubs, gainedSubs, sentViews, gainedViews });
  const was = m["activity_refilling"] === "true";
  await putMarker("activity_refilling", String(check.low));
  if (check.low && !was) {
    await notify(activityAlertText(check.lost));
    await refillRecent();
  }
  const last = Number(m["rotation_last_at"] ?? 0) || Date.parse(m["conveyor_start_at"] ?? "") || 0;
  const prep = preRotation(last, now);
  const prepWas = clean((await db.from("radar_state").select("value").eq("key", "pre_rotation_active").maybeSingle()).data?.value) === "true";
  await putMarker("pre_rotation_active", String(prep.active));
  await putMarker("premium_bake_active", String(prep.premiumBake));
  if (prep.active && !prepWas) await notify("⏳ GLOBAL AYLANMAGA TAYYORGARLIK BOSHLANDI (24 SOAT QOLDI). UZ Search (751, 752) 1.35x ga ko‘tarildi.");
  const major = Number(clean((await db.from("radar_state").select("value").eq("key", "rotation_major_at").maybeSingle()).data?.value)) || MAJOR_ANCHOR;
  const bigBake = majorPrebake(major, now);
  const wave2 = secondWaveReady(Number(m["rotation_last_at"] ?? 0), now);
  const { data: prem } = await db.from("dashboard_events").select("payload,created_at").eq("kind", "provider_order")
    .gte("created_at", new Date(now - 45 * 86400000).toISOString()).limit(2000);
  const active = activePremium((prem ?? []).map((r) => ({ ...(r.payload as object), at: Date.parse(r.created_at) })), now);
  const floor = premiumFloorFactor(active);
  await Promise.all([
    putMarker("cycle_boost_active", String(bigBake || wave2)),
    putMarker("premium_floor_factor", String(floor)),
  ]);
  const lines = shieldLines(check.low, prep);
  lines.push(cycleLine(major, now));
  if (bigBake) lines.push("🔥 Katta global aylanma oynasi: Premium + UZ Search 1.35x tayyorgarlik");
  if (wave2) lines.push("🔁 2-mustahkamlovchi aylanma kutilmoqda (50–57 soat): 1.35x tayyor holat");
  if (floor > 1) lines.push(`⭐️ Faol Premium ${active} < 60,000: Premium ulushi 1.25x`);
  return lines;
}

async function viewAttackShield(channel: string) {
  const now = Date.now();
  const H = 3600000;
  const [{ data: views }, { data: orders }, { data: st }] = await Promise.all([
    db.from("dashboard_events").select("payload,created_at").eq("kind", "post_view").gte("created_at", new Date(now - 24 * H).toISOString()).order("created_at", { ascending: true }).limit(2000),
    db.from("dashboard_events").select("payload,created_at").eq("kind", "provider_order").gte("created_at", new Date(now - 26 * H).toISOString()).limit(2000),
    db.from("radar_state").select("key,value").in("key", ["conveyor_post_1", "conveyor_post_2", "backup_post_text", "foreign_shield_until"]),
  ]);
  const m = Object.fromEntries((st ?? []).map((r) => [r.key, clean(r.value)]));
  const slots = [["conveyor_post_1", m["conveyor_post_1"] ?? ""], ["conveyor_post_2", m["conveyor_post_2"] ?? ""]] as const;
  // Our orders deliver over time, so a wider window of our sends is subtracted (conservative).
  const sentTo = (link: string, sinceMs: number) => {
    const seen = new Set<string>();
    let n = 0;
    for (const o of orders ?? []) {
      const p = o.payload as { provider?: string; order_id?: string; quantity?: number; link?: string; service?: string };
      if (p.link !== link || !p.order_id || !["751", "752", "8312"].includes(p.service ?? "") || seen.has(orderIdentity(p)) || Date.parse(o.created_at) < now - sinceMs) continue;
      seen.add(orderIdentity(p));
      n += p.quantity ?? 0;
    }
    return n;
  };
  const growth = (postId: string, sinceMs: number) => {
    const rows = (views ?? []).filter((e) => Date.parse(e.created_at) >= now - sinceMs)
      .map((e) => e.payload as Data).filter((d) => d.channel === channel && String(d.post_id) === postId);
    return rows.length > 1 ? Number((rows.at(-1) as Record<string, unknown>)["lower"]) - Number(rows[0]?.upper) : 0;
  };
  let foreignHour = 0;
  for (const [slot, link] of slots) {
    const id = postIdOf(link);
    if (!id) continue;
    const f1 = foreignViews(growth(String(id), H), sentTo(link, 3 * H));
    const f24 = foreignViews(growth(String(id), 24 * H), sentTo(link, 26 * H));
    foreignHour += f1;
    if (counterShieldNeeded(f1)) {
      // Once per post/hour. Queue only; radar never spends provider balances.
      const key = `counter_pending:${Math.floor(now / H)}:${id}`;
      const { error } = await db.from("radar_state").insert({ key, value: JSON.stringify({ link, sent: [], detectedAt: now }) });
      if (!error) await notify(`🛡️ Post /${id}: +${f1} ortiqcha ko‘rish. Keyingi konveyerda 8312 +2000 va 751 +2000 rejalashtirildi (GEO tasdiqlanmagan).`);
    }
    // Auto-swap (delete + repost) disabled at the owner's request; only the 3.0x wash runs.
    void slot; void f24;
  }
  if (attackDecision(foreignHour, 0).shield && Number(m["foreign_shield_until"] ?? 0) <= now) {
    await putMarker("foreign_shield_until", String(now + FOREIGN_SHIELD_MS));
    await notify(`⚠️ BEGONA PROSMOTR HUJUMI: 1 soatda +${foreignHour} ta begona ko‘rish. 6 soatga UZ Search (751, 752) 3.0x yuvish yoqildi.`);
  }
}


/** Resolve with `fallback` if `p` is slower than `ms`, so the hourly report is always saved. */
function within<T>(p: Promise<T>, fallback: T, ms = 1000): Promise<T> {
  return Promise.race([p, new Promise<T>((r) => setTimeout(() => r(fallback), ms))]);
}

/** Search diagnostic: run on every rotation transition or from the panel button. */
export async function runSearchDiagnostic(channel: string) {
  const { countContent, diagnose, diagnosticText, DIAG_BOOST_MS } = await import("./search-diagnostic");
  const now = Date.now();
  const day = new Date(now - 26 * 3600000).toISOString();
  const [{ data: orders }, { data: members }, { data: comps }, { data: s }] = await Promise.all([
    readOrderHistory(new Date(now - 46 * 86400000).toISOString()).then((data) => ({ data })),
    db.from("dashboard_events").select("payload,created_at").eq("kind", "member_count").gte("created_at", day).order("created_at", { ascending: true }).limit(500),
    db.from("dashboard_events").select("payload,created_at").eq("kind", "competitor_count").gte("created_at", day).order("created_at", { ascending: true }).limit(2000),
    db.from("dashboard_settings").select("current_subscribers").eq("id", 1).maybeSingle(),
  ]);
  const events = (orders ?? []).map((o) => ({ ...(o.payload as object), at: Date.parse(o.created_at) }));
  const split = premiumSplit(events, now);
  const seen = new Set<string>();
  let clicks7d = 0;
  for (const e of events as { provider?: string; order_id?: string; service?: string; quantity?: number; at: number }[]) {
    if (!e.order_id || seen.has(orderIdentity(e)) || now - e.at > 7 * 86400000) continue;
    seen.add(orderIdentity(e));
    if (["751", "752", "8312"].includes(e.service ?? "") && e.quantity) clicks7d += e.quantity;
  }
  const mine = (members ?? []).map((m) => m.payload as Data).filter((d) => d.channel === channel);
  const subscribers = Number(mine.at(-1)?.count ?? s?.current_subscribers ?? 0);
  const ourDaily = mine.length > 1 ? Number(mine.at(-1)?.count) - Number(mine[0]?.count) : 0;
  const lead = (comps ?? []).map((c) => c.payload as Data).filter((d) => d.channel === LEADER);
  const leaderDaily = lead.length > 1 ? Number(lead.at(-1)?.count) - Number(lead[0]?.count) : null;
  let content = { apk: 0, links: 0 };
  try {
    const r = await fetch(`https://t.me/s/${channel}`, { signal: AbortSignal.timeout(3000) });
    if (r.ok) content = countContent((await r.text()).slice(0, 3 * 1024 * 1024));
  } catch { /* page unavailable: content check skipped */ }
  const input = { mature: split.mature, maturing: split.maturing, clicks7d, subscribers, leaderDaily, ourDaily, apkFiles: content.apk, externalLinks: content.links };
  const result = diagnose(input);
  const until = String(now + DIAG_BOOST_MS);
  await Promise.all([
    putMarker("diag_search_until", result.boostSearch ? until : "0"),
    putMarker("diag_premium_until", result.boostPremium ? until : "0"),
  ]);
  const text = diagnosticText(input, result.findings);
  await db.from("dashboard_events").insert({ kind: "search_diagnostic", payload: { ...input, findings: result.findings.map((f) => f.text) } });
  await notify(text);
  return { text, findings: result.findings.map((f) => f.text) };
}
