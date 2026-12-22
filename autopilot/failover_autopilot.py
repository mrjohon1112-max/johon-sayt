import json
import math
import os
import random
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from big5_autopilot import Big5AutopilotEngine
from competitor_spy import CompetitorSpy
from db_utils import DB_WRITE_LOCK, connect_sqlite
from farm_scanner import (
    MAX_RATES_1K,
    MEMBER_TIERS,
    MID_NITRO_MAX_1K,
    PRIMARY_CEILING_1K,
    api_post,
    classify_nitro_tier,
    is_allowed_premium_3_slot,
    is_cis_geo_allowed,
    is_primary_5_farm,
    is_real_telegram_premium_service,
    load_configured_farms,
    scan_all_real_premium_under_2usd,
    to_usd,
)
from invite_link_manager import (
    assert_private_invite_link,
    get_chunk_qty_limits,
    is_force_private_link,
    is_strict_per_order_link,
    panel_short_code,
)
from micro_drip_engine import MicroDripAntiSpamEngine
from order_attribution_tracker import OrderAttributionTracker
from shield_radar import ShieldRadar

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


def now_tashkent() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S (Toshkent)")


def current_hour_key_tashkent() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H")


def today_str() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")


class SmmFailoverClient:
    def __init__(self, url: str, key: str, timeout: float = 20.0) -> None:
        self.url = url.strip()
        self.key = key.strip()
        self.timeout = timeout

    def post(self, params: Dict[str, Any]) -> Dict[str, Any]:
        if not self.url or not self.key:
            return {"error": "API_NOT_SET"}
        body = urllib.parse.urlencode({"key": self.key, **params}).encode("utf-8")
        req = urllib.request.Request(
            self.url,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Mozilla/5.0"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            return {"error": str(exc)}

    def add(self, service_id: int, link: str, qty: int, enforce_private: bool = True) -> Dict[str, Any]:
        if enforce_private:
            ok_link, err_link = assert_private_invite_link(link, f"SmmFailoverClient #{service_id}")
            if not ok_link:
                return {"error": err_link}
        return self.post({"action": "add", "service": int(service_id), "link": link, "quantity": int(qty)})

    def status(self, order_id: str) -> Dict[str, Any]:
        return self.post({"action": "status", "order": str(order_id)})

    def refill(self, order_id: str) -> Dict[str, Any]:
        return self.post({"action": "refill", "order": str(order_id)})

    def cancel(self, order_id: str) -> Dict[str, Any]:
        return self.post({"action": "cancel", "orders": str(order_id)})

    def balance(self) -> Dict[str, Any]:
        return self.post({"action": "balance"})


class TgBotReporter:
    def __init__(self, token: Optional[str] = None, chat_id: Optional[str] = None, group_id: Optional[str] = None) -> None:
        self.token = (token or os.environ.get("TELEGRAM_BOT_TOKEN", "") or os.environ.get("BOT_TOKEN", "")).strip()
        self.chat_id = (chat_id or os.environ.get("TELEGRAM_CHAT_ID", "") or os.environ.get("ADMIN_ID", "")).strip()
        self.group_id = (group_id or os.environ.get("TARGET_GROUP_ID", "")).strip()

    def _call(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.token:
            return {"ok": False}
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = urllib.parse.urlencode(payload).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=25.0) as r:
                return json.loads(r.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as he:
            try:
                raw = he.read().decode("utf-8", errors="replace")
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                pass
            return {"ok": False, "error_code": int(getattr(he, "code", 0) or 0), "description": str(he)}
        except Exception as exc:
            return {"ok": False, "description": str(exc)}

    def get_chat_member(self, user_id: int) -> Dict[str, Any]:
        if not self.group_id or not user_id:
            return {"ok": False}
        return self._call("getChatMember", {"chat_id": self.group_id, "user_id": int(user_id)})

    def send(self, text: str, chat_id: Optional[str] = None) -> None:
        target = (chat_id or self.chat_id).strip()
        if not target:
            return
        for start in range(0, len(text), 3800):
            self._call("sendMessage", {"chat_id": target, "text": text[start:start + 3800], "disable_web_page_preview": True})

    def get_members(self) -> Optional[int]:
        if not self.group_id:
            return None
        res = self._call("getChatMemberCount", {"chat_id": self.group_id})
        if res.get("ok") and "result" in res:
            return int(res["result"])
        return None

    def get_chat_member_count_by_ref(self, chat_ref: str) -> Optional[int]:
        ref = (chat_ref or "").strip()
        if not ref:
            return None
        if ref.startswith("https://t.me/") or ref.startswith("http://t.me/") or ref.startswith("t.me/"):
            slug = ref.split("t.me/", 1)[-1].split("/", 1)[0].split("?", 1)[0].strip()
            if not slug or slug.startswith("+") or slug.startswith("joinchat"):
                return None
            ref = f"@{slug}"
        elif not ref.startswith("@") and not ref.lstrip("-").isdigit():
            ref = f"@{ref}"
        res = self._call("getChatMemberCount", {"chat_id": ref})
        if res.get("ok") and "result" in res:
            return int(res["result"])
        return None

    def create_private_invite_link(self, name: str = "SmmServer") -> Optional[str]:
        """Guruh uchun doimiy private invite link (https://t.me/+...) yaratadi yoki eksport qiladi."""
        if not self.group_id:
            return None
        res = self._call(
            "createChatInviteLink",
            {"chat_id": self.group_id, "name": name[:32], "creates_join_request": "false"},
        )
        if res.get("ok"):
            link = str((res.get("result") or {}).get("invite_link") or "").strip()
            if link:
                return link
        exp = self._call("exportChatInviteLink", {"chat_id": self.group_id})
        if exp.get("ok"):
            link = str(exp.get("result") or "").strip()
            if link:
                return link
        return None


def _extract_domain(api_url: str) -> str:
    try:
        host = urllib.parse.urlparse(str(api_url or "").strip()).netloc
        return host.replace("www.", "") if host else str(api_url or "")
    except Exception:
        return str(api_url or "")


class FailoverAutopilot16:
    """
    20+ Fermali 100% Avtopilot:
    - Qat'iy Narx Qulfi (Hard Price Ceiling): 45d/30d/20d <= $1.45/1K, 15d <= $1.10/1K.
      $1.45/1K dan qimmat tariflar avtomatik oqimga umuman qo'shilmaydi!
    - MicroDripAntiSpamEngine: har soat boshida 4-5 ta tomchiga bo'lib (11-17 daq, ±18%),
      har 60 soniyada pop_due_drops() orqali yuboradi.
    - Cheksiz aylana (Infinite Loop): max_cap_per_link limitida faqat tirik (expires_ts > now)
      buyurtmalar hisoblanadi.
    - 5-daqiqalik Auto-Retry, 15-daq Large-Group Canary Check (BLACKLIST_LARGE_GROUP),
      20-daq Pending Cancel+Retry, va drop sezilsa avtomatik action=refill!
    - $5.00 Low Balance Watchdog (har 30 daq, 4h anti-spam) + TOP-1 Monopoliya Qulfi (1.15x).
    - Telegram komandalar: /holat, /48h, /rank1, /hujum, /comp, /start_auto, /pause.
    """

    HARD_PRICE_CEILING = dict(MAX_RATES_1K)
    PRIMARY_PRICE_CEILING = dict(PRIMARY_CEILING_1K)
    LOW_BALANCE_THRESHOLD_USD = 5.00  # Barcha faol panellar uchun past balans chegarasi $5.00
    SPEND_ALERT_STEP_USD = 5.00       # Har $5.00 sarflanganda Telegram hisobot
    ADVANCE_WARNING_HOURS = 2.0       # Balans tugashi / NITRO avto-yoqilishidan 2 soat oldin ogohlantirish
    ACTIVE_FARM_MIN_BAL_USD = 0.05    # $0.00 zaxira fermalar spam qilmaydi
    BALANCE_ALERT_COOLDOWN_SEC = 4 * 3600
    ADVANCE_WARN_COOLDOWN_SEC = 2 * 3600
    TARGET_TOTAL_CAPACITY = 1_050_000 # 3 ta yirik Premium server sig'imi
    TARGET_PREM_CAPACITY = 900_000    # Qat'iy maqsad: 900,000 haqiqiy Telegram Premium (is_premium=True)
    MAX_PREM_DROP_QTY = 1000          # Har bir Premium zakaz/tomchi <= 1,000 (500–1,000 drip-feed)
    PENDING_STALL_TIMEOUT_SEC = 20 * 60
    CANARY_CHECK_MIN_AGE_SEC = 15 * 60

    RAMP_ALLOWED_TIERS = [
        (1, 3,   ("45d", "30d", "base_365d", "search_click", "views")),
        (4, 7,   ("45d", "30d", "base_365d", "search_click", "views")),
        (8, 11,  ("45d", "30d", "20d", "base_365d", "search_click", "views")),
        (12, 14, ("45d", "30d", "base_365d", "search_click", "views")),
    ]
    MONOPOLY_ALLOWED_TIERS = ("45d", "30d", "base_365d", "search_click", "views")

    def __init__(
        self,
        db_path: str | Path,
        farms_json_path: str | Path,
        target_link: str,
        daily_budget_usd: float = 75.0,
        tg: Optional[TgBotReporter] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.farms_json_path = Path(farms_json_path)
        self.target_link = target_link.strip()
        self.daily_budget_usd = float(daily_budget_usd)
        self.tg = tg or TgBotReporter()
        self.shield = ShieldRadar()
        self.comp_spy = CompetitorSpy(self.db_path)
        self.drip_engine = MicroDripAntiSpamEngine(self.db_path)
        self.drip_engine.backfill_micro_test_premiums()
        self.panel_tracker = OrderAttributionTracker(self.db_path, self.tg)
        self.big5 = Big5AutopilotEngine(self.db_path, self.tg, self.panel_tracker)
        self._star_scan_cooldown_until: float = 0.0
        self._star_scan_delay_sec: float = 1.2
        self._star_scan_batch_size: int = 50
        self._star_scan_cycles: int = 0
        self._lock = DB_WRITE_LOCK
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS autopilot_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    started_ts REAL NOT NULL,
                    monopoly_mode INTEGER NOT NULL DEFAULT 0,
                    short_waves_on INTEGER NOT NULL DEFAULT 1,
                    shield_until_ts REAL NOT NULL DEFAULT 0.0,
                    shield_mult REAL NOT NULL DEFAULT 1.0,
                    shield_reason TEXT NOT NULL DEFAULT 'NORMAL',
                    last_members INTEGER NOT NULL DEFAULT 0,
                    last_expected_gain INTEGER NOT NULL DEFAULT 0,
                    current_rank INTEGER NOT NULL DEFAULT 0,
                    lockdown_active INTEGER NOT NULL DEFAULT 0,
                    last_epi REAL NOT NULL DEFAULT 0.0,
                    paused INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS farm_cooldowns (
                    farm_id TEXT PRIMARY KEY,
                    cooldown_until_ts REAL NOT NULL DEFAULT 0.0,
                    fail_reason TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS large_group_blacklist (
                    farm_id TEXT PRIMARY KEY,
                    service_id INTEGER NOT NULL DEFAULT 0,
                    farm_name TEXT NOT NULL DEFAULT '',
                    reason TEXT NOT NULL DEFAULT '',
                    blacklisted_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS balance_alert_log (
                    farm_key TEXT PRIMARY KEY,
                    farm_name TEXT NOT NULL,
                    last_balance_usd REAL NOT NULL DEFAULT 0.0,
                    last_alert_ts REAL NOT NULL DEFAULT 0.0,
                    checked_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS farm_registry (
                    farm_id TEXT PRIMARY KEY,
                    parent_farm TEXT NOT NULL DEFAULT '',
                    farm_name TEXT NOT NULL DEFAULT '',
                    tier TEXT NOT NULL DEFAULT '',
                    service_id INTEGER NOT NULL DEFAULT 0,
                    rate_per_1k REAL NOT NULL DEFAULT 0.0,
                    max_cap INTEGER NOT NULL DEFAULT 0,
                    role TEXT NOT NULL DEFAULT 'PRIMARY',
                    mode TEXT NOT NULL DEFAULT 'PRIMARY',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS failover_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date_str TEXT NOT NULL,
                    farm_id TEXT NOT NULL,
                    farm_name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    service_id INTEGER NOT NULL,
                    order_id TEXT NOT NULL,
                    quantity INTEGER NOT NULL,
                    is_premium INTEGER NOT NULL DEFAULT 1,
                    cost_usd REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'Pending',
                    sent_ts REAL NOT NULL,
                    ripen_ts REAL NOT NULL,
                    expires_ts REAL NOT NULL,
                    sent_tashkent TEXT NOT NULL,
                    retried INTEGER NOT NULL DEFAULT 0,
                    refill_requested INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS compensation_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    date_str TEXT NOT NULL,
                    tier_group TEXT NOT NULL,
                    qty_needed INTEGER NOT NULL,
                    qty_filled INTEGER NOT NULL DEFAULT 0,
                    source_window TEXT NOT NULL DEFAULT '',
                    created_ts REAL NOT NULL
                );
                """
            )
            if conn.execute("SELECT id FROM autopilot_state WHERE id = 1").fetchone() is None:
                conn.execute(
                    "INSERT INTO autopilot_state (id, started_ts, monopoly_mode, short_waves_on, shield_until_ts, shield_mult, shield_reason, last_members, last_expected_gain, current_rank, lockdown_active, last_epi, paused) VALUES (1, ?, 0, 1, 0.0, 1.0, 'NORMAL', 0, 0, 0, 0, 0.0, 0)",
                    (time.time(),),
                )
            st_cols = {r["name"] for r in conn.execute("PRAGMA table_info(autopilot_state)").fetchall()}
            if "lockdown_active" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN lockdown_active INTEGER NOT NULL DEFAULT 0")
            if "last_epi" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN last_epi REAL NOT NULL DEFAULT 0.0")
            if "paused" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN paused INTEGER NOT NULL DEFAULT 0")
            if "target_prem_total" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN target_prem_total INTEGER NOT NULL DEFAULT 500000")
            if "target_base_total" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN target_base_total INTEGER NOT NULL DEFAULT 200000")
            if "boost_hourly_extra" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN boost_hourly_extra INTEGER NOT NULL DEFAULT 0")
            if "boost_until_ts" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN boost_until_ts REAL NOT NULL DEFAULT 0.0")
            if "last_global_rotation" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN last_global_rotation TEXT NOT NULL DEFAULT '2026-12-16 18:44'")
            if "allow_expensive_backup" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN allow_expensive_backup INTEGER NOT NULL DEFAULT 0")
            if "last_comp_check_ts" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN last_comp_check_ts REAL NOT NULL DEFAULT 0.0")
            if "nitro_stage" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN nitro_stage INTEGER NOT NULL DEFAULT 0")
            if "last_spend_alert_date" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN last_spend_alert_date TEXT NOT NULL DEFAULT ''")
            if "last_spend_alert_milestone" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN last_spend_alert_milestone INTEGER NOT NULL DEFAULT 0")
            if "global_search_boost" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN global_search_boost REAL NOT NULL DEFAULT 1.0")
            if "global_search_boost_until" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN global_search_boost_until REAL NOT NULL DEFAULT 0.0")
            if "global_search_boost_reason" not in st_cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN global_search_boost_reason TEXT NOT NULL DEFAULT 'NORMAL'")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS advance_warning_log (
                    warn_key TEXT PRIMARY KEY,
                    last_sent_ts REAL NOT NULL DEFAULT 0.0,
                    last_msg TEXT NOT NULL DEFAULT ''
                )
                """
            )
            conn.execute(
                "UPDATE autopilot_state SET last_global_rotation = '2026-12-16 18:44' WHERE id = 1 AND (last_global_rotation IS NULL OR last_global_rotation = '')"
            )

            fo_cols = {r["name"] for r in conn.execute("PRAGMA table_info(failover_orders)").fetchall()}
            if "retried" not in fo_cols:
                conn.execute("ALTER TABLE failover_orders ADD COLUMN retried INTEGER NOT NULL DEFAULT 0")
            if "refill_requested" not in fo_cols:
                conn.execute("ALTER TABLE failover_orders ADD COLUMN refill_requested INTEGER NOT NULL DEFAULT 0")
            if "refill_requested_ts" not in fo_cols:
                conn.execute("ALTER TABLE failover_orders ADD COLUMN refill_requested_ts REAL NOT NULL DEFAULT 0.0")
            if "replacement_queued" not in fo_cols:
                conn.execute("ALTER TABLE failover_orders ADD COLUMN replacement_queued INTEGER NOT NULL DEFAULT 0")
            if "pool" not in fo_cols:
                conn.execute("ALTER TABLE failover_orders ADD COLUMN pool TEXT NOT NULL DEFAULT 'MAIN'")
            if "order_link" not in fo_cols:
                conn.execute("ALTER TABLE failover_orders ADD COLUMN order_link TEXT NOT NULL DEFAULT ''")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS private_invite_links (
                    link_key TEXT PRIMARY KEY,
                    invite_link TEXT NOT NULL,
                    created_ts REAL NOT NULL
                )
                """
            )
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            if has_uj:
                uj_cols = {r["name"] for r in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
                if "star_lost" not in uj_cols:
                    conn.execute("ALTER TABLE user_joins ADD COLUMN star_lost INTEGER NOT NULL DEFAULT 0")
                if "star_lost_ts" not in uj_cols:
                    conn.execute("ALTER TABLE user_joins ADD COLUMN star_lost_ts REAL NOT NULL DEFAULT 0.0")
                if "last_star_check_ts" not in uj_cols:
                    conn.execute("ALTER TABLE user_joins ADD COLUMN last_star_check_ts REAL NOT NULL DEFAULT 0.0")
                if "pre_renewed" not in uj_cols:
                    conn.execute("ALTER TABLE user_joins ADD COLUMN pre_renewed INTEGER NOT NULL DEFAULT 0")
                if "pre_renew_order_id" not in uj_cols:
                    conn.execute("ALTER TABLE user_joins ADD COLUMN pre_renew_order_id TEXT NOT NULL DEFAULT ''")
                if "pre_renewed_at" not in uj_cols:
                    conn.execute("ALTER TABLE user_joins ADD COLUMN pre_renewed_at REAL NOT NULL DEFAULT 0.0")

    def sync_farm_registry(self, slots: List[Dict[str, Any]]) -> None:
        """farms_active.json dagi ASOSIY (PRIMARY), NITRO ZAXIRA va TEST_ONLY kanallarni autopilot.db ga saqlaydi."""
        if not slots:
            return
        now_str = now_tashkent()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM farm_registry")
            for s in slots:
                is_test = bool(s.get("test_only"))
                is_nitro = bool(s.get("emergency_only")) and not is_test
                mode = "TEST_ONLY" if is_test else ("NITRO_LOCKED" if is_nitro else "PRIMARY")
                enabled_int = 0 if (is_test or is_nitro) else (1 if s.get("enabled", True) else 0)
                conn.execute(
                    """
                    INSERT OR REPLACE INTO farm_registry
                    (farm_id, parent_farm, farm_name, tier, service_id, rate_per_1k, max_cap, role, mode, enabled, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(s.get("farm_id", "")),
                        str(s.get("parent_farm", "")),
                        str(s.get("name", "")),
                        str(s.get("tier", "")),
                        int(s.get("service_id", 0)),
                        float(s.get("rate_per_1k", 0.0)),
                        int(s.get("max_cap_per_link", 0)),
                        str(s.get("role", "PRIMARY")),
                        mode,
                        enabled_int,
                        now_str,
                    ),
                )

            # 1xPanel [base_365d] pauzada qoladi; 1xPanel [30d #566] va LordOfPanels (30d + base_365d parallel) faol!
            marker_id = "_marker_lord_dual_active_v3"
            if conn.execute("SELECT 1 FROM farm_cooldowns WHERE farm_id = ?", (marker_id,)).fetchone() is None:
                until_pause = time.time() + 30 * 86400
                reason_pause = "1xPanel [base_365d] pauza — o'rnini LordOfPanels [base_365d] yopmoqda (Refill kuzatilmoqda)"
                for s in slots:
                    blob = f"{s.get('name', '')} {s.get('api_url', '')}".lower()
                    if "1xpanel" in blob:
                        if int(s.get("service_id", 0)) == 566:
                            conn.execute("DELETE FROM farm_cooldowns WHERE farm_id = ?", (s["farm_id"],))
                        elif str(s.get("tier", "")) == "base_365d":
                            conn.execute(
                                """
                                INSERT INTO farm_cooldowns (farm_id, cooldown_until_ts, fail_reason)
                                VALUES (?, ?, ?)
                                ON CONFLICT(farm_id) DO UPDATE SET cooldown_until_ts = excluded.cooldown_until_ts, fail_reason = excluded.fail_reason
                                """,
                                (s["farm_id"], until_pause, reason_pause),
                            )
                    elif "lordofpanels" in blob and str(s.get("tier", "")) in ("30d", "base_365d"):
                        conn.execute("DELETE FROM farm_cooldowns WHERE farm_id = ?", (s["farm_id"],))
                conn.execute(
                    "INSERT INTO farm_cooldowns (farm_id, cooldown_until_ts, fail_reason) VALUES (?, 0.0, 'applied')",
                    (marker_id,),
                )
            # YAKUNIY 3-SERVER PREMIUM KONFIGURATSIYA: 1xPanel #750, SmmServer #3757/#3762, GrowFollows #2941 eski cooldown/blacklistni tozalash
            big3_marker = "_marker_3big_premium_servers_v1"
            if conn.execute("SELECT 1 FROM farm_cooldowns WHERE farm_id = ?", (big3_marker,)).fetchone() is None:
                for s in slots:
                    if is_allowed_premium_3_slot(str(s.get("name", "")), str(s.get("api_url", "")), int(s.get("service_id", 0))):
                        conn.execute("DELETE FROM farm_cooldowns WHERE farm_id = ?", (s["farm_id"],))
                        conn.execute("DELETE FROM large_group_blacklist WHERE farm_id = ?", (s["farm_id"],))
                conn.execute(
                    "INSERT INTO farm_cooldowns (farm_id, cooldown_until_ts, fail_reason) VALUES (?, 0.0, 'applied')",
                    (big3_marker,),
                )

    def _load_slots(self) -> List[Dict[str, Any]]:
        if not self.farms_json_path.exists():
            return []
        try:
            data = json.loads(self.farms_json_path.read_text(encoding="utf-8"))
            self.sync_farm_registry(data)
            return [s for s in data if s.get("enabled", True) and not s.get("test_only")]
        except Exception:
            return []

    def run_cheap_micro_test(self, requested_qty: int = 100, dry_run: bool = False) -> str:
        """Faqat TEST_ONLY anomal arzon ID'lar (headsmm 6796/6798/6809, smmdevil 744) uchun 100-500 talik yagona micro-test."""
        if not self.farms_json_path.exists():
            return "⚠️ farms_active.json topilmadi."
        all_data = json.loads(self.farms_json_path.read_text(encoding="utf-8"))
        test_slots = [s for s in all_data if s.get("test_only")]
        if not test_slots:
            return "⚠️ TEST_ONLY ro'yxatida xizmat topilmadi."
        if not self.target_link:
            return "⚠️ TARGET_LINK sozlanmagan."

        base_qty = max(100, min(500, int(requested_qty)))
        lines = [f"🧪 ANOMAL ARZON MICRO-TEST ({now_tashkent()} | Limit: 100–500 ta):"]
        now_ts = time.time()
        today = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")

        for s in test_slots:
            q = max(base_qty, int(s.get("min_qty", 100)))
            q = min(500, q)
            client = SmmFailoverClient(s["api_url"], s["api_key"])
            bal = client.balance()
            bal_usd = float(bal.get("balance", 0.0)) if isinstance(bal, dict) and "balance" in bal else 0.0
            est_cost = round((q / 1000.0) * float(s["rate_per_1k"]), 4)
            if bal_usd < max(0.05, est_cost):
                lines.append(
                    f"⏸️ {s['name']} (ID {s['service_id']}, ${s['rate_per_1k']:.3f}/1K): Balans yetarli emas (${bal_usd:.2f}, kerak ~${est_cost:.3f})"
                )
                continue
            if dry_run:
                lines.append(f"🧪 [DRY] {s['name']} ID {s['service_id']} -> {q} ta (~${est_cost:.3f})")
                continue
            p_code = panel_short_code(str(s.get("name", "")), str(s.get("api_url", "")))
            link_info = self.panel_tracker.link_manager.create_order_link(p_code, int(s["service_id"]), q)
            if not link_info:
                lines.append(f"⚠️ {s['name']} ID {s['service_id']}: yangi private invite link yaratib bo'lmadi — zakaz yuborilmadi")
                continue
            res = client.add(int(s["service_id"]), link_info["invite_link"], q)
            if isinstance(res, dict) and "order" in res:
                oid = str(res["order"])
                final_lname = self.panel_tracker.link_manager.rename_order_link(
                    link_info["invite_link"], p_code, int(s["service_id"]), oid, q
                )
                self.panel_tracker.record_external_panel_order(
                    panel=p_code.lower(),
                    service_id=int(s["service_id"]),
                    order_id=oid,
                    invite_link=link_info["invite_link"],
                    link_name=final_lname,
                    qty=q,
                    rate_per_1k=float(s["rate_per_1k"]),
                    charge=est_cost,
                )
                with self._lock, self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO failover_orders
                        (date_str, farm_id, farm_name, tier, service_id, order_id, quantity, is_premium, cost_usd, status, sent_ts, ripen_ts, expires_ts, sent_tashkent)
                        VALUES (?, ?, ?, 'test_only', ?, ?, ?, 1, ?, 'Pending', ?, ?, ?, ?)
                        """,
                        (today, s["farm_id"], s["name"], int(s["service_id"]), oid, q, est_cost, now_ts, now_ts + 48 * 3600, now_ts + 30 * 86400, now_tashkent()),
                    )
                lines.append(f"✅ {s['name']} | ID {s['service_id']} | {q} ta (~${est_cost:.3f}) -> Order #{oid}")
            else:
                err = res.get("error", "API xato") if isinstance(res, dict) else "API xato"
                lines.append(f"❌ {s['name']} | ID {s['service_id']} | Xato: {err}")

        lines.append("ℹ️ Haqiqiy 30d Premium ekanini guruhdagi joinlardan tekshiring; tasdiqlansa 1-o'ringa ko'taramiz.")
        return "\n".join(lines)

    def _put_farm_on_cooldown(self, conn: sqlite3.Connection, farm_id: str, minutes: int, reason: str) -> None:
        conn.execute(
            """
            INSERT INTO farm_cooldowns (farm_id, cooldown_until_ts, fail_reason)
            VALUES (?, ?, ?)
            ON CONFLICT(farm_id) DO UPDATE SET
                cooldown_until_ts = excluded.cooldown_until_ts,
                fail_reason = excluded.fail_reason
            """,
            (farm_id, time.time() + minutes * 60, reason),
        )

    def _blacklist_large_group(self, conn: sqlite3.Connection, farm_id: str, service_id: int, farm_name: str, reason: str) -> None:
        conn.execute(
            """
            INSERT INTO large_group_blacklist (farm_id, service_id, farm_name, reason, blacklisted_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(farm_id) DO UPDATE SET
                reason = excluded.reason,
                blacklisted_at = excluded.blacklisted_at
            """,
            (farm_id, int(service_id), farm_name, reason, now_tashkent()),
        )

    def _allowed_tiers(self, day_num: int, monopoly_mode: bool, short_waves_on: bool) -> tuple[str, ...]:
        if monopoly_mode or day_num > 20:
            allowed = self.MONOPOLY_ALLOWED_TIERS
        else:
            allowed = self.MONOPOLY_ALLOWED_TIERS
            for d1, d2, tiers in self.RAMP_ALLOWED_TIERS:
                if d1 <= day_num <= d2:
                    allowed = tiers
                    break
        if monopoly_mode or not short_waves_on:
            allowed = tuple(t for t in allowed if t not in ("20d", "15d"))
        return allowed

    def get_active_farm_usage(self, conn: sqlite3.Connection, farm_id: str, now_ts: float) -> int:
        """Cheksiz aylana (Infinite Loop): faqat tirik (expires_ts > now) buyurtmalarni hisoblaydi."""
        row = conn.execute(
            """
            SELECT COALESCE(SUM(quantity), 0) AS c
            FROM failover_orders
            WHERE farm_id = ? AND expires_ts > ? AND status NOT IN ('Canceled', 'Refunded')
            """,
            (farm_id, now_ts),
        ).fetchone()
        return int(row["c"]) if row else 0

    def get_2m_capacity_summary(self, slots: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
        all_slots = slots if slots is not None else self._load_slots()
        now_ts = time.time()
        total_cap = 0
        prem_cap = 0
        active_live = 0
        with self._lock, self._connect() as conn:
            bl = {r["farm_id"] for r in conn.execute("SELECT farm_id FROM large_group_blacklist").fetchall()}
            for s in all_slots:
                if s["farm_id"] in bl:
                    continue
                tier = s.get("tier", "")
                if float(s.get("rate_per_1k", 999)) > self.HARD_PRICE_CEILING.get(tier, 1.45):
                    continue
                max_c = int(s.get("max_cap_per_link", 0))
                used = self.get_active_farm_usage(conn, s["farm_id"], now_ts)
                avail = max(0, max_c - used)
                active_live += used
                total_cap += avail
                if tier in ("45d", "30d", "20d", "15d"):
                    prem_cap += avail
        warnings: List[str] = []
        if total_cap < self.TARGET_TOTAL_CAPACITY:
            warnings.append(f"⚠️ Umumiy sig'im 2,000,000 dan kam: {total_cap:,}")
        if prem_cap < self.TARGET_PREM_CAPACITY:
            warnings.append(f"⚠️ Premium zaxira 950,000 dan kam: {prem_cap:,}")
        return {
            "total_available_cap": total_cap,
            "prem_available_cap": prem_cap,
            "active_live_orders_qty": active_live,
            "blacklisted_count": len(bl),
            "ok_2m": total_cap >= self.TARGET_TOTAL_CAPACITY,
            "ok_950k_prem": prem_cap >= self.TARGET_PREM_CAPACITY,
            "warnings": warnings,
        }

    def _estimate_farm_daily_need_usd(
        self,
        farm_key: str,
        farm_name: str,
        farm_url: str,
        active_farm_count: int,
        slots: Optional[List[Dict[str, Any]]] = None,
    ) -> float:
        """
        Joriy tezlik/kvota bo'yicha berilgan ferma uchun kunlik zarur USD miqdorini hisoblaydi.
        """
        now_ts = time.time()
        slots_list = slots if slots is not None else self._load_slots()
        flow_st = self.get_safe_daily_member_flow_status()
        safe_cap = max(25_000, int(flow_st.get("safe_daily_cap", 32_000)))
        eff_budget, _ = self.get_effective_daily_budget()

        # Ushbu fermaga tegishli eng arzon 30d Premium narxi
        rates = [
            float(s["rate_per_1k"])
            for s in slots_list
            if str(s.get("parent_farm") or s["farm_id"].split("_")[0]) == farm_key
            and s.get("tier") in ("30d", "45d")
            and s.get("refill")
            and not s.get("test_only")
        ]
        avg_rate = min(rates) if rates else 1.45

        # Oxirgi 24 soatdagi real sarf (agar buyurtmalar bo'lsa)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT COALESCE(SUM(cost_usd), 0.0) AS s, COUNT(*) AS c
                FROM failover_orders
                WHERE (farm_id LIKE ? OR LOWER(farm_name) LIKE ?)
                  AND sent_ts >= ? AND status NOT IN ('Canceled', 'Refunded')
                """,
                (f"{farm_key}_%", f"%{farm_name.split('. ', 1)[-1].lower()}%", now_ts - 86400),
            ).fetchone()
            recent_24h_spend = float(row["s"]) if row else 0.0
            recent_24h_cnt = int(row["c"]) if row else 0

        share_cnt = max(1, min(6, active_farm_count or 4))
        quota_share_usd = (safe_cap / float(share_cnt)) * (avg_rate / 1000.0)
        budget_share_usd = eff_budget / float(share_cnt)
        baseline = max(quota_share_usd, budget_share_usd)
        if recent_24h_cnt >= 3 and recent_24h_spend > 0:
            daily_need = max(baseline, recent_24h_spend * 1.10)
        else:
            daily_need = baseline
        return round(max(5.0, min(eff_budget, daily_need)), 2)

    def _check_spend_milestone_alert(self, dry_run: bool = False) -> Optional[str]:
        """Har $5.00 sarflanganda Telegram'ga aniq sarf hisoboti yuboradi."""
        if dry_run:
            return None
        today = today_str()
        with self._lock, self._connect() as conn:
            st = dict(conn.execute(
                "SELECT last_spend_alert_date, last_spend_alert_milestone FROM autopilot_state WHERE id = 1"
            ).fetchone())
            row = conn.execute(
                """
                SELECT COALESCE(SUM(cost_usd), 0.0) AS s,
                       COALESCE(SUM(quantity), 0) AS q,
                       COUNT(*) AS c
                FROM failover_orders
                WHERE date_str = ? AND status NOT IN ('Canceled', 'Refunded')
                """,
                (today,),
            ).fetchone()
            spent_today = float(row["s"]) if row else 0.0
            qty_today = int(row["q"]) if row else 0
            ord_cnt = int(row["c"]) if row else 0

            last_date = str(st.get("last_spend_alert_date") or "")
            last_ms = int(st.get("last_spend_alert_milestone") or 0) if last_date == today else 0
            curr_ms = int(spent_today // self.SPEND_ALERT_STEP_USD)
            if curr_ms <= last_ms or curr_ms < 1:
                return None

            conn.execute(
                "UPDATE autopilot_state SET last_spend_alert_date = ?, last_spend_alert_milestone = ? WHERE id = 1",
                (today, curr_ms),
            )

        eff_budget, budget_label = self.get_effective_daily_budget()
        flow_st = self.get_safe_daily_member_flow_status()
        avg_1k = (spent_today / (qty_today / 1000.0)) if qty_today > 0 else 0.0
        milestone_usd = curr_ms * self.SPEND_ALERT_STEP_USD
        msg = "\n".join([
            f"💵 SARF HISOBOTI (${milestone_usd:.2f} chegarasi | {now_tashkent()})",
            f"• Bugungi jami sarf: ${spent_today:.2f} / ${eff_budget:.2f} [{budget_label}]",
            f"• Yuborildi: {qty_today:,} ta ({ord_cnt} ta buyurtma) | O'rtacha 1K: ${avg_1k:.3f}",
            f"• Xavfsiz oqim: {flow_st['sent_total_today']:,} / {flow_st['safe_daily_cap']:,} ta ({flow_st['band_label']})",
        ])
        self.tg.send(msg)
        return msg

    @staticmethod
    def nitro_stage_label(stage: int) -> str:
        if stage >= 2:
            return "To'liq NITRO ($2.81–$4.00/1K)"
        if stage == 1:
            return "O'rta NITRO ($2.01–$2.80/1K)"
        return "ASOSIY (<= $2.00/1K)"

    def evaluate_auto_nitro_stage(
        self,
        slots: Optional[List[Dict[str, Any]]] = None,
        bal_info: Optional[Dict[str, Any]] = None,
        send_alerts: bool = True,
    ) -> Dict[str, Any]:
        """
        Guruh kattalashib kunlik xavfsiz oqim oshganda yoki ASOSIY (<= $2.00/1K) fermalar
        sig'imi/balansi/tezligi yetmay qolganda:
        - Avval O'rta NITRO ($2.01–$2.80/1K) ni,
        - Zarurat tug'ilganda To'liq NITRO ($2.81–$4.00/1K) ni avtomatik yoqadi.
        """
        slots_list = slots if slots is not None else self._load_slots()
        flow_st = self.get_safe_daily_member_flow_status()
        safe_cap = int(flow_st["safe_daily_cap"])
        now_ts = time.time()

        bal_map: Dict[str, float] = {}
        if bal_info and bal_info.get("results"):
            for r in bal_info["results"]:
                if r.get("ok") and r.get("usd") is not None:
                    bal_map[str(r["id"])] = float(r["usd"])

        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT nitro_stage, allow_expensive_backup FROM autopilot_state WHERE id = 1").fetchone())
            prev_stage = int(st.get("nitro_stage") or 0)
            manual_unlock = bool(int(st.get("allow_expensive_backup") or 0))
            bl = {r["farm_id"] for r in conn.execute("SELECT farm_id FROM large_group_blacklist").fetchall()}
            cds = {
                r["farm_id"]: float(r["cooldown_until_ts"])
                for r in conn.execute("SELECT farm_id, cooldown_until_ts FROM farm_cooldowns").fetchall()
            }
            if not bal_map:
                for brow in conn.execute("SELECT farm_key, last_balance_usd FROM balance_alert_log").fetchall():
                    bal_map[str(brow["farm_key"])] = float(brow["last_balance_usd"])

            def _tier_health(target_ntier: str) -> tuple[int, int, float]:
                usable_farms = set()
                usable_cap = 0
                usable_bal = 0.0
                counted_bal_keys = set()
                for s in slots_list:
                    if s.get("tier") not in ("30d", "45d") or not s.get("refill") or s.get("test_only"):
                        continue
                    if s["farm_id"] in bl or cds.get(s["farm_id"], 0.0) > now_ts:
                        continue
                    nt = s.get("nitro_tier") or classify_nitro_tier(float(s.get("rate_per_1k", 0)), bool(s.get("emergency_only")))
                    if nt != target_ntier:
                        continue
                    pkey = str(s.get("parent_farm") or s["farm_id"].split("_")[0])
                    known_b = bal_map.get(pkey, float(s.get("balance_usd") or 0.0))
                    if known_b < self.ACTIVE_FARM_MIN_BAL_USD:
                        continue
                    rem_cap = max(0, int(s.get("max_cap_per_link", 0)) - self.get_active_farm_usage(conn, s["farm_id"], now_ts))
                    if rem_cap < int(s.get("min_qty", 10)):
                        continue
                    usable_farms.add(pkey)
                    usable_cap += rem_cap
                    if pkey not in counted_bal_keys:
                        usable_bal += known_b
                        counted_bal_keys.add(pkey)
                return len(usable_farms), usable_cap, round(usable_bal, 2)

            p_cnt, p_cap, p_bal = _tier_health("PRIMARY")
            m_cnt, m_cap, m_bal = _tier_health("MID_NITRO")
            f_cnt, f_cap, f_bal = _tier_health("FULL_NITRO")

            # Avto-bosqich qarori:
            # 1) Qo'lda /unlock_backup yoqilgan bo'lsa -> kamida Stage 2
            # 2) ASOSIY faol fermalar yetarli bo'lmasa (soni == 0, yoki bo'sh sig'im < safe_cap, yoki balans < $3.00 va O'rta NITRO kerak)
            #    -> Stage 1 (O'rta NITRO)
            # 3) ASOSIY + O'rta NITRO ham yetarli bo'lmasa (yoki 150K+ katta oqimda sig'im yetmasa)
            #    -> Stage 2 (To'liq NITRO)
            need_mid = (p_cnt == 0) or (p_cap < safe_cap) or (safe_cap >= 50_000 and p_cnt < 2)
            need_full = need_mid and ((p_cnt + m_cnt == 0) or ((p_cap + m_cap) < safe_cap) or (safe_cap >= 60_000 and (p_cnt + m_cnt) < 2))

            if manual_unlock:
                new_stage = 2
            elif need_full:
                new_stage = 2
            elif need_mid:
                new_stage = 1
            else:
                new_stage = 0

            if new_stage != prev_stage:
                conn.execute("UPDATE autopilot_state SET nitro_stage = ? WHERE id = 1", (new_stage,))

        if send_alerts and new_stage > prev_stage:
            reason_txt = (
                f"ASOSIY faol fermalar: {p_cnt} ta (sig'im {p_cap:,}, balans ${p_bal:.2f}) | "
                f"Xavfsiz oqim: {safe_cap:,}/kun"
            )
            self.tg.send(
                f"🚀 AVTO-NITRO YOQILDI: {self.nitro_stage_label(prev_stage)} -> {self.nitro_stage_label(new_stage)}\n"
                f"• Sabab: {reason_txt}\n"
                f"• O'rta NITRO faol: {m_cnt} ta (${m_bal:.2f}) | To'liq NITRO faol: {f_cnt} ta (${f_bal:.2f})"
            )

        return {
            "stage": new_stage,
            "prev_stage": prev_stage,
            "label": self.nitro_stage_label(new_stage),
            "primary": {"farms": p_cnt, "cap": p_cap, "bal": p_bal},
            "mid_nitro": {"farms": m_cnt, "cap": m_cap, "bal": m_bal},
            "full_nitro": {"farms": f_cnt, "cap": f_cap, "bal": f_bal},
        }

    def check_2h_advance_warnings(
        self,
        bal_info: Dict[str, Any],
        send_alerts: bool = True,
    ) -> List[str]:
        """
        2 SOAT OLDIN OGOHLANTIRISH (barcha bosqichlarda — ASOSIY, O'rta NITRO, To'liq NITRO):
        Joriy tezlik va balansni hisoblab, birorta ferma puli tugashiga yoki
        O'rta NITRO / To'liq NITRO avto-yoqilishiga 2 soat qolganda Telegram'ga aniq ogohlantirish yuboradi.
        """
        now_ts = time.time()
        slots = self._load_slots()
        flow_st = self.get_safe_daily_member_flow_status()
        safe_cap = max(25_000, int(flow_st["safe_daily_cap"]))
        active_farms = bal_info.get("active_farms", [])
        active_cnt = max(1, len(active_farms))

        # Oxirgi 4 soatdagi soatlik real sarf (har bir parent_farm bo'yicha)
        farm_hourly_burn: Dict[str, float] = {}
        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT nitro_stage FROM autopilot_state WHERE id = 1").fetchone())
            curr_stage = int(st.get("nitro_stage") or 0)
            for r in conn.execute(
                """
                SELECT farm_id, COALESCE(SUM(cost_usd), 0.0) AS s
                FROM failover_orders
                WHERE sent_ts >= ? AND status NOT IN ('Canceled', 'Refunded')
                GROUP BY farm_id
                """,
                (now_ts - 4 * 3600,),
            ).fetchall():
                pkey = str(r["farm_id"]).split("_")[0]
                farm_hourly_burn[pkey] = farm_hourly_burn.get(pkey, 0.0) + float(r["s"]) / 4.0

        # Har bir faol ferma uchun 2 soatda tugash tekshiruvi
        expiring_2h_items: List[str] = []
        primary_bal_total = 0.0
        primary_burn_total = 0.0
        mid_bal_total = 0.0
        mid_burn_total = 0.0

        for r in bal_info.get("results", []):
            if not r.get("ok") or r.get("usd") is None:
                continue
            usd = float(r["usd"])
            if usd <= self.ACTIVE_FARM_MIN_BAL_USD:
                continue
            fid = str(r["id"])
            fname = str(r["name"]).split(". ", 1)[-1]
            domain = _extract_domain(str(r.get("url", "")))
            daily_need = self._estimate_farm_daily_need_usd(fid, r["name"], str(r.get("url", "")), active_cnt, slots)
            est_hourly = max(farm_hourly_burn.get(fid, 0.0), daily_need / 24.0)
            hours_left = (usd / est_hourly) if est_hourly > 0.01 else 99.0

            # Qaysi bosqichga tegishli?
            f_slots = [s for s in slots if str(s.get("parent_farm") or s["farm_id"].split("_")[0]) == fid and s.get("tier") == "30d" and not s.get("test_only")]
            f_tiers = {s.get("nitro_tier") or classify_nitro_tier(float(s.get("rate_per_1k", 0)), bool(s.get("emergency_only"))) for s in f_slots}
            if "PRIMARY" in f_tiers or not f_tiers:
                primary_bal_total += usd
                primary_burn_total += est_hourly
            elif "MID_NITRO" in f_tiers:
                mid_bal_total += usd
                mid_burn_total += est_hourly

            if hours_left <= self.ADVANCE_WARNING_HOURS:
                topup = max(5.0, round(daily_need, 2))
                expiring_2h_items.append(f"{fname} ({domain}) -> ${topup:.2f} (kunlik norma | qoldi: ${usd:.2f}, ~{hours_left:.1f}s)")

        sent_warnings: List[str] = []

        def _maybe_send(warn_key: str, text: str) -> None:
            with self._lock, self._connect() as conn:
                prev = conn.execute(
                    "SELECT last_sent_ts FROM advance_warning_log WHERE warn_key = ?",
                    (warn_key,),
                ).fetchone()
                last_ts = float(prev["last_sent_ts"]) if prev else 0.0
                if (now_ts - last_ts) < self.ADVANCE_WARN_COOLDOWN_SEC:
                    return
                conn.execute(
                    """
                    INSERT INTO advance_warning_log (warn_key, last_sent_ts, last_msg)
                    VALUES (?, ?, ?)
                    ON CONFLICT(warn_key) DO UPDATE SET last_sent_ts = excluded.last_sent_ts, last_msg = excluded.last_msg
                    """,
                    (warn_key, now_ts, text),
                )
            if send_alerts:
                self.tg.send(text)
            sent_warnings.append(text)

        # 1) Alohida ferma balansi 2 soat ichida tugaydi (joriy bosqichda)
        if expiring_2h_items:
            stage_name = self.nitro_stage_label(curr_stage)
            msg = (
                f"⏰ 2 SOAT OLDIN OGOHLANTIRISH: 2 soatdan keyin {stage_name} bo'yicha balans tugaydi — "
                f"quyidagi fermalarni to'ldiring:\n" + "\n".join(f"• {x}" for x in expiring_2h_items)
            )
            _maybe_send(f"bal_2h_stage_{curr_stage}", msg)

        # 2) ASOSIY tugab 2 soat ichida O'rta NITRO avto-yoqilishi kutilmoqda
        if curr_stage == 0 and primary_burn_total > 0.05 and (primary_bal_total / primary_burn_total) <= self.ADVANCE_WARNING_HOURS:
            mid_recs = self._format_nitro_stage_topup_recs(slots, "MID_NITRO", safe_cap)
            msg = (
                f"⏰ 2 SOAT OLDIN OGOHLANTIRISH: 2 soatdan keyin O'rta NITRO ($2.01–$2.80/1K) ishga tushadi / ASOSIY balans tugaydi — "
                f"quyidagi fermalarni to'ldiring:\n{mid_recs}"
            )
            _maybe_send("nitro_2h_to_mid", msg)

        # 3) O'rta NITRO ham tugab 2 soat ichida To'liq NITRO avto-yoqilishi kutilmoqda
        if curr_stage <= 1 and (primary_burn_total + mid_burn_total) > 0.05:
            comb_bal = primary_bal_total + mid_bal_total
            comb_burn = primary_burn_total + mid_burn_total
            if curr_stage == 1 and (comb_bal / comb_burn) <= self.ADVANCE_WARNING_HOURS:
                full_recs = self._format_nitro_stage_topup_recs(slots, "FULL_NITRO", safe_cap)
                msg = (
                    f"⏰ 2 SOAT OLDIN OGOHLANTIRISH: 2 soatdan keyin To'liq NITRO ($2.81–$4.00/1K) ishga tushadi / balans tugaydi — "
                    f"quyidagi fermalarni to'ldiring:\n{full_recs}"
                )
                _maybe_send("nitro_2h_to_full", msg)

        return sent_warnings

    def _format_nitro_stage_topup_recs(self, slots: List[Dict[str, Any]], target_ntier: str, safe_cap: int) -> str:
        seen: Dict[str, tuple[str, str, float]] = {}
        for s in slots:
            if s.get("tier") != "30d" or not s.get("refill") or s.get("test_only"):
                continue
            nt = s.get("nitro_tier") or classify_nitro_tier(float(s.get("rate_per_1k", 0)), bool(s.get("emergency_only")))
            if nt != target_ntier:
                continue
            pkey = str(s.get("parent_farm") or s["farm_id"].split("_")[0])
            fname = str(s.get("name", "")).split(" [", 1)[0].split(". ", 1)[-1]
            dom = _extract_domain(str(s.get("api_url", "")))
            rate = float(s.get("rate_per_1k", 2.40))
            if pkey not in seen or rate < seen[pkey][2]:
                seen[pkey] = (fname, dom, rate)
        if not seen:
            return "• O'rta/To'liq NITRO zaxira fermalari hali sozlanmagan"
        per_farm_qty = safe_cap / float(max(1, min(4, len(seen))))
        lines = []
        for fname, dom, rate in list(seen.values())[:5]:
            norm_usd = max(10.0, round((per_farm_qty / 1000.0) * rate, 2))
            lines.append(f"• {fname} ({dom}) -> ${norm_usd:.2f} (kunlik norma | ${rate:.3f}/1K)")
        return "\n".join(lines)

    def check_low_balances(self, send_alerts: bool = True) -> Dict[str, Any]:
        farms = [f for f in load_configured_farms() if f["key"] and not f["key"].startswith("API_KEY_")]
        now_ts = time.time()
        t_str = now_tashkent()

        def _fetch_one(f: Dict[str, str]) -> Dict[str, Any]:
            res = api_post(f["url"], f["key"], {"action": "balance"}, timeout=15.0)
            if isinstance(res, dict) and "balance" in res:
                raw_bal = float(res.get("balance") or 0.0)
                cur = str(res.get("currency") or "USD").upper()
                usd = round(to_usd(raw_bal, cur), 2)
                return {"id": f["id"], "name": f["name"], "url": f["url"], "ok": True, "usd": usd, "currency": cur, "raw": raw_bal}
            return {"id": f["id"], "name": f["name"], "url": f["url"], "ok": False, "usd": None, "error": str(res.get("error", "API xato")) if isinstance(res, dict) else "API xato"}

        results: List[Dict[str, Any]] = []
        if farms:
            with ThreadPoolExecutor(max_workers=min(10, len(farms))) as ex:
                futs = [ex.submit(_fetch_one, f) for f in farms]
                for fut in as_completed(futs):
                    results.append(fut.result())
        results.sort(key=lambda x: x["id"])

        active_count = sum(1 for r in results if r["ok"] and r["usd"] is not None and float(r["usd"]) > self.ACTIVE_FARM_MIN_BAL_USD)
        slots = self._load_slots()

        low_farms: List[Dict[str, Any]] = []
        active_farms: List[Dict[str, Any]] = []
        due_alert_lines: List[str] = []

        with self._lock, self._connect() as conn:
            for r in results:
                if not r["ok"] or r["usd"] is None:
                    continue
                usd = float(r["usd"])
                prev = conn.execute(
                    "SELECT last_alert_ts, last_balance_usd FROM balance_alert_log WHERE farm_key = ?",
                    (r["id"],),
                ).fetchone()
                last_alert_ts = float(prev["last_alert_ts"]) if prev else 0.0
                prev_bal = float(prev["last_balance_usd"]) if prev else 0.0

                # Faqat balans to'ldirilgan (faol) fermalar: hozir > $0.05 yoki oldin > $0.50 bo'lgan
                is_active_funded = (usd > self.ACTIVE_FARM_MIN_BAL_USD) or (prev_bal > 0.50)
                if usd > self.ACTIVE_FARM_MIN_BAL_USD:
                    active_farms.append(r)

                if is_active_funded and usd < self.LOW_BALANCE_THRESHOLD_USD:
                    low_farms.append(r)
                    just_depleted = (usd <= self.ACTIVE_FARM_MIN_BAL_USD and prev_bal > self.ACTIVE_FARM_MIN_BAL_USD)
                    if send_alerts and (just_depleted or (now_ts - last_alert_ts) >= self.BALANCE_ALERT_COOLDOWN_SEC):
                        short_name = str(r["name"]).split(". ", 1)[-1]
                        domain = _extract_domain(str(r.get("url", "")))
                        daily_need = self._estimate_farm_daily_need_usd(r["id"], r["name"], str(r.get("url", "")), max(1, active_count), slots)
                        topup_usd = max(5.0, round(max(daily_need - usd, daily_need * 0.8), 2))
                        status_tag = "TUGADI ($0.00)" if usd <= self.ACTIVE_FARM_MIN_BAL_USD else f"${usd:.2f} qoldi"
                        due_alert_lines.append(
                            f"• {short_name} ({domain}) — {status_tag} -> Kunlik oqim uchun ${topup_usd:.2f} soling"
                        )
                        last_alert_ts = now_ts

                conn.execute(
                    """
                    INSERT INTO balance_alert_log (farm_key, farm_name, last_balance_usd, last_alert_ts, checked_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(farm_key) DO UPDATE SET
                        farm_name = excluded.farm_name,
                        last_balance_usd = excluded.last_balance_usd,
                        last_alert_ts = excluded.last_alert_ts,
                        checked_at = excluded.checked_at
                    """,
                    (r["id"], r["name"], usd, last_alert_ts, t_str),
                )

        # ESKI PANELLAR UCHUN "BALANS TUGADI / PUL SOLING" ALERTLARI BUTUNLAY O'CHIRILGAN!
        # Balans ogohlantirishlari FAQAT BIG_5 ning 5 ta asosiy paneli (<$5.00) uchun ishlaydi.
        alerts_sent: List[str] = []
        if hasattr(self, "big5") and self.big5 is not None:
            self.big5.refresh_big5_balances_if_due(force=True, send_alerts=send_alerts)

        out = {
            "checked": len(results),
            "total_usd": round(sum(float(r["usd"]) for r in results if r["ok"] and r["usd"] is not None), 2),
            "active_farms": active_farms,
            "low_farms": low_farms,
            "alerts_sent": alerts_sent,
            "results": results,
        }
        if send_alerts:
            self.evaluate_auto_nitro_stage(slots=slots, bal_info=out, send_alerts=True)
            self.check_2h_advance_warnings(out, send_alerts=True)
        return out

    def activate_rank1_lock(self, reason: str = "Qo'lda /rank1 komandasi") -> str:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE autopilot_state SET monopoly_mode = 1, short_waves_on = 0, current_rank = 1 WHERE id = 1"
            )
        return (
            "👑 TOP-1 MONOPOLIYA QULFI YOQILDI (MONOPOLY_RANK1_LOCK)!\n"
            f"• Sabab: {reason}\n"
            "• Tezlik: avtomatik 1.15x ushlab turish rejimi\n"
            "• Oqim: 20d/15d o'chirildi -> 45d + 30d Premium + Global Search Click + Post Views\n"
            "• Himoya: 48h pishish va 72h oldindan o'rin yopish 24/7 faol."
        )

    def activate_manual_shield(self, mult: float = 1.85, hours: int = 12, dry_run: bool = False) -> str:
        now_ts = time.time()
        until_ts = now_ts + hours * 3600
        lock_res = self.shield.apply_lockdown(self.tg, dry_run=dry_run)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE autopilot_state
                SET shield_until_ts = ?, shield_mult = ?, shield_reason = ?, lockdown_active = 1, last_epi = 9.5
                WHERE id = 1
                """,
                (until_ts, float(mult), f"Qo'lda /hujum ({mult:.2f}x)"),
            )
        sim_tag = " [SIMULYATSIYA]" if dry_run else ""
        return (
            f"🚨 QALQON RADARI {mult:.2f}x GA KO'TARILDI ({hours} soat){sim_tag}!\n"
            f"• Lockdown (setChatPermissions): {lock_res.get('action', 'LOCKDOWN_ON')}\n"
            "• Tomchilab urish va kompensatsiya oqimi maksimal himoya rejimida."
        )

    def set_paused(self, paused: bool) -> str:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE autopilot_state SET paused = ? WHERE id = 1", (1 if paused else 0,))
        if paused:
            return "⏸️ AVTOPILOT PAUZAGA OLINDI (/pause). Yangi buyurtmalar vaqtincha to'xtatildi, monitoring faol. Davom ettirish: /start_auto"
        return "▶️ AVTOPILOT QAYTA ISHGA TUSHIRILDI (/start_auto). Tomchilab urish va 48h pishish konveyeri 24/7 faol!"

    def activate_stage2_boost(self, add_qty: int, days: int = 8) -> str:
        """
        2-Bosqich Qo'shimcha Kuchaytirish (/plus300k -> 800K, /plus400k -> 900K):
        Maqsadli bazani avtomatik 800K yoki 900K ga ko'tarib, 7-9 kun (8 kun) ichida tomchilab qo'shadi.
        """
        now_ts = time.time()
        new_target = 500_000 + int(add_qty)
        hourly_extra = math.ceil(int(add_qty) / (max(7, min(9, int(days))) * 24.0))
        until_ts = now_ts + int(days) * 86400
        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT target_prem_total FROM autopilot_state WHERE id = 1").fetchone())
            cur_target = int(st.get("target_prem_total", 500_000))
            final_target = max(new_target, cur_target + int(add_qty)) if cur_target < 900_000 else min(1_200_000, cur_target + int(add_qty))
            if add_qty == 300_000 and cur_target == 500_000:
                final_target = 800_000
            elif add_qty == 400_000 and cur_target == 500_000:
                final_target = 900_000
            conn.execute(
                """
                UPDATE autopilot_state
                SET target_prem_total = ?, boost_hourly_extra = ?, boost_until_ts = ?, paused = 0
                WHERE id = 1
                """,
                (final_target, hourly_extra, until_ts),
            )
        return (
            f"🚀 2-BOSQICH KUCHAYTIRISH YOQILDI (+{add_qty:,} Premium)!\n"
            f"• Yangi maqsadli Premium baza: {final_target:,} ta\n"
            f"• Muddat: {days} kun (7–9 kunlik silliq Micro-Drip, har 11–16 daqiqada)\n"
            f"• Qo'shimcha tezlik: +{hourly_extra:,} Prem/soat (+ 48h pishish va 72h oldindan o'rin yopish)\n"
            "• Maqsadga yetgach avtomatik yangi darajada ushlab turish (HOLD) rejimiga o'tadi."
        )

    def format_48h_pipeline(self) -> str:
        """/48h komandasi: 48 soatlik pishish konveyeri va eng yaqin pishadigan partiyalarni 1 tagacha aniq ko'rsatadi."""
        now_ts = time.time()
        ripen = self.drip_engine.get_exact_ripen_stats()
        with self._lock, self._connect() as conn:
            next_batches = conn.execute(
                """
                SELECT farm_name, tier, qty, ripen_ts, expires_ts
                FROM premium_ripen_ledger
                WHERE ripen_ts > ? AND expires_ts > ?
                ORDER BY ripen_ts ASC LIMIT 6
                """,
                (now_ts, now_ts),
            ).fetchall()
        batch_lines = [
            f"• {b['farm_name']} [{b['tier']}]: {int(b['qty']):,} ta -> {max(0.1, (float(b['ripen_ts']) - now_ts)/3600.0):.1f} soatda pishadi"
            for b in next_batches
        ] or ["• Hozircha pishish jarayonida partiya yo'q (yangi buyurtmalar yuborilganda 48h taymer ishga tushadi)"]

        real_v = self.drip_engine.get_real_verified_premium_stats()
        daily_lines = [
            f"• {d['date']}: ⭐ Pishgan(48h+): {d['prem_ripe']:,} | ⏳ Pishmoqda(<48h): {d['prem_ripening']:,} | 👤 Oddiy: {d['regular']:,}"
            for d in real_v["daily_breakdown"][-10:]
        ] or ["• Hali jonli kirishlar qayd etilmagan"]

        return "\n".join([
            f"🧬 48 SOATLIK HAQIQIY PREMIUM KONVEYERI ({now_tashkent()})",
            f"• ✅ Pishgan haqiqiy Premium ⭐ (48h+): {real_v['ripe_48h_plus']:,} ta",
            f"• ⏳ Pishayotgan haqiqiy Premium ⭐ (<48h): {real_v['ripening_in_progress']:,} ta",
            f"• ⭐ Jami haqiqiy Premium: {real_v['total_real_premium']:,} | 👤 Oddiy (yulduzchasiz): {real_v['regular_active']:,}",
            f"• ♻️ 72 soatda tugaydigan (oldindan o'rin yopish): {ripen['expiring_72h']:,} ta",
            "",
            "📅 KUNMA-KUN HAQIQIY YULDUZCHALI PREMIUM:",
            *daily_lines,
            "",
            "⏱️ Eng yaqin pishadigan partiyalar:",
            *batch_lines,
        ])

    def check_orders_retry_and_refill(self, dry_run: bool = False) -> List[str]:
        """
        Har 5 daqiqada ishlaydi:
        1) Large-Group Canary Check (15+ daqiqa): Canceled/Partial bo'lsa -> BLACKLIST_LARGE_GROUP + zaxiradan qayta urish.
        2) 20-daqiqa Pending qotib qolish: cancel API + 2h cooldown + zaxiradan darhol qayta urish (bitta tomchi ham yo'qolmaydi).
        3) Auto-Refill: tushish/partial sezilsa va refill=True bo'lsa -> avtomatik action=refill yuboradi.
        """
        if dry_run:
            return []
        slots = self._load_slots()
        slot_map = {s["farm_id"]: s for s in slots}
        now_ts = time.time()
        t_str = now_tashkent()
        today = today_str()
        alerts: List[str] = []

        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT * FROM failover_orders
                WHERE (status NOT IN ('Completed', 'Canceled', 'Refunded') OR (is_premium = 1 AND refill_requested = 0 AND sent_ts >= ?))
                ORDER BY id DESC LIMIT 30
                """,
                (now_ts - 24 * 3600,),
            ).fetchall()]

            spent_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ?",
                (today,),
            ).fetchone()["s"])

        eff_budget, _ = self.get_effective_daily_budget()
        rem_budget = max(0.0, eff_budget - spent_today)

        for r in rows:
            s = slot_map.get(r["farm_id"])
            if not s:
                continue
            client = SmmFailoverClient(s["api_url"], s["api_key"])
            # HTTP so'rov SQLite tranzaksiya va lock TASHQARISIDA bajariladi!
            res = client.status(r["order_id"])
            if "status" not in res:
                continue

            new_st = str(res["status"])
            remains = int(float(res.get("remains") or 0))
            age_sec = now_ts - float(r["sent_ts"])
            low_st = new_st.lower()

            retry_qty = 0
            is_failed_st = any(k in low_st for k in ("cancel", "partial", "fail", "error"))
            is_stalled_pending = ("pending" in low_st) and (age_sec >= self.PENDING_STALL_TIMEOUT_SEC)

            # 1-2. Qisqa DB yozish (status + blacklist/cooldown), cancel API lock tashqarisida
            do_cancel_api = is_stalled_pending and not int(r["retried"]) and bool(s.get("cancel"))
            if do_cancel_api:
                client.cancel(r["order_id"])

            with self._lock, self._connect() as conn:
                conn.execute("UPDATE failover_orders SET status = ? WHERE id = ?", (new_st, r["id"]))

                if is_failed_st and not int(r["retried"]):
                    if age_sec >= self.CANARY_CHECK_MIN_AGE_SEC or "cancel" in low_st or "partial" in low_st:
                        self._blacklist_large_group(
                            conn, r["farm_id"], int(r["service_id"]), r["farm_name"],
                            f"Katta guruhda #{r['order_id']} -> {new_st} (remains={remains})",
                        )
                        alerts.append(f"🚫 BLACKLIST_LARGE_GROUP: {r['farm_name']} (ID {r['service_id']}) '{new_st}' berdi -> qora ro'yxatga tushdi!")
                    self._put_farm_on_cooldown(conn, r["farm_id"], 180, f"Buyurtma #{r['order_id']} -> {new_st}")
                    retry_qty = remains if ("partial" in low_st and remains > 0) else int(r["quantity"])

                elif is_stalled_pending and not int(r["retried"]):
                    self._put_farm_on_cooldown(conn, r["farm_id"], 120, f"20 daq Pending #{r['order_id']}")
                    conn.execute("UPDATE failover_orders SET status = 'Canceled' WHERE id = ?", (r["id"],))
                    retry_qty = int(r["quantity"])
                    alerts.append(f"⏱️ {r['farm_name']} #{r['order_id']} 20 daq Pendingda qoldi -> bekor qilindi va zaxiradan qayta urilmoqda!")

                order_drop_cnt = 0
                has_ml = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='member_leaves'"
                ).fetchone()
                if has_ml:
                    order_drop_cnt = int(conn.execute(
                        "SELECT COUNT(*) AS c FROM member_leaves WHERE attributed_order_id = ? OR (attributed_farm_id = ? AND left_ts >= ?)",
                        (str(r["order_id"]), str(r["farm_id"]), float(r["sent_ts"])),
                    ).fetchone()["c"])

            # 3. ZERO-WASTE Auto-Refill (HTTP refill so'rovi DB lock tashqarisida!)
            order_drop_pct = (order_drop_cnt / max(1, int(r["quantity"]))) * 100.0
            row_pool = str(r.get("pool") or "MAIN")
            if row_pool == "MINI_POOL_165K" and order_drop_cnt >= 10 and order_drop_pct > 5.0:
                with self._lock, self._connect() as conn:
                    self._put_farm_on_cooldown(
                        conn, r["farm_id"], 360,
                        f"MINI_POOL_165K drop {order_drop_pct:.1f}% > 5% (vaqtincha pauza)",
                    )
                alerts.append(
                    f"⚠️ MINI_POOL_165K DROP > 5%: {r['farm_name']} (ID {r['service_id']}) — "
                    f"{order_drop_pct:.1f}% ({order_drop_cnt}/{r['quantity']}) -> rotatsiyadan 6 soatga pauza qilindi!"
                )
            if s.get("refill") and not int(r["refill_requested"]) and (
                "partial" in low_st
                or (age_sec >= 12 * 3600 and "completed" in low_st and remains > 0)
                or (order_drop_cnt > 0 and age_sec >= 1800)
            ):
                ref_res = client.refill(r["order_id"])
                with self._lock, self._connect() as conn:
                    conn.execute(
                        "UPDATE failover_orders SET refill_requested = 1, refill_requested_ts = ? WHERE id = ?",
                        (now_ts, r["id"]),
                    )
                if "refill" in ref_res:
                    alerts.append(f"♻️ Bepul Refill yuborildi ({order_drop_cnt} drop / {order_drop_pct:.1f}%): {r['farm_name']} #{r['order_id']} -> Refill #{ref_res['refill']}")

            # 3b. ZERO-WASTE Almashtirish (open DB tranzaksiya yo'q paytda!)
            ref_ts = float(r.get("refill_requested_ts") or 0.0)
            rep_q = int(r.get("replacement_queued") or 0)
            refill_timed_out_24h = bool(int(r["refill_requested"])) and ref_ts > 0 and (now_ts - ref_ts) >= 24 * 3600
            near_expiry_72h = (float(r["expires_ts"]) - now_ts) <= 72 * 3600
            if (not rep_q) and order_drop_cnt >= 10 and (refill_timed_out_24h or near_expiry_72h):
                tg_rep = "prem" if int(r["is_premium"]) else "base_365d"
                self.drip_engine.enqueue_drop_replacement(tg_rep, order_drop_cnt)
                with self._lock, self._connect() as conn:
                    conn.execute("UPDATE failover_orders SET replacement_queued = 1 WHERE id = ?", (r["id"],))
                why = "Refill 24h bermadi" if refill_timed_out_24h else "30d muddati <=72h"
                alerts.append(f"🔄 Zero-Waste almashtirish ({why}): {r['farm_name']} #{r['order_id']} uchun +{order_drop_cnt} ta tomchi navbatga qo'shildi.")

            # 4. Darhol zaxiradagi keyingi arzon fermadan qayta urish
            if retry_qty >= 10 and rem_budget > 0.05:
                with self._lock, self._connect() as conn:
                    conn.execute("UPDATE failover_orders SET retried = 1 WHERE id = ?", (r["id"],))
                cands = [x for x in slots if x["tier"] == r["tier"] and x["farm_id"] != r["farm_id"]]
                lgs, fvs, sp, disp = self._dispatch_with_failover(
                    None, cands, retry_qty, rem_budget, now_ts, t_str, today, int(r["is_premium"]),
                    pool=row_pool,
                )
                rem_budget = max(0.0, rem_budget - sp)
                if disp > 0:
                    alerts.append(f"🔁 Auto-Retry muvaffaqiyatli ({disp:,} ta qayta urildi):")
                    alerts.extend(lgs)
                alerts.extend(fvs)

        return alerts

    @staticmethod
    def _is_smmserver_slot(slot: Dict[str, Any]) -> bool:
        blob = f"{slot.get('name', '')} {slot.get('api_url', '')}".lower().replace(" ", "")
        return "smmserver" in blob

    def _get_order_link_for_slot(self, slot: Dict[str, Any]) -> str:
        """
        SmmServer (#3757, #3762) uchun Refill va qotib qolmaslik maqsadida doimiy private invite link qaytaradi.
        Har bir SmmServer servisi uchun alohida saqlangan invite link (smmserver_3757 / smmserver_3762) ishlatiladi.
        """
        if not self._is_smmserver_slot(slot):
            return self.target_link

        env_link = (os.environ.get("SMMSERVER_INVITE_LINK") or os.environ.get("PRIVATE_INVITE_LINK") or "").strip()
        if env_link:
            return env_link

        if "t.me/+" in self.target_link or "joinchat/" in self.target_link:
            return self.target_link

        sid = int(slot.get("service_id", 0))
        link_key = f"smmserver_{sid}"
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT invite_link FROM private_invite_links WHERE link_key = ?",
                (link_key,),
            ).fetchone()
            if row and str(row["invite_link"]).strip():
                return str(row["invite_link"]).strip()

        created = self.tg.create_private_invite_link(name=f"SmmServer-{sid}")
        if created:
            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO private_invite_links (link_key, invite_link, created_ts)
                    VALUES (?, ?, ?)
                    """,
                    (link_key, created, time.time()),
                )
            print(f"[smmserver_link] Private invite link yaratildi ({link_key}): {created}", flush=True)
            return created
        return self.target_link

    def _has_active_order_on_link(self, slot: Dict[str, Any], order_link: str, now_ts: float) -> bool:
        """
        SmmServer da bitta linkdagi aktiv zakaz tugamasdan turib, o'sha linkka ikkinchi zakaz yuborilishini qat'iy bloklaydi.
        Agar bazada Pending/In progress zakaz bo'lsa, jonli API statusini tekshiradi: tugagan bo'lsa bazani yangilab ruxsat beradi.
        """
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT id, order_id, status, order_link
                FROM failover_orders
                WHERE (
                    (order_link != '' AND order_link = ?)
                    OR (order_link = '' AND farm_id = ?)
                )
                  AND LOWER(COALESCE(farm_name, '')) LIKE '%smmserver%'
                  AND sent_ts >= ?
                  AND LOWER(status) IN ('pending', 'in progress', 'processing')
                ORDER BY id DESC LIMIT 5
                """,
                (order_link, str(slot["farm_id"]), now_ts - 24 * 3600),
            ).fetchall()]

        if not rows:
            return False

        client = SmmFailoverClient(slot["api_url"], slot["api_key"])
        still_active = False
        for r in rows:
            res = client.status(str(r["order_id"]))
            if "status" in res:
                new_st = str(res["status"])
                with self._lock, self._connect() as conn:
                    conn.execute("UPDATE failover_orders SET status = ? WHERE id = ?", (new_st, int(r["id"])))
                if new_st.lower() in ("pending", "in progress", "processing"):
                    still_active = True
            else:
                still_active = True
        return still_active

    def _dispatch_with_failover(
        self,
        conn: Optional[sqlite3.Connection],
        candidates: List[Dict[str, Any]],
        needed_qty: int,
        remaining_budget: float,
        now_ts: float,
        t_str: str,
        today: str,
        is_prem: int,
        pool: str = "MAIN",
    ) -> tuple[List[str], List[str], float, int]:
        """
        - QAT'IY NARX QULFI (Hard Price Ceiling): 45d/30d/20d <= $1.45/1K, 15d <= $1.10/1K.
          Hech qachon $1.45/1K dan qimmat tarifga o'tmaydi!
        - BLACKLIST_LARGE_GROUP: katta guruhda Canceled/Partial bergan ID lar avtomatik o'tkazib yuboriladi.
        - Cheksiz aylana (Infinite Loop): max_cap_per_link faqat tirik (expires_ts > now) buyurtmalarni hisoblaydi.
        - Ustuvorlik: refill=True + 100K+ katta limit + <50% yuklama + eng arzon narx.
        """
        logs: List[str] = []
        failover_notes: List[str] = []
        spent = 0.0
        dispatched_total = 0

        enriched: List[tuple[tuple[int, int, int, int, float, float], Dict[str, Any], int]] = []
        with self._lock, self._connect() as c_read:
            bl = {r["farm_id"] for r in c_read.execute("SELECT farm_id FROM large_group_blacklist").fetchall()}
            st_bk = c_read.execute("SELECT allow_expensive_backup, nitro_stage FROM autopilot_state WHERE id = 1").fetchone()
            allow_exp_backup = bool(int(st_bk["allow_expensive_backup"])) if st_bk else False
            nitro_stage = int(st_bk["nitro_stage"]) if (st_bk and st_bk["nitro_stage"] is not None) else 0
            if allow_exp_backup:
                nitro_stage = max(nitro_stage, 2)

            for s in candidates:
                if s["farm_id"] in bl:
                    continue

                tier = s.get("tier", "")
                rate = float(s["rate_per_1k"])

                # ZERO-WASTE QOIDA 1: A'zo tariflarida No Refill (kafolatsiz) xizmatlarga HECH QACHON buyurtma berilmasin!
                if tier in MEMBER_TIERS and not s.get("refill"):
                    continue

                # TEST_ONLY anomal arzon ID'lar hech qachon asosiy oqimga kirmaydi!
                if s.get("test_only"):
                    continue

                # 2-BOSQICHLI AVTO-NITRO QULFI:
                # Stage 0: ASOSIY (<= $2.00/1K)
                # Stage 1: O'rta NITRO ($2.01–$2.80/1K)
                # Stage 2: To'liq NITRO ($2.81–$4.00/1K)
                n_tier = s.get("nitro_tier") or classify_nitro_tier(rate, bool(s.get("emergency_only")))
                if n_tier == "MID_NITRO" and nitro_stage < 1:
                    continue
                if n_tier == "FULL_NITRO" and nitro_stage < 2:
                    continue

                primary_ceil = self.PRIMARY_PRICE_CEILING.get(tier, 2.00)
                if rate > primary_ceil and nitro_stage < 1:
                    continue

                ceiling = self.HARD_PRICE_CEILING.get(tier, 2.00)
                if rate > ceiling:
                    continue

                # YAKUNIY 3-SERVER PREMIUM QULFI:
                # Telegram Premium (45d/30d/20d/15d) FAQAT 1xPanel #750, SmmServer #3757/#3762, GrowFollows #2941 orqali!
                # Qolgan barcha Premium panellar (IgProvider, SmmTgPro, 1xPanel #566, SMMProvider, mayda panellar) bloklanadi.
                if is_prem or tier in ("45d", "30d", "20d", "15d"):
                    if not is_allowed_premium_3_slot(str(s.get("name", "")), str(s.get("api_url", "")), int(s.get("service_id", 0))):
                        continue
                    if s.get("service_name") and not is_real_telegram_premium_service(str(s.get("service_name", ""))):
                        continue

                # QAT'IY MDH/O'ZBEKISTON GEO-FILTRI (search_click va views uchun)
                if tier in ("search_click", "views") and not is_cis_geo_allowed(str(s.get("service_name", ""))):
                    continue

                cd = c_read.execute("SELECT cooldown_until_ts FROM farm_cooldowns WHERE farm_id = ?", (s["farm_id"],)).fetchone()
                if cd and float(cd["cooldown_until_ts"]) > now_ts:
                    continue

                # Balansi < $0.05 ($0.00) bo'lgan PRIMARY fermalarni (ProSmm, N1Panel, PRM4U va b.)
                # 'Not enough funds' chiqarmasdan, balans to'ldirilguncha vaqtincha o'tkazib yuborish
                parent_key = str(s.get("parent_farm") or s["farm_id"].split("_")[0])
                bal_row = c_read.execute(
                    "SELECT last_balance_usd FROM balance_alert_log WHERE farm_key = ?",
                    (parent_key,),
                ).fetchone()
                known_bal: Optional[float] = (
                    float(bal_row["last_balance_usd"])
                    if bal_row is not None
                    else (float(s["balance_usd"]) if s.get("balance_usd") is not None else None)
                )
                if known_bal is not None and known_bal < self.ACTIVE_FARM_MIN_BAL_USD:
                    continue

                max_cap = max(1, int(s.get("max_cap_per_link", 0)))
                active_used = self.get_active_farm_usage(c_read, s["farm_id"], now_ts)
                rem_cap = max(0, max_cap - active_used)
                if rem_cap < int(s.get("min_qty", 10)):
                    continue

                pending_1h = int(c_read.execute(
                    """
                    SELECT COUNT(*) AS c FROM failover_orders
                    WHERE farm_id = ? AND sent_ts >= ? AND status IN ('Pending', 'In progress', 'Processing')
                    """,
                    (s["farm_id"], now_ts - 3600),
                ).fetchone()["c"])
                recent_1h_orders = int(c_read.execute(
                    """
                    SELECT COUNT(*) AS c FROM failover_orders
                    WHERE farm_id = ? AND sent_ts >= ? AND status NOT IN ('Canceled', 'Refunded')
                    """,
                    (s["farm_id"], now_ts - 3600),
                ).fetchone()["c"])
                load_ratio = active_used / float(max_cap)
                # Anti-tiqilish: agar sekin fermada >=2 ta Pending/In progress yig'ilsa yoki yuklama >=45% bo'lsa,
                # avtomatik boshqa tez fermalarga o'tadi!
                congested = 1 if (load_ratio >= 0.45 or pending_1h >= 2) else 0

                # Bosqich ustuvorligi: 0=ASOSIY (<= $2.00), 1=O'rta NITRO ($2.01–$2.80), 2=To'liq NITRO ($2.81–$4.00)
                stage_rank = 0 if n_tier == "PRIMARY" else (1 if n_tier == "MID_NITRO" else 2)

                # 3 TA YIRIK PREMIUM SERVER ROTATSIYASI: arzonidan boshlab (1xPanel #750 -> SmmServer #3757 -> #3762 -> GrowFollows #2941)
                # balansli va faol kanallar o'rtasida teng va uzilishsiz taqsimlanadi!
                if tier == "30d":
                    sort_key = (stage_rank, congested, recent_1h_orders, rate, round(load_ratio, 3), 0.0)
                elif tier == "base_365d":
                    # base_365d ustuvorligi: 1) LordOfPanels (30d bilan parallel), 2) SmmCloud, 3) IgProvider
                    b_blob = f"{s.get('name', '')} {s.get('api_url', '')}".lower()
                    if "lordofpanels" in b_blob:
                        base_prio = 0
                    elif "smmcloud" in b_blob:
                        base_prio = 1
                    elif "igprovider" in b_blob:
                        base_prio = 2
                    else:
                        base_prio = 3
                    sort_key = (stage_rank, congested, base_prio, recent_1h_orders, round(load_ratio, 3), rate)
                else:
                    sort_key = (stage_rank, congested, 0, 0, round(load_ratio, 3), rate)
                enriched.append((sort_key, s, rem_cap))

        enriched.sort(key=lambda item: item[0])
        ready: List[tuple[Dict[str, Any], int]] = [(s, rem_cap) for _, s, rem_cap in enriched]

        if not ready or needed_qty <= 0:
            return logs, failover_notes, spent, dispatched_total

        primary_count = len(ready)
        qty_left = needed_qty

        for idx, (slot, rem_cap) in enumerate(ready):
            if qty_left < int(slot.get("min_qty", 10)) or (remaining_budget - spent) <= 0.05:
                break

            # Arzonidan to'liq ishlatish; Premium uchun har bir zakaz qat'iy <= 1,000 (500–1,000 drip-feed)
            qty = min(qty_left, rem_cap, self.MAX_PREM_DROP_QTY) if is_prem else min(qty_left, rem_cap)

            rate = float(slot["rate_per_1k"])
            est_cost = round((qty / 1000.0) * rate, 4)
            if est_cost > (remaining_budget - spent):
                qty = int(((remaining_budget - spent) / rate) * 1000)
                est_cost = round((qty / 1000.0) * rate, 4)
            if qty < int(slot.get("min_qty", 10)):
                continue

            # GLOBAL 100% 1:1 PRIVATE INVITE LINK QOIDASI (BARCHA PANELLAR UCHUN):
            # Har bir yangi zakaz (100, 200, 500, 1000+ bo'lishidan qat'i nazar) uchun alohida yangi https://t.me/+... link yaratiladi!
            # Eski/umumiy yoki ochiq link hech qachon ishlatilmaydi.
            p_code = panel_short_code(str(slot.get("name", "")), str(slot.get("api_url", "")))
            sid_int = int(slot["service_id"])
            if is_force_private_link() or is_strict_per_order_link():
                link_info = self.panel_tracker.link_manager.create_order_link(p_code, sid_int, qty)
                if not link_info:
                    alert_txt = (
                        f"🚨 PRIVATE LINK YARATILMADI ({slot['name']} ID {sid_int}, {qty} ta): "
                        f"rate limit yoki Telegram xatosi — zakaz ochiq linkka tushirilmadi, navbatda ushlab turildi!"
                    )
                    print(f"[private_link_guard] {alert_txt}", flush=True)
                    failover_notes.append(alert_txt)
                    self.tg.send(alert_txt)
                    continue
                order_link = link_info["invite_link"]
                link_name = link_info["link_name"]
            else:
                order_link = self._get_order_link_for_slot(slot)
                link_name = f"P{p_code}_{sid_int}_{qty}"

            ok_guard, err_guard = assert_private_invite_link(order_link, f"{slot['name']} #{sid_int}")
            if not ok_guard:
                print(f"[private_link_guard] {err_guard}", flush=True)
                failover_notes.append(f"🚫 {err_guard}")
                self.tg.send(f"🚨 {err_guard}")
                continue

            if self._is_smmserver_slot(slot) and self._has_active_order_on_link(slot, order_link, now_ts):
                print(
                    f"[smmserver_guard] {slot['name']} (ID {sid_int}) — linkda aktiv zakaz hali tugamagan, navbatdagi serverga o'tildi.",
                    flush=True,
                )
                continue

            # HTTP buyurtma SQLite lock va tranzaksiya TASHQARISIDA!
            client = SmmFailoverClient(slot["api_url"], slot["api_key"])
            res = client.add(sid_int, order_link, qty)

            if "order" in res:
                oid = str(res["order"])
                if is_force_private_link() or is_strict_per_order_link():
                    link_name = self.panel_tracker.link_manager.rename_order_link(
                        order_link, p_code, sid_int, oid, qty
                    )
                    self.panel_tracker.record_external_panel_order(
                        panel=str(slot.get("name", p_code)).split(" [", 1)[0].split(". ", 1)[-1].lower().replace(" ", ""),
                        service_id=sid_int,
                        order_id=oid,
                        invite_link=order_link,
                        link_name=link_name,
                        qty=qty,
                        rate_per_1k=rate,
                        charge=est_cost,
                    )
                ripen_ts = now_ts + (48 * 3600 if is_prem else 0)
                dur = int(slot.get("duration_days", 30)) if is_prem else 365
                expires_ts = now_ts + max(1, dur) * 86400
                with self._lock, self._connect() as c_write:
                    c_write.execute(
                        """
                        INSERT INTO failover_orders (
                            date_str, farm_id, farm_name, tier, service_id, order_id,
                            quantity, is_premium, cost_usd, status, sent_ts, ripen_ts, expires_ts, sent_tashkent, pool, order_link
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?, ?, ?, ?)
                        """,
                        (today, slot["farm_id"], slot["name"], slot["tier"], sid_int, oid, qty, is_prem, est_cost, now_ts, ripen_ts, expires_ts, t_str, str(pool or "MAIN"), order_link),
                    )
                if is_prem:
                    self.drip_engine.record_ripen_batch(
                        order_id=oid, farm_name=slot["name"], tier=slot["tier"],
                        qty=qty, duration_days=dur, farm_id=slot["farm_id"], sent_ts=now_ts,
                        pool=str(pool or "MAIN"),
                    )
                spent += est_cost
                dispatched_total += qty
                qty_left -= qty
                tag = "ZAXIRA" if idx >= primary_count else "ASOSIY"
                logs.append(f"• ✅ [{tag}] {slot['name']} (ID {slot['service_id']}): {qty} ta -> #{oid} (${est_cost:.3f})")
            else:
                err = str(res.get("error", "API xatosi"))
                is_oof = ("not enough funds" in err.lower() or "insufficient" in err.lower())
                with self._lock, self._connect() as c_write:
                    if is_oof:
                        p_key = str(slot.get("parent_farm") or slot["farm_id"].split("_")[0])
                        c_write.execute(
                            """
                            INSERT INTO balance_alert_log (farm_key, farm_name, last_balance_usd, last_alert_ts, checked_at)
                            VALUES (?, ?, 0.0, ?, ?)
                            ON CONFLICT(farm_key) DO UPDATE SET last_balance_usd = 0.0, last_alert_ts = excluded.last_alert_ts, checked_at = excluded.checked_at
                            """,
                            (p_key, slot["name"], now_ts, t_str),
                        )
                    self._put_farm_on_cooldown(c_write, slot["farm_id"], 120, err)
                if is_oof:
                    # Eski panellar uchun "BALANS TUGADI / pul soling" Telegram alerti o'chirilgan (faqat BIG_5 da <$5.00 alert bor)
                    pass
                failover_notes.append(f"⚡ {slot['name']} to'xtadi ({err}) -> Keyingi toza fermaga o'tkazildi!")

        return logs, failover_notes, spent, dispatched_total

    def plan_and_schedule_hour(
        self,
        manual_members: Optional[int] = None,
        detected_rank: Optional[int] = None,
        views_spike_ratio: float = 1.0,
        dry_run: bool = False,
    ) -> str:
        """
        Har soat boshida (00-daqiqada, Toshkent vaqti) majburiy Soatlik Hisobot va Tomchilash jadvali:
        - Guruh a'zolari va real soatlik o'sish (+X ta)
        - Pishgan Premium (48h+) va Pishayotgan (<48h) aniq soni
        - Soatlik tomchilar, Refill, Auto-Retry, Blacklist holati
        - Fermalar qoldiq balansi (<$5.00 ogohlantirish) va o'rtacha 1K narx
        """
        now_ts = time.time()
        t_str = now_tashkent()
        today = today_str()
        slots = self._load_slots()

        live_m = manual_members if (manual_members and manual_members > 0) else self.tg.get_members()
        comp_boost, comp_who = self.comp_spy.get_competitor_boost()
        bal_info = self.check_low_balances(send_alerts=(not dry_run))

        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT * FROM autopilot_state WHERE id = 1").fetchone())
            paused = bool(st.get("paused", 0))
            members_now = int(live_m) if (live_m and live_m > 0) else int(st["last_members"])
            prev_members = int(st["last_members"])
            prev_rank = int(st["current_rank"])
            rank_now = int(detected_rank) if (detected_rank and detected_rank > 0) else prev_rank
            delta = (members_now - prev_members) if prev_members > 0 else 0

            monopoly_locked = bool(st["monopoly_mode"])
            short_waves_on = bool(st["short_waves_on"])
            rank1_note = ""
            if rank_now == 1 and not monopoly_locked:
                monopoly_locked = True
                short_waves_on = False
                rank1_note = "👑 1-O'RINGA CHIQILDI! MONOPOLY_RANK1_LOCK (1.15x) avtomatik yoqildi!"

            ev = self.shield.evaluate(
                delta=delta, prev_members=prev_members, last_expected_gain=int(st["last_expected_gain"]),
                prev_rank=prev_rank, rank_now=rank_now, views_spike_ratio=views_spike_ratio, competitor_boost=comp_boost,
            )

            shield_until = float(st["shield_until_ts"])
            shield_mult = float(st["shield_mult"])
            shield_reason = str(st["shield_reason"])
            lockdown_active = int(st.get("lockdown_active", 0))

            if ev.active:
                shield_until = max(shield_until, now_ts + 12 * 3600)
                shield_mult = max(shield_mult, ev.multiplier)
                shield_reason = " | ".join(ev.reasons)
                if ev.lockdown_needed and not lockdown_active:
                    self.shield.apply_lockdown(self.tg, dry_run=dry_run)
                    lockdown_active = 1
            elif shield_until <= now_ts:
                shield_mult = 1.0
                shield_reason = "NORMAL"
                if lockdown_active:
                    self.shield.release_lockdown(self.tg, dry_run=dry_run)
                    lockdown_active = 0

            shield_active = shield_until > now_ts
            gs_boost_val = float(st.get("global_search_boost") or 1.0) if float(st.get("global_search_boost_until") or 0.0) > now_ts else 1.0
            eff_comp_boost = max(comp_boost, gs_boost_val)
            eff_shield = max(shield_mult if shield_active else 1.0, eff_comp_boost)
            day_num = max(1, int((now_ts - float(st["started_ts"])) / 86400.0) + 1)

            target_prem_total = int(st.get("target_prem_total", 500_000))
            target_base_total = int(st.get("target_base_total", 200_000))
            boost_until = float(st.get("boost_until_ts", 0.0))
            boost_extra = int(st.get("boost_hourly_extra", 0)) if boost_until > now_ts else 0

            targets = self.drip_engine.get_hourly_targets(
                day_num=day_num, current_members=members_now,
                monopoly_rank1_locked=monopoly_locked, shield_mult=eff_shield, comp_qty=ev.comp_qty,
                target_prem_total=target_prem_total, target_base_total=target_base_total,
                boost_hourly_extra=boost_extra,
            )
            scheduled = [] if paused else self.drip_engine.schedule_hourly_drops(targets)
            ripen_stats = self.drip_engine.get_exact_ripen_stats()
            upcoming = self.drip_engine.get_upcoming_drops(limit=8)

            # Oxirgi 1 soat statistikasi (urilgan tomchilar, refill, retry, o'rtacha 1K narx)
            h_row = conn.execute(
                """
                SELECT COUNT(*) AS cnt, COALESCE(SUM(quantity), 0) AS qty,
                       COALESCE(SUM(cost_usd), 0.0) AS cost,
                       COALESCE(SUM(retried), 0) AS retried,
                       COALESCE(SUM(refill_requested), 0) AS refills
                FROM failover_orders WHERE sent_ts >= ?
                """,
                (now_ts - 3600,),
            ).fetchone()
            h_qty = int(h_row["qty"])
            h_cost = float(h_row["cost"])
            avg_1k = (h_cost / (h_qty / 1000.0)) if h_qty > 0 else 0.0

            spent_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ?",
                (today,),
            ).fetchone()["s"])

            if not dry_run:
                conn.execute(
                    """
                    UPDATE autopilot_state
                    SET monopoly_mode = ?, short_waves_on = ?, shield_until_ts = ?, shield_mult = ?,
                        shield_reason = ?, last_members = ?, last_expected_gain = ?, current_rank = ?,
                        lockdown_active = ?, last_epi = ?
                    WHERE id = 1
                    """,
                    (
                        1 if monopoly_locked else 0, 1 if short_waves_on else 0,
                        shield_until, shield_mult, shield_reason, members_now,
                        targets["prem_hourly"] + targets["base_hourly"], rank_now,
                        lockdown_active, ev.external_pressure_index,
                    ),
                )

        low_cnt = len(bal_info.get("low_farms", []))
        p5_bal_str = self.get_primary_5_balances_str(bal_info)
        eff_budget, budget_label = self.get_effective_daily_budget(int(st.get("target_prem_total", 500_000)))
        drop_lines = [f"• +{u['in_minutes']:04.1f} daq -> {u['tier_group']}: {u['qty']:,} ta" for u in upcoming[:6]] or ["• Navbat bo'sh"]
        leave_stats = self.get_hourly_leave_and_drop_stats(3600)
        if not dry_run:
            self.enqueue_hourly_drop_compensation()
        comp_sum = self.get_today_compensation_summary()
        high_drop_lines = [
            f"⚠️ DROP >5% OGOHLANTIRISH: {f['farm_name']} — {f['drop_pct']:.1f}% ({f['dropped']}/{f['ordered']} ta chiqib ketdi)"
            for f in leave_stats["high_drop_farms"][:5]
        ]

        return "\n".join([
            f"🕒 SOATLIK ANIQ HISOBOT ({t_str}){' [DRY-RUN]' if dry_run else ''}{' [PAUZA]' if paused else ''}",
            *([rank1_note] if rank1_note else []),
            f"👥 Guruh a'zolari: {members_now:,} (soatlik real o'sish: {delta:+d} ta)",
            f"🧬 Pishgan Premium (48h+): {ripen_stats['ripe_48h_plus']:,} | Pishayotgan (<48h): {ripen_stats['ripening_in_progress']:,} | 72h tugaydigan: {ripen_stats['expiring_72h']:,}",
            f"📉 Oxirgi soat chiqib ketdi: {leave_stats['left_total']:,} ta (Premium: {leave_stats['left_premium']:,} ta)",
            f"♻️ Auto-Qoplash (bugun): -{comp_sum['minus_total']:,} -> +{comp_sum['plus_total']:,} (Prem: -{comp_sum['minus_prem']:,}/+{comp_sum['plus_prem']:,} | 365d: -{comp_sum['minus_base']:,}/+{comp_sum['plus_base']:,} | Navbatda: {comp_sum['pending_total']:,})",
            f"♻️ Bepul Refill yuborildi: {int(h_row['refills'])} ta | 📦 Oxirgi soat tomchi: {int(h_row['cnt'])} ta ({h_qty:,} ta) | 🔁 Qayta urilgan: {int(h_row['retried'])}",
            *high_drop_lines,
            self.get_global_search_timer_line(),
            f"💰 3 ta yirik Premium server balansi (Jami: ${bal_info['total_usd']:.2f} | <$5: {low_cnt} ta): {p5_bal_str}",
            f"💵 Byudjet [{budget_label}]: ${spent_today:.2f} / ${eff_budget:.2f} | O'rtacha 1K: ${avg_1k:.3f}",
            "",
            f"💧 KEYINGI TOMCHILAR JADVALI ({len(scheduled)} ta porsiya rejalashtirildi):",
            *drop_lines,
            *(["", self.panel_tracker.format_hourly_newpanels_block()] if self.panel_tracker.format_hourly_newpanels_block() else []),
        ])

    def process_due_drops(self, dry_run: bool = False) -> Optional[str]:
        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT paused FROM autopilot_state WHERE id = 1").fetchone())
            if bool(st.get("paused", 0)):
                return None

        # Har daqiqada yangi Premium chiqishlarni darhol Auto-Qoplash navbatiga olish (1-raqamli ustuvorlik)
        if not dry_run:
            self.enqueue_hourly_drop_compensation()

        due = self.drip_engine.pop_due_drops()
        has_pending_comp = self.get_today_compensation_summary()["pending_total"] >= 10
        if not due and not has_pending_comp:
            return None

        if dry_run:
            summary = ", ".join(f"{d['tier_group']}:{d['qty']}" for d in due)
            print(f"[micro_drip][dry_run] Vaqti yetgan {len(due)} ta tomchi simulyatsiya qilindi: {summary}", flush=True)
            return None

        now_ts = time.time()
        t_str = now_tashkent()
        today = today_str()
        slots = self._load_slots()
        all_logs: List[str] = []
        all_failovers: List[str] = []
        spent = 0.0

        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT * FROM autopilot_state WHERE id = 1").fetchone())
            day_num = max(1, int((now_ts - float(st["started_ts"])) / 86400.0) + 1)
            allowed = self._allowed_tiers(day_num, bool(st["monopoly_mode"]), bool(st["short_waves_on"]))
            spent_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ?",
                (today,),
            ).fetchone()["s"])
            spent_non_prem_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ? AND is_premium = 0",
                (today,),
            ).fetchone()["s"])

        eff_budget, _ = self.get_effective_daily_budget()
        rem_budget = max(0.0, eff_budget - spent_today)
        # Kunlik byudjetning 90%+ qismi faqat 30d Premium (Refill) uchun qulflanadi (365d baza + views <= 10%)
        max_non_prem_daily = eff_budget * 0.10
        rem_non_prem_budget = max(0.0, max_non_prem_daily - spent_non_prem_today)
        flow_st = self.get_safe_daily_member_flow_status()
        rem_safe_members = int(flow_st["remaining_safe"])

        # 1-RAQAMLI USTUVORLIK — Auto-Qoplash (Premium chiqish + yulduz o'chishi) yangi o'sish tomchilaridan OLDIN bajariladi!
        if (rem_budget - spent) > 0.05:
            c_logs, c_fvs, c_sp, c_disp = self._fulfill_compensation_queue(
                slots, rem_budget - spent, 0, now_ts, t_str, today
            )
            all_logs.extend(c_logs)
            all_failovers.extend(c_fvs)
            spent += c_sp

        for drop in due:
            tg_name = drop["tier_group"]
            qty = int(drop["qty"])
            if qty <= 0 or (rem_budget - spent) <= 0.05:
                continue
            # pre_renew_prem (72h oldindan almashtirish) kunlik safe flow throttle dan TO'LIQ OZOD (bypass) va ustuvor!
            if tg_name in ("prem", "base_365d"):
                if rem_safe_members < 10:
                    continue
                qty = min(qty, rem_safe_members)
            drop_pool = "MAIN"
            if tg_name == "pre_renew_prem":
                # 27-kun / 72h oldindan o'rin yopish (1.05x) -> TO'G'RIDAN-TO'G'RI BIG_5 ORQALI + pre_renewed=1 belgilash!
                if hasattr(self, "big5") and self.big5 is not None and not dry_run:
                    b_res = self.big5.dispatch_big5_drip_tick(is_compensation=True, requested_qty=qty)
                    if b_res and b_res.get("ok"):
                        marked = self.mark_users_pre_renewed(str(b_res["order_id"]), int(b_res["qty"]))
                        all_logs.append(
                            f"♻️ [BIG_5 72h Pre-Renewal] {b_res['panel']} #{b_res['service_id']}: {b_res['qty']:,} ta -> #{b_res['order_id']} (${b_res['charge']:.3f} | pre_renewed={marked})"
                        )
                        spent += float(b_res.get("charge") or 0.0)
                        continue
                cands = [s for s in slots if s["tier"] in ("30d", "45d") and s.get("refill")]
                is_p = 1
                drop_budget = rem_budget - spent
                drop_pool = "PRE_RENEWAL_72H"
            elif tg_name == "prem":
                # Asosiy fokus: faqat 30d (va <=$2.00 bo'lsa 45d) Refill Premium
                cands = [s for s in slots if s["tier"] in ("30d", "45d") and s.get("refill")]
                is_p = 1
                drop_budget = rem_budget - spent
            elif tg_name == "base_365d":
                cands = [s for s in slots if s["tier"] == "base_365d" and s.get("refill")]
                is_p = 0
                drop_budget = min(rem_budget - spent, rem_non_prem_budget)
            elif tg_name == "search_click":
                cands = [s for s in slots if s["tier"] == "search_click"]
                is_p = 0
                drop_budget = min(rem_budget - spent, rem_non_prem_budget)
            else:
                cands = [s for s in slots if s["tier"] == "views"]
                is_p = 0
                drop_budget = min(rem_budget - spent, rem_non_prem_budget)

            if drop_budget <= 0.02:
                continue
            lgs, fvs, sp, disp_qty = self._dispatch_with_failover(
                None, cands, qty, drop_budget, now_ts, t_str, today, is_p, pool=drop_pool
            )
            all_logs.extend(lgs)
            all_failovers.extend(fvs)
            spent += sp
            if tg_name in ("prem", "base_365d") and disp_qty > 0:
                rem_safe_members = max(0, rem_safe_members - disp_qty)
            if is_p == 0:
                rem_non_prem_budget = max(0.0, rem_non_prem_budget - sp)

        if not all_logs and not all_failovers:
            return None

        if spent > 0:
            self._check_spend_milestone_alert(dry_run=dry_run)

        ripen = self.drip_engine.get_exact_ripen_stats()
        return "\n".join([
            f"💧 TOMCHI YUBORILDI ({t_str})",
            *all_logs,
            *(["🔄 Avto-Zaxira:"] + all_failovers if all_failovers else []),
            f"🧬 Pishgan (48h+): {ripen['ripe_48h_plus']:,} | Pishmoqda: {ripen['ripening_in_progress']:,} | Sarf: ${spent:.3f}",
        ])

    def get_effective_daily_budget(self, target_prem_total: int = 900_000) -> tuple[float, str]:
        """
        900K SOF PREMIUM BYUDJET VA TEZLIK QULFI:
        - HOLD rejimi ($18.67/kun) faqat sof Premium (live_prem, user.is_premium==True) >= 900,000 ga yetgandagina yoqiladi.
        - Yumshoq Start ($40/kun) tormozi olib tashlandi -> $160.00/kun (900K Turbo rejim).
        """
        ripen = self.drip_engine.get_exact_ripen_stats()
        live_prem = ripen["ripe_48h_plus"] + ripen["ripening_in_progress"]
        prem_goal = max(900_000, int(target_prem_total))
        if live_prem >= prem_goal:
            return 18.67, f"HOLD ($18.67/kun — {prem_goal // 1000}K sof Premium saqlash)"
        return 160.00, "900K Premium Turbo ($160/kun)"

    def get_primary_5_balances_str(self, bal_info: Dict[str, Any]) -> str:
        """5 ta asosiy PRIMARY ferma (LordOfPanels, 1xPanel, PRM4U, N1Panel, ProSmm) balanslarini aniq ko'rsatadi."""
        p5_rows: List[str] = []
        for r in bal_info.get("results", []):
            if is_primary_5_farm(str(r.get("name", "")), str(r.get("url", ""))):
                short = str(r.get("name", "")).split(". ", 1)[-1]
                usd = r.get("usd")
                p5_rows.append(f"{short} ${float(usd):.2f}" if (r.get("ok") and usd is not None) else f"{short} N/A")
        return ", ".join(p5_rows) if p5_rows else "topilmadi"

    def get_hourly_leave_and_drop_stats(self, window_sec: int = 3600) -> Dict[str, Any]:
        """
        Oxirgi soatda chiqib ketganlar (jami va Premium) hamda so'nggi 72 soatdagi
        buyurtmalarda chiqib ketish (drop) 5% dan oshgan fermalarni hisoblaydi.
        """
        now_ts = time.time()
        hour_ago = now_ts - float(window_sec)
        cutoff_72h = now_ts - 72 * 3600
        left_total = 0
        left_premium = 0
        high_drop_farms: List[Dict[str, Any]] = []

        with self._lock, self._connect() as conn:
            has_ml = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='member_leaves'"
            ).fetchone()
            if has_ml:
                row = conn.execute(
                    """
                    SELECT COUNT(*) AS tot, COALESCE(SUM(is_premium), 0) AS prem
                    FROM member_leaves WHERE left_ts >= ?
                    """,
                    (hour_ago,),
                ).fetchone()
                left_total = int(row["tot"]) if row else 0
                left_premium = int(row["prem"]) if row else 0

            # Har bir ferma bo'yicha 72h buyurtma hajmi vs chiqib ketishlar (drop > 5%)
            farm_ordered: Dict[str, Dict[str, Any]] = {}
            for r in conn.execute(
                """
                SELECT farm_id, farm_name, COALESCE(SUM(quantity), 0) AS qty, MIN(sent_ts) AS first_ts
                FROM failover_orders
                WHERE sent_ts >= ? AND status NOT IN ('Canceled', 'Refunded')
                GROUP BY farm_id, farm_name
                """,
                (cutoff_72h,),
            ).fetchall():
                fid = str(r["farm_id"])
                farm_ordered[fid] = {
                    "farm_id": fid,
                    "farm_name": str(r["farm_name"]),
                    "ordered": int(r["qty"]),
                    "first_ts": float(r["first_ts"]),
                    "dropped": 0,
                }

            has_rl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='premium_ripen_ledger'"
            ).fetchone()
            if has_rl:
                for r in conn.execute(
                    """
                    SELECT farm_id, farm_name, COALESCE(SUM(qty), 0) AS qty, COALESCE(SUM(dropped_qty), 0) AS drp, MIN(sent_ts) AS first_ts
                    FROM premium_ripen_ledger
                    WHERE sent_ts >= ?
                    GROUP BY farm_id, farm_name
                    """,
                    (cutoff_72h,),
                ).fetchall():
                    fid = str(r["farm_id"] or r["farm_name"])
                    if fid not in farm_ordered:
                        farm_ordered[fid] = {
                            "farm_id": fid,
                            "farm_name": str(r["farm_name"]),
                            "ordered": int(r["qty"]),
                            "first_ts": float(r["first_ts"]),
                            "dropped": int(r["drp"]),
                        }
                    else:
                        farm_ordered[fid]["dropped"] = max(farm_ordered[fid]["dropped"], int(r["drp"]))

            if has_ml:
                for fid, info in farm_ordered.items():
                    ml_cnt = int(conn.execute(
                        """
                        SELECT COUNT(*) AS c FROM member_leaves
                        WHERE attributed_farm_id = ? AND left_ts >= ?
                        """,
                        (fid, info["first_ts"]),
                    ).fetchone()["c"])
                    info["dropped"] = max(info["dropped"], ml_cnt)

            for info in farm_ordered.values():
                if info["ordered"] >= 20 and info["dropped"] > 0:
                    pct = (info["dropped"] / float(info["ordered"])) * 100.0
                    if pct > 5.0:
                        high_drop_farms.append({
                            "farm_id": info["farm_id"],
                            "farm_name": info["farm_name"],
                            "ordered": info["ordered"],
                            "dropped": info["dropped"],
                            "drop_pct": round(pct, 1),
                        })

        high_drop_farms.sort(key=lambda x: x["drop_pct"], reverse=True)
        return {
            "left_total": left_total,
            "left_premium": left_premium,
            "high_drop_farms": high_drop_farms,
        }

    def get_global_search_timer_line(self) -> str:
        """Oxirgi Global Search aylanish sanasi (2026-12-16 18:44) va 19-21 dekabr / 15-20 yanvar oynalari taymeri."""
        now_dt = datetime.now(TASHKENT_TZ)
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT last_global_rotation FROM autopilot_state WHERE id = 1").fetchone()
        last_rot = (str(row["last_global_rotation"]) if row and row["last_global_rotation"] else "2026-12-16 18:44")

        def _fmt_window(label: str, start_dt: datetime, end_dt: datetime) -> str:
            if start_dt <= now_dt <= end_dt:
                rem_h = max(1, int((end_dt - now_dt).total_seconds() // 3600))
                return f"{label}: 🟢 OYNA OCHIQ ({rem_h}h qoldi)"
            if now_dt < start_dt:
                diff = start_dt - now_dt
                days = diff.days
                hours = int(diff.seconds // 3600)
                return f"{label}: {days}k {hours}s qoldi"
            return f"{label}: ✅ o'tdi"

        w1 = _fmt_window(
            "19–21 dek",
            datetime(2026, 12, 19, 0, 0, tzinfo=TASHKENT_TZ),
            datetime(2026, 12, 21, 23, 59, tzinfo=TASHKENT_TZ),
        )
        w2 = _fmt_window(
            "15–20 yan",
            datetime(2027, 1, 15, 0, 0, tzinfo=TASHKENT_TZ),
            datetime(2027, 1, 20, 23, 59, tzinfo=TASHKENT_TZ),
        )
        return f"🌐 Global Search (oxirgi: {last_rot}) | {w1} | {w2}"

    def format_holat_report(self, check_balances: bool = True) -> str:
        slots = self._load_slots()
        cap_info = self.get_2m_capacity_summary(slots)
        ripen = self.drip_engine.get_exact_ripen_stats()
        upcoming = self.drip_engine.get_upcoming_drops(limit=6)
        comp_boost, comp_who = self.comp_spy.get_competitor_boost()
        bal = self.check_low_balances(send_alerts=False) if check_balances else {"checked": 0, "total_usd": 0.0, "low_farms": []}

        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT * FROM autopilot_state WHERE id = 1").fetchone())
            spent_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ?",
                (today_str(),),
            ).fetchone()["s"])

        now_ts = time.time()
        paused_txt = "⏸️ PAUZA (/start_auto bilan yoqing)" if bool(st.get("paused", 0)) else "▶️ FAOL"
        shield_active = float(st["shield_until_ts"]) > now_ts
        shield_line = f"🚨 FAOL ({float(st['shield_mult']):.2f}x | {st['shield_reason']})" if shield_active else "🛡️ Tinch (1.00x)"
        rank1_line = "👑 YOQILGAN (MONOPOLY_RANK1_LOCK 1.15x)" if bool(st["monopoly_mode"]) else "📈 Ramp rejimi"

        p5_bal_str = self.get_primary_5_balances_str(bal)
        eff_budget, budget_label = self.get_effective_daily_budget(int(st.get("target_prem_total", 500_000)))
        flow_st = self.get_safe_daily_member_flow_status()
        comp_sum = self.get_today_compensation_summary()
        flow_status_tag = (
            f"🟢 Zaxira: {flow_st['remaining_safe']:,} ta qoldi"
            if flow_st["remaining_safe"] > 0
            else "⏸️ LIMITGA YETDI (kutish rejimi)"
        )
        drop_lines = [f"• +{u['in_minutes']:04.1f} daq -> {u['tier_group']}: {u['qty']:,} ta" for u in upcoming] or ["• Navbat bo'sh"]
        leave_stats = self.get_hourly_leave_and_drop_stats(3600)
        high_drop_lines = [
            f"• ⚠️ DROP >5%: {f['farm_name']} — {f['drop_pct']:.1f}% ({f['dropped']}/{f['ordered']})"
            for f in leave_stats["high_drop_farms"][:5]
        ]

        nitro_stage = int(st.get("nitro_stage") or 0)
        if bool(int(st.get("allow_expensive_backup") or 0)):
            nitro_stage = max(nitro_stage, 2)
        nitro_line = self.nitro_stage_label(nitro_stage)
        gs_boost = float(st.get("global_search_boost") or 1.0) if float(st.get("global_search_boost_until") or 0.0) > now_ts else 1.0
        gs_reason = str(st.get("global_search_boost_reason") or "NORMAL") if gs_boost > 1.0 else "NORMAL"
        eff_raqib_mult = max(comp_boost, gs_boost)
        eff_raqib_who = comp_who if comp_boost >= gs_boost else gs_reason

        live_prem_now = int(ripen["ripe_48h_plus"]) + int(ripen["ripening_in_progress"])
        prem_goal_now = max(900_000, int(st.get("target_prem_total", 900_000)))
        net_900k_rem = max(0, prem_goal_now - live_prem_now)
        real_v = self.drip_engine.get_real_verified_premium_stats()
        daily_lines = [
            f"• {d['date']}: ⭐ Pishgan(48h+): {d['prem_ripe']:,} | ⏳ Pishmoqda(<48h): {d['prem_ripening']:,} | 👤 Oddiy: {d['regular']:,}"
            for d in real_v["daily_breakdown"][-7:]
        ] or ["• Hali jonli kirishlar qayd etilmagan"]
        # Jonli BIG_5 balanslari (keshsiz, real vaqtda API dan) + 5/5 panel bloki (7Panel #21069 bilan!)
        big5_live_blk = self.big5.format_live_big5_panels_block(refresh=bool(check_balances))
        _, big5_day_usd = self.big5._recent_ordered_qty(24.0)
        unified_pending = self.big5.get_unified_comp_queue_pending()
        comp_mode = self.get_comp_multiplier_mode(live_prem=live_prem_now)
        lr = self.panel_tracker.link_manager.get_rate_stats()

        return "\n".join([
            f"📊 JONLI AVTOPILOT HOLATI — 900K REAL PREMIUM ({now_tashkent()})",
            f"• Holat: {paused_txt} | Real (Net) 900K Premium ⭐: {live_prem_now:,} / {prem_goal_now:,} (qoldi: {net_900k_rem:,}) | Oddiy baza: alohida",
            f"• Rejim: STRICT_BALANCED_5_PANEL | Qoplash qulfi: {comp_mode['label']} (27-kun: 1.05×) | Private Link 1:1: {lr['hourly_created']}/{lr['hourly_limit']}/h, {lr['daily_created']}/{lr['daily_limit']}/kun",
            f"• TOP-1 Qulf: {rank1_line} | Qalqon: {shield_line}",
            f"• {self.get_global_search_timer_line()}",
            f"• 📉 Oxirgi soat chiqib ketdi: {leave_stats['left_total']:,} ta (Premium: {leave_stats['left_premium']:,} ta) | Yulduzi o'chgan (getChatMember): {real_v.get('star_lost_total', 0):,} ta",
            f"• ♻️ #1 Ustuvor Auto-Qoplash [{comp_mode['label']}] (BIG_5 yagona navbat): -{comp_sum['minus_total']:,} -> +{comp_sum['plus_total']:,} (Premium: -{comp_sum['minus_prem']:,} / +{comp_sum['plus_prem']:,} | Navbatda: {unified_pending:,})",
            *high_drop_lines,
            f"• Kunlik BIG_5 byudjet: ${big5_day_usd:.2f} / ${self.big5.daily_budget_usd:.2f} | Raqib/Radar: {eff_raqib_mult:.2f}x ({eff_raqib_who})",
            "",
            f"🚦 XAVFSIZ KUNLIK OQIM ({flow_st['band_label']} | A'zolar: {flow_st['members']:,}):",
            f"• Bugun real Premium: {flow_st['sent_total_today']:,} / {flow_st['safe_daily_cap']:,} ta (tomchi limiti: 500–1,000)",
            f"• Holat: {flow_status_tag}",
            "",
            "⭐ HAQIQIY TELEGRAM PREMIUM (user.is_premium=True | /48h batafsil):",
            f"• ✅ Pishgan (48h+): {real_v['ripe_48h_plus']:,} | ⏳ Pishmoqda (<48h): {real_v['ripening_in_progress']:,} | ♻️ 72h (27-kun): {ripen['expiring_72h']:,}",
            *daily_lines,
            "",
            big5_live_blk,
        ])

    # ── MINI_POOL_165K (HOZIROQ faol — 21-dekabr qulfi yechildi, 8 kanal / 6 panel) ──
    MINI_POOL_NAME = "MINI_POOL_165K"
    MINI_POOL_TARGET_TOTAL = 165_000
    MINI_POOL_START_DT = datetime(2026, 12, 19, 0, 0, tzinfo=TASHKENT_TZ)
    # (domain_key, service_id, panel_label, quota, rate_hint, shared_with_main)
    MINI_POOL_CHANNELS = [
        ("nicesmmpanel", 224, "NiceSmmPanel", 20_000, 1.610, False),
        ("nicesmmpanel", 22161, "NiceSmmPanel", 20_000, 1.610, False),
        ("caspersmm", 24513, "CasperSmm", 20_000, 1.680, False),
        ("caspersmm", 24366, "CasperSmm", 15_000, 1.680, False),
        ("snmspeedpanel", 2096, "SnmSpeedPanel", 30_000, 1.400, False),
        ("1xpanel", 566, "1xPanel", 20_000, 1.400, True),
        ("mrsmm", 2654, "MrSmm", 20_000, 1.573, False),
        ("smmcloud", 9225, "SmmCloud", 20_000, 1.764, False),
    ]

    def _match_mini_pool_slots(self, slots: List[Dict[str, Any]]) -> List[tuple[Dict[str, Any], tuple[Any, ...]]]:
        matched: List[tuple[Dict[str, Any], tuple[Any, ...]]] = []
        for cfg in self.MINI_POOL_CHANNELS:
            dkey, sid = cfg[0], int(cfg[1])
            for s in slots:
                blob = f"{s.get('name', '')} {s.get('api_url', '')}".lower()
                if dkey in blob and int(s.get("service_id", 0)) == sid:
                    matched.append((s, cfg))
                    break
        return matched

    def get_mini_pool_165k_stats(self, bal_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        now_ts = time.time()
        now_dt = datetime.now(TASHKENT_TZ)
        is_active = now_dt >= self.MINI_POOL_START_DT
        slots = self._load_slots()
        matched = self._match_mini_pool_slots(slots)

        with self._lock, self._connect() as conn:
            tot_row = conn.execute(
                """
                SELECT COALESCE(SUM(quantity), 0) AS sent, COALESCE(SUM(cost_usd), 0.0) AS cost
                FROM failover_orders
                WHERE pool = ? AND status NOT IN ('Canceled', 'Refunded')
                """,
                (self.MINI_POOL_NAME,),
            ).fetchone()
            sent_pool = int(tot_row["sent"]) if tot_row else 0
            cost_pool = float(tot_row["cost"]) if tot_row else 0.0

            # Shared channel (1xPanel #566) MAIN usage so we never double-count its 20K link cap
            shared_main_used = 0
            paused_channels: List[str] = []
            panel_balances: Dict[str, Optional[float]] = {}

            bal_lookup: Dict[str, float] = {}
            if bal_info:
                for r in bal_info.get("results", []):
                    if r.get("ok") and r.get("usd") is not None:
                        blob = f"{r.get('name', '')} {r.get('url', '')}".lower()
                        for dkey in ("nicesmmpanel", "caspersmm", "snmspeedpanel", "1xpanel", "mrsmm", "smmcloud"):
                            if dkey in blob:
                                bal_lookup[dkey] = float(r["usd"])

            for s, cfg in matched:
                dkey, sid, plabel, quota, rate_hint, shared = cfg
                if shared:
                    shared_main_used += int(conn.execute(
                        """
                        SELECT COALESCE(SUM(quantity), 0) AS q
                        FROM failover_orders
                        WHERE farm_id = ? AND pool != ? AND expires_ts > ? AND status NOT IN ('Canceled', 'Refunded')
                        """,
                        (s["farm_id"], self.MINI_POOL_NAME, now_ts),
                    ).fetchone()["q"])
                cd = conn.execute(
                    "SELECT cooldown_until_ts, fail_reason FROM farm_cooldowns WHERE farm_id = ?",
                    (s["farm_id"],),
                ).fetchone()
                if cd and float(cd["cooldown_until_ts"]) > now_ts:
                    paused_channels.append(f"{plabel} #{sid} ({cd['fail_reason']})")
                if plabel not in panel_balances:
                    if dkey in bal_lookup:
                        panel_balances[plabel] = bal_lookup[dkey]
                    else:
                        pkey = str(s.get("parent_farm") or s["farm_id"].split("_")[0])
                        brow = conn.execute(
                            "SELECT last_balance_usd FROM balance_alert_log WHERE farm_key = ?",
                            (pkey,),
                        ).fetchone()
                        panel_balances[plabel] = (
                            float(brow["last_balance_usd"]) if brow is not None
                            else (float(s["balance_usd"]) if s.get("balance_usd") is not None else None)
                        )

        ripen = self.drip_engine.get_pool_ripen_stats(self.MINI_POOL_NAME)
        net_live_pool = int(ripen["ripe_48h_plus"]) + int(ripen["ripening_in_progress"])
        effective_target = max(0, self.MINI_POOL_TARGET_TOTAL - min(20_000, shared_main_used))
        # Sof (net) qoldiq: minuslar qoplangandan keyingina 165K maqsad to'lgan hisoblanadi
        remaining = max(0, effective_target - net_live_pool)
        avg_rate = (cost_pool / (sent_pool / 1000.0)) if sent_pool > 0 else 1.58

        return {
            "is_active": is_active,
            "start_str": "2026-12-21 00:00 (Toshkent)",
            "sent": sent_pool,
            "net_live": net_live_pool,
            "remaining": remaining,
            "target": self.MINI_POOL_TARGET_TOTAL,
            "shared_main_used": shared_main_used,
            "cost_usd": cost_pool,
            "avg_rate_1k": avg_rate,
            "ripe_48h_plus": ripen["ripe_48h_plus"],
            "confirmed_72h_plus": ripen["confirmed_72h_plus"],
            "ripening_in_progress": ripen["ripening_in_progress"],
            "expiring_72h": ripen["expiring_72h"],
            "panel_balances": panel_balances,
            "paused_channels": paused_channels,
        }

    def format_mini_pool_165k_block(self, bal_info: Optional[Dict[str, Any]] = None) -> str:
        st = self.get_mini_pool_165k_stats(bal_info=bal_info)
        status_txt = "🟢 FAOL (parallel 48h/72h konveyer)" if st["is_active"] else f"⏳ KUTMOQDA (start: {st['start_str']})"
        bal_parts = [
            f"{p}: ${v:.2f}" if v is not None else f"{p}: N/A"
            for p, v in st["panel_balances"].items()
        ]
        shared_note = f" | 1xPanel #566 asosiy kvota: {st['shared_main_used']:,}" if st["shared_main_used"] > 0 else ""
        lines = [
            f"🧩 MINI_POOL_165K (8 kanal / 6 panel -> 665K maqsad) — {status_txt}",
            f"• Yuborildi: {st['sent']:,} / {st['target']:,} | Qoldi: {st['remaining']:,}{shared_note}",
            f"• 48h+ pishgan: {st['ripe_48h_plus']:,} | 72h+ tasdiqlangan: {st['confirmed_72h_plus']:,} | ⏳ Pishmoqda: {st['ripening_in_progress']:,}",
            f"• O'rtacha narx: ${st['avg_rate_1k']:.3f}/1K (sarf: ${st['cost_usd']:.2f})",
            f"• Panel balanslari: {', '.join(bal_parts) if bal_parts else 'skanerlanmoqda'}",
        ]
        if st["paused_channels"]:
            lines.append(f"• ⚠️ Pauzada: {', '.join(st['paused_channels'][:4])}")
        return "\n".join(lines)

    # ── XAVFSIZ KUNLIK OQIM NAZORATI (Ramp-1 + MINI_POOL_165K birgalikda — 825K Turbo) ──
    @staticmethod
    def compute_safe_daily_member_cap(members: int) -> tuple[int, str]:
        """
        Guruhning joriy a'zolar soniga qarab kunlik xavfsiz o'sish chegarasi (31-dekabrgacha 825K):
        - <60K / 60K–100K a'zo: 50,000 – 65,000 / kun
        - 100K–200K a'zo: 75,000 – 95,000 / kun
        - 200K+ a'zo: 95,000 – 115,000 / kun
        """
        m = max(0, int(members))
        if m < 60_000:
            return 50_000, "<60K -> 50K/kun"
        if m < 100_000:
            ratio = (m - 60_000) / 40_000.0
            cap = int(round((50_000 + ratio * 15_000) / 500.0) * 500)
            return max(50_000, min(65_000, cap)), "60K–100K -> 50K–65K/kun"
        if m < 200_000:
            ratio = (m - 100_000) / 100_000.0
            cap = int(round((75_000 + ratio * 20_000) / 500.0) * 500)
            return max(75_000, min(95_000, cap)), "100K–200K -> 75K–95K/kun"
        ratio = min(1.0, (m - 200_000) / 200_000.0)
        cap = int(round((95_000 + ratio * 20_000) / 500.0) * 500)
        return max(95_000, min(115_000, cap)), "200K+ -> 95K–115K/kun"

    def get_safe_daily_member_flow_status(self) -> Dict[str, Any]:
        today = today_str()
        now_dt = datetime.now(TASHKENT_TZ)
        today_start_ts = now_dt.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        inflight_cutoff_ts = time.time() - 7200
        # FAQAT bugun guruhga haqiqatan kirgan real Premium (user_joins is_premium=1)
        # + oxirgi 2 soatda jarayonda turgan (Pending/In progress/Processing) toza Premium zakazlar sanalsin
        prem_tiers = ("45d", "30d", "20d", "15d")
        placeholders = ",".join("?" for _ in prem_tiers)
        fake_sids = (3938, 5125, 8809, 3662, 4003, 14121)
        fake_ph = ",".join("?" for _ in fake_sids)
        with self._lock, self._connect() as conn:
            st_row = conn.execute("SELECT last_members FROM autopilot_state WHERE id = 1").fetchone()
            members = int(st_row["last_members"]) if (st_row and st_row["last_members"]) else 0
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            real_prem_joined_today = int(conn.execute(
                "SELECT COUNT(*) AS c FROM user_joins WHERE joined_ts >= ? AND is_premium = 1",
                (today_start_ts,),
            ).fetchone()["c"]) if has_uj else 0
            inflight_main = int(conn.execute(
                f"""
                SELECT COALESCE(SUM(quantity), 0) AS s FROM failover_orders
                WHERE date_str = ? AND sent_ts >= ? AND tier IN ({placeholders}) AND COALESCE(pool, 'MAIN') != ?
                  AND status IN ('Pending', 'In progress', 'Processing')
                  AND service_id NOT IN ({fake_ph})
                  AND LOWER(COALESCE(farm_name, '')) NOT LIKE '%lordofpanels%'
                  AND farm_id NOT IN (SELECT farm_id FROM large_group_blacklist)
                """,
                (today, inflight_cutoff_ts, *prem_tiers, self.MINI_POOL_NAME, *fake_sids),
            ).fetchone()["s"])
            inflight_mini = int(conn.execute(
                f"""
                SELECT COALESCE(SUM(quantity), 0) AS s FROM failover_orders
                WHERE date_str = ? AND sent_ts >= ? AND tier IN ({placeholders}) AND pool = ?
                  AND status IN ('Pending', 'In progress', 'Processing')
                  AND service_id NOT IN ({fake_ph})
                  AND LOWER(COALESCE(farm_name, '')) NOT LIKE '%lordofpanels%'
                  AND farm_id NOT IN (SELECT farm_id FROM large_group_blacklist)
                """,
                (today, inflight_cutoff_ts, *prem_tiers, self.MINI_POOL_NAME, *fake_sids),
            ).fetchone()["s"])
            sent_main = real_prem_joined_today + inflight_main
            sent_mini = inflight_mini

        safe_cap, band_label = self.compute_safe_daily_member_cap(members)
        sent_total = sent_main + sent_mini
        remaining_safe = max(0, safe_cap - sent_total)
        return {
            "members": members,
            "safe_daily_cap": safe_cap,
            "band_label": band_label,
            "sent_main_today": sent_main,
            "sent_mini_today": sent_mini,
            "sent_total_today": sent_total,
            "remaining_safe": remaining_safe,
        }

    def process_mini_pool_165k_tick(self, dry_run: bool = False, chunk_qty: Optional[int] = None) -> Optional[str]:
        """
        PAUZA / O'CHIRILGAN: YAKUNIY 3-SERVER KONFIGURATSIYA bo'yicha barcha mayda Premium panellar
        (NiceSmmPanel, CasperSmm, SnmSpeedPanel, 1xPanel #566, MrSmm, SmmCloud) to'xtatilgan.
        Faqat 1xPanel #750, SmmServer #3757/#3762 va GrowFollows #2941 ishlaydi.
        """
        return None
        if datetime.now(TASHKENT_TZ) < self.MINI_POOL_START_DT:
            return None
        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT paused FROM autopilot_state WHERE id = 1").fetchone())
            if bool(st.get("paused", 0)):
                return None
        mp_ripen = self.drip_engine.get_pool_ripen_stats(self.MINI_POOL_NAME)
        net_live_pool = int(mp_ripen["ripe_48h_plus"]) + int(mp_ripen["ripening_in_progress"])
        if net_live_pool >= self.MINI_POOL_TARGET_TOTAL:
            return None

        flow_st = self.get_safe_daily_member_flow_status()
        rem_safe = int(flow_st["remaining_safe"])
        if rem_safe < 50:
            return None

        slots = self._load_slots()
        matched = self._match_mini_pool_slots(slots)
        if not matched:
            return None

        now_ts = time.time()
        t_str = now_tashkent()
        today = today_str()
        candidates = [s for s, _ in matched]
        target_chunk = int(chunk_qty) if chunk_qty is not None else random.randint(200, 250)
        qty_to_send = min(target_chunk, self.MINI_POOL_TARGET_TOTAL - net_live_pool, rem_safe)
        if qty_to_send < 50:
            return None

        lgs, fvs, sp, disp = self._dispatch_with_failover(
            None, candidates, qty_to_send, 20.0, now_ts, t_str, today, 1,
            pool=self.MINI_POOL_NAME,
        )
        if not lgs:
            return None
        if sp > 0:
            self._check_spend_milestone_alert(dry_run=dry_run)
        return "\n".join([
            f"🧩 MINI_POOL_165K TOMCHI ({t_str})",
            *lgs,
            f"• Sarf: ${sp:.3f} | Sof tirik: {net_live_pool + disp:,} / {self.MINI_POOL_TARGET_TOTAL:,} | Kunlik xavfsiz qoldiq: {max(0, rem_safe - disp):,}",
        ])

    # ── NET-GROWTH AUTO-COMPENSATION (2x GROWTH -> 1x HOLD maqsad qulfi + pre_renewed=1 dublikat himoyasi) ──
    def get_comp_multiplier_mode(self, live_prem: Optional[int] = None) -> Dict[str, Any]:
        """
        Real (Net) Premium < target (500K / 900K) bo'lganda 2x GROWTH,
        maqsadga yetishi bilan avtomatik 1x HOLD ga tushadigan qulf.
        (pre_renew_prem 27-kun doimo 1.05x da qoladi.)
        """
        if live_prem is None:
            ripen = self.drip_engine.get_exact_ripen_stats()
            live_prem = int(ripen["ripe_48h_plus"]) + int(ripen["ripening_in_progress"])
        target = max(100_000, int(getattr(self.big5, "target_members", 900_000)))
        if int(live_prem) < target:
            return {"mult": 2, "label": "2× GROWTH", "live_prem": int(live_prem), "target": target}
        return {"mult": 1, "label": "1× HOLD", "live_prem": int(live_prem), "target": target}

    def mark_users_pre_renewed(self, order_id: str, qty: int) -> int:
        """27-kunlik pre_renew_prem buyurtmasi yuborilganda mos a'zolarga pre_renewed=1 belgisini qo'yadi."""
        if not order_id or int(qty) <= 0:
            return 0
        now_ts = time.time()
        day27_cutoff = now_ts - 27 * 86400
        day30_cutoff = now_ts - 30 * 86400
        with self._lock, self._connect() as conn:
            has_uj = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_joins'").fetchone()
            if not has_uj:
                return 0
            cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
            if "pre_renewed" not in cols:
                return 0
            rows = conn.execute(
                """
                SELECT user_id FROM user_joins
                WHERE is_premium = 1
                  AND LOWER(COALESCE(status, 'member')) != 'left'
                  AND COALESCE(star_lost, 0) = 0
                  AND COALESCE(pre_renewed, 0) = 0
                  AND joined_ts <= ? AND joined_ts > ?
                ORDER BY joined_ts ASC
                LIMIT ?
                """,
                (day27_cutoff, day30_cutoff, int(qty)),
            ).fetchall()
            if not rows:
                return 0
            uids = [int(r["user_id"]) for r in rows]
            ph = ",".join("?" for _ in uids)
            conn.execute(
                f"UPDATE user_joins SET pre_renewed = 1, pre_renew_order_id = ?, pre_renewed_at = ? WHERE user_id IN ({ph})",
                (str(order_id), now_ts, *uids),
            )
            return len(uids)

    def enqueue_hourly_drop_compensation(self) -> Dict[str, int]:
        """
        Oxirgi tekshiruvdan beri chiqib ketgan a'zolarni (dropped_premium va dropped_base)
        hisoblab, compensation_queue ga qo'shadi:
        - pre_renewed=1 bo'lgan (27-kunda allaqachon o'rni yopilgan) a'zolar qayta qo'shilmaydi (dublikat himoyasi);
        - Real (Net) Premium < target bo'lganda 2x GROWTH, target ga yetganda 1x HOLD.
        """
        now_ts = time.time()
        today = today_str()
        t_win = now_tashkent()
        comp_mode = self.get_comp_multiplier_mode()
        mult = int(comp_mode["mult"])
        dropped_prem = 0
        dropped_base = 0
        skipped_pre_renewed = 0
        with self._lock, self._connect() as conn:
            has_ml = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='member_leaves'"
            ).fetchone()
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            has_pr_col = False
            if has_uj:
                uj_cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
                has_pr_col = "pre_renewed" in uj_cols
            st_row = conn.execute("SELECT last_comp_check_ts FROM autopilot_state WHERE id = 1").fetchone()
            last_ts = float(st_row["last_comp_check_ts"]) if (st_row and st_row["last_comp_check_ts"]) else 0.0
            since_ts = last_ts if last_ts > 0 else (now_ts - 3600.0)
            if has_ml:
                if has_pr_col:
                    row = conn.execute(
                        """
                        SELECT COUNT(*) AS tot,
                               COALESCE(SUM(CASE WHEN ml.is_premium = 1 AND COALESCE(uj.pre_renewed, 0) = 0 THEN 1 ELSE 0 END), 0) AS prem_unrenewed,
                               COALESCE(SUM(CASE WHEN ml.is_premium = 1 AND COALESCE(uj.pre_renewed, 0) = 1 THEN 1 ELSE 0 END), 0) AS prem_skipped,
                               COALESCE(SUM(CASE WHEN ml.is_premium = 0 THEN 1 ELSE 0 END), 0) AS base_cnt
                        FROM member_leaves ml
                        LEFT JOIN user_joins uj ON uj.user_id = ml.user_id
                        WHERE ml.left_ts > ? AND ml.left_ts <= ?
                        """,
                        (since_ts, now_ts),
                    ).fetchone()
                    dropped_prem = int(row["prem_unrenewed"]) if row else 0
                    skipped_pre_renewed = int(row["prem_skipped"]) if row else 0
                    dropped_base = int(row["base_cnt"]) if row else 0
                else:
                    row = conn.execute(
                        """
                        SELECT COUNT(*) AS tot, COALESCE(SUM(is_premium), 0) AS prem
                        FROM member_leaves WHERE left_ts > ? AND left_ts <= ?
                        """,
                        (since_ts, now_ts),
                    ).fetchone()
                    tot_left = int(row["tot"]) if row else 0
                    dropped_prem = int(row["prem"]) if row else 0
                    dropped_base = max(0, tot_left - dropped_prem)
            if dropped_prem > 0:
                qty_to_queue = dropped_prem * mult
                conn.execute(
                    "INSERT INTO compensation_queue (date_str, tier_group, qty_needed, qty_filled, source_window, created_ts) VALUES (?, 'prem', ?, 0, ?, ?)",
                    (today, qty_to_queue, f"{t_win} [{comp_mode['label']}]", now_ts),
                )
            if dropped_base > 0:
                conn.execute(
                    "INSERT INTO compensation_queue (date_str, tier_group, qty_needed, qty_filled, source_window, created_ts) VALUES (?, 'base_365d', ?, 0, ?, ?)",
                    (today, dropped_base, t_win, now_ts),
                )
            conn.execute("UPDATE autopilot_state SET last_comp_check_ts = ? WHERE id = 1", (now_ts,))
        return {
            "dropped_premium": dropped_prem,
            "queued_premium": dropped_prem * mult,
            "skipped_pre_renewed": skipped_pre_renewed,
            "dropped_base": dropped_base,
            "mult": mult,
        }

    def get_today_compensation_summary(self) -> Dict[str, int]:
        today = today_str()
        with self._lock, self._connect() as conn:
            t_rows = conn.execute(
                """
                SELECT tier_group,
                       COALESCE(SUM(qty_needed), 0) AS needed,
                       COALESCE(SUM(qty_filled), 0) AS filled
                FROM compensation_queue
                WHERE date_str = ?
                GROUP BY tier_group
                """,
                (today,),
            ).fetchall()
            p_rows = conn.execute(
                """
                SELECT tier_group,
                       COALESCE(SUM(MAX(0, qty_needed - qty_filled)), 0) AS pend
                FROM compensation_queue
                WHERE qty_needed > qty_filled
                GROUP BY tier_group
                """
            ).fetchall()
        m_prem = p_prem = m_base = p_base = pend_prem = pend_base = 0
        for r in t_rows:
            if r["tier_group"] == "prem":
                m_prem, p_prem = int(r["needed"]), int(r["filled"])
            elif r["tier_group"] == "base_365d":
                m_base, p_base = int(r["needed"]), int(r["filled"])
        for r in p_rows:
            if r["tier_group"] == "prem":
                pend_prem = int(r["pend"])
            elif r["tier_group"] == "base_365d":
                pend_base = int(r["pend"])
        return {
            "minus_prem": m_prem,
            "plus_prem": p_prem,
            "minus_base": m_base,
            "plus_base": p_base,
            "minus_total": m_prem + m_base,
            "plus_total": p_prem + p_base,
            "pending_prem": pend_prem,
            "pending_base": pend_base,
            "pending_total": pend_prem + pend_base,
        }

    def _fulfill_compensation_queue(
        self,
        slots: List[Dict[str, Any]],
        rem_budget: float,
        rem_safe_members: int,
        now_ts: float,
        t_str: str,
        today: str,
    ) -> tuple[List[str], List[str], float, int]:
        """
        compensation_queue dagi to'lanmagan minuslarni xavfsiz limit va byudjet ichida + bilan qoplaydi:
        - prem: FAQAT toza faol 30d Premium panellar (LordOfPanels, SmmCloud, IgProvider — 1xPanel EMAS!)
        - base_365d: LordOfPanels (#1) / SmmCloud / IgProvider dagi base_365d
        """
        logs: List[str] = []
        failovers: List[str] = []
        total_spent = 0.0
        total_disp = 0

        with self._lock, self._connect() as conn:
            pending_rows = [dict(r) for r in conn.execute(
                """
                SELECT id, tier_group, qty_needed, qty_filled
                FROM compensation_queue
                WHERE qty_needed > qty_filled
                ORDER BY id ASC LIMIT 20
                """
            ).fetchall()]

        if not pending_rows:
            return logs, failovers, 0.0, 0

        for tg_name in ("prem", "base_365d"):
            group_rows = [r for r in pending_rows if r["tier_group"] == tg_name]
            need_total = sum(max(0, int(r["qty_needed"]) - int(r["qty_filled"])) for r in group_rows)
            if need_total < 10 or (rem_budget - total_spent) <= 0.05:
                continue

            # Qoplash (replacement) kunlik safe flow throttle dan to'liq ozod (bypass) va har tomchi <= 1,000
            qty_to_fill = min(need_total, self.MAX_PREM_DROP_QTY if tg_name == "prem" else 500)
            if tg_name == "prem":
                # BARCHA Premium o'rin yopish (drop + 27-kun/72h + yulduzi o'chgan) -> TO'G'RIDAN-TO'G'RI BIG_5 ORQALI!
                if hasattr(self, "big5") and self.big5 is not None:
                    b_res = self.big5.dispatch_big5_drip_tick(is_compensation=True, requested_qty=qty_to_fill)
                    if b_res and b_res.get("ok"):
                        disp = int(b_res["qty"])
                        sp = float(b_res.get("charge") or 0.0)
                        left_to_credit = disp
                        with self._lock, self._connect() as conn:
                            for r in group_rows:
                                if left_to_credit <= 0:
                                    break
                                gap = max(0, int(r["qty_needed"]) - int(r["qty_filled"]))
                                add = min(gap, left_to_credit)
                                if add > 0:
                                    conn.execute("UPDATE compensation_queue SET qty_filled = qty_filled + ? WHERE id = ?", (add, int(r["id"])))
                                    left_to_credit -= add
                        total_spent += sp
                        total_disp += disp
                        logs.append(
                            f"♻️ Auto-Qoplash [BIG_5] (+{disp:,} prem | {b_res['panel']} #{b_res['service_id']} -> #{b_res['order_id']}, ${sp:.3f})"
                        )
                        continue
                cands = [
                    s for s in slots
                    if s["tier"] in ("30d", "45d")
                    and s.get("refill")
                ]
                is_p = 1
            else:
                cands = [s for s in slots if s["tier"] == "base_365d" and s.get("refill")]
                is_p = 0

            if not cands:
                continue

            lgs, fvs, sp, disp = self._dispatch_with_failover(
                None, cands, qty_to_fill, rem_budget - total_spent, now_ts, t_str, today, is_p,
                pool="COMPENSATION",
            )
            if disp > 0:
                left_to_credit = disp
                with self._lock, self._connect() as conn:
                    for r in group_rows:
                        if left_to_credit <= 0:
                            break
                        gap = max(0, int(r["qty_needed"]) - int(r["qty_filled"]))
                        add = min(gap, left_to_credit)
                        if add > 0:
                            conn.execute(
                                "UPDATE compensation_queue SET qty_filled = qty_filled + ? WHERE id = ?",
                                (add, int(r["id"])),
                            )
                            left_to_credit -= add
                total_spent += sp
                total_disp += disp
                logs.append(f"♻️ Auto-Qoplash (+{disp:,} {tg_name} | Bypass):")
                logs.extend(lgs)
            failovers.extend(fvs)

        return logs, failovers, total_spent, total_disp

    # ── TELEGRAM API RADAR (Raqib + Global Search oynasi erta ochilishi) ──
    def scan_telegram_radar(self, dry_run: bool = False) -> List[str]:
        """
        Mavjud Telegram API orqali:
        1) Ro'yxatdagi raqiblarning jonli a'zo soni va o'sish tezligini skanerlaydi.
        2) Bayramga yaqin Global Search oynasi erta ochilsa/aylansa (organik sakrash yoki oyna boshlanishi)
           darhol Telegram'ga prioritet xabar yuboradi va Raqib/Radar koeffitsientini
           xavfsiz chegara ichida 1.25x–1.50x ga avtomatik oshiradi.
        """
        now_ts = time.time()
        now_dt = datetime.now(TASHKENT_TZ)
        alerts: List[str] = []

        def _can_send(warn_key: str, cooldown_sec: float = 3600.0) -> bool:
            with self._lock, self._connect() as conn:
                prev = conn.execute(
                    "SELECT last_sent_ts FROM advance_warning_log WHERE warn_key = ?",
                    (warn_key,),
                ).fetchone()
                last_ts = float(prev["last_sent_ts"]) if prev else 0.0
                if (now_ts - last_ts) < cooldown_sec:
                    return False
                conn.execute(
                    """
                    INSERT INTO advance_warning_log (warn_key, last_sent_ts, last_msg)
                    VALUES (?, ?, ?)
                    ON CONFLICT(warn_key) DO UPDATE SET last_sent_ts = excluded.last_sent_ts, last_msg = excluded.last_msg
                    """,
                    (warn_key, now_ts, now_tashkent()),
                )
            return True

        # 1) Raqiblarni Telegram API orqali jonli skanerlash
        comps = self.comp_spy.list_all()
        for c in comps:
            uname = str(c.get("username") or "").strip()
            if not uname:
                continue
            live_cnt = self.tg.get_chat_member_count_by_ref(uname)
            if live_cnt is None or live_cnt <= 0:
                continue
            rec = self.comp_spy.update_from_telegram_scan(str(c["tag"]), uname, live_cnt)
            if rec and rec.get("surge"):
                if _can_send(f"radar_comp_{rec['tag']}", cooldown_sec=3 * 3600):
                    msg = (
                        f"🚨 PRIORITET RADAR — RAQIB TEZLASHDI ({now_tashkent()})\n"
                        f"• Raqib: {rec['tag']} ({rec['username']})\n"
                        f"• Jonli a'zolar: {rec['members']:,} | Kunlik sur'at: +{rec['daily_growth']:,}/kun\n"
                        f"• Harakat: Raqib koeffitsienti xavfsiz chegara ichida avtomatik {rec['boost_mult']:.2f}x ga oshirildi!"
                    )
                    alerts.append(msg)
                    if not dry_run:
                        self.tg.send(msg)

        # 2) Global Search oynasi va organik aylanish (rotation) nazorati
        live_members = self.tg.get_members()
        with self._lock, self._connect() as conn:
            st = dict(conn.execute(
                "SELECT last_members, global_search_boost, global_search_boost_until FROM autopilot_state WHERE id = 1"
            ).fetchone())
            sent_1h = int(conn.execute(
                """
                SELECT COALESCE(SUM(quantity), 0) AS s FROM failover_orders
                WHERE sent_ts >= ? AND tier IN ('45d', '30d', '20d', '15d', 'base_365d')
                  AND status NOT IN ('Canceled', 'Refunded')
                """,
                (now_ts - 3600,),
            ).fetchone()["s"])

        prev_m = int(st.get("last_members") or 0)
        # Bayram oynalari: 19-21 dekabr 2026 va 15-20 yanvar 2027
        in_dec_window = datetime(2026, 12, 19, 0, 0, tzinfo=TASHKENT_TZ) <= now_dt <= datetime(2026, 12, 21, 23, 59, tzinfo=TASHKENT_TZ)
        in_jan_window = datetime(2027, 1, 15, 0, 0, tzinfo=TASHKENT_TZ) <= now_dt <= datetime(2027, 1, 20, 23, 59, tzinfo=TASHKENT_TZ)
        organic_gain = (live_members - prev_m - sent_1h) if (live_members and prev_m > 0) else 0
        early_rotation_detected = organic_gain >= max(150, int(max(100, sent_1h) * 0.25))

        new_gs_mult = 1.0
        new_gs_reason = ""
        if early_rotation_detected:
            new_gs_mult = 1.50 if organic_gain >= 400 else 1.35
            new_gs_reason = f"Global Search organik sakrash (+{organic_gain:,}/soat)"
            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    UPDATE autopilot_state
                    SET last_global_rotation = ?, global_search_boost = ?, global_search_boost_until = ?, global_search_boost_reason = ?
                    WHERE id = 1
                    """,
                    (now_dt.strftime("%Y-%m-%d %H:%M"), new_gs_mult, now_ts + 6 * 3600, new_gs_reason),
                )
            if _can_send("radar_gs_rotation", cooldown_sec=4 * 3600):
                msg = (
                    f"🌐 PRIORITET RADAR — GLOBAL SEARCH ERTA AYLANDI/OCHILDI ({now_tashkent()})\n"
                    f"• Aniqlangan organik o'sish: +{organic_gain:,} ta/soat (buyurtmalarimizdan tashqari)\n"
                    f"• Harakat: Koeffitsient xavfsiz chegara ichida avtomatik {new_gs_mult:.2f}x ga oshirildi!"
                )
                alerts.append(msg)
                if not dry_run:
                    self.tg.send(msg)
        elif in_dec_window or in_jan_window:
            w_tag = "19–21 dekabr bayram oynasi" if in_dec_window else "15–20 yanvar oynasi"
            new_gs_mult = 1.25
            new_gs_reason = f"Global Search {w_tag}"
            with self._lock, self._connect() as conn:
                curr_b = float(st.get("global_search_boost") or 1.0)
                curr_u = float(st.get("global_search_boost_until") or 0.0)
                if curr_u <= now_ts or new_gs_mult > curr_b:
                    conn.execute(
                        """
                        UPDATE autopilot_state
                        SET global_search_boost = ?, global_search_boost_until = ?, global_search_boost_reason = ?
                        WHERE id = 1
                        """,
                        (new_gs_mult, now_ts + 4 * 3600, new_gs_reason),
                    )
            if _can_send(f"radar_gs_window_{now_dt.strftime('%Y-%m-%d')}", cooldown_sec=12 * 3600):
                msg = (
                    f"🌐 PRIORITET RADAR — GLOBAL SEARCH OYNASI FAOL ({w_tag})\n"
                    f"• Harakat: Raqib/Radar koeffitsienti xavfsiz chegara ichida avtomatik {new_gs_mult:.2f}x ga sozlandi!"
                )
                alerts.append(msg)
                if not dry_run:
                    self.tg.send(msg)

        return alerts

    # ── 1-DAQIQALIK ZERO-STALL NAZORATI ──
    def check_zero_stall_1m(self, dry_run: bool = False) -> List[str]:
        """
        Har 60 soniyada eng so'nggi faol buyurtmalarni tekshiradi:
        Birorta ferma Canceled/Partial/Error bersa yoki qotib qolsa,
        1 daqiqa ichida darhol keyingi toza fermaga o'tkazadi (zero-stall).
        """
        if dry_run:
            return []
        slots = self._load_slots()
        slot_map = {s["farm_id"]: s for s in slots}
        now_ts = time.time()
        t_str = now_tashkent()
        today = today_str()
        alerts: List[str] = []

        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT * FROM failover_orders
                WHERE retried = 0 AND sent_ts >= ?
                  AND status IN ('Pending', 'In progress', 'Processing')
                ORDER BY id DESC LIMIT 12
                """,
                (now_ts - 3600,),
            ).fetchall()]
            if not rows:
                return []
            spent_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ?",
                (today,),
            ).fetchone()["s"])

        eff_budget, _ = self.get_effective_daily_budget()
        rem_budget = max(0.0, eff_budget - spent_today)

        for r in rows:
            s = slot_map.get(r["farm_id"])
            if not s:
                continue
            client = SmmFailoverClient(s["api_url"], s["api_key"])
            res = client.status(r["order_id"])
            if "status" not in res:
                continue
            new_st = str(res["status"])
            low_st = new_st.lower()
            remains = int(float(res.get("remains") or 0))
            age_sec = now_ts - float(r["sent_ts"])
            is_failed = any(k in low_st for k in ("cancel", "partial", "fail", "error"))
            is_stalled = ("pending" in low_st) and (age_sec >= self.PENDING_STALL_TIMEOUT_SEC)
            if not is_failed and not is_stalled:
                continue

            if is_stalled and bool(s.get("cancel")):
                client.cancel(r["order_id"])

            retry_qty = remains if ("partial" in low_st and remains > 0) else int(r["quantity"])
            with self._lock, self._connect() as conn:
                conn.execute(
                    "UPDATE failover_orders SET status = ?, retried = 1 WHERE id = ?",
                    ("Canceled" if is_stalled else new_st, r["id"]),
                )
                self._put_farm_on_cooldown(conn, r["farm_id"], 120, f"Zero-Stall 1m #{r['order_id']} -> {new_st}")

            if retry_qty >= 10 and rem_budget > 0.05:
                row_pool = str(r.get("pool") or "MAIN")
                cands = [
                    x for x in slots
                    if x["tier"] == r["tier"]
                    and x["farm_id"] != r["farm_id"]
                    and not (row_pool == "COMPENSATION" and "1xpanel" in f"{x.get('name', '')} {x.get('api_url', '')}".lower())
                ]
                lgs, fvs, sp, disp = self._dispatch_with_failover(
                    None, cands, retry_qty, rem_budget, now_ts, t_str, today, int(r["is_premium"]),
                    pool=row_pool,
                )
                rem_budget = max(0.0, rem_budget - sp)
                if sp > 0:
                    self._check_spend_milestone_alert(dry_run=dry_run)
                if disp > 0:
                    alerts.append(
                        f"⚡ ZERO-STALL (1 daq): {r['farm_name']} #{r['order_id']} ({new_st}) -> keyingi toza fermadan +{disp:,} ta darhol yuborildi!"
                    )
                    alerts.extend(lgs)
                alerts.extend(fvs)

        return alerts

    def purge_fake_premium_and_blacklist(self) -> Dict[str, Any]:
        """
        1) LordOfPanels ID 3938 ([Premium Quality] = oddiy a'zo) ni qora ro'yxatga (large_group_blacklist) qo'shadi.
        2) farms_active.json dagi barcha Premium kanallarni is_real_telegram_premium_service() dan o'tkazib,
           soxta Premium topilsa qora ro'yxatga kiritadi.
        3) premium_ripen_ledger dan ID 3938 (va boshqa aniqlangan soxta Premiumlar) orqali yuborilgan
           barcha sonlarni ayirib tashlab, haqiqiy live_prem ni qayta hisoblaydi.
        """
        before = self.drip_engine.get_exact_ripen_stats()
        before_live = int(before["ripe_48h_plus"]) + int(before["ripening_in_progress"])
        slots = self._load_slots()
        fake_farm_ids = {"f07_30d", "f07_30d_3938"}
        fake_service_ids = {3938}
        audited_fake: List[str] = []

        for s in slots:
            if s.get("tier") in ("45d", "30d", "20d", "15d") and not s.get("test_only"):
                sname = str(s.get("service_name", ""))
                sid = int(s.get("service_id", 0))
                if (sid == 3938 and "lordofpanels" in f"{s.get('name', '')} {s.get('api_url', '')}".lower()) or (
                    sname and not is_real_telegram_premium_service(sname)
                ):
                    fake_farm_ids.add(str(s["farm_id"]))
                    fake_service_ids.add(sid)
                    audited_fake.append(f"{s['name']} (ID {sid}): {sname}")

        purged_rows = 0
        purged_qty = 0
        with self._lock, self._connect() as conn:
            # 1. Blacklist LordOfPanels ID 3938 + any detected fake Premiums
            self._blacklist_large_group(
                conn, "f07_30d", 3938, "7. LordOfPanels [30d #3938]",
                "FAKE_PREMIUM: [Premium Quality] oddiy a'zo — Premium ro'yxatidan chiqarildi",
            )
            self._blacklist_large_group(
                conn, "f07_30d_3938", 3938, "7. LordOfPanels [30d #3938]",
                "FAKE_PREMIUM: [Premium Quality] oddiy a'zo — Premium ro'yxatidan chiqarildi",
            )

            # 2. failover_orders dan fake service_id buyurtmalarini topish
            ph = ",".join("?" for _ in fake_service_ids)
            fake_oids = {
                str(r["order_id"])
                for r in conn.execute(
                    f"SELECT order_id FROM failover_orders WHERE service_id IN ({ph}) AND is_premium = 1",
                    tuple(fake_service_ids),
                ).fetchall()
            }
            # Shuningdek LordOfPanels 30d buyurtmalarini ham qo'shamiz
            for r in conn.execute(
                "SELECT order_id FROM failover_orders WHERE LOWER(farm_name) LIKE '%lordofpanels%' AND tier = '30d'"
            ).fetchall():
                fake_oids.add(str(r["order_id"]))

            # 3. premium_ripen_ledger dan barcha soxta Premium yozuvlarini tozalash
            has_rl = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='premium_ripen_ledger'"
            ).fetchone()
            if has_rl:
                if fake_oids:
                    ph_o = ",".join("?" for _ in fake_oids)
                    row_o = conn.execute(
                        f"SELECT COUNT(*) AS c, COALESCE(SUM(MAX(0, qty - dropped_qty)), 0) AS q FROM premium_ripen_ledger WHERE order_id IN ({ph_o})",
                        tuple(fake_oids),
                    ).fetchone()
                    purged_rows += int(row_o["c"])
                    purged_qty += int(row_o["q"])
                    conn.execute(f"DELETE FROM premium_ripen_ledger WHERE order_id IN ({ph_o})", tuple(fake_oids))

                row_n = conn.execute(
                    """
                    SELECT COUNT(*) AS c, COALESCE(SUM(MAX(0, qty - dropped_qty)), 0) AS q
                    FROM premium_ripen_ledger
                    WHERE farm_id IN ('f07_30d', 'f07_30d_3938')
                       OR LOWER(farm_name) LIKE '%3938%'
                       OR (LOWER(farm_name) LIKE '%lordofpanels%' AND tier = '30d')
                    """
                ).fetchone()
                if row_n and int(row_n["c"]) > 0:
                    purged_rows += int(row_n["c"])
                    purged_qty += int(row_n["q"])
                    conn.execute(
                        """
                        DELETE FROM premium_ripen_ledger
                        WHERE farm_id IN ('f07_30d', 'f07_30d_3938')
                           OR LOWER(farm_name) LIKE '%3938%'
                           OR (LOWER(farm_name) LIKE '%lordofpanels%' AND tier = '30d')
                        """
                    )

            # failover_orders da ID 3938 ni is_premium = 0 qilib belgilab qo'yish (tarix buzilmasin, lekin Premium emas)
            if fake_oids:
                ph_o = ",".join("?" for _ in fake_oids)
                conn.execute(f"UPDATE failover_orders SET is_premium = 0 WHERE order_id IN ({ph_o})", tuple(fake_oids))

        after = self.drip_engine.get_exact_ripen_stats()
        after_live = int(after["ripe_48h_plus"]) + int(after["ripening_in_progress"])
        print(
            f"[FAKE_PREMIUM_PURGE] Blacklisted=ID 3938 | Purged rows={purged_rows} | Purged qty={purged_qty:,} | "
            f"live_prem: {before_live:,} -> {after_live:,} (48h+={after['ripe_48h_plus']:,}, ripening={after['ripening_in_progress']:,})",
            flush=True,
        )
        return {
            "purged_rows": purged_rows,
            "purged_qty": purged_qty,
            "before_live_prem": before_live,
            "after_live_prem": after_live,
            "audited_fake": audited_fake,
        }

    def audit_real_telegram_premium_joins(self) -> Dict[str, Any]:
        """
        Telegram API chat_member orqali user_joins jadvaliga yozilgan real kirishlardan
        user.is_premium == True (yulduzchali) foizini umumiy va ferma bo'yicha hisoblaydi.
        """
        now_ts = time.time()
        cutoff_24h = now_ts - 24 * 3600
        out: Dict[str, Any] = {
            "all_total": 0, "all_prem": 0, "all_pct": 0.0,
            "h24_total": 0, "h24_prem": 0, "h24_pct": 0.0,
            "by_farm": [],
        }
        with self._lock, self._connect() as conn:
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            if not has_uj:
                print("[REAL_TG_PREMIUM_AUDIT] user_joins jadvali hali bo'sh.", flush=True)
                return out
            r_all = conn.execute(
                "SELECT COUNT(*) AS tot, COALESCE(SUM(is_premium), 0) AS prem FROM user_joins"
            ).fetchone()
            r_24 = conn.execute(
                "SELECT COUNT(*) AS tot, COALESCE(SUM(is_premium), 0) AS prem FROM user_joins WHERE joined_ts >= ?",
                (cutoff_24h,),
            ).fetchone()
            all_t, all_p = int(r_all["tot"] or 0), int(r_all["prem"] or 0)
            h24_t, h24_p = int(r_24["tot"] or 0), int(r_24["prem"] or 0)
            out["all_total"] = all_t
            out["all_prem"] = all_p
            out["all_pct"] = round((all_p / float(all_t)) * 100.0, 2) if all_t > 0 else 0.0
            out["h24_total"] = h24_t
            out["h24_prem"] = h24_p
            out["h24_pct"] = round((h24_p / float(h24_t)) * 100.0, 2) if h24_t > 0 else 0.0

            farm_rows = conn.execute(
                """
                SELECT COALESCE(NULLIF(attributed_farm_name, ''), 'Noma''lum/Organik') AS fname,
                       COUNT(*) AS tot,
                       COALESCE(SUM(is_premium), 0) AS prem
                FROM user_joins
                GROUP BY fname
                ORDER BY tot DESC
                LIMIT 15
                """
            ).fetchall()
            for fr in farm_rows:
                ft, fp = int(fr["tot"] or 0), int(fr["prem"] or 0)
                out["by_farm"].append({
                    "farm": str(fr["fname"]),
                    "total": ft,
                    "prem": fp,
                    "pct": round((fp / float(ft)) * 100.0, 1) if ft > 0 else 0.0,
                })

        print(
            f"[REAL_TG_PREMIUM_AUDIT] Jami kirganlar={out['all_total']:,} | Real is_premium=True: {out['all_prem']:,} ({out['all_pct']:.2f}%) | "
            f"Oxirgi 24h: {out['h24_prem']:,}/{out['h24_total']:,} ({out['h24_pct']:.2f}%)",
            flush=True,
        )
        for bf in out["by_farm"]:
            print(
                f"[REAL_TG_PREMIUM_BY_FARM] {bf['farm']}: {bf['prem']:,}/{bf['total']:,} ({bf['pct']:.1f}% real Premium)",
                flush=True,
            )
        real_v = self.drip_engine.get_real_verified_premium_stats()
        print(
            f"[REAL_TG_PREMIUM_ACTIVE] Pishgan(48h+)={real_v['ripe_48h_plus']:,} | Pishmoqda(<48h)={real_v['ripening_in_progress']:,} | "
            f"Jami_Real_Prem={real_v['total_real_premium']:,} | Oddiy_Aktiv={real_v['regular_active']:,}",
            flush=True,
        )
        for d in real_v["daily_breakdown"]:
            print(
                f"[REAL_TG_PREMIUM_DAILY] {d['date']} | Pishgan(48h+)={d['prem_ripe']:,} | Pishmoqda(<48h)={d['prem_ripening']:,} | Oddiy={d['regular']:,}",
                flush=True,
            )
        fst = self.get_safe_daily_member_flow_status()
        print(
            f"[SAFE_FLOW_CLEAN] Bugun_Toza_Prem={fst['sent_total_today']:,} / {fst['safe_daily_cap']:,} "
            f"(Ramp-1={fst['sent_main_today']:,} + MINI_POOL={fst['sent_mini_today']:,} | Qoldi={fst['remaining_safe']:,} | {fst['band_label']})",
            flush=True,
        )
        return out

    def audit_and_block_fake_premium_waves(
        self,
        lookback_sec: int = 1800,
        min_age_sec: int = 600,
        min_joins: int = 15,
        min_prem_pct: float = 70.0,
        send_alerts: bool = True,
        verbose: bool = False,
    ) -> List[Dict[str, Any]]:
        """
        REAL-TIME YULDUZCHA QULFI (Anti-Fake Guard):
        Har bir Premium buyurtma yuborilgandan keyingi 10–15 daqiqalik oynada ([sent_ts, sent_ts + 900])
        guruhga kirgan a'zolar orasida user.is_premium == True ulushini hisoblaydi.
        Agar shu oynada base_365d buyurtma aralashmagan bo'lsa va kirgan >= 15 a'zodan
        < 70% qismi yulduzchali bo'lsa -> o'sha (farm_id, service_id) ni DARHOL
        large_group_blacklist ga qo'shib bloklaydi va Telegram'ga ogohlantirish yuboradi.
        """
        now_ts = time.time()
        cutoff_ts = now_ts - max(600, int(lookback_sec))
        max_sent_ts = now_ts - max(0, int(min_age_sec))
        blocked_events: List[Dict[str, Any]] = []

        with self._lock, self._connect() as conn:
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            if not has_uj:
                return blocked_events

            # Eski soxta to'lqinlar (LordOfPanels #3938, IgProvider #5125) bilan ustma-ust tushgan
            # toza kanallarni (1xPanel #750/#949/#767, SmmCloud #9225) noto'g'ri blokdan tozalash
            conn.execute(
                """
                DELETE FROM large_group_blacklist
                WHERE reason LIKE 'YULDUZCHA_QULFI_AUTO_BLOCK:%'
                  AND service_id IN (750, 949, 767, 9225)
                """
            )
            # IgProvider #5125 ni qora ro'yxatda qat'iy qoldirish (31.9%–54.3% real Premium!)
            self._blacklist_large_group(
                conn,
                "farm43_30d_5125",
                5125,
                "43. IgProvider [30d #5125]",
                "CONFIRMED_FAKE_WAVE: 12:39-12:48 oynasida 31.9%-54.3% real Premium (<70%)",
            )

            all_recent_orders = conn.execute(
                """
                SELECT id, farm_id, farm_name, service_id, tier, quantity, sent_ts, status
                FROM failover_orders
                WHERE sent_ts >= ?
                ORDER BY sent_ts ASC
                """,
                (cutoff_ts,),
            ).fetchall()

            base_order_ts = [
                float(r["sent_ts"])
                for r in all_recent_orders
                if str(r["tier"] or "").lower() == "base_365d"
            ]
            already_bl = {
                str(r["farm_id"])
                for r in conn.execute("SELECT farm_id FROM large_group_blacklist").fetchall()
            }

            if verbose:
                # Oxirgi 2.5 soatdagi barcha buyurtmalar va ularning 15-daqiqalik to'lqini
                for r in all_recent_orders:
                    sts = float(r["sent_ts"])
                    dt_lbl = datetime.fromtimestamp(sts, tz=TASHKENT_TZ).strftime("%H:%M:%S")
                    w = conn.execute(
                        """
                        SELECT COUNT(*) AS tot, COALESCE(SUM(is_premium), 0) AS prem
                        FROM user_joins
                        WHERE joined_ts >= ? AND joined_ts <= ?
                        """,
                        (sts, sts + 900),
                    ).fetchone()
                    wt, wp = int(w["tot"] or 0), int(w["prem"] or 0)
                    wpct = (wp / float(wt) * 100.0) if wt > 0 else 0.0
                    print(
                        f"[WAVE_AUDIT] {dt_lbl} | {r['farm_name']} (ID={r['service_id']}, tier={r['tier']}, qty={r['quantity']}, st={r['status']}) "
                        f"-> +15m joins: prem={wp}/{wt} ({wpct:.1f}%)",
                        flush=True,
                    )

            # Har bir Premium buyurtmani tekshirish (10–15 daqiqa o'tganlari)
            # Agar ayni bir oynada bir nechta Premium panel ketgan bo'lsa, faqat o'sha oynada yolg'iz ketgan
            # YOKI umumiy ulushi < 70% bo'lgan va base_365d aralashmagan kanallarni tutamiz.
            prem_orders = [
                r for r in all_recent_orders
                if str(r["tier"] or "").lower() in ("45d", "30d", "20d", "15d")
                and float(r["sent_ts"]) <= max_sent_ts
            ]
            for r in prem_orders:
                fid = str(r["farm_id"])
                if fid in already_bl:
                    continue
                sts = float(r["sent_ts"])
                sid = int(r["service_id"] or 0)
                fname = str(r["farm_name"] or fid)
                # Agar shu oynada base_365d buyurtma ketgan bo'lsa, noto'g'ri bloklamaymiz
                if any((sts - 600) <= bts <= (sts + 900) for bts in base_order_ts):
                    continue
                w = conn.execute(
                    """
                    SELECT COUNT(*) AS tot, COALESCE(SUM(is_premium), 0) AS prem
                    FROM user_joins
                    WHERE joined_ts >= ? AND joined_ts <= ?
                    """,
                    (sts, sts + 900),
                ).fetchone()
                wt, wp = int(w["tot"] or 0), int(w["prem"] or 0)
                if wt < int(min_joins):
                    continue
                wpct = (wp / float(wt)) * 100.0
                if wpct < float(min_prem_pct):
                    reason = (
                        f"YULDUZCHA_QULFI_AUTO_BLOCK: {fname} ID {sid} -> "
                        f"is_premium={wp}/{wt} ({wpct:.1f}% < {min_prem_pct:.0f}%)"
                    )
                    self._blacklist_large_group(conn, fid, sid, fname, reason)
                    already_bl.add(fid)
                    ev = {
                        "farm_id": fid,
                        "farm_name": fname,
                        "service_id": sid,
                        "prem": wp,
                        "total": wt,
                        "pct": round(wpct, 1),
                        "sent_time": datetime.fromtimestamp(sts, tz=TASHKENT_TZ).strftime("%H:%M:%S"),
                    }
                    blocked_events.append(ev)
                    print(f"[YULDUZCHA_QULFI_BLOCKED] {reason}", flush=True)

        if blocked_events and send_alerts:
            lines = ["🚨 YULDUZCHA QULFI — SOXTA PREMIUM AVTO-BLOKLANDI:"]
            for ev in blocked_events:
                lines.append(
                    f"• {ev['farm_name']} | ID {ev['service_id']} (yuborildi: {ev['sent_time']}) -> "
                    f"Real yulduzcha: {ev['prem']}/{ev['total']} ({ev['pct']:.1f}% < {min_prem_pct:.0f}%) — BLACKLISTGA OLINDI!"
                )
            lines.append("• Ushbu Service ID ga endi bir sent ham sarflanmaydi; oqim faqat toza Premium panellardan davom etadi.")
            self.tg.send("\n".join(lines))

        return blocked_events

    def scan_premium_star_loss_batch(self, max_checks: Optional[int] = None, dry_run: bool = False) -> Dict[str, Any]:
        """
        Adaptiv getChatMember yulduz o'chish skaneri (~40-60 a'zo/daqiqa, ~57K-86K/kun):
        - 25-30 kunlik oynaga #1 ustuvorlik beradi (keyin >30 kunliklar);
        - FloodWait (429) kelsa retry_after ga amal qilib tezlikni vaqtincha pasaytiradi, keyin sekin tiklaydi
          va tekshirilmay qolgan a'zolarning last_star_check_ts ni o'zgartirmasdan keyingi siklga saqlab qoladi;
        - pre_renewed=1 bo'lgan a'zolar (27-kunda allaqachon o'rni yopilgan) compensation_queue ga qayta qo'shilmaydi;
        - Real (Net) Premium < target bo'lganda 2x GROWTH, maqsadga yetganda 1x HOLD bilan compensation_queue (source_window) ga yozadi!
        """
        now_ts = time.time()
        if dry_run or not self.tg.group_id or now_ts < self._star_scan_cooldown_until:
            return {"checked": 0, "star_lost": 0, "left": 0, "queued": 0, "flood_wait": False}

        batch_limit = int(max_checks) if max_checks is not None else int(self._star_scan_batch_size)
        day25_cutoff = now_ts - 25 * 86400
        day30_cutoff = now_ts - 30 * 86400
        recheck_cutoff = now_ts - 12 * 3600
        with self._lock, self._connect() as conn:
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            if not has_uj:
                return {"checked": 0, "star_lost": 0, "left": 0, "queued": 0, "flood_wait": False}
            uj_cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
            pr_expr = "COALESCE(pre_renewed, 0)" if "pre_renewed" in uj_cols else "0"
            candidates = [dict(r) for r in conn.execute(
                f"""
                SELECT user_id, joined_ts, {pr_expr} AS pre_renewed
                FROM user_joins
                WHERE is_premium = 1
                  AND LOWER(COALESCE(status, 'member')) != 'left'
                  AND COALESCE(star_lost, 0) = 0
                  AND COALESCE(last_star_check_ts, 0.0) <= ?
                  AND joined_ts <= ?
                ORDER BY CASE WHEN joined_ts > ? THEN 0 ELSE 1 END ASC,
                         COALESCE(last_star_check_ts, 0.0) ASC,
                         joined_ts ASC
                LIMIT ?
                """,
                (recheck_cutoff, day25_cutoff, day30_cutoff, batch_limit),
            ).fetchall()]

        self._star_scan_cycles += 1
        if not candidates:
            if self._star_scan_cycles == 1:
                print(
                    f"[star_loss_scan] 1-sikl OK: 25+ kunlik tekshirishga nomzod=0 | delay={self._star_scan_delay_sec:.2f}s | batch={batch_limit} | FloodWait=False",
                    flush=True,
                )
            return {"checked": 0, "star_lost": 0, "left": 0, "queued": 0, "flood_wait": False}

        checked = 0
        star_lost_cnt = 0
        left_cnt = 0
        comp_need_unrenewed = 0
        skipped_pre_renewed = 0
        hit_flood_wait = False

        for row in candidates:
            uid = int(row["user_id"])
            is_pre_ren = int(row.get("pre_renewed") or 0) == 1
            res = self.tg.get_chat_member(uid)
            if not res.get("ok"):
                err_code = int(res.get("error_code") or 0)
                retry_after = (res.get("parameters") or {}).get("retry_after")
                if retry_after is not None or err_code == 429:
                    wait_s = float(retry_after or 30.0) + 5.0
                    self._star_scan_cooldown_until = time.time() + wait_s
                    self._star_scan_delay_sec = min(5.0, round(self._star_scan_delay_sec * 1.6, 2))
                    self._star_scan_batch_size = max(15, int(self._star_scan_batch_size * 0.6))
                    hit_flood_wait = True
                    print(
                        f"[star_loss_scan] FloodWait ({wait_s:.0f}s) -> delay={self._star_scan_delay_sec:.2f}s, batch={self._star_scan_batch_size}; qolgan {len(candidates) - checked} ta saqlab qolindi.",
                        flush=True,
                    )
                    break
                continue
            checked += 1
            cm = res.get("result") or {}
            st = str(cm.get("status") or "").lower()
            user_obj = cm.get("user") or {}
            still_prem = bool(user_obj.get("is_premium"))
            with self._lock, self._connect() as conn:
                if st in ("left", "kicked"):
                    conn.execute(
                        "UPDATE user_joins SET status = 'left', left_ts = ?, last_star_check_ts = ? WHERE user_id = ?",
                        (now_ts, now_ts, uid),
                    )
                    left_cnt += 1
                    if is_pre_ren:
                        skipped_pre_renewed += 1
                    else:
                        comp_need_unrenewed += 1
                elif not still_prem:
                    conn.execute(
                        "UPDATE user_joins SET is_premium = 0, star_lost = 1, star_lost_ts = ?, last_star_check_ts = ? WHERE user_id = ?",
                        (now_ts, now_ts, uid),
                    )
                    star_lost_cnt += 1
                    if is_pre_ren:
                        skipped_pre_renewed += 1
                    else:
                        comp_need_unrenewed += 1
                else:
                    conn.execute(
                        "UPDATE user_joins SET last_star_check_ts = ? WHERE user_id = ?",
                        (now_ts, uid),
                    )
            if self._star_scan_delay_sec > 0:
                time.sleep(self._star_scan_delay_sec)

        # FloodWait bo'lmasa tezlikni sekin normaga (~45-55/daq) tiklash
        if not hit_flood_wait and checked > 0:
            self._star_scan_delay_sec = max(1.05, round(self._star_scan_delay_sec * 0.90, 2))
            self._star_scan_batch_size = min(55, self._star_scan_batch_size + 5)

        queued_qty = 0
        if comp_need_unrenewed > 0:
            comp_mode = self.get_comp_multiplier_mode()
            queued_qty = comp_need_unrenewed * int(comp_mode["mult"])
            t_win = now_tashkent()
            today = today_str()
            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO compensation_queue (date_str, tier_group, qty_needed, qty_filled, source_window, created_ts)
                    VALUES (?, 'prem', ?, 0, ?, ?)
                    """,
                    (today, queued_qty, f"getChatMember [{comp_mode['label']}] star_lost={star_lost_cnt}, left={left_cnt}, skip_pr={skipped_pre_renewed} ({t_win})", now_ts),
                )

        if self._star_scan_cycles == 1 or queued_qty > 0 or hit_flood_wait:
            print(
                f"[star_loss_scan] Sikl #{self._star_scan_cycles}: tekshirildi={checked} | star_lost={star_lost_cnt} | left={left_cnt} | skip_pre_renewed={skipped_pre_renewed} | queued=+{queued_qty} | delay={self._star_scan_delay_sec:.2f}s | FloodWait={hit_flood_wait}",
                flush=True,
            )
        return {
            "checked": checked,
            "star_lost": star_lost_cnt,
            "left": left_cnt,
            "skipped_pre_renewed": skipped_pre_renewed,
            "queued": queued_qty,
            "flood_wait": hit_flood_wait,
        }

    def handle_command(self, text: str, dry_run: bool = False) -> Optional[str]:
        parts = text.strip().split()
        cmd = parts[0].lower().split("@")[0] if parts else ""
        if cmd in ("/holat", "/status"):
            return self.format_holat_report(check_balances=True) + "\n\n" + self.big5.format_status_block(live_members=self.tg.get_members())
        big5_cmd_res = self.big5.handle_admin_command(cmd, parts[1:])
        if big5_cmd_res is not None:
            return big5_cmd_res
        if cmd == "/48h":
            return self.format_48h_pipeline()
        if cmd == "/proof":
            return self.panel_tracker.format_proof_command(parts[1] if len(parts) > 1 else "")
        if cmd == "/fake":
            return self.panel_tracker.format_fake_command()
        if cmd == "/newpanels":
            return self.panel_tracker.format_newpanels_command()
        if cmd in ("/balances", "/balans"):
            bal_lines = ["💰 BARCHA FAOL VA YANGI PANELLAR BALANSI:"]
            for f in self.farms:
                if f.get("id") in self._allowed_premium_farm_ids():
                    b_val = self.balance_cache.get(f["id"])
                    b_s = f"${b_val:.2f}" if isinstance(b_val, (int, float)) else "N/A"
                    bal_lines.append(f"• {f['name']}: {b_s}")
            bal_lines.append("")
            bal_lines.append(self.panel_tracker.format_newpanels_command())
            return "\n".join(bal_lines)
        if cmd == "/test_order":
            return self.panel_tracker.handle_test_order_command(parts[1:])
        if cmd in ("/cleanup_old_links", "/cleanup_links"):
            apply_flag = len(parts) > 1 and parts[1].lower() in ("apply", "yes", "real")
            with self._lock, self._connect() as conn:
                res = self.panel_tracker.link_manager.cleanup_expired_links(conn, min_age_days=30, dry_run=(not apply_flag))
            mode_txt = "REAL REVOKE" if apply_flag else "DRY-RUN (tasdiq uchun: /cleanup_old_links apply)"
            return f"🧹 30+ kunlik eski invite linklar [{mode_txt}]: nomzod={res['candidates']}, revoke={res['revoked']}, skip={res['skipped']}"
        if cmd == "/plus300k":
            return self.activate_stage2_boost(300_000, days=8)
        if cmd == "/plus400k":
            return self.activate_stage2_boost(400_000, days=8)
        if cmd == "/rank1":
            return self.activate_rank1_lock(reason="Telegram /rank1 komandasi")
        if cmd == "/hujum":
            return self.activate_manual_shield(mult=1.85, hours=12, dry_run=dry_run)
        if cmd == "/start_auto":
            return self.set_paused(False)
        if cmd == "/pause":
            return self.set_paused(True)
        if cmd == "/unlock_backup":
            return "🔒 3-server 900K Premium rejimi faol: NITRO ($2.01–$4.00) o'chirilgan."
        if cmd == "/lock_backup":
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE autopilot_state SET allow_expensive_backup = 0, nitro_stage = 0 WHERE id = 1")
            return "🔒 NITRO ZAXIRA qulflangan — faqat 3 ta yirik Premium server (<$1.90/1K) faol."
        if cmd == "/test_cheap":
            qty_arg = int(parts[1]) if (len(parts) > 1 and parts[1].isdigit()) else 100
            return self.run_cheap_micro_test(requested_qty=qty_arg, dry_run=dry_run)
        if cmd == "/scan_prem2":
            return scan_all_real_premium_under_2usd(max_rate_usd=2.00)
        if cmd == "/comp":
            return self.comp_spy.handle_command(text)
        return None

    def run_forever(self) -> None:
        """
        24/7 asosiy sikl:
        - Har soat boshida (00-daqiqada, Toshkent vaqti) schedule_hourly_drops() + majburiy Soatlik Hisobot.
        - Har 60 soniyada pop_due_drops() + 1-daqiqalik Zero-Stall nazorati.
        - Har 5 daqiqada check_orders_retry_and_refill() (Large-Group Canary, 20m Pending Retry, Auto-Refill).
        - Har 15 daqiqada Telegram API Radari (Raqib + Global Search oynasi).
        - Har 30 daqiqada $5.00 Low Balance Watchdog + Avto-NITRO + 2 soat oldin ogohlantirish.
        """
        last_hour_key = ""
        last_retry_ts = 0.0
        last_bal_ts = 0.0
        last_mini_pool_ts = 0.0
        last_radar_ts = 0.0
        while True:
            now_ts = time.time()
            h_key = current_hour_key_tashkent()
            try:
                if h_key != last_hour_key:
                    report = self.plan_and_schedule_hour(dry_run=False)
                    self.tg.send(report)
                    last_hour_key = h_key

                drop_msg = self.process_due_drops(dry_run=False)
                if drop_msg:
                    print(drop_msg, flush=True)
                    self.tg.send(drop_msg)

                zs_alerts = self.check_zero_stall_1m(dry_run=False)
                if zs_alerts:
                    self.tg.send("\n".join(zs_alerts))

                if (now_ts - last_mini_pool_ts) >= 720:
                    mp_msg = self.process_mini_pool_165k_tick(dry_run=False)
                    if mp_msg:
                        self.tg.send(mp_msg)
                    last_mini_pool_ts = now_ts

                if (now_ts - last_retry_ts) >= 300:
                    retry_alerts = self.check_orders_retry_and_refill(dry_run=False)
                    if retry_alerts:
                        self.tg.send("\n".join(["🔧 5-DAQIQALIK AUTO-RETRY & REFILL:"] + retry_alerts))
                    self.audit_and_block_fake_premium_waves(
                        lookback_sec=1800, min_age_sec=600, min_joins=15, min_prem_pct=70.0, send_alerts=True
                    )
                    np_alerts = self.panel_tracker.check_panel_orders_status()
                    if np_alerts:
                        self.tg.send("\n\n".join(np_alerts))
                    self.panel_tracker.sync_panels_if_due(force=False)
                    # BIG_5 Avtopilot (STRICT_BALANCED_5_PANEL + WARM_ELASTIC_BOOSTER): 5m Balans + Circuit Breaker + Canary + 2x Comp + Drip Tick
                    self.big5.refresh_big5_balances_if_due()
                    self.big5.run_circuit_breaker_scaling_and_refill()
                    self.big5.dispatch_elastic_booster_canary_if_needed()
                    self.big5.dispatch_2x_compensation_if_ready()
                    self.big5.dispatch_big5_drip_tick(is_compensation=False)
                    self.big5.log_live_heartbeat()
                    self.big5.run_refund_watch_if_due()
                    last_retry_ts = now_ts

                if (now_ts - last_radar_ts) >= 900:
                    self.scan_telegram_radar(dry_run=False)
                    last_radar_ts = now_ts

                if (now_ts - last_bal_ts) >= 1800:
                    self.check_low_balances(send_alerts=True)
                    last_bal_ts = now_ts
            except Exception as exc:
                self.tg.send(f"⚠️ Avtopilot xatosi: {exc}")
            time.sleep(60)
