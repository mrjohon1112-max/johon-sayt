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
          const update = await request.json();
          const msg = update?.message ?? update?.channel_post;
          const text = typeof msg?.text === "string" ? msg.text.trim() : "";
          const chatId = msg?.chat?.id != null ? String(msg.chat.id) : "";
          if (chatId && /^\/(holat|48h|plus300k|plus400k|rank1|hujum|comp|start_auto|pause)(\s|@|$)/i.test(text)) {
            const cmdPort = process.env.AUTOPILOT_CMD_PORT || "8788";
            await fetch(`http://127.0.0.1:${cmdPort}/command`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ text, chat_id: chatId }),
              signal: AbortSignal.timeout(8000),
            }).catch((err) => console.error("Autopilot command bridge failed", err));
          }
          await handleChatMember(update);
          return Response.json({ ok: true });
        } catch (error) {
          console.error("Telegram ad webhook failed", error);
          return Response.json({ ok: false }, { status: 500 });
        }
      },
    },
  },
});
