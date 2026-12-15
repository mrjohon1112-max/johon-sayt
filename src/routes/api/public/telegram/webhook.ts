import { createFileRoute } from "@tanstack/react-router";

export const Route = createFileRoute("/api/public/telegram/webhook")({
  server: {
    handlers: {
      POST: async ({ request }) => {
        const { handleChatMember, webhookSecret } = await import("@/lib/ads.server");
        const expected = await webhookSecret();
        const actual = request.headers.get("X-Telegram-Bot-Api-Secret-Token") ?? "";
        let diff = expected.length ^ actual.length;
        for (let i = 0; i < expected.length; i++) diff |= expected.charCodeAt(i) ^ (actual.charCodeAt(i) || 0);
        if (diff !== 0) return new Response("Unauthorized", { status: 401 });
        try {
          await handleChatMember(await request.json());
          return Response.json({ ok: true });
        } catch (error) {
          console.error("Telegram ad webhook failed", error);
          return Response.json({ ok: false }, { status: 500 });
        }
      },
    },
  },
});
