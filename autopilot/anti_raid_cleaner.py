import json
import re
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional

from micro_drip_engine import MicroDripAntiSpamEngine
from shield_radar import ShieldRadar

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


# Ierogliflar (CJK, Arab/Fors, Devanagari) va spam belgilari
SPAM_SCRIPT_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af\u0600-\u06ff\u0900-\u097f]")
SPAM_NAME_RE = re.compile(r"(http|t\.me|@|casino|crypto|invest|porn|sex|free\s*money|airdrop|earn\s*\$|выигр|заработ)", re.IGNORECASE)
LINK_OR_AD_RE = re.compile(r"(https?://|t\.me/|telegram\.me/|@[a-zA-Z0-9_]{4,})", re.IGNORECASE)

LIVE_POLLS = [
    ("🔥 Bugungi o'yin va prognozlardan qaysi biri sizga ko'proq yoqdi?", ["⚽ Futbol", "🎰 Bonuslar", "📱 APK yangilanish", "📊 Jonli statistika"]),
    ("⚡ Ilovaning qaysi versiyasidan foydalanayapsiz?", ["Android (oxirgi APK)", "iOS", "Veb versiya", "Hali o'rnatmadim"]),
    ("🎯 Keyingi postda nima chiqarishimizni xohlaysiz?", ["🎁 Yangi promokod", "📲 Tezkor yuklab olish", "💡 Foydali qo'llanma", "🏆 TOP o'yinlar"]),
    ("🚀 Guruhdagi yangiliklar tezligi qanday?", ["🔥 A'lo, juda tez", "👍 Yaxshi", "📈 Yana ko'proq post kerak"]),
]


