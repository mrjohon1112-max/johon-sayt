import { SMM_RETIRED } from "./ads";
import { supabaseAdmin as db } from "@/integrations/supabase/client.server";
import { providerRequest, telegramCall } from "./dashboard-provider.server";
import {
  conveyorGateOpen,
  conveyorOrderLink,
  DEFAULT_POST_1,
  DEFAULT_POST_2,
  scheduledTarget,
  dailyTarget,

  hourStep,
  missedHours,
  rampDay,
  rampServices,
  selectPostLinks,
} from "./dashboard-ramp";
import { shieldQuantity } from "./activity-shield";
import { DEFAULT_BACKUP_POST_TEXT } from "./swap-shield";
import { LEADER } from "./competitors";
import { providerLabels, PROVIDERS, type DashboardProvider } from "./dashboard-providers";
import { allocateViews, elapsedScheduledHours, sentViewsByPost, COUNTER_QUANTITY, type SentEvent } from "./multi-farm";
import { submitFarmOrder } from "./dashboard-orders.server";
import { ProviderRefusal } from "./dashboard-provider.server";
import { readOrderHistory } from "./dashboard-events.server";
import { isFrozen } from "./premium-pool";
import { lockMultiplier, monopolyStatusLine, pacedDaily, viewFloorDaily } from "./monopoly";
import { evaluateRank, initialRankState, rankReportLines, scaleQuantity, type RankState } from "./global-rank";
import { premiumPackages, topOneDailyTargets } from "./top-one";
import { pooledSettled } from "./async-pool";
import { readSearchSnapshot } from "./search-radar.server";
import { observedRank } from "./top-one";
import { carryCap, economyMode, modeDaily, modeLines, type EconomyMode } from "./economy-mode";

const tashkentDate = (value = new Date()) =>
  new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tashkent",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(value);
const today = () => tashkentDate();

