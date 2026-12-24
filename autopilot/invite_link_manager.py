import os
import re
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Deque, Dict, Optional, Tuple

from db_utils import DB_WRITE_LOCK, connect_sqlite

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))

TELEGRAM_LINK_NAME_MAX = 32


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def is_force_private_link() -> bool:
    return _env_bool("FORCE_PRIVATE_LINK", True)


def is_allow_public_link() -> bool:
    return _env_bool("ALLOW_PUBLIC_LINK", False)


def is_strict_per_order_link() -> bool:
    return _env_bool("STRICT_PER_ORDER_LINK", True)


def get_chunk_qty_limits() -> Tuple[int, int]:
    """MIN_CHUNK_QTY / TARGET_CHUNK_QTY (.env orqali sozlanadigan; 0 bo'lsa standart rejim)."""
    try:
        min_c = max(0, int(os.environ.get("MIN_CHUNK_QTY", "0") or "0"))
    except Exception:
        min_c = 0
    try:
        tgt_c = max(0, int(os.environ.get("TARGET_CHUNK_QTY", "0") or "0"))
    except Exception:
        tgt_c = 0
    return min_c, tgt_c


def assert_private_invite_link(link: str, context_label: str = "") -> Tuple[bool, str]:
    """
    Global kod darajasidagi qat'iy himoya:
    FORCE_PRIVATE_LINK=true va ALLOW_PUBLIC_LINK=false paytida faqat 'https://t.me/+...' formatiga ruxsat beradi!
    """
    clean = str(link or "").strip()
    if is_allow_public_link() and not is_force_private_link():
        return (bool(clean), "" if clean else "Bo'sh link")
    if clean.startswith("https://t.me/+") and len(clean) > len("https://t.me/+") + 4:
        return True, ""
    return (
        False,
        f"PRIVATE_LINK_GUARD_BLOCKED ({context_label or 'panel'}): faqat https://t.me/+... ruxsat etiladi, berilgan='{clean[:40]}'",
    )


EXTRA_PANEL_SHORT_CODES: Dict[str, str] = {}


def register_panel_short_code(panel_key: str, short_code: str) -> None:
    """Yangi panel qo'shilganda 1-config orqali qisqa kodini dinamik ro'yxatdan o'tkazadi."""
    norm = re.sub(r"[^a-z0-9]", "", str(panel_key or "").lower())
    code = re.sub(r"[^A-Za-z0-9]", "", str(short_code or "")).upper()[:4]
    if norm and code:
        EXTRA_PANEL_SHORT_CODES[norm] = code


def panel_short_code(farm_name: str, api_url: str = "") -> str:
    """Har bir SMM panel uchun qisqa 2 belgili kod (link name <= 32 belgi uchun)."""
    blob = f"{farm_name} {api_url}".lower().replace(" ", "").replace("-", "").replace("_", "")
    for key, code in EXTRA_PANEL_SHORT_CODES.items():
        if key in blob:
            return code
    mapping = [
        ("1xpanel", "1X"),
        ("smmserver", "SS"),
        ("growfollows", "GF"),
        ("spiderpanel", "SP"),
        ("whalesmm", "WS"),
        ("7panel", "7P"),
        ("sevenpanel", "7P"),
        ("smmttop", "ST"),
        ("smmmain", "SM"),
        ("smmcloud", "SC"),
        ("caspersmm", "CS"),
        ("lordofpanels", "LP"),
        ("thelordofthepanels", "LP"),
        ("smmdevil", "SD"),
        ("igprovider", "IG"),
        ("smmprovider", "SP"),
        ("smmpanelking", "PK"),
    ]
    for key, code in mapping:
        if key in blob:
            return code
    letters = re.sub(r"[^A-Za-z0-9]", "", str(farm_name or "PM")).upper()
    # Raqamli prefiksni (masalan "52. ") o'tkazib yuborish
    letters = re.sub(r"^[0-9]+", "", letters)
    return (letters[:2] or "PM")


