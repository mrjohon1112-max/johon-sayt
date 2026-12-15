import { createFileRoute } from "@tanstack/react-router";
import { authenticateCronRequest } from "@/integrations/supabase/cron-auth";

export const Route = createFileRoute("/api/public/jobs/search")({
  server: { handlers: { POST: async ({ request }) => {
    const failure = await authenticateCronRequest(request);
    if (failure) return failure;
    const { runSearchRadar } = await import("@/lib/search-radar.server");
    try {
      const result = await runSearchRadar({ apiId: process.env["TELEGRAM_API_ID"] ?? "", apiHash: process.env["TELEGRAM_API_HASH"] ?? "", encryptionKey: process.env["TELEGRAM_SESSION_ENCRYPTION_KEY"] ?? "" });
      return Response.json(result);
    } catch {
      return Response.json({ message: "Qidiruv tekshiruvi bajarilmadi.", scanned: false }, { status: 500 });
    }
  } } },
});