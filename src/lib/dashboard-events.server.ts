import { supabaseAdmin as db } from "@/integrations/supabase/client.server";

/** Page durable history instead of silently losing rows at the API row limit. */
export async function readOrderHistory(since: string) {
  const rows: { payload: unknown; created_at: string }[] = [];
  for (let offset = 0; ; offset += 500) {
    const { data, error } = await db.from("dashboard_events").select("payload,created_at")
      .eq("kind", "provider_order").gte("created_at", since).order("created_at").order("id").range(offset, offset + 499);
    if (error) throw new Error("Buyurtma tarixi o‘qilmadi.");
    rows.push(...(data ?? []));
    if ((data?.length ?? 0) < 500) break;
  }
  return rows;
}