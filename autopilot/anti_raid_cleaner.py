import json
import re
import sqlite3
import threading
import time
from collections import deque
from db_utils import DB_WRITE_LOCK, connect_sqlite
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Set

from micro_drip_engine import MicroDripAntiSpamEngine
from shield_radar import ShieldRadar

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


LINK_OR_AD_RE = re.compile(r"(https?://|t\.me/|telegram\.me/|@[a-zA-Z0-9_]{4,})", re.IGNORECASE)

LIVE_POLLS = [
    ("🔥 Bugungi o'yin va prognozlardan qaysi biri sizga ko'proq yoqdi?", ["⚽ Futbol", "🎰 Bonuslar", "📱 APK yangilanish", "📊 Jonli statistika"]),
    ("⚡ Ilovaning qaysi versiyasidan foydalanayapsiz?", ["Android (oxirgi APK)", "iOS", "Veb versiya", "Hali o'rnatmadim"]),
    ("🎯 Keyingi postda nima chiqarishimizni xohlaysiz?", ["🎁 Yangi promokod", "📲 Tezkor yuklab olish", "💡 Foydali qo'llanma", "🏆 TOP o'yinlar"]),
    ("🚀 Guruhdagi yangiliklar tezligi qanday?", ["🔥 A'lo, juda tez", "👍 Yaxshi", "📈 Yana ko'proq post kerak"]),
]


