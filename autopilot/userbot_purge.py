"""BIR MARTALIK: admin akkaunt sessiyasi (userbot) bilan 48 soatdan eski xabarlarni ham o'chirish.
Faqat TG_API_ID, TG_API_HASH, TG_SESSION berilganda ishlaydi. Chegara (cutoff) dan yangi xabarlarga tegmaydi.
Kalitlar logga yozilmaydi."""
import asyncio
import json
import os
from typing import Any

import group_purge

KEY = "userbot_purge_v1"
CHUNK = 100


def _state(watch: Any, value: Any = None) -> Any:
    if value is None:
        with watch._connect() as c:
            r = c.execute("SELECT v FROM watch_meta WHERE k = ?", (KEY,)).fetchone()
        return json.loads(r[0]) if r else {}
    with group_purge.DB_WRITE_LOCK, watch._connect() as c:
        c.execute("INSERT OR REPLACE INTO watch_meta VALUES (?, ?)", (KEY, json.dumps(value)))


async def purge(client: Any, entity: Any, watch: Any, s: Any, sleep: Any = asyncio.sleep) -> Any:
    perms = await client.get_permissions(entity, "me")
    if not (perms.is_admin and perms.delete_messages):
        s["done"] = "no_rights"
        return s
    while s["next"] > 0 and not s["done"]:
        ids = list(range(s["next"], max(0, s["next"] - CHUNK), -1))
        try:
            res = await client.delete_messages(entity, ids, revoke=True)
        except Exception as exc:
            wait = getattr(exc, "seconds", None)
            if wait:  # FloodWait: kutib, shu partiyani qayta uramiz
                print(f"[userbot_purge] FloodWait {wait}s", flush=True)
                await sleep(wait + 1)
                continue
            s["done"] = f"error:{type(exc).__name__}"
            break
        s["deleted"] += sum(x.pts_count for x in res)
        s["next"] = ids[-1] - 1
        _state(watch, s)
        await sleep(2)
    if not s["done"]:
        left = await client.get_messages(entity, max_id=s["cutoff"] + 1, limit=100)
        s["remaining"], s["done"] = len(left), "complete"
    return s


async def _main(watch: Any, s: Any) -> Any:
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    client = TelegramClient(StringSession(os.environ["TG_SESSION"].strip()), int(os.environ["TG_API_ID"]),
                            os.environ["TG_API_HASH"].strip(), receive_updates=False)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            s["done"] = "bad_session"
            return s
        gid = int(watch.tg.group_id)
        name = (watch.tg._call("getChat", {"chat_id": gid}).get("result") or {}).get("username")
        if name:
            entity = await client.get_entity(name)
        else:
            await client.get_dialogs()
            entity = await client.get_entity(gid)
        return await purge(client, entity, watch, s)
    finally:
        await client.disconnect()


def run(watch: Any) -> None:
    if not all(os.environ.get(k, "").strip() for k in ("TG_API_ID", "TG_API_HASH", "TG_SESSION")):
        print("[userbot_purge] sessiya kiritilmagan", flush=True)
        return
    s = _state(watch)
    cutoff = group_purge._load(watch).get("cutoff")
    if s.get("done") in ("complete", "no_rights") or not cutoff:
        return
    s = {"cutoff": cutoff, "next": s.get("next", cutoff), "deleted": s.get("deleted", 0), "done": ""}
    try:
        s = asyncio.run(_main(watch, s))
    except Exception as exc:
        s["done"] = f"error:{type(exc).__name__}"
    _state(watch, s)
    print(f"[userbot_purge_done] {json.dumps(s)}", flush=True)
    note = (f"✅ Userbot tozalashi tugadi. O'chirildi: {s['deleted']:,}. Eski qolgan xabar: {s['remaining']}{'+' if s['remaining'] >= 100 else ''}"
            if s["done"] == "complete" else f"⚠️ Userbot tozalashi to'xtadi ({s['done']}). O'chirildi: {s['deleted']:,}.")
    chat = watch._alert_chat()
    if chat:
        watch.tg._call("sendMessage", {"chat_id": chat, "text": note})
