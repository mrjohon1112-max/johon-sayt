"""Read-only native MTProto service. Never join groups, send messages or place orders."""
import asyncio
import hmac
import os
import time
from datetime import datetime, timezone

from aiohttp import web
from telethon import TelegramClient, functions, types
from telethon.errors import FloodWaitError
from telethon.sessions import StringSession
from search_extract import public_peer_rows

WORDS = ("xbet", "melbet", "mostbet")

def create_app():
    # Runtime-only credentials. No credential values or provider exceptions are logged.
    api_id = os.environ["TELEGRAM_API_ID"]
    api_hash = os.environ["TELEGRAM_API_HASH"]
    session = os.environ["TELEGRAM_USER_SESSION"]
    shared = os.environ["USERBOT_SHARED_SECRET"]
    client = TelegramClient(StringSession(session), int(api_id), api_hash,
                            receive_updates=False, flood_sleep_threshold=0,
                            request_retries=0, connection_retries=1, timeout=3)
    client.session.save_entities = False
    lock = asyncio.Lock()
    cached = None
    cached_at = 0
    retry_at = 0

    async def snapshot(request):
        nonlocal cached, cached_at, retry_at
        if not hmac.compare_digest(request.headers.get("Authorization", ""), "Bearer " + shared):
            return web.json_response({"error": "unauthorized"}, status=401)
        if time.monotonic() < retry_at:
            return web.json_response({"error": "flood_wait"}, status=429)
        async with lock:
            if time.monotonic() < retry_at:
                return web.json_response({"error": "flood_wait"}, status=429)
            if cached and time.monotonic() - cached_at < 25 * 60:
                return web.json_response(cached)
            try:
                async with asyncio.timeout(7):
                    if not client.is_connected():
                        await client.connect()
                    if not await client.is_user_authorized():
                        return web.json_response({"error": "account_not_authorized"}, status=401)
                    me = await client.get_me()
                    if not me or me.bot:
                        return web.json_response({"error": "user_account_required"}, status=403)
                    lists = []
                    for keyword in WORDS:
                        result = await client(functions.contacts.SearchRequest(q=keyword, limit=100))
                        entities = {chat.id: {"username": chat.username, "title": chat.title,
                                              "broadcast": chat.broadcast, "megagroup": chat.megagroup}
                                    for chat in result.chats if isinstance(chat, types.Channel)}
                        # Deliberately exclude personalized my_results and individual users.
                        peers = [peer.channel_id for peer in result.results if isinstance(peer, types.PeerChannel)]
                        lists.append({"keyword": keyword, "rows": public_peer_rows(peers, entities)})
                    cached = {"observedAt": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "lists": lists}
                    cached_at = time.monotonic()
                    return web.json_response(cached)
            except FloodWaitError as error:
                retry_at = time.monotonic() + max(1, error.seconds)
                return web.json_response({"error": "flood_wait"}, status=429)
            except (TimeoutError, asyncio.TimeoutError):
                return web.json_response({"error": "scan_timeout"}, status=504)
            except Exception:
                return web.json_response({"error": "scan_failed"}, status=503)

    async def cleanup(_app):
        if client.is_connected():
            await client.disconnect()

    app = web.Application(client_max_size=1024)
    app.router.add_post("/snapshot", snapshot)
    app.on_cleanup.append(cleanup)
    return app

if __name__ == "__main__":
    web.run_app(create_app(), host="0.0.0.0", port=int(os.environ.get("PORT", "8080")), access_log=None)