"""BIR MARTALIK guruh tozalash: boshlangan paytdagi oxirgi xabar ID sidan pastga qarab o'chiradi.
Undan keyingi (yangi) postlarga hech qachon tegmaydi. A'zolarga va bazadagi a'zo yozuvlariga tegmaydi."""
import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

from db_utils import DB_WRITE_LOCK

KEY = "group_purge_v1"
CHUNK, CHUNK_SEC = 40, 2.0      # ~20 ta/soniya
BLOCKED_STOP = 2000             # ketma-ket shuncha "o'chirib bo'lmaydi" -> 48 soat chegarasiga yetildi


def classify(res: Dict[str, Any]) -> str:
    if res.get("ok"):
        return "deleted"
    text = str(res.get("description", "")).lower()
    if "not found" in text:
        return "missing"
    if "can't be deleted" in text:
        return "blocked"
    if "rights" in text or "admin_required" in text:
        return "rights"
    return "error"


def _delete(tg: Any, group: str, mid: int, sleep: Any) -> str:
    for _ in range(5):
        res = tg._call("deleteMessage", {"chat_id": group, "message_id": mid})
        wait = (res.get("parameters") or {}).get("retry_after")
        if wait:
            print(f"[purge] FloodWait {wait}s", flush=True)
            sleep(float(wait) + 1)
            continue
        out = classify(res)
        if out != "error":
            return out
        sleep(2)
    return "error"


def _load(watch: Any) -> Dict[str, Any]:
    with watch._connect() as c:
        r = c.execute("SELECT v FROM watch_meta WHERE k = ?", (KEY,)).fetchone()
    return json.loads(r[0]) if r else {}


def _save(watch: Any, state: Dict[str, Any]) -> None:
    with DB_WRITE_LOCK, watch._connect() as c:
        c.execute("INSERT OR REPLACE INTO watch_meta VALUES (?, ?)", (KEY, json.dumps(state)))


def run(watch: Any, sleep: Any = time.sleep) -> Dict[str, Any]:
    tg, group = watch.tg, str(getattr(watch.tg, "group_id", "") or "")
    s = _load(watch)
    if not group or s.get("done"):
        return s
    if not s:
        sent = tg._call("sendMessage", {"chat_id": group, "text": "🧹", "disable_notification": True})
        top = int((sent.get("result") or {}).get("message_id") or 0)
        if not top:
            print(f"[purge] boshlanmadi: {sent.get('description')}", flush=True)
            return {}
        _delete(tg, group, top, sleep)
        s = {"cutoff": top - 1, "next": top - 1, "deleted": 0, "missing": 0, "blocked": 0, "error": 0, "streak": 0, "done": ""}
        # sinov: turli yoshdagi eski xabarlarni bot o'chira oladimi
        probe = Counter()
        for mid in sorted({max(2, (top - 1) * p // 20) for p in range(1, 18)}):
            out = _delete(tg, group, mid, sleep)
            probe[out] += 1
            if out == "deleted":
                s["deleted"] += 1
        s["probe"] = dict(probe)
        _save(watch, s)
        print(f"[purge_probe] {json.dumps({'cutoff': s['cutoff'], **probe})}", flush=True)
    started, chunks = time.time(), 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        while s["next"] > 1 and not s["done"]:
            t0 = time.time()
            ids: List[int] = list(range(s["next"], max(1, s["next"] - CHUNK), -1))
            for out in pool.map(lambda mid: _delete(tg, group, mid, sleep), ids):
                if out == "rights":
                    s["done"] = "no_rights"
                    continue
                s[out] += 1
                if out == "blocked":
                    s["streak"] += 1
                elif out == "deleted":
                    s["streak"] = 0
            s["next"] = ids[-1] - 1
            if s["streak"] >= BLOCKED_STOP and not s["done"]:
                s["done"] = "old_blocked"
            _save(watch, s)
            chunks += 1
            if chunks % 100 == 0:
                print(f"[purge] {json.dumps(s)} {chunks * CHUNK / max(1, time.time() - started):.0f}/s", flush=True)
            sleep(max(0.0, CHUNK_SEC - (time.time() - t0)))
    s["done"] = s["done"] or "complete"
    _save(watch, s)
    print(f"[purge_done] {json.dumps(s)}", flush=True)
    note = {"complete": "✅ Guruhdagi eski xabarlar tozalandi.",
            "old_blocked": "⚠️ Tozalash TO'LIQ EMAS: 48 soatdan eski xabarlarni bot o'chira olmaydi.",
            "no_rights": "⚠️ Botda xabar o'chirish huquqi yo'q."}[s["done"]]
    chat = watch._alert_chat()
    if chat:
        tg._call("sendMessage", {"chat_id": chat, "text": f"{note}\nO'chirildi: {s['deleted']:,} ta xabar."})
    return s
