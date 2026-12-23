#!/usr/bin/env python3
"""
Global 1 Anti-Raid / Oddiy (yulduzsiz) akkauntlar himoyasi.

- Default holatda O'CHIQ (Global 1 ga chiqqanda /himoya_on bilan yoqiladi).
- Yulduzli (Premium) va BIG_5 a'zolarga tegmaydi.
- Avto-xabarlarga tegmaydi.
- Join Request rejimi: is_premium -> approve, oddiy -> decline + raid hisoblagich.
- Ochiq guruh (chat_member) rejimi: yangi kirgan oddiy -> ban -> 0.5s -> unban + raid hisoblagich.
- Anti-Raid ogohlantirish: 60 soniyada 50+ oddiy kirsa adminga darhol xabar yuboradi.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, Optional


class Global1Shield:
    RAID_WINDOW_SEC = 60
    RAID_THRESHOLD = 50
    META_KEY = "global1_shield_active"

    def __init__(self, db_path: str, tg: Any, target_chat_id: Optional[str] = None) -> None:
        self.db_path = str(db_path)
        self.tg = tg
        self.target_chat_id = str(target_chat_id or getattr(tg, "target_chat_id", "") or "").strip()
        self._lock = threading.RLock()
        self.non_premium_joins: Deque[float] = deque()
        self.total_filtered: int = 0
        self.shield_active: bool = False
        self._init_db()
        self.shield_active = self._load_active_state()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS big5_runtime_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                )
                """
            )

    def _load_active_state(self) -> bool:
        try:
            with self._lock, self._connect() as conn:
                r = conn.execute("SELECT v FROM big5_runtime_meta WHERE k = ?", (self.META_KEY,)).fetchone()
                return bool(r and str(r["v"]) == "1")
        except Exception:
            return False

    def _save_active_state(self, active: bool) -> None:
        try:
            with self._lock, self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO big5_runtime_meta (k, v) VALUES (?, ?)",
                    (self.META_KEY, "1" if active else "0"),
                )
        except Exception:
            pass

    def _resolve_target_chat_id(self) -> str:
        if self.target_chat_id:
            return self.target_chat_id
        return str(getattr(self.tg, "target_chat_id", "") or "").strip()

    def _matches_target_chat(self, chat_obj: Dict[str, Any]) -> bool:
        target = self._resolve_target_chat_id()
        if not target:
            return False
        cid = str(chat_obj.get("id", "")).strip()
        uname = str(chat_obj.get("username", "")).strip().lower()
        t_clean = target.lstrip("@").lower()
        return cid == target or (uname and uname == t_clean)

    # --- BOSHQARUV KOMANDALARI ---
    def enable(self) -> str:
        with self._lock:
            self.shield_active = True
            self._save_active_state(True)
        return (
            "Global 1 himoya YOQILDI.\n"
            "- Yulduzli (Premium) va BIG_5 a'zolarga tegmaydi.\n"
            "- Begona oddiy (yulduzsiz) botlar chiqarib yuboriladi.\n"
            "- Avto-xabarlarga tegmaydi."
        )

    def disable(self) -> str:
        with self._lock:
            self.shield_active = False
            self.non_premium_joins.clear()
            self._save_active_state(False)
        return "Global 1 himoya O'CHIRILDI (kutish rejimi)."

    def status_text(self) -> str:
        with self._lock:
            st = "FAOL (YOQILGAN)" if self.shield_active else "O'CHIQ (KUTISHDA)"
            self._prune_raid_window(time.time())
            recent = len(self.non_premium_joins)
            tot = self.total_filtered
        return f"Himoya holati: {st}\n• Oxirgi 60s filtrlangan oddiy: {recent} ta | Jami: {tot:,} ta"

    def handle_command(self, cmd: str) -> Optional[str]:
        c = cmd.strip().lower().split("@")[0]
        if c == "/himoya_on":
            return self.enable()
        if c == "/himoya_off":
            return self.disable()
        if c == "/himoya_holat":
            return self.status_text()
        return None

    # --- ANTI-RAID HISOBLAGICH ---
    def _prune_raid_window(self, now: float) -> None:
        while self.non_premium_joins and now - self.non_premium_joins[0] > self.RAID_WINDOW_SEC:
            self.non_premium_joins.popleft()

    def _track_raid(self) -> bool:
        alert = False
        now = time.time()
        with self._lock:
            self.total_filtered += 1
            self.non_premium_joins.append(now)
            self._prune_raid_window(now)
            if len(self.non_premium_joins) == self.RAID_THRESHOLD:
                alert = True
        if alert:
            try:
                self.tg.send(
                    f"DIQQAT! RAID ANIQLANDI: {self.RAID_WINDOW_SEC} soniyada "
                    f"{self.RAID_THRESHOLD}+ ta oddiy (yulduzsiz) akkaunt kirdi. "
                    f"Barchasi avtomatik filtrlanmoqda."
                )
            except Exception:
                pass
        return alert

    # --- 1. JOIN REQUEST + 2. OCHIQ GURUH (chat_member) ---
    def handle_update(self, upd: Dict[str, Any], dry_run: bool = False) -> Optional[str]:
        if not self.shield_active:
            return None

        # 1) chat_join_request
        req = upd.get("chat_join_request")
        if isinstance(req, dict):
            chat = req.get("chat") or {}
            if not self._matches_target_chat(chat):
                return None
            user = req.get("from") or {}
            uid = user.get("id")
            cid = chat.get("id")
            if uid is None or cid is None:
                return None
            if bool(user.get("is_premium")):
                if not dry_run:
                    self.tg._call("approveChatJoinRequest", {"chat_id": cid, "user_id": uid})
                return "approved_premium"
            else:
                if not dry_run:
                    self.tg._call("declineChatJoinRequest", {"chat_id": cid, "user_id": uid})
                self._track_raid()
                return "declined_non_premium"

        # 2) chat_member (ochiq guruh rejimi)
        cm = upd.get("chat_member")
        if isinstance(cm, dict):
            chat = cm.get("chat") or {}
            if not self._matches_target_chat(chat):
                return None
            old_m = cm.get("old_chat_member") or {}
            new_m = cm.get("new_chat_member") or {}
            old_s = str(old_m.get("status", "")).lower()
            new_s = str(new_m.get("status", "")).lower()
            if old_s in ("left", "kicked") and new_s == "member":
                user = new_m.get("user") or {}
                uid = user.get("id")
                cid = chat.get("id")
                if uid is None or cid is None:
                    return None
                # Yulduzli (Premium) -> tegmaymiz (BIG_5 bemalol o'tadi)
                if bool(user.get("is_premium")):
                    return "allowed_premium"
                # Oddiy (yulduzsiz) -> jimgina chiqarib yuboramiz (ban -> 0.5s -> unban)
                if not dry_run:
                    def _soft_kick(chat_id: Any, user_id: Any) -> None:
                        try:
                            self.tg._call("banChatMember", {"chat_id": chat_id, "user_id": user_id})
                            time.sleep(0.5)
                            self.tg._call(
                                "unbanChatMember",
                                {"chat_id": chat_id, "user_id": user_id, "only_if_banned": True},
                            )
                        except Exception:
                            pass

                    threading.Thread(target=_soft_kick, args=(cid, uid), daemon=True).start()
                self._track_raid()
                return "kicked_non_premium"

        return None
