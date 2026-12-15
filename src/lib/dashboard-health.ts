export const RADAR_CHECK_INTERVAL_MS = 20 * 60 * 1000;
export const RADAR_HEARTBEAT_TIMEOUT_MS = 25 * 60 * 1000;

export function secondsUntilNext(nowMs: number, intervalMs: number) {
  const next = Math.floor(nowMs / intervalMs) * intervalMs + intervalMs;
  return Math.max(0, Math.ceil((next - nowMs) / 1000));
}

export function schedulerAlive(nowMs: number, lastRunAt: string | null) {
  if (!lastRunAt) return false;
  const lastRunMs = Date.parse(lastRunAt);
  if (!Number.isFinite(lastRunMs)) return false;
  const age = nowMs - lastRunMs;
  return age >= 0 && age <= RADAR_HEARTBEAT_TIMEOUT_MS;
}
