import { supabaseAdmin as db } from "@/integrations/supabase/client.server";
import {
  RADAR_CHECK_INTERVAL_MS,
  schedulerAlive,
  secondsUntilNext,
} from "./dashboard-health";

function clean(value: unknown): string {
  let result = String(value ?? "");
  while (result.length > 1 && result.startsWith('"') && result.endsWith('"')) {
    try {
      result = JSON.parse(result) as string;
    } catch {
      break;
    }
  }
  return result;
}

export async function readHealth() {
  const now = Date.now();
  const { data, error } = await db
    .from("radar_state")
    .select("key, value")
    .in("key", ["radar_last_run_at", "radar_last_hourly_at"]);
  if (error) throw new Error("Tizim holatini o‘qib bo‘lmadi.");

  const values = new Map((data ?? []).map((row) => [row.key, clean(row.value)]));
  const lastRunAt = values.get("radar_last_run_at") || null;
  const lastHourlyAt = values.get("radar_last_hourly_at") || null;

  return {
    ok: true,
    worker: {
      is_alive: schedulerAlive(now, lastRunAt),
      mode: "managed_schedule",
    },
    last_run_at: lastRunAt,
    next_run_in_sec: secondsUntilNext(now, RADAR_CHECK_INTERVAL_MS),
    hourly: {
      last_run_at: lastHourlyAt,
      next_run_in_sec: secondsUntilNext(now, 60 * 60 * 1000),
    },
  };
}
