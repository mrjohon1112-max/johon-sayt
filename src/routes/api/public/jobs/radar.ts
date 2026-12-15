import { createFileRoute } from "@tanstack/react-router";
import { authenticateCronRequest } from "@/integrations/supabase/cron-auth";
export const Route = createFileRoute("/api/public/jobs/radar")({
  server: {
    handlers: {
      POST: async ({ request }) => {
        const failure = await authenticateCronRequest(request);
        if (failure) return failure;
        try {
          // SMM is retired and Ads notifications are disabled; compatibility no-op.
          const { runAdsGuard } = await import("@/lib/ads.server");
          await runAdsGuard();
          return Response.json({ ok: true });
        } catch (error) {
          console.error("Radar schedule failed", error);
          return Response.json({ ok: false }, { status: 500 });
        }
      },
    },
  },
});
