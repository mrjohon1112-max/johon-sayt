// Read-only audit adapted from the supplied master engine. Never submits orders.
type Row = { payload: unknown; created_at: string };
type RecordRow = Record<string, unknown>;
const asRecord = (x: unknown): RecordRow | null =>
  x !== null && typeof x === "object" && !Array.isArray(x) ? x as RecordRow : null;

export const MASTER_DAILY_REFERENCE_USD = 65;
const TASHKENT_OFFSET = 5 * 3600000;

export function tashkentDayStart(now: number) {
  return new Date(Math.floor((now + TASHKENT_OFFSET) / 86400000) * 86400000 - TASHKENT_OFFSET).toISOString();
}

export function masterAudit(rows: Row[], channel: string, now: number) {
  const start = Date.parse(tashkentDayStart(now));
  const target = channel.replace(/^@/, "").toLowerCase();
  const orders = new Map<string, { status: string; channelMatch: boolean; submitted: boolean; cost: number | null }>();
  for (const row of [...rows].sort((a, b) => Date.parse(a.created_at) - Date.parse(b.created_at))) {
    const at = Date.parse(row.created_at);
    if (!Number.isFinite(at) || at < start || at > now) continue;
    const p = asRecord(row.payload);
    if (!p || typeof p.order_id !== "string" || !p.order_id) continue;
    const key = `${typeof p.provider === "string" ? p.provider : "soc-proof"}:${p.order_id}`;
    const order = orders.get(key) ?? { status: "", channelMatch: false, submitted: false, cost: null };
    if (typeof p.status === "string") order.status = p.status.toLowerCase();
    if (typeof p.link === "string") {
      try {
        const link = new URL(p.link);
        if (link.protocol === "https:" && ["t.me", "telegram.me"].includes(link.hostname.toLowerCase()) &&
            link.pathname.split("/").filter(Boolean)[0]?.toLowerCase() === target &&
            typeof p.quantity === "number" && Number.isFinite(p.quantity) && p.quantity > 0) {
          order.channelMatch = true;
          order.submitted = true;
          if (typeof p.cost_usd === "number" && Number.isFinite(p.cost_usd) && p.cost_usd >= 0) order.cost = p.cost_usd;
        }
      } catch { /* Ignore malformed history, never fabricate measurements. */ }
    }
    orders.set(key, order);
  }
  const scoped = [...orders.values()].filter((order) => order.channelMatch && order.submitted);
  const known = scoped.filter((order) => order.cost !== null);
  const knownUsd = known.reduce((sum, order) => sum + (order.cost ?? 0), 0);
  return {
    count: scoped.length,
    bad: scoped.filter((order) => /cancel|partial|fail|error|refund/.test(order.status)).length,
    knownUsd,
    unknownCostCount: scoped.length - known.length,
  };
}

export function masterAuditLines(audit: ReturnType<typeof masterAudit> | null) {
  if (!audit) return ["📋 SMM tarixi: o‘lchov olinmadi (yangi buyurtmalar o‘chiq)."];
  const cost = audit.unknownCostCount > 0
    ? `$${audit.knownUsd.toFixed(2)} qayd etilgan; ${audit.unknownCostCount} ta narx noma'lum`
    : `$${audit.knownUsd.toFixed(2)} qayd etilgan`;
  return [
    `📋 Bugungi eski buyurtma hisobi: ${audit.count} ta | Muammoli: ${audit.bad} ta`,
    `💵 SMM xarajat tarixi: ${cost} | $65 nazorat mezoni (avtomatik xarajat emas)`,
    ...(audit.knownUsd >= MASTER_DAILY_REFERENCE_USD ? ["⚠️ Qayd etilgan xarajat nazorat mezoniga yetgan."] : []),
  ];
}
