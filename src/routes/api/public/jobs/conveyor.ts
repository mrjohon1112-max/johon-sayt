import { createFileRoute } from "@tanstack/react-router";
import { authenticateCronRequest } from "@/integrations/supabase/cron-auth";

export const Route = createFileRoute("/api/public/jobs/conveyor")({
  server: {
    handlers: {
      POST: async ({ request }) => {
        const failure = await authenticateCronRequest(request);
        if (failure) return failure;
        try {
          const report = ["Johon Sayt · Soatlik konveyer"];
          const { runConveyor } = await import("@/lib/dashboard-conveyor.server");
          await runConveyor(report);
          // Not sent separately: merged into the single hourly report at :05.
          const { supabaseAdmin } = await import("@/integrations/supabase/client.server");
          await supabaseAdmin.from("radar_state").upsert([
            { key: "conveyor_last_report", value: report.slice(1).join("\n") },
            { key: "conveyor_last_report_hour", value: String(Math.floor(Date.now() / 3600000)) },
          ]);
          return Response.json({ ok: true });
        } catch (error) {
          console.error("Conveyor schedule failed", error);
          return Response.json({ ok: false }, { status: 500 });
        }
      },
    },
  },
});
