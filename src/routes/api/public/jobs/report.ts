import { createFileRoute } from "@tanstack/react-router";
import { authenticateCronRequest } from "@/integrations/supabase/cron-auth";

export const Route = createFileRoute("/api/public/jobs/report")({
  server: {
    handlers: {
      POST: async ({ request }) => {
        const failure = await authenticateCronRequest(request);
        if (failure) return failure;
        try {
          const { sendAdsReport } = await import("@/lib/ads.server");
          await sendAdsReport();
          return Response.json({ ok: true });
        } catch (error) {
          console.error("Hourly Telegram report failed", error);
          return Response.json({ ok: false }, { status: 500 });
        }
      },
    },
  },
});