def format_invite_link_name(
    panel_code: str,
    service_id: int,
    qty: int,
    order_id: Optional[str] = None,
    hhmm: Optional[str] = None,
) -> str:
    """
    Telegram'ning 32 belgili link name limitiga qat'iy mos nom yaratadi:
    - Zakazdan oldin: P{panel_code}_{service_id}_{qty}_{HHMM} (masalan P1X_750_500_2115)
    - Zakazdan keyin: P{panel_code}_{service_id}_{order_id}   (masalan P1X_750_334102)
    """
    code = re.sub(r"[^A-Za-z0-9]", "", str(panel_code or "PM")).upper()[:4] or "PM"
    sid_str = str(int(service_id))
    qty_str = str(int(qty))
    # BIG_5 (SP117_, SP167_, ST4443_, ST4424_, WS2339_, SM1091_, 7P21069_) maxsus formati <=32 belgi
    if code in ("SP", "WS", "ST", "SM", "7P"):
        if order_id:
            oid_clean = re.sub(r"[^A-Za-z0-9]", "", str(order_id))
            return f"{code}{sid_str}_{oid_clean}"[:32]
        t_part = hhmm or datetime.now(TASHKENT_TZ).strftime("%H%M")
        return f"{code}{sid_str}_{qty_str}_{t_part}"[:32]
    prefix = code if code.startswith("P") else f"P{code}"
    if order_id:
        oid_clean = re.sub(r"[^A-Za-z0-9]", "", str(order_id))
        candidate = f"{prefix}_{sid_str}_{oid_clean}"
        if len(candidate) <= TELEGRAM_LINK_NAME_MAX:
            return candidate
        avail = TELEGRAM_LINK_NAME_MAX - len(prefix) - len(sid_str) - 2
        if avail >= 4:
            return f"{prefix}_{sid_str}_{oid_clean[-avail:]}"[:TELEGRAM_LINK_NAME_MAX]
        return candidate[:TELEGRAM_LINK_NAME_MAX]
    stamp = hhmm or datetime.now(TASHKENT_TZ).strftime("%H%M")
    candidate = f"{prefix}_{sid_str}_{qty_str}_{stamp}"
    return candidate[:TELEGRAM_LINK_NAME_MAX]


