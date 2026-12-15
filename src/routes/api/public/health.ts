import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/api/public/health")({
  server: {
    handlers: {
      GET: async () => {
        const { readHealth } = await import("@/lib/dashboard-health.server");
        return Response.json(await readHealth(), {
          headers: { "Cache-Control": "no-store" },
        });
      },
    },
  },
});