export async function readConveyor() {
  const { data } = await db.from("radar_state").select("key,value").or("key.like.conveyor%,key.eq.backup_post_text");
  const m = Object.fromEntries((data ?? []).map((r) => [r.key, clean(r.value)]));
  const startAt = m["conveyor_start_at"] ?? "";
  const start = startAt && Number.isFinite(Date.parse(startAt))
    ? tashkentDate(new Date(startAt))
    : m["conveyor_start"] ?? "";
  return {
    enabled: m["conveyor_enabled"] === "true",
    live: m["conveyor_live"] === "true",
    rampEnabled: m["conveyor_ramp"] !== "false",
    autoPosts: m["conveyor_auto_posts"] !== "false",
    monopoly: m["conveyor_monopoly"] === "true",
    mode: economyMode(m["conveyor_mode"]),
    backupPostText: m["backup_post_text"] || DEFAULT_BACKUP_POST_TEXT,
    link: m["conveyor_link"] ?? "",
    postLink1: m["conveyor_post_1"] || DEFAULT_POST_1,
    postLink2: m["conveyor_post_2"] || DEFAULT_POST_2,
    postsDate: m["conveyor_posts_date"] ?? "",
    startAt,
    start,
    day: start ? rampDay(start, today()) : 0,
    boost: m["conveyor_boost"] === "true",
    shield: m["conveyor_shield"] === "true",
    services: rampServices.map((s) => ({
      id: s.id,
      name: s.name,
      provider: s.provider,
      acc: Number(m[`conveyor_acc:${s.id}`] ?? 0),
      total: Number(m[`conveyor_total:${s.id}`] ?? 0),
      cap: s.cap ?? null,
    })),
  };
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
async function put(key: string, value: string) {
  const { error } = await db.from("radar_state").upsert({ key, value });
  if (error) throw new Error(`Holat saqlanmadi: ${error.message}`);
}
export async function setConveyor(input: {
  enabled: boolean;
  live: boolean;
  rampEnabled: boolean;
  autoPosts: boolean;
  monopoly?: boolean | undefined;
  mode?: EconomyMode | undefined;
  backupPostText?: string | undefined;
  link: string;
  postLink1: string;
  postLink2: string;
  startAt: string;
}) {
  const current = await readConveyor();
  await put("conveyor_link", input.link);
  await put("conveyor_post_1", input.postLink1);
  await put("conveyor_post_2", input.postLink2);
  await put("conveyor_enabled", String(input.enabled));
  await put("conveyor_live", String(input.live));
  await put("conveyor_ramp", String(input.rampEnabled));
  await put("conveyor_auto_posts", String(input.autoPosts));
  if (input.backupPostText !== undefined) await put("backup_post_text", input.backupPostText);
  if (input.monopoly !== undefined) await put("conveyor_monopoly", String(input.monopoly));
  if (input.mode !== undefined) {
    // A new mode starts from empty accumulators: an old backlog must never leave as one spike.
    if (input.mode !== current.mode) await Promise.all(rampServices.map((s) => put(`conveyor_acc:${s.id}`, "0")));
    await put("conveyor_mode", input.mode);
  }
  await put("conveyor_start_at", input.startAt);
  if (input.startAt) {
    await put("conveyor_start", tashkentDate(new Date(input.startAt)));
  } else if (
    input.enabled &&
    (!current.start || (current.startAt && Date.parse(current.startAt) > Date.now()))
  ) {
    await put("conveyor_start", today());
  }
}
export async function flagConveyor(flag: "boost" | "shield") {
  await put(`conveyor_${flag}`, "true");
}
export async function syncConveyorPosts(
  channel: string,
  posts: { post_id: string }[],
) {
  const c = await readConveyor();
  if (!c.autoPosts || posts.length < 2) return false;
  const { post1: postLink1, post2: postLink2 } = selectPostLinks(
    { post1: c.postLink1, post2: c.postLink2 },
    posts.map((post) => `https://t.me/${channel}/${post.post_id}`),
  );
  if (c.postLink1 === postLink1 && c.postLink2 === postLink2 && c.postsDate === today()) return false;
  await put("conveyor_post_1", postLink1);
  await put("conveyor_post_2", postLink2);
  await put("conveyor_posts_date", today());
  await db.from("dashboard_events").insert({
    kind: "log",
    payload: { message: `Post havolalari avtomatik yangilandi: ${posts[0]?.post_id}, ${posts[1]?.post_id}.` },
  });
  return true;
}
export async function runConveyor(report: string[], backlogOnly = false) {
  if (SMM_RETIRED) { report.push("SMM konveyeri to‘xtatilgan: buyurtma yuborilmaydi."); return; }
  const token = crypto.randomUUID();
  const { data: claimed, error } = await db.rpc("claim_conveyor_lease", { p_token: token });
  if (error) throw new Error("Konveyer qulfi tekshirilmadi.");
  if (!claimed) { report.push("Konveyer: boshqa sikl ishlamoqda."); return; }
  try { await runConveyorLocked(report, backlogOnly); }
  finally { await db.rpc("release_conveyor_lease", { p_token: token }); }
}
async function runConveyorLocked(report: string[], backlogOnly: boolean) {
  const deadline = Date.now() + 8000;
  const c = await readConveyor();
  if (!c.enabled || !c.link) return;
  if (!conveyorGateOpen(c.startAt, new Date())) {
    report.push(`Konveyer · boshlanish vaqti kutilmoqda: ${c.startAt}.`);
    return;
  }
  if (!c.live) {
    report.push("Konveyer · DEMO rejim. Haqiqiy buyurtma yuborilmadi.");
    return;
  }
  const day = c.rampEnabled ? c.day : 1;
  const lines = [`Konveyer · ${day}-kun${c.rampEnabled ? "" : " · avto-o‘sish o‘chiq"}`];
  const missingViewLinks = !c.postLink1 || !c.postLink2;
  if (missingViewLinks) lines.push("Ko‘rish xizmatlari: ikki ochiq post havolasi kutilmoqda.");
  const rank = await evaluateGlobalRank();
  const mono = await monopolyContext();
  const topOne = c.monopoly && rank.info.currentRank === 1;
  rank.info.multiplier = lockMultiplier(c.monopoly, rank.info.multiplier, mono.rotating);
  // Strict schedule: boosts only during an emergency (Telegram update / competitor surge / 48h shield).
  const emergency = mono.rotating || rank.info.boostActive;
  if (!emergency) {
    rank.info.multiplier = 1;
    rank.info.modeLabel = "QAT'IY JADVAL (favqulodda holat yo‘q)";
  }
  if (c.monopoly) rank.info.modeLabel = mono.rotating ? "MONOPOLIYA QULFI · 1.35x (global aylanma)" : "MONOPOLIYA QULFI · 1.15x";
  lines.push(...rank.lines.slice(0, 2), `⚡ Rejim: ${rank.info.modeLabel} -> ${rank.info.multiplier}x`);
  const plan = (id: string) => { const service = rampServices.find((s) => s.id === id); return service ? scheduledTarget(service, day, Date.now()) : 0; };
  const boostOn = c.monopoly && emergency;
  const pace201 = boostOn ? pacedDaily(plan("201"), mono.leaderDaily) : { daily: plan("201"), paced: false };
  const pace751 = boostOn ? pacedDaily(plan("751"), mono.leaderDaily) : { daily: plan("751"), paced: false };
  const daily751 = boostOn ? viewFloorDaily(pace751.daily, plan("752"), mono.subscribers) : pace751.daily;
  const overrides: Record<string, { daily: number; paced: boolean }> = {
    "201": pace201,
    "751": { daily: daily751, paced: pace751.paced || daily751 > pace751.daily },
  };
  if (topOne) {
    const plans = Object.fromEntries(rampServices.map((s) => [s.id, plan(s.id)]));
    const paced = topOneDailyTargets(plans, mono.leaderDaily);
    for (const id of ["540", "5433", "1451", "751", "752", "8312"]) {
      const daily = paced[id] ?? 0;
      overrides[id] = { daily, paced: daily > (plans[id] ?? 0) };
    }
    lines.push("🔒 1-O‘RINNI USHLASH: UZ Premium + Search oqimi raqobatchi kunlik o‘sishining kamida 1.25x rejasida.");
  }
  if (c.monopoly) {
    lines.push(monopolyStatusLine(pace201.daily, mono.leaderDaily));
    lines.push(`Global aylanma radari: ${mono.rotating ? "AYLANMOQDA / YANGILANMOQDA" : "BARQAROR"}`);
    lines.push(`Jonli ko‘rishlar: UZ Search ${daily751}/kun + UZ Prem Search ${plan("752")}/kun (≥15% obunachi).`);
  }
  const flags = Object.fromEntries(((await db.from("radar_state").select("key,value").in("key", ["activity_refilling", "pre_rotation_active", "premium_bake_active", "rotation_freeze_until", "foreign_shield_until", "cycle_boost_active", "premium_floor_factor", "diag_search_until", "diag_premium_until"])).data ?? []).map((r) => [r.key, clean(r.value)]));
  const shield = emergency
    ? { refilling: flags["activity_refilling"] === "true", prep: flags["pre_rotation_active"] === "true", bake: flags["premium_bake_active"] === "true" }
    : { refilling: false, prep: false, bake: false };
  // Scheduled cycle readiness (big window pre-bake / second wave) runs even on ordinary days.
  if (flags["cycle_boost_active"] === "true") {
    shield.prep = true;
    shield.bake = true;
    lines.push("🔥 Aylanma sikli tayyorgarligi: Premium + UZ Search 1.35x.");
  }
  if (Number(flags["diag_search_until"] ?? 0) > Date.now()) {
    shield.prep = true;
    lines.push("🩺 Diagnostika: Search Click kam — UZ Search 1.35x.");
  }
  if (Number(flags["diag_premium_until"] ?? 0) > Date.now()) {
    shield.bake = true;
    lines.push("🩺 Diagnostika: raqobatchi ustun — Premium 1.35x.");
  }
  const premiumFloor = Number(flags["premium_floor_factor"] ?? 1) || 1;
  if (premiumFloor > 1) lines.push(`⭐️ Premium zaxirasi 60,000 dan kam: 1451/798 ${premiumFloor}x.`);
  const freezeUntil = Number(flags["rotation_freeze_until"] ?? 0);
  const foreignShield = Number(flags["foreign_shield_until"] ?? 0) > Date.now();
  if (foreignShield) lines.push("🧽 Begona prosmotr yuvish: UZ Search 3.0x (6 soat).");
  const frozenNow = freezeUntil > Date.now();
  if (frozenNow) lines.push("❄️ Aylanma muzlatish: obunachi va Premium pauza, faqat UZ Search ishlaydi.");
  if (shield.bake && !frozenNow) lines.push("🔥 72 soatlik pishirish: Premium 1.35x.");
  if (shield.refilling) lines.push("📊 Faollik pasaygan: UZ Search + Qidiruv Prem 1.35x to‘ldirilmoqda.");
  if (shield.prep) lines.push("⏳ Aylanma tayyorgarligi: UZ Search 1.35x.");
  // Economy mode: exact daily amounts only; multipliers, pacing and counter-orders are off.
  const economy = c.mode !== "off";
  const modeCtx = { rankOne: rank.info.currentRank === 1, rivalDaily: mono.rivalDaily };
  if (c.mode !== "off") {
    lines.length = 1;
    lines.push(...modeLines(c.mode, { ...modeCtx, rank: rank.info.currentRank }));
    if (frozenNow) lines.push("❄️ Aylanma pauzasi (3 soat): obunachi va Premium to‘xtatilgan, faqat UZ Search ishlaydi.");
  }
  const nowHour = Math.floor(Date.now() / 3600000);
  const lastHour = Number(clean((await db.from("radar_state").select("value").eq("key", "conveyor_last_hour").maybeSingle()).data?.value)) || 0;
  if (!backlogOnly && lastHour === nowHour) { report.push("Konveyer: ushbu soat allaqachon bajarilgan."); return; }
  const hours = missedHours(lastHour, nowHour);
  if (hours > 1 && !backlogOnly) lines.push(`⏪ ${hours - 1} soat qoldig‘i qo‘shildi.`);
  const history = await readOrderHistory("1970-01-01T00:00:00.000Z");
  const viewsSent = sentViewsByPost(history.map((e) => ({ ...(e.payload as object), at: Date.parse(e.created_at) })) as SentEvent[]);
  const persistOrder = async (r: { provider: DashboardProvider; service: string; order: string; fallback: boolean }, quantity: number, link: string, source: string, counter = false) => {
    const { error } = await db.from("dashboard_events").insert({ kind: "provider_order", payload: {
      provider: r.provider, order_id: r.order, status: "Pending", service: r.service, quantity, link,
      ...(r.fallback ? { fallback_for: source } : {}), ...(counter ? { counter_shield: true } : {}),
    } });
    if (error) throw new Error("Yuborildi, ammo tarix saqlanmadi; qayta yuborish bloklandi.");
  };
  const results = await pooledSettled(rampServices, async (service) => {
    if (backlogOnly && service.id !== "295") return [];
    const eco = modeDaily(c.mode, service.id, modeCtx);
    if (eco === 0) return [];
    if (service.views && missingViewLinks) return [];
    if (isFrozen(service.id, freezeUntil, Date.now())) return [`${service.name}: muzlatilgan.`];
    const saved = c.services.find((s) => s.id === service.id);
    if (!saved) return [];
    const state = eco ? { ...saved, acc: Math.min(saved.acc, carryCap(eco, service.batch ?? service.min)) } : saved;
    const ov = overrides[service.id];
    const effectiveHours = backlogOnly ? 0 : elapsedScheduledHours(service, lastHour, nowHour);
    const daily = backlogOnly ? 0 : eco ?? ov?.daily ?? scheduledTarget(service, day, Date.now());
    const step = hourStep(service, day, state, { boost: !economy && emergency && c.boost, shield: !economy && Boolean((emergency && c.shield) || (foreignShield && service.views && service.provider === "soc-proof")), daily, hours: economy ? Math.min(3, effectiveHours || 1) : effectiveHours || 1 });
    const qtyBase = step.quantity > 0 ? (backlogOnly || economy || ov?.paced ? step.quantity : scaleQuantity(step.quantity, rank.info)) : 0;
    const floored = !economy && premiumFloor > 1 && (service.id === "1451" || service.id === "798") ? Math.round(qtyBase * premiumFloor) : qtyBase;
    const qty = economy ? floored : Math.min(shieldQuantity(floored, service.id, shield), Math.max(floored, 20000));
    if (qty === 0) { await put(`conveyor_acc:${service.id}`, String(step.acc)); return []; }
    const drip = premiumPackages(service, qty);
    const targets = service.views ? allocateViews(qty, c.postLink1, c.postLink2, viewsSent, service.min) : drip.packages.map((quantity) => ({ link: c.link, quantity }));
    // Reserve before awaiting, so parallel services share the same 50/50 ledger.
    for (const t of targets) if (service.views) viewsSent[t.link] = (viewsSent[t.link] ?? 0) + t.quantity;
    let failed = drip.remainder;
    const serviceLines: string[] = drip.remainder > 0 ? [`${service.name}: ${drip.remainder} tomchilatish qoldig‘i keyingi soatga saqlandi.`] : [];
    const attempts = await Promise.allSettled(targets.map(async (t) => {
      try {
        const result = await submitFarmOrder(service, t.link, t.quantity, deadline);
        await persistOrder(result, t.quantity, t.link, service.id);
        return `${providerLabels[result.provider]} ID ${result.service}: ${t.quantity} yuborildi${service.views ? ` → /${t.link.split("/").pop()}` : ""}${result.fallback ? ` (zaxira ${service.id})` : ""}`;
      } catch (error) {
        if (error instanceof ProviderRefusal) {
          failed += t.quantity;
          if (service.views) viewsSent[t.link] = Math.max(0, (viewsSent[t.link] ?? 0) - t.quantity);
          return `${service.name}: ${t.quantity} rad etildi — keyingi soatga saqlandi.`;
        }
        // Unknown paid request outcome: retain it separately, never auto-duplicate.
        await put(`conveyor_uncertain:${service.id}:${nowHour}:${t.link}`, JSON.stringify({ provider: service.provider, quantity: t.quantity, link: t.link }));
        return `${service.name}: ${t.quantity} javobi noaniq — takroriy to‘lov bloklandi.`;
      }
    }));
    for (const r of attempts) serviceLines.push(r.status === "fulfilled" ? r.value : `${service.name}: holat saqlanmadi.`);
    const baseUnsent = qty ? step.quantity * failed / qty : 0;
    await put(`conveyor_acc:${service.id}`, String(step.acc + baseUnsent));
    const successfulBase = step.quantity - baseUnsent;
    const total = state.total + successfulBase;
    await put(`conveyor_total:${service.id}`, String(service.cap && total >= service.cap ? total % service.cap : total));
    return serviceLines;
  });
  lines.push(...results.flatMap((r) => r.status === "fulfilled" ? r.value : ["Xizmat holati saqlanmadi; jurnalni tekshiring."]));
  // Radar only enqueues; all paid counter-orders use this same admin-stoppable conveyor.
  if (!backlogOnly && !economy) {
    const pending = (await db.from("radar_state").select("key,value").like("key", "counter_pending:%")).data ?? [];
    const counterResults = await pooledSettled(pending, async (row) => {
      let job: { link: string; sent?: string[]; uncertain?: string[] };
      try { job = JSON.parse(clean(row.value)); } catch { return; }
      const sent = job.sent ?? [];
      const uncertain = job.uncertain ?? [];
      const outcomes = await Promise.allSettled(["8312", "751"].filter((id) => !sent.includes(id) && !uncertain.includes(id)).map(async (id) => {
        const service = rampServices.find((s) => s.id === id);
        if (!service) return;
        try {
          const result = await submitFarmOrder(service, job.link, COUNTER_QUANTITY, deadline);
          await persistOrder(result, COUNTER_QUANTITY, job.link, id, true);
          sent.push(id);
          lines.push(`Qalqon ${providerLabels[result.provider]} ID ${id}: ${COUNTER_QUANTITY} yuborildi → /${job.link.split("/").pop()}`);
        } catch (error) {
          if (!(error instanceof ProviderRefusal)) uncertain.push(id);
          lines.push(`Qalqon ID ${id}: ${error instanceof ProviderRefusal ? "keyingi soatga saqlandi" : "javobi noaniq, takrorlash bloklandi"}.`);
        }
      }));
      void outcomes;
      if (sent.length === 2) await db.from("radar_state").delete().eq("key", row.key);
      else await put(row.key, JSON.stringify({ ...job, sent, uncertain }));
    });
    void counterResults;
  }
  if (!economy && emergency && c.boost) lines.push("Obunachi tushishi: 1.35x boost qo‘llandi.");
  if (!economy && emergency && c.shield) lines.push("Ko‘rish tebranishi: 3.0x qalqon qo‘llandi.");
  if (!backlogOnly) await put("conveyor_last_hour", String(nowHour));
  if (!backlogOnly) {
    await put("conveyor_boost", "false");
    await put("conveyor_shield", "false");
  }
  report.push(...lines);
}
export async function refillRecent() {
  if (SMM_RETIRED) return;
  const { data } = await db
    .from("dashboard_events")
    .select("payload")
    .eq("kind", "provider_order")
    .order("created_at", { ascending: false })
    .limit(10);
  for (const row of data ?? []) {
    const p = row.payload as { provider?: DashboardProvider; order_id?: string };
    if (!p.provider || !p.order_id || !PROVIDERS.includes(p.provider)) continue;
    try {
      await providerRequest(p.provider, "refill", { order: p.order_id });
    } catch {
      /* refill not available for this order */
    }
  }
  try {
    await telegramCall("sendMessage", { text: "Konveyer · so‘nggi buyurtmalar uchun refill so‘raldi." });
  } catch {
    /* ignore */
  }
}

async function evaluateGlobalRank() {
  const [{ data: row }, { data: s }, { data: orders }] = await Promise.all([
    db.from("radar_state").select("value").eq("key", "global_rank_state").maybeSingle(),
    db.from("dashboard_settings").select("current_subscribers").eq("id", 1).maybeSingle(),
    db.from("dashboard_events").select("payload").eq("kind", "provider_order").order("created_at", { ascending: false }).limit(10),
  ]);
  let prev: RankState = initialRankState;
  try {
    prev = { ...initialRankState, ...(JSON.parse(clean(row?.value)) as RankState) };
  } catch { /* first run */ }
  const [snapshot, settings] = await Promise.all([readSearchSnapshot(), db.from("dashboard_settings").select("channel").eq("id", 1).maybeSingle()]);
  const observed = observedRank(snapshot, settings.data?.channel ?? "", Date.now());
  const detected = snapshot ? observed ?? 0 : Number(clean((await db.from("radar_state").select("value").eq("key", "global_rank_detected").maybeSingle()).data?.value)) || 0;
  const members = Number(s?.current_subscribers ?? 0);
  const statuses = (orders ?? []).map((o) => String((o.payload as { status?: string }).status ?? ""));
  const extra = Object.fromEntries(((await db.from("radar_state").select("key,value").in("key", ["competitor_boost_until", "competitor_speed_factor"])).data ?? []).map((r) => [r.key, Number(clean(r.value))]));
  const { state, info } = evaluateRank(prev, { members, statuses, detectedRank: detected }, Date.now());
  if (snapshot && observed === null) { info.currentRank = 0; info.rank1Reached = false; }
  await put("global_rank_state", JSON.stringify(state));
  if ((extra["competitor_boost_until"] ?? 0) > Date.now() && info.multiplier < 1.35) {
    info.multiplier = 1.35;
    info.boostActive = true;
    info.modeLabel = "48 SOATLIK HIMOYA (1.35x) — raqobatchi/global aylanma";
  } else if (info.rank1Reached && !info.boostActive) {
    const f = extra["competitor_speed_factor"] ?? 1.15;
    if (f > info.multiplier) {
      info.multiplier = Math.round(f * 100) / 100;
      info.modeLabel = `1-O'RIN MONOPOLIYA (raqobatchidan +20%)`;
    }
  }
  return { info, lines: [...rankReportLines(info, members), ...(snapshot ? ["Qidiruv o‘rni: akkauntimizdagi eng yaxshi Top-10 kuzatuvi."] : [])] };
}

async function monopolyContext() {
  const [{ data: snap }, { data: s }, { data: m }] = await Promise.all([
    db.from("dashboard_events").select("payload").eq("kind", "competitor_snapshot").order("created_at", { ascending: false }).limit(1).maybeSingle(),
    db.from("dashboard_settings").select("current_subscribers").eq("id", 1).maybeSingle(),
    db.from("radar_state").select("value").eq("key", "competitor_boost_until").maybeSingle(),
  ]);
  const p = (snap?.payload ?? {}) as { rows?: { channel: string; delta24h: number | null }[]; rotating?: boolean };
  const leader = p.rows?.find((r) => r.channel === LEADER);
  const growth = (p.rows ?? []).map((r) => r.delta24h).filter((d): d is number => d !== null);
  return {
    rivalDaily: growth.length ? Math.max(...growth) : null,
    leaderDaily: leader?.delta24h ?? null,
    rotating: Boolean(p.rotating) || Number(clean(m?.value)) > Date.now(),
    subscribers: Number(s?.current_subscribers ?? 0),
  };
}