class PrivateInviteLinkManager:
    """
    Global modular '1 zakaz = 1 alohida yangi PRIVATE invite link' menejeri + Global Rate Limiter.
    - creates_join_request=False
    - member_limit=None (MAJBURIY: 30D Refill uchun)
    - expire_date=None (30 kun tirik qolishi uchun)
    - Global rate limiter (soatlik/kunlik kuzatuv + min interval + FloodWait/RetryAfter exponential backoff).
    - Link yaratib bo'lmasa None qaytaradi — HECH QACHON ochiq linkka tushirmaydi!
    """

    def __init__(
        self,
        tg: Any,
        db_path: Optional[str | Path] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
    ) -> None:
        self.tg = tg
        self.db_path = Path(db_path) if db_path else None
        self.sleep_fn = sleep_fn
        self.max_retries = max(1, int(max_retries))
        self.min_interval_sec = max(0.0, float(os.environ.get("INVITE_LINK_MIN_INTERVAL_SEC", "1.2") or "1.2"))
        self.max_per_hour = max(10, int(os.environ.get("INVITE_LINK_MAX_PER_HOUR", "180") or "180"))
        self.max_per_day = max(50, int(os.environ.get("INVITE_LINK_MAX_PER_DAY", "2000") or "2000"))
        self._rate_lock = threading.Lock()
        self._last_create_ts: float = 0.0
        self._created_timestamps: Deque[float] = deque()
        if self.db_path:
            self._init_rate_table()

    def _init_rate_table(self) -> None:
        if not self.db_path:
            return
        with DB_WRITE_LOCK, connect_sqlite(self.db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS invite_link_rate_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_ts REAL NOT NULL,
                    panel_code TEXT NOT NULL DEFAULT '',
                    service_id INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            cutoff = time.time() - 86400
            rows = conn.execute(
                "SELECT created_ts FROM invite_link_rate_log WHERE created_ts >= ? ORDER BY created_ts ASC",
                (cutoff,),
            ).fetchall()
            for r in rows:
                self._created_timestamps.append(float(r["created_ts"]))

    def _prune_window(self, now_ts: float) -> Tuple[int, int]:
        day_cutoff = now_ts - 86400
        hour_cutoff = now_ts - 3600
        while self._created_timestamps and self._created_timestamps[0] < day_cutoff:
            self._created_timestamps.popleft()
        daily_cnt = len(self._created_timestamps)
        hourly_cnt = sum(1 for t in self._created_timestamps if t >= hour_cutoff)
        return hourly_cnt, daily_cnt

    def get_rate_stats(self) -> Dict[str, int]:
        with self._rate_lock:
            h, d = self._prune_window(time.time())
        return {
            "hourly_created": h,
            "hourly_limit": self.max_per_hour,
            "daily_created": d,
            "daily_limit": self.max_per_day,
        }

    def _record_created(self, panel_code: str, service_id: int) -> None:
        now_ts = time.time()
        with self._rate_lock:
            self._last_create_ts = now_ts
            self._created_timestamps.append(now_ts)
            self._prune_window(now_ts)
        if self.db_path:
            try:
                with DB_WRITE_LOCK, connect_sqlite(self.db_path) as conn:
                    conn.execute(
                        "INSERT INTO invite_link_rate_log (created_ts, panel_code, service_id) VALUES (?, ?, ?)",
                        (now_ts, str(panel_code), int(service_id)),
                    )
            except Exception:
                pass

    def _call_with_retry(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        backoff = 1.5
        last_res: Dict[str, Any] = {"ok": False, "description": "unknown error"}
        for attempt in range(self.max_retries):
            res = self.tg._call(method, payload)
            last_res = res if isinstance(res, dict) else {"ok": False, "description": str(res)}
            if last_res.get("ok"):
                return last_res
            err_code = int(last_res.get("error_code") or 0)
            params = last_res.get("parameters") or {}
            retry_after = params.get("retry_after")
            desc = str(last_res.get("description") or "").lower()
            if retry_after is not None or err_code == 429 or "flood" in desc or "too many requests" in desc:
                wait_sec = float(retry_after) + 1.0 if retry_after is not None else backoff
                wait_sec = min(wait_sec, 60.0)
                print(
                    f"[invite_link] FloodWait/RetryAfter ({method}, attempt {attempt + 1}/{self.max_retries}): {wait_sec:.1f}s kutilmoqda",
                    flush=True,
                )
                self.sleep_fn(wait_sec)
                backoff = min(backoff * 2.0, 30.0)
                continue
            if attempt < self.max_retries - 1 and (err_code >= 500 or err_code == 0):
                self.sleep_fn(backoff)
                backoff = min(backoff * 2.0, 15.0)
                continue
            break
        return last_res

    def create_named_link(self, name: str, chat_id: Optional[str] = None) -> Optional[str]:
        """Doimiy (panel/servisga biriktiriladigan) yopiq invite link: admin tasdig'isiz, muddatsiz, limitsiz."""
        target_chat = str(chat_id or getattr(self.tg, "group_id", "") or "").strip()
        if not target_chat:
            return None
        res = self._call_with_retry(
            "createChatInviteLink",
            {"chat_id": target_chat, "name": str(name)[:32], "creates_join_request": "false"},
        )
        url = str((res.get("result") or {}).get("invite_link") or "").strip() if res.get("ok") else ""
        if not url:
            print(f"[invite_link] doimiy link yaratilmadi ({name}): {str(res.get('description', ''))[:120]}", flush=True)
        return url or None

    def create_order_link(
        self,
        panel_code: str,
        service_id: int,
        qty: int,
        chat_id: Optional[str] = None,
    ) -> Optional[Dict[str, str]]:
        """
        Har bir yangi zakaz uchun mutlaqo yangi PRIVATE invite link yaratadi.
        Global rate limiter + creates_join_request=False + member_limit=None + expire_date=None.
        """
        target_chat = str(chat_id or getattr(self.tg, "group_id", "") or "").strip()
        if not target_chat:
            return None

        with self._rate_lock:
            now_ts = time.time()
            h_cnt, d_cnt = self._prune_window(now_ts)
            if h_cnt >= self.max_per_hour or d_cnt >= self.max_per_day:
                print(
                    f"[invite_link] RATE_LIMIT_HOLD: soatlik={h_cnt}/{self.max_per_hour}, kunlik={d_cnt}/{self.max_per_day} — zakaz navbatda ushlab turiladi.",
                    flush=True,
                )
                return None
            gap = self.min_interval_sec - (now_ts - self._last_create_ts)
        if gap > 0:
            self.sleep_fn(gap)

        link_name = format_invite_link_name(panel_code, service_id, qty)
        payload: Dict[str, Any] = {
            "chat_id": target_chat,
            "name": link_name,
            "creates_join_request": "false",
        }
        # member_limit=None va expire_date=None -> 30D Refill uchun cheklovsiz
        res = self._call_with_retry("createChatInviteLink", payload)
        if not res.get("ok"):
            print(
                f"[invite_link] Yangi private link yaratib bo'lmadi ({link_name}): {res.get('description', 'error')}",
                flush=True,
            )
            return None
        invite_url = str((res.get("result") or {}).get("invite_link") or "").strip()
        ok_guard, err_guard = assert_private_invite_link(invite_url, panel_code)
        if not ok_guard:
            print(f"[invite_link] {err_guard}", flush=True)
            return None
        self._record_created(panel_code, service_id)
        return {"invite_link": invite_url, "link_name": link_name}

    def rename_order_link(
        self,
        invite_link: str,
        panel_code: str,
        service_id: int,
        order_id: str,
        qty: int,
        chat_id: Optional[str] = None,
    ) -> str:
        """
        Panel order_id qaytargach link nomini P{panel_code}_{service_id}_{order_id} ko'rinishida (<=32 belgi) yangilaydi.
        """
        target_chat = str(chat_id or getattr(self.tg, "group_id", "") or "").strip()
        new_name = format_invite_link_name(panel_code, service_id, qty, order_id=order_id)
        if not target_chat or not invite_link:
            return new_name
        payload: Dict[str, Any] = {
            "chat_id": target_chat,
            "invite_link": invite_link,
            "name": new_name,
            "creates_join_request": "false",
        }
        res = self._call_with_retry("editChatInviteLink", payload)
        if not res.get("ok"):
            print(
                f"[invite_link] editChatInviteLink ogohlantirish ({new_name}): {res.get('description', 'error')}",
                flush=True,
            )
        return new_name

    def cleanup_expired_links(
        self,
        conn: sqlite3.Connection,
        min_age_days: int = 30,
        chat_id: Optional[str] = None,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        """
        30 kundan oshgan va muammosiz yopilgan (alert_state='OK', support da'vosi yo'q)
        eski invite linklarni /cleanup_old_links buyrug'i orqali revoke qiladi.
        30 kun ichidagi yoki muammoli linklarga HECH QACHON tegmaydi!
        """
        cutoff = time.time() - max(30, int(min_age_days)) * 86400
        rows = conn.execute(
            """
            SELECT id, order_id, invite_link, link_name, alert_state, created_at
            FROM panel_orders
            WHERE created_at <= ?
              AND alert_state = 'OK'
              AND COALESCE(support_note, '') = ''
              AND invite_link != ''
              AND COALESCE(link_revoked, 0) = 0
            ORDER BY id ASC LIMIT 50
            """,
            (cutoff,),
        ).fetchall()
        target_chat = str(chat_id or getattr(self.tg, "group_id", "") or "").strip()
        revoked = 0
        skipped = 0
        for r in rows:
            if dry_run or not target_chat:
                skipped += 1
                continue
            res = self._call_with_retry(
                "revokeChatInviteLink",
                {"chat_id": target_chat, "invite_link": str(r["invite_link"])},
            )
            if res.get("ok"):
                conn.execute("UPDATE panel_orders SET link_revoked = 1 WHERE id = ?", (int(r["id"]),))
                revoked += 1
            else:
                skipped += 1
        return {"candidates": len(rows), "revoked": revoked, "skipped": skipped, "dry_run": dry_run}