class AntiRaidCleaner:
    """
    Raqiblarning tezkor bot (Raid) va spam hujumlaridan himoya + Auto-Cleaner + 1.65x Counter-Push:
    1) Anti-Raid Lockdown: 1 daqiqada rejadan tashqari > 40 ta begona akkaunt kirsa ->
       RAID_MODE (30 daq setChatPermissions lockdown + 1.65x Qalqon + Telegram ogohlantirish).
    2) Auto-Cleaner:
       - Raid paytida kirgan yoki ismida spam/ieroglif bor akkauntlarni darhol banChatMember qiladi.
       - Kirganiga 48 soat bo'lmagan a'zo silka (http, t.me, @), forward yoki reklama tashlasa ->
         xabarni darhol o'chirib (deleteMessage) foydalanuvchini bloklaydi (banChatMember).
       - Barcha "joined / left" tizim xabarlarini avtomatik o'chiradi.
    3) Counter-Push (1.65x): ban qilingan/chiqib ketgan har bir begona bot o'rniga 1.65x MDH Search Click
       va 30d/45d Premium tomchilarini navbatga qo'shadi.
    4) Raqiblarning o'lik OP zaifligini bosish uchun kuniga 3-4 marta jonli so'rovnoma (sendPoll).
    """

    RAID_THRESHOLD_PER_MIN = 40
    RAID_LOCKDOWN_SEC = 30 * 60
    NEWBIE_WINDOW_SEC = 48 * 3600
    COUNTER_PUSH_MULT = 1.65

    def __init__(
        self,
        db_path: str | Path,
        tg: Any,
        drip_engine: Optional[MicroDripAntiSpamEngine] = None,
        shield: Optional[ShieldRadar] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.tg = tg
        self.drip_engine = drip_engine or MicroDripAntiSpamEngine(self.db_path)
        self.shield = shield or ShieldRadar()
        self._lock = threading.RLock()
        self._recent_joins: Deque[float] = deque()
        self.raid_until_ts: float = 0.0
        self.banned_count: int = 0
        self.deleted_service_msgs: int = 0
        self._last_poll_ts: float = 0.0
        self._poll_idx: int = 0
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS user_joins (
                    user_id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL DEFAULT '',
                    full_name TEXT NOT NULL DEFAULT '',
                    joined_ts REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS raid_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    counter_push_qty INTEGER NOT NULL DEFAULT 0,
                    created_ts REAL NOT NULL
                );
                """
            )

    @property
    def raid_mode_active(self) -> bool:
        return time.time() < self.raid_until_ts

    @staticmethod
    def is_spam_profile(full_name: str, username: str = "") -> bool:
        blob = f"{full_name or ''} {username or ''}".strip()
        if not blob:
            return False
        if SPAM_SCRIPT_RE.search(blob):
            return True
        if SPAM_NAME_RE.search(blob):
            return True
        return False

    @staticmethod
    def is_link_or_ad_message(msg: Dict[str, Any]) -> bool:
        if msg.get("forward_from") or msg.get("forward_from_chat") or msg.get("forward_origin"):
            return True
        text = str(msg.get("text") or msg.get("caption") or "")
        if LINK_OR_AD_RE.search(text):
            return True
        for ent in (msg.get("entities") or []) + (msg.get("caption_entities") or []):
            if str(ent.get("type", "")) in ("url", "text_link", "mention", "text_mention"):
                return True
        return False

    def _record_join(self, user_id: int, username: str, full_name: str, now_ts: float) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO user_joins (user_id, username, full_name, joined_ts)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    full_name = excluded.full_name,
                    joined_ts = excluded.joined_ts
                """,
                (int(user_id), username or "", full_name or "", now_ts),
            )

    def _is_newbie_48h(self, user_id: int, now_ts: float) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT joined_ts FROM user_joins WHERE user_id = ?", (int(user_id),)).fetchone()
        if not row:
            return False
        return (now_ts - float(row["joined_ts"])) < self.NEWBIE_WINDOW_SEC

    def _enqueue_counter_push(self, bot_count: int, dry_run: bool = False) -> int:
        if bot_count <= 0:
            return 0
        push_qty = max(10, round(bot_count * self.COUNTER_PUSH_MULT))
        if not dry_run:
            self.drip_engine.enqueue_counter_push(push_qty)
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO raid_events (event_type, detail, counter_push_qty, created_ts) VALUES ('COUNTER_PUSH', ?, ?, ?)",
                (f"{bot_count} ta begona bot -> 1.65x ({push_qty} ta MDH Click + 30d/45d Prem)", push_qty, time.time()),
            )
        return push_qty

    def _activate_raid_mode(self, chat_id: str, joins_in_min: int, dry_run: bool = False) -> Dict[str, Any]:
        now_ts = time.time()
        already_active = now_ts < self.raid_until_ts
        self.raid_until_ts = max(self.raid_until_ts, now_ts + self.RAID_LOCKDOWN_SEC)

        lock_res = self.shield.apply_lockdown(self.tg, dry_run=dry_run)
        push_qty = self._enqueue_counter_push(joins_in_min, dry_run=dry_run)

        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE autopilot_state
                SET shield_until_ts = MAX(shield_until_ts, ?),
                    shield_mult = MAX(shield_mult, 1.65),
                    shield_reason = 'RAID_MODE (1.65x Qalqon)',
                    lockdown_active = 1
                WHERE id = 1
                """,
                (now_ts + 12 * 3600,),
            )
            conn.execute(
                "INSERT INTO raid_events (event_type, detail, counter_push_qty, created_ts) VALUES ('RAID_LOCKDOWN', ?, ?, ?)",
                (f"1 daq ichida +{joins_in_min} begona kirish (chat={chat_id})", push_qty, now_ts),
            )

        alert_msg = "🚨 DIQQAT: Guruhga bot hujumi (Raid) aniqlandi! Guruh yopildi, tozalash va 1.65x Qalqon ishga tushdi"
        if not already_active and not dry_run:
            self.tg.send(alert_msg)

        return {
            "raid_activated": True,
            "joins_in_min": joins_in_min,
            "lockdown": lock_res,
            "counter_push_qty": push_qty,
            "alert": alert_msg,
        }

    def register_unexpected_joins(self, count: int, chat_id: str, planned_per_min: int = 0, dry_run: bool = False) -> Optional[Dict[str, Any]]:
        now_ts = time.time()
        with self._lock:
            for _ in range(max(0, int(count))):
                self._recent_joins.append(now_ts)
            cutoff = now_ts - 60.0
            while self._recent_joins and self._recent_joins[0] < cutoff:
                self._recent_joins.popleft()
            unexpected = max(0, len(self._recent_joins) - max(0, int(planned_per_min)))

        if unexpected > self.RAID_THRESHOLD_PER_MIN:
            return self._activate_raid_mode(chat_id, unexpected, dry_run=dry_run)
        return None

    def _ban_user(self, chat_id: str, user_id: int, dry_run: bool = False) -> Dict[str, Any]:
        self.banned_count += 1
        if dry_run:
            return {"ok": True, "simulated": True, "action": "banChatMember", "user_id": user_id}
        return self.tg._call("banChatMember", {"chat_id": chat_id, "user_id": int(user_id)})

    def _delete_message(self, chat_id: str, message_id: int, dry_run: bool = False) -> Dict[str, Any]:
        if dry_run:
            return {"ok": True, "simulated": True, "action": "deleteMessage", "message_id": message_id}
        return self.tg._call("deleteMessage", {"chat_id": chat_id, "message_id": int(message_id)})

    def handle_update(self, upd: Dict[str, Any], planned_per_min: int = 0, dry_run: bool = False) -> Dict[str, Any]:
        """Har bir Telegram update'ni (message / chat_member) 0.2s ichida tekshiradi va tozalaydi."""
        actions: List[str] = []
        now_ts = time.time()
        target_group = str(getattr(self.tg, "group_id", "") or "").strip()

        msg = upd.get("message") or {}
        if msg:
            chat_id = str(msg.get("chat", {}).get("id", ""))
            msg_id = int(msg.get("message_id", 0) or 0)
            is_target_group = (not target_group) or (chat_id == target_group)

            if is_target_group and chat_id.startswith("-"):
                # 1. Barcha "joined / left" tizim xabarlarini avtomatik o'chirish
                new_members = msg.get("new_chat_members") or []
                left_member = msg.get("left_chat_member")
                if new_members or left_member:
                    if msg_id:
                        self._delete_message(chat_id, msg_id, dry_run=dry_run)
                        self.deleted_service_msgs += 1
                        actions.append("DELETE_SERVICE_MSG")

                if new_members:
                    raid_res = self.register_unexpected_joins(len(new_members), chat_id, planned_per_min=planned_per_min, dry_run=dry_run)
                    if raid_res:
                        actions.append(f"RAID_LOCKDOWN(+{raid_res['counter_push_qty']})")

                    banned_here = 0
                    for u in new_members:
                        uid = int(u.get("id", 0) or 0)
                        if not uid:
                            continue
                        fname = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
                        uname = str(u.get("username", "") or "")
                        self._record_join(uid, uname, fname, now_ts)
                        if self.raid_mode_active or self.is_spam_profile(fname, uname):
                            self._ban_user(chat_id, uid, dry_run=dry_run)
                            banned_here += 1
                            actions.append(f"BAN_SPAM_JOIN({uid})")
                    if banned_here > 0:
                        self._enqueue_counter_push(banned_here, dry_run=dry_run)

                if left_member and self.raid_mode_active:
                    self._enqueue_counter_push(1, dry_run=dry_run)
                    actions.append("COUNTER_PUSH_LEFT")

                # 2. 48 soat bo'lmagan yangi a'zo silka / forward / reklama tashlasa -> 0.2s da o'chirib ban!
                sender = msg.get("from") or {}
                sender_id = int(sender.get("id", 0) or 0)
                if sender_id and not sender.get("is_bot") and not new_members and not left_member:
                    if self._is_newbie_48h(sender_id, now_ts) and self.is_link_or_ad_message(msg):
                        if msg_id:
                            self._delete_message(chat_id, msg_id, dry_run=dry_run)
                        self._ban_user(chat_id, sender_id, dry_run=dry_run)
                        self._enqueue_counter_push(1, dry_run=dry_run)
                        actions.append(f"DELETE_AND_BAN_NEWBIE_AD({sender_id})")

        # chat_member update (yangi a'zo kirganda)
        cm = upd.get("chat_member") or {}
        if cm:
            chat_id = str(cm.get("chat", {}).get("id", ""))
            is_target_group = (not target_group) or (chat_id == target_group)
            new_st = str(cm.get("new_chat_member", {}).get("status", ""))
            old_st = str(cm.get("old_chat_member", {}).get("status", ""))
            u = cm.get("new_chat_member", {}).get("user") or {}
            uid = int(u.get("id", 0) or 0)
            if is_target_group and uid and old_st in ("left", "kicked") and new_st == "member":
                fname = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
                uname = str(u.get("username", "") or "")
                self._record_join(uid, uname, fname, now_ts)
                raid_res = self.register_unexpected_joins(1, chat_id, planned_per_min=planned_per_min, dry_run=dry_run)
                if raid_res:
                    actions.append(f"RAID_LOCKDOWN(+{raid_res['counter_push_qty']})")
                if self.raid_mode_active or self.is_spam_profile(fname, uname):
                    self._ban_user(chat_id, uid, dry_run=dry_run)
                    self._enqueue_counter_push(1, dry_run=dry_run)
                    actions.append(f"BAN_SPAM_JOIN({uid})")

        return {"actions": actions, "raid_mode": self.raid_mode_active}

    def tick(self, dry_run: bool = False) -> None:
        """Har 60 soniyada chaqiriladi: 30 daqiqalik Raid Lockdown ni yechadi va kuniga 3-4 marta jonli Poll tashlaydi."""
        now_ts = time.time()
        if self.raid_until_ts > 0 and now_ts >= self.raid_until_ts:
            self.raid_until_ts = 0.0
            self.shield.release_lockdown(self.tg, dry_run=dry_run)
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE autopilot_state SET lockdown_active = 0 WHERE id = 1")
            if not dry_run:
                self.tg.send("🔓 RAID_MODE 30 daqiqalik blokirovka yakunlandi — guruh qayta ochildi, 1.65x Qalqon va Counter-Push faol.")

        # Kuniga 3-4 marta (har 5.5 soatda, Toshkent vaqti 09:00-22:00 oralig'ida) jonli so'rovnoma (sendPoll)
        hour_tz = datetime.now(TASHKENT_TZ).hour
        if (not dry_run) and getattr(self.tg, "group_id", "") and (9 <= hour_tz <= 22) and ((now_ts - self._last_poll_ts) >= 5.5 * 3600):
            q, opts = LIVE_POLLS[self._poll_idx % len(LIVE_POLLS)]
            self._poll_idx += 1
            self._last_poll_ts = now_ts
            self.tg._call("sendPoll", {
                "chat_id": self.tg.group_id,
                "question": q,
                "options": json.dumps(opts, ensure_ascii=False),
                "is_anonymous": "true",
            })