class AntiRaidCleaner:
    """
    XAVFSIZ Auto-Cleaner (BAN / KICK BUTUNLAY O'CHIRILGAN):
    - Hech qachon hech bir a'zoni banChatMember / kickChatMember qilmaydi!
    - Yangi kirgan a'zolar (new_chat_members / chat_member) va RAID_MODE bloklovi butunlay o'chirilgan.
    - Faqat "joined / left" tizim xabarlarini va foydalanuvchi xabar yozganda taqiqlangan reklama
      silkasini (deleteMessage) o'chiradi.
    - Kuniga 3-4 marta jonli so'rovnoma (sendPoll) yuboradi.
    - Ishga tushganda avval bazaga yozilgan barcha user_id larni unbanChatMember(only_if_banned=True)
      orqali blokdan chiqarib tekshiradi.
    """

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
        self._lock = DB_WRITE_LOCK
        self._recent_joins: Deque[float] = deque()
        self.raid_until_ts: float = 0.0
        self.banned_count: int = 0
        self.deleted_service_msgs: int = 0
        self.deleted_ad_msgs: int = 0
        self._last_poll_ts: float = 0.0
        self._poll_idx: int = 0
        self._admin_ids: Set[int] = set()
        self._admin_cache_ts: float = 0.0
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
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

                CREATE TABLE IF NOT EXISTS unban_recovery_done (
                    user_id INTEGER PRIMARY KEY,
                    unbanned_ts REAL NOT NULL,
                    ok INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS member_leaves (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    is_premium INTEGER NOT NULL DEFAULT 0,
                    left_ts REAL NOT NULL,
                    was_ripening INTEGER NOT NULL DEFAULT 0,
                    was_ripe INTEGER NOT NULL DEFAULT 0,
                    attributed_farm_id TEXT NOT NULL DEFAULT '',
                    attributed_farm_name TEXT NOT NULL DEFAULT '',
                    attributed_order_id TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS drop_replacement_buffer (
                    tier_group TEXT PRIMARY KEY,
                    pending_qty INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            uj_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
            if "is_premium" not in uj_cols:
                conn.execute("ALTER TABLE user_joins ADD COLUMN is_premium INTEGER NOT NULL DEFAULT 0")
            if "status" not in uj_cols:
                conn.execute("ALTER TABLE user_joins ADD COLUMN status TEXT NOT NULL DEFAULT 'member'")
            if "left_ts" not in uj_cols:
                conn.execute("ALTER TABLE user_joins ADD COLUMN left_ts REAL NOT NULL DEFAULT 0.0")
            if "attributed_farm_id" not in uj_cols:
                conn.execute("ALTER TABLE user_joins ADD COLUMN attributed_farm_id TEXT NOT NULL DEFAULT ''")
            if "attributed_farm_name" not in uj_cols:
                conn.execute("ALTER TABLE user_joins ADD COLUMN attributed_farm_name TEXT NOT NULL DEFAULT ''")
            if "attributed_order_id" not in uj_cols:
                conn.execute("ALTER TABLE user_joins ADD COLUMN attributed_order_id TEXT NOT NULL DEFAULT ''")

    @property
    def raid_mode_active(self) -> bool:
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

    def _get_admin_ids(self, chat_id: str) -> Set[int]:
        now_ts = time.time()
        if self._admin_ids and (now_ts - self._admin_cache_ts) < 600:
            return self._admin_ids
        if not chat_id:
            return self._admin_ids
        try:
            res = self.tg._call("getChatAdministrators", {"chat_id": chat_id})
            if res.get("ok") and isinstance(res.get("result"), list):
                ids: Set[int] = set()
                for item in res["result"]:
                    uid = int((item.get("user") or {}).get("id", 0) or 0)
                    if uid:
                        ids.add(uid)
                self._admin_ids = ids
                self._admin_cache_ts = now_ts
        except Exception:
            pass
        return self._admin_ids

    def _find_recent_order_attribution(self, conn: sqlite3.Connection, is_premium: int, now_ts: float) -> tuple[str, str, str]:
        """So'nggi 24 soat ichida yuborilgan mos buyurtmaga (fermaga) a'zoni bog'laydi (drop >5% kuzatuvi uchun)."""
        cutoff = now_ts - 24 * 3600
        has_fo = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='failover_orders'"
        ).fetchone()
        if has_fo:
            row = conn.execute(
                """
                SELECT farm_id, farm_name, order_id FROM failover_orders
                WHERE sent_ts >= ? AND is_premium = ? AND status NOT IN ('Canceled', 'Refunded')
                ORDER BY sent_ts DESC LIMIT 1
                """,
                (cutoff, int(is_premium)),
            ).fetchone()
            if row:
                return str(row["farm_id"]), str(row["farm_name"]), str(row["order_id"])
        if is_premium:
            has_rl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='premium_ripen_ledger'"
            ).fetchone()
            if has_rl:
                row = conn.execute(
                    """
                    SELECT farm_id, farm_name, order_id FROM premium_ripen_ledger
                    WHERE sent_ts >= ? AND expires_ts > ?
                    ORDER BY sent_ts DESC LIMIT 1
                    """,
                    (cutoff, now_ts),
                ).fetchone()
                if row:
                    return str(row["farm_id"]), str(row["farm_name"]), str(row["order_id"])
        return "", "", ""

    def _record_join(
        self,
        user_id: int,
        username: str,
        full_name: str,
        now_ts: float,
        is_premium: bool = False,
    ) -> None:
        prem_i = 1 if is_premium else 0
        with self._lock, self._connect() as conn:
            fid, fname, oid = self._find_recent_order_attribution(conn, prem_i, now_ts)
            conn.execute(
                """
                INSERT INTO user_joins (user_id, username, full_name, joined_ts, is_premium, status, left_ts, attributed_farm_id, attributed_farm_name, attributed_order_id)
                VALUES (?, ?, ?, ?, ?, 'member', 0.0, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    username = excluded.username,
                    full_name = excluded.full_name,
                    joined_ts = excluded.joined_ts,
                    is_premium = MAX(user_joins.is_premium, excluded.is_premium),
                    status = 'member',
                    left_ts = 0.0,
                    attributed_farm_id = CASE WHEN excluded.attributed_farm_id != '' THEN excluded.attributed_farm_id ELSE user_joins.attributed_farm_id END,
                    attributed_farm_name = CASE WHEN excluded.attributed_farm_name != '' THEN excluded.attributed_farm_name ELSE user_joins.attributed_farm_name END,
                    attributed_order_id = CASE WHEN excluded.attributed_order_id != '' THEN excluded.attributed_order_id ELSE user_joins.attributed_order_id END
                """,
                (int(user_id), username or "", full_name or "", now_ts, prem_i, fid, fname, oid),
            )

    def _record_leave(self, user_obj: Dict[str, Any], now_ts: float, dry_run: bool = False) -> Optional[Dict[str, Any]]:
        """
        Guruhdan chiqib ketgan (status: left) foydalanuvchini darhol 'left' deb belgilaydi:
        - Agar Premium bo'lsa, Pishayotgan (<48h) yoki Pishgan (48h+) hisoblagichidan ayiradi
        - Avtomatik almashtirish buferiga qo'shadi (>= 10 ta yig'ilganda drip_queue ga navbatga soladi)
        """
        uid = int(user_obj.get("id", 0) or 0)
        if not uid:
            return None
        u_is_prem = 1 if user_obj.get("is_premium") else 0
        uname = str(user_obj.get("username", "") or "")
        full_name = f"{user_obj.get('first_name', '')} {user_obj.get('last_name', '')}".strip()

        with self._lock, self._connect() as conn:
            prev = conn.execute(
                """
                SELECT joined_ts, is_premium, status, left_ts, attributed_farm_id, attributed_farm_name, attributed_order_id
                FROM user_joins WHERE user_id = ?
                """,
                (uid,),
            ).fetchone()

            # Botning o'zi tozalagan a'zo: "o'zi chiqdi" deb ikkinchi marta hisoblanmaydi
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'member_exit_log'").fetchone() and conn.execute(
                "SELECT 1 FROM member_exit_log WHERE user_id = ? AND reason IN ('bot_removed', 'raid_removed') AND ts > ?", (uid, now_ts - 600)
            ).fetchone():
                return None

            # Bir xil chiqish uchun left_chat_member + chat_member ikki marta yozilmasligi (30s dedupe)
            if prev and prev["status"] == "left" and (now_ts - float(prev["left_ts"] or 0.0)) < 30.0:
                return None

            is_prem = 1 if (u_is_prem or (prev and int(prev["is_premium"]))) else 0
            joined_ts = float(prev["joined_ts"]) if prev else 0.0
            attr_fid = str(prev["attributed_farm_id"]) if prev and prev["attributed_farm_id"] else ""
            attr_fname = str(prev["attributed_farm_name"]) if prev and prev["attributed_farm_name"] else ""
            attr_oid = str(prev["attributed_order_id"]) if prev and prev["attributed_order_id"] else ""

            if not attr_fid:
                attr_fid, attr_fname, attr_oid = self._find_recent_order_attribution(conn, is_prem, now_ts)

            if prev:
                conn.execute(
                    """
                    UPDATE user_joins
                    SET status = 'left', left_ts = ?, is_premium = MAX(is_premium, ?),
                        attributed_farm_id = CASE WHEN attributed_farm_id = '' THEN ? ELSE attributed_farm_id END,
                        attributed_farm_name = CASE WHEN attributed_farm_name = '' THEN ? ELSE attributed_farm_name END,
                        attributed_order_id = CASE WHEN attributed_order_id = '' THEN ? ELSE attributed_order_id END
                    WHERE user_id = ?
                    """,
                    (now_ts, is_prem, attr_fid, attr_fname, attr_oid, uid),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO user_joins (user_id, username, full_name, joined_ts, is_premium, status, left_ts, attributed_farm_id, attributed_farm_name, attributed_order_id)
                    VALUES (?, ?, ?, ?, ?, 'left', ?, ?, ?, ?)
                    """,
                    (uid, uname, full_name, now_ts, is_prem, now_ts, attr_fid, attr_fname, attr_oid),
                )

            was_ripening = 0
            was_ripe = 0
            if is_prem:
                if joined_ts > 0 and (now_ts - joined_ts) >= 48 * 3600:
                    was_ripe = 1
                else:
                    was_ripening = 1

            conn.execute(
                """
                INSERT INTO member_leaves (user_id, is_premium, left_ts, was_ripening, was_ripe, attributed_farm_id, attributed_farm_name, attributed_order_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (uid, is_prem, now_ts, was_ripening, was_ripe, attr_fid, attr_fname, attr_oid),
            )

        deducted = False
        if is_prem:
            deducted = self.drip_engine.deduct_premium_drop(
                is_ripe=bool(was_ripe),
                farm_id=attr_fid,
                order_id=attr_oid,
                count=1,
            )

        # ZERO-WASTE QOIDA: darhol pul sarflab yangi buyurtma urmaymiz!
        # Avval failover_autopilot.check_orders_retry_and_refill() bepul panel Refill yuboradi;
        # faqat Refill 24 soatda bermasa yoki 30d tugashiga <= 72h qolsa yangi tomchi navbatga qo'shiladi.
        return {
            "user_id": uid,
            "is_premium": bool(is_prem),
            "deducted": deducted,
            "queued_replacement": 0,
            "farm_name": attr_fname,
        }

    def register_unexpected_joins(self, count: int, chat_id: str, planned_per_min: int = 0, dry_run: bool = False) -> Optional[Dict[str, Any]]:
        """O'chirilgan: SMM tomchi obunachilarini xato bloklamaslik uchun RAID_MODE ban/lockdown qilinmaydi."""
        return None

    def _delete_message(self, chat_id: str, message_id: int, dry_run: bool = False) -> Dict[str, Any]:
        if dry_run:
            return {"ok": True, "simulated": True, "action": "deleteMessage", "message_id": message_id}
        return self.tg._call("deleteMessage", {"chat_id": chat_id, "message_id": int(message_id)})

    def unban_all_recorded_members(self, dry_run: bool = False) -> Dict[str, Any]:
        """
        Avval bot tomonidan guruhda qayd etilgan (user_joins) barcha non-admin foydalanuvchilarni
        unbanChatMember(only_if_banned=True) bilan blokdan chiqaradi.
        only_if_banned=True faqat ban qilinganlarga ta'sir qiladi, hozirgi a'zolarni chiqarmaydi!
        """
        chat_id = str(getattr(self.tg, "group_id", "") or "").strip()
        if not chat_id:
            return {"ok": False, "reason": "no_group_id", "checked": 0, "unbanned_ok": 0, "errors": 0}

        # Agar eski RAID_MODE lockdown qolib ketgan bo'lsa, guruh ruxsatlarini darhol ochamiz
        try:
            with self._lock, self._connect() as conn:
                st = conn.execute("SELECT lockdown_active FROM autopilot_state WHERE id = 1").fetchone()
                if st and int(st["lockdown_active"]):
                    self.shield.release_lockdown(self.tg, dry_run=dry_run)
                    conn.execute("UPDATE autopilot_state SET lockdown_active = 0 WHERE id = 1")
        except Exception:
            pass

        admin_ids = self._get_admin_ids(chat_id) if not dry_run else set()

        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT uj.user_id
                FROM user_joins uj
                LEFT JOIN unban_recovery_done ur ON ur.user_id = uj.user_id
                WHERE ur.user_id IS NULL
                ORDER BY uj.joined_ts DESC
                """
            ).fetchall()

        user_ids = [int(r["user_id"]) for r in rows if int(r["user_id"]) not in admin_ids]
        unbanned_ok = 0
        errors = 0
        now_ts = time.time()

        print(f"[unban_recovery] Boshlanmoqda: chat={chat_id}, tekshiriladigan user_id={len(user_ids)} ta (adminlar={len(admin_ids)} ta o'tkazib yuborildi)", flush=True)

        for uid in user_ids:
            if dry_run:
                unbanned_ok += 1
                continue
            res = self.tg._call(
                "unbanChatMember",
                {"chat_id": chat_id, "user_id": uid, "only_if_banned": "true"},
            )
            if not res.get("ok") and int(res.get("error_code", 0) or 0) == 429:
                retry_after = float(((res.get("parameters") or {}).get("retry_after")) or 3)
                time.sleep(min(retry_after + 0.5, 15.0))
                res = self.tg._call(
                    "unbanChatMember",
                    {"chat_id": chat_id, "user_id": uid, "only_if_banned": "true"},
                )

            ok_flag = 1 if res.get("ok") else 0
            if ok_flag:
                unbanned_ok += 1
            else:
                errors += 1

            with self._lock, self._connect() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO unban_recovery_done (user_id, unbanned_ts, ok) VALUES (?, ?, ?)",
                    (uid, now_ts, ok_flag),
                )
            time.sleep(0.05)

        summary = (
            f"🔓 XAVFSIZLIK TUZATISHI + UNBAN YAKUNLANDI\n"
            f"• banChatMember va RAID_MODE bloklovi 100% O'CHIRILDI (bot endi hech kimni ban/kick qilmaydi).\n"
            f"• Faqat reklama silkalari va joined/left tizim xabarlari deleteMessage bilan o'chiriladi.\n"
            f"• Bazadan tekshirilgan user_id: {len(user_ids)} ta | unbanChatMember(only_if_banned=True) muvaffaqiyatli: {unbanned_ok} ta | xato: {errors} ta."
        )
        print(f"[unban_recovery] {summary}", flush=True)
        if not dry_run:
            self.tg.send(summary)

        return {
            "ok": True,
            "checked": len(user_ids),
            "unbanned_ok": unbanned_ok,
            "errors": errors,
        }

    def handle_update(self, upd: Dict[str, Any], planned_per_min: int = 0, dry_run: bool = False) -> Dict[str, Any]:
        """
        Har bir Telegram update'ni tekshiradi:
        - HECH KIMNI ban yoki kick qilmaydi!
        - Faqat joined/left tizim xabarlarini va non-admin reklama silkalarini o'chiradi (deleteMessage).
        """
        actions: List[str] = []
        now_ts = time.time()
        target_group = str(getattr(self.tg, "group_id", "") or "").strip()

        msg = upd.get("message") or {}
        if msg:
            chat_id = str(msg.get("chat", {}).get("id", ""))
            msg_id = int(msg.get("message_id", 0) or 0)
            is_target_group = (not target_group) or (chat_id == target_group)

            if is_target_group and chat_id.startswith("-"):
                # 1. "joined / left" tizim xabarlarini o'chirish (foydalanuvchiga tegmasdan!)
                new_members = msg.get("new_chat_members") or []
                left_member = msg.get("left_chat_member")
                if new_members or left_member:
                    if msg_id:
                        self._delete_message(chat_id, msg_id, dry_run=dry_run)
                        self.deleted_service_msgs += 1
                        actions.append("DELETE_SERVICE_MSG")

                if new_members:
                    for u in new_members:
                        uid = int(u.get("id", 0) or 0)
                        if uid:
                            fname = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
                            uname = str(u.get("username", "") or "")
                            self._record_join(uid, uname, fname, float(msg.get("date") or now_ts), is_premium=bool(u.get("is_premium")))

                if left_member and isinstance(left_member, dict):
                    l_res = self._record_leave(left_member, now_ts, dry_run=dry_run)
                    if l_res:
                        actions.append(f"RECORD_LEFT({l_res['user_id']}{',PREM' if l_res['is_premium'] else ''})")

                # 2. Xabar yozilganda taqiqlangan reklama silka bo'lsa -> FAQAT xabarni o'chirish (ban YO'Q!)
                sender = msg.get("from") or {}
                sender_id = int(sender.get("id", 0) or 0)
                if sender_id and not sender.get("is_bot") and not new_members and not left_member:
                    admin_ids = self._get_admin_ids(chat_id) if not dry_run else set()
                    if sender_id not in admin_ids and self.is_link_or_ad_message(msg):
                        if msg_id:
                            self._delete_message(chat_id, msg_id, dry_run=dry_run)
                            self.deleted_ad_msgs += 1
                            actions.append(f"DELETE_AD_MSG({msg_id})")

        # chat_member update: kirish (member) va chiqish (left) kuzatuvi (ban/kick/raid YO'Q)
        cm = upd.get("chat_member") or {}
        if cm:
            chat_id = str(cm.get("chat", {}).get("id", ""))
            is_target_group = (not target_group) or (chat_id == target_group)
            new_st = str(cm.get("new_chat_member", {}).get("status", ""))
            old_st = str(cm.get("old_chat_member", {}).get("status", ""))
            u = cm.get("new_chat_member", {}).get("user") or {}
            uid = int(u.get("id", 0) or 0)
            if is_target_group and uid:
                # linkli ham, linksiz (ochiq username) ham; "restricted" bo'lib kirgan a'zo ham hisobga olinadi
                if old_st in ("left", "kicked") and (new_st == "member" or (new_st == "restricted" and cm["new_chat_member"].get("is_member"))):
                    fname = f"{u.get('first_name', '')} {u.get('last_name', '')}".strip()
                    uname = str(u.get("username", "") or "")
                    self._record_join(uid, uname, fname, float(cm.get("date") or now_ts), is_premium=bool(u.get("is_premium")))
                elif old_st in ("member", "restricted", "administrator") and (
                        new_st in ("left", "kicked") or (new_st == "restricted" and cm["new_chat_member"].get("is_member") is False)):
                    l_res = self._record_leave(u, float(cm.get("date") or now_ts), dry_run=dry_run)
                    if l_res:
                        actions.append(f"RECORD_LEFT({l_res['user_id']}{',PREM' if l_res['is_premium'] else ''})")

        return {"actions": actions, "raid_mode": False}

    def tick(self, dry_run: bool = False) -> None:
        """Har 60 soniyada chaqiriladi: kuniga 3-4 marta jonli Poll tashlaydi."""
        now_ts = time.time()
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
