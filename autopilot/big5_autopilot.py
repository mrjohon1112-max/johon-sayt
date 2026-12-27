import json
import math
import os
import random
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from db_utils import DB_WRITE_LOCK, connect_sqlite
from farm_scanner import load_configured_farms, to_usd
from invite_link_manager import (
    PrivateInviteLinkManager,
    assert_private_invite_link,
    panel_short_code,
    register_panel_short_code,
)
from smm_panel_clients import ManagedSmmPanelClient, mask_secret
from whalesmm_orchestrator import WhaleSmmOrchestrator

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))

BLOCKED_LEGACY_SERVICES = {
    ("1xpanel", 566),
    ("1xpanel", 239),
    ("1xpanel", 814),
    ("lordofpanels", 3938),
}

LEGACY_DRAIN_SERVICES: Dict[str, List[int]] = {
    "1xpanel": [750],
    "growfollows": [2941],
    "smmserver": [3757, 3762],
    "mrsmm": [2654],
    "snmspeedpanel": [2096],
    "smmcloud": [9225],
    "igprovider": [5126, 2950],
    "caspersmm": [24366],
    "nicesmmpanel": [224, 22161],
    "lordofpanels": [],  # #3938 BLOKDA — dinamik toza 30D Premium qidiriladi
    "prm4u": [],
    "global-smm": [],
}

ADAPTIVE_STEP_LADDER = [500, 1000, 1500, 2000]

BANNED_BIG5_SLOTS = {
    ("smmttop", 4424),      # Ketma-ket 5 marta Partial — BUTUNLAY O'CHIRILGAN
    ("spiderpanel", 117),   # Zaxira/o'chiq — faqat #167 faol
    ("whalesmm", 2399),     # Real kirish ~0% — butunlay o'chirilgan
}


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _parse_int_list(raw: str, default: List[int]) -> List[int]:
    out: List[int] = []
    for part in str(raw or "").split(","):
        p = part.strip()
        if p.isdigit():
            out.append(int(p))
    return out or list(default)


def _norm_panel_key(name: str, url: str = "") -> str:
    blob = f"{name} {url}".lower().replace(" ", "").replace("-", "").replace("_", "")
    for key, norm in [
        ("spiderpanel", "spiderpanel"),
        ("smmttop", "smmttop"),
        ("whalesmm", "whalesmm"),
        ("smmmain", "smmmain"),
        ("7panel", "sevenpanel"),
        ("sevenpanel", "sevenpanel"),
        ("1xpanel", "1xpanel"),
        ("growfollows", "growfollows"),
        ("smmserver", "smmserver"),
        ("mrsmm", "mrsmm"),
        ("snmspeedpanel", "snmspeedpanel"),
        ("smmcloud", "smmcloud"),
        ("igprovider", "igprovider"),
        ("caspersmm", "caspersmm"),
        ("lordofpanels", "lordofpanels"),
        ("thelordofthepanels", "lordofpanels"),
        ("nicesmmpanel", "nicesmmpanel"),
        ("prm4u", "prm4u"),
        ("globalsmm", "global-smm"),
    ]:
        if key in blob:
            return norm
    return re.sub(r"[^a-z0-9-]", "", str(name or "unknown").lower())


class Big5ServiceSlot:
    """BIG_5 ichidagi bitta (panel, service_id) aktiv servis sloti."""

    def __init__(
        self,
        slot_id: str,
        panel_key: str,
        display_name: str,
        short_code: str,
        service_id: int,
        api_url: str,
        api_key: str,
        enabled: bool,
        max_rate_per_1k: float = 4.00,
        fallback_rate: float = 2.70,
        fallback_min: int = 500,
        fallback_max: int = 200_000,
        immutable_link_on_processing: bool = False,
        is_high_base: bool = False,
        is_elastic_booster: bool = False,
        daily_qty_cap: int = 0,
        post_fn: Optional[Callable[[str, Dict[str, Any], float], Any]] = None,
    ) -> None:
        self.slot_id = slot_id
        self.panel_key = panel_key
        self.display_name = display_name
        self.short_code = short_code
        self.service_id = int(service_id)
        self.is_high_base = bool(is_high_base)
        self.is_elastic_booster = bool(is_elastic_booster)
        self.daily_qty_cap = max(0, int(daily_qty_cap))
        self.client = ManagedSmmPanelClient(
            panel_key=panel_key,
            display_name=display_name,
            short_code=short_code,
            api_url=api_url,
            api_key=api_key,
            service_id=service_id,
            enabled=enabled,
            fallback_rate=fallback_rate,
            fallback_min=fallback_min,
            fallback_max=fallback_max,
            max_rate_per_1k=max_rate_per_1k,
            immutable_link_on_processing=immutable_link_on_processing,
            post_fn=post_fn,
        )

    @property
    def min_qty(self) -> int:
        return max(1, int(self.client.meta.get("min") or 500))

    @property
    def max_qty(self) -> int:
        return max(self.min_qty, int(self.client.meta.get("max") or 200_000))

    @property
    def rate_per_1k(self) -> float:
        return float(self.client.meta.get("rate") or 0.0)

    @property
    def min_order_cost(self) -> float:
        return round((self.min_qty / 1000.0) * self.rate_per_1k, 4)

    @property
    def supports_refill(self) -> bool:
        return bool(self.client.meta.get("refill"))


def build_big5_slots(
    post_fn: Optional[Callable[[str, Dict[str, Any], float], Any]] = None,
) -> Dict[str, Big5ServiceSlot]:
    """
    STRICT_BALANCED_5_PANEL + WARM_ELASTIC_BOOSTER:
    - SpiderPanel: #167 (ENABLE_SPIDER_167=true; #117 o'chiq/zaxira)
    - SmmTTop: #4443 (ENABLE_SMMTTOP_4443=true; #4424 BUTUNLAY O'CHIRILGAN!)
    - WhaleSmm: #2339 (asosiy) + #2399 (WARM_ELASTIC_BOOSTER: Own Service 30-45D, $3.55/1K, min 50, max 100K, 20K/Day)
    - SmmMain: #1091 (ENABLE_SMMMAIN_1091=true)
    - 7Panel: #21069 (ENABLE_7PANEL_21069=true, max $4.60/1K, min 1000, max 400K)
    """
    std_max = float(os.environ.get("MAX_PANEL_RATE_PER_1K", "4.00"))
    high_max = float(os.environ.get("SEVENPANEL_MAX_RATE_PER_1K", "4.60"))

    specs = [
        (
            "spiderpanel", "SpiderPanel", "SP",
            os.environ.get("SPIDERPANEL_API_URL", "https://spiderpanel.com/api/v2"),
            os.environ.get("SPIDERPANEL_API_KEY", ""),
            [167],
            _env_bool("ENABLE_SPIDER_167", _env_bool("ENABLE_SPIDERPANEL", True)),
            std_max, 2.70, 500, 200_000, False, False, False, 0,
        ),
        (
            "smmttop", "SmmTTop", "ST",
            os.environ.get("SMMTTOP_API_URL", "https://smmttop.com/api/v2"),
            os.environ.get("SMMTTOP_API_KEY", ""),
            [4443],
            _env_bool("ENABLE_SMMTTOP_4443", _env_bool("ENABLE_SMMTTOP", True)),
            std_max, 2.52, 500, 200_000, False, False, False, 0,
        ),
        (
            "whalesmm", "WhaleSmm", "WS",
            os.environ.get("WHALESMM_API_URL", "https://whalesmm.com/api/v2"),
            os.environ.get("WHALESMM_API_KEY", ""),
            [2339],
            _env_bool("ENABLE_WHALESMM_2339", _env_bool("ENABLE_WHALESMM", True)),
            std_max, 3.39, 500, 200_000, True, False, False, 0,
        ),
        (
            "whalesmm", "WhaleSmm", "WS",
            os.environ.get("WHALESMM_API_URL", "https://whalesmm.com/api/v2"),
            os.environ.get("WHALESMM_API_KEY", ""),
            [2399],
            _env_bool("ENABLE_WHALESMM_2399", _env_bool("ENABLE_WHALESMM", True)),
            std_max, 3.55, 50, 100_000, True, False, True, 20_000,
        ),
        (
            "smmmain", "SmmMain", "SM",
            os.environ.get("SMMMAIN_API_URL", "https://smmmain.com/api/v2"),
            os.environ.get("SMMMAIN_API_KEY", ""),
            _parse_int_list(os.environ.get("SMMMAIN_SERVICE_ID", ""), [1091]),
            _env_bool("ENABLE_SMMMAIN_1091", _env_bool("ENABLE_SMMMAIN", True)),
            float(os.environ.get("SMMMAIN_MAX_RATE_PER_1K", "") or std_max), 2.99, 500, 100_000, False, False, False, 0,
        ),
        (
            "sevenpanel", "7Panel", "7P",
            os.environ.get("SEVENPANEL_API_URL", "https://7panel.net/api/v2"),
            os.environ.get("SEVENPANEL_API_KEY", ""),
            [21069],
            _env_bool("ENABLE_7PANEL_21069", _env_bool("ENABLE_SEVENPANEL", True)),
            high_max, 4.50, 1000, 400_000, False, True, False, 0,
        ),
    ]

    if os.environ.get("MOTHERPANNEL_API_KEY", "").strip():
        specs.append((
            "motherpannel", "MotherPannel", "MP",
            os.environ.get("MOTHERPANNEL_API_URL", "https://motherpannel.com/api/v2"),
            os.environ.get("MOTHERPANNEL_API_KEY", ""),
            [8500],
            _env_bool("ENABLE_MOTHERPANNEL_8500", True),
            float(os.environ.get("MOTHERPANNEL_MAX_RATE_PER_1K", "6.00")), 5.85, 500, 300_000, False, False, False, 0,
        ))

    if os.environ.get("SMMRZ_API_KEY", "").strip():
        specs.append((
            "smmrz", "SmmRz", "RZ",
            os.environ.get("SMMRZ_API_URL", "https://smmrz.com/api/v2"),
            os.environ.get("SMMRZ_API_KEY", ""),
            [6674],
            _env_bool("ENABLE_SMMRZ_6674", True),
            float(os.environ.get("SMMRZ_MAX_RATE_PER_1K", "4.50")), 4.078, 10, 150_000, False, False, False, 0,
        ))

    slots: Dict[str, Big5ServiceSlot] = {}
    for pkey, dname, scode, url, key, sids, en, mrate, frate, fmin, fmax, imm, hbase, eboost, dcap in specs:
        register_panel_short_code(pkey, scode)
        for sid in sids:
            if (pkey, sid) in BANNED_BIG5_SLOTS:
                continue
            slot_id = f"{pkey}:{sid}"
            slots[slot_id] = Big5ServiceSlot(
                slot_id=slot_id,
                panel_key=pkey,
                display_name=dname,
                short_code=scode,
                service_id=sid,
                api_url=url,
                api_key=key,
                enabled=en,
                max_rate_per_1k=mrate,
                fallback_rate=frate,
                fallback_min=fmin,
                fallback_max=fmax,
                immutable_link_on_processing=imm,
                is_high_base=hbase,
                is_elastic_booster=eboost,
                daily_qty_cap=dcap,
                post_fn=post_fn,
            )

    # 1-CONFIG SHABLON: BIG5_EXTRA_SLOTS_JSON env orqali yangi sayt (masalan 600K baza) yoki ID ni kodga tegmasdan ulash
    extra_raw = os.environ.get("BIG5_EXTRA_SLOTS_JSON", "").strip()
    if extra_raw:
        try:
            extra_items = json.loads(extra_raw)
            if isinstance(extra_items, list):
                for item in extra_items:
                    if not isinstance(item, dict):
                        continue
                    pkey = _norm_panel_key(str(item.get("panel_key") or item.get("display_name") or ""), str(item.get("api_url") or ""))
                    sid = int(item.get("service_id") or 0)
                    if not pkey or sid <= 0 or (pkey, sid) in BANNED_BIG5_SLOTS:
                        continue
                    dname = str(item.get("display_name") or pkey.title())
                    scode = str(item.get("short_code") or panel_short_code(dname, str(item.get("api_url") or "")))
                    register_panel_short_code(pkey, scode)
                    api_url = str(item.get("api_url") or os.environ.get(str(item.get("api_url_env") or ""), "")).strip()
                    api_key = str(item.get("api_key") or os.environ.get(str(item.get("api_key_env") or ""), "")).strip()
                    slot_id = f"{pkey}:{sid}"
                    slots[slot_id] = Big5ServiceSlot(
                        slot_id=slot_id,
                        panel_key=pkey,
                        display_name=dname,
                        short_code=scode,
                        service_id=sid,
                        api_url=api_url,
                        api_key=api_key,
                        enabled=bool(item.get("enabled", True)),
                        max_rate_per_1k=float(item.get("max_rate_per_1k", std_max)),
                        fallback_rate=float(item.get("rate", 3.00)),
                        fallback_min=int(item.get("min", 500)),
                        fallback_max=int(item.get("max", 200_000)),
                        immutable_link_on_processing=bool(item.get("immutable_link_on_processing", False)),
                        is_high_base=bool(item.get("is_high_base", False)),
                        is_elastic_booster=bool(item.get("is_elastic_booster", False)),
                        daily_qty_cap=int(item.get("daily_qty_cap", 0)),
                        post_fn=post_fn,
                    )
        except Exception as exc:
            print(f"[big5_config] BIG5_EXTRA_SLOTS_JSON parse xato: {exc}", flush=True)

    return slots


class Big5AutopilotEngine:
    """
    To'liq BIG_5 avtopilot:
    - Barcha 5 ta panel (7 ta ID) teng AKTIV (zaxira yo'q)
    - Tomchilab DRIP_PACING_ENGINE (hozirgi -> 500K -> 900K, anti-spike)
    - Avtomatik 2x FAILOVER (panel to'xtasa qolganlari 2.0x gacha yuk oladi)
    - BLENDED_PRICE_CONTROLLER (maqsad <= $3.40/1K, failover da 7Panel to'liq quvvatda)
    - 1 zakaz = 1 alohida PRIVATE link + MAX_CONCURRENT_PER_SERVICE=1 + STAGGERED_SLOT_MODE
    - Circuit Breaker (FAKE_COMPLETE / STUCK_TIMEOUT / past Premium) + Adaptive Scaling
    - 30D Refill da >5% drop bo'lsa avval tekin action=refill + 2x Auto-Qoplash (100 -> 200)
    - Eski panellar DRAIN_AND_RETIRE + har 30 daqiqada REFUND_WATCH
    - 6 soatlik xavfsiz getChatMember (400+200) yulduz skaneri
    """

    def __init__(
        self,
        db_path: str | Path,
        tg: Any,
        panel_tracker: Any,
        slots: Optional[Dict[str, Big5ServiceSlot]] = None,
        post_fn: Optional[Callable[[str, Dict[str, Any], float], Any]] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.tg = tg
        self.panel_tracker = panel_tracker
        self._lock = DB_WRITE_LOCK
        self._post_fn = post_fn
        self.slots: Dict[str, Big5ServiceSlot] = slots if slots is not None else build_big5_slots(post_fn=post_fn)

        # Config (env orqali sozlanadigan)
        self.autopilot_enabled = _env_bool("AUTOPILOT_ENABLED", True)
        self.dry_run = _env_bool("DRY_RUN", False)
        # False: sifat himoyasi slotni pauza/karantin qilmaydi, faqat ogohlantiradi
        self.auto_pause = _env_bool("BIG5_AUTO_PAUSE", False)
        # Har bir panel/servisga 1 tadan doimiy yopiq link (bot o'zi yaratadi).
        # Qo'lda berish: PANEL_INVITE_LINKS='{"snmspeedpanel:2060":"https://t.me/+..."}'
        try:
            raw_links = json.loads(os.environ.get("PANEL_INVITE_LINKS", "") or "{}")
            self.panel_invite_links = {str(k).strip().lower(): str(v).strip() for k, v in raw_links.items() if str(v).strip()}
        except Exception:
            print("[big5_config] PANEL_INVITE_LINKS JSON xato — e'tiborga olinmadi", flush=True)
            self.panel_invite_links = {}
        # Qat'iy rejim: ACTIVE_SLOTS berilsa faqat shu slotlarga yangi zakaz boradi, qolganlari pauza
        self.active_slots = {x.strip() for x in os.environ.get("ACTIVE_SLOTS", "").split(",") if x.strip()}
        # SMMMAIN_SERVICE_ID + SMMMAIN_INVITE_LINK: SmmMain zakazlari shu servis va qo'lda berilgan linkka boradi
        sm_sid = os.environ.get("SMMMAIN_SERVICE_ID", "").strip()
        sm_link = os.environ.get("SMMMAIN_INVITE_LINK", "").strip()
        if sm_sid and sm_link:
            self.panel_invite_links[f"smmmain:{sm_sid}"] = sm_link
        rz_link = os.environ.get("SMMRZ_INVITE_LINK", "").strip()
        if rz_link:
            self.panel_invite_links["smmrz:6674"] = rz_link
        self.watch_order_ids = [x.strip() for x in os.environ.get("WATCH_ORDER_IDS", "9314439").split(",") if x.strip()]
        self.target_members = int(os.environ.get("TARGET_MEMBERS", "900000"))
        self.target_365d = int(os.environ.get("TARGET_365D", "200000"))
        self.daily_budget_usd = float(os.environ.get("DAILY_BUDGET_USD", "600.0"))
        self.max_daily_comp_usd = float(os.environ.get("MAX_DAILY_COMP_USD", "120.0"))
        self.target_blended_1k = float(os.environ.get("TARGET_BLENDED_RATE_1K", "3.40"))
        self.failover_mult = float(os.environ.get("FAILOVER_MULTIPLIER", "2.0"))
        self.safe_hourly_cap = int(os.environ.get("SAFE_HOURLY_CAP", "4000"))
        self.safe_daily_cap = int(os.environ.get("SAFE_DAILY_CAP", "150000"))
        self.grace_minutes = int(os.environ.get("GRACE_MINUTES", "40"))
        self.staggered_slot_mode = _env_bool("STAGGERED_SLOT_MODE", True)
        self.stagger_seconds = float(os.environ.get("BIG5_STAGGER_SECONDS", "300"))
        self.target_post_link = (
            os.environ.get("TARGET_POST_LINK")
            or os.environ.get("TARGET_LINK")
            or os.environ.get("TARGET_GROUP_LINK")
            or ""
        ).strip()

        self.panel_balances: Dict[str, float] = {}
        self.conversion_services: Dict[str, Dict[str, Any]] = {}
        self.legacy_panels: Dict[str, Dict[str, Any]] = {}
        self.lordofpanels_choice: Dict[str, Any] = {}
        self.last_slot_dispatch_ts: float = 0.0
        self.last_slot_dispatch_ts_by_slot: Dict[str, float] = {}
        self._per_service_locks: Dict[str, threading.Lock] = {sid: threading.Lock() for sid in self.slots}
        self.last_balance_refresh_ts: float = 0.0
        self.last_refund_watch_ts: float = 0.0
        self.last_star_scan_ts: float = 0.0
        self.last_balance_alert_ts: Dict[str, float] = {}
        self.pacing_throttle_mult: float = 1.0
        self.last_star_scan_result: Dict[str, Any] = {}
        self.whalesmm_orch = WhaleSmmOrchestrator(shared_wallet_provider="whalesmm", reserve_usd=0.0)

        # 1-config avtomatik ulanish: barcha BIG_5/extra slotlarni panel_tracker va short_code registriga ulash
        for slot in self.slots.values():
            register_panel_short_code(slot.panel_key, slot.short_code)
            if self.panel_tracker is not None and hasattr(self.panel_tracker, "register_panel_client"):
                self.panel_tracker.register_panel_client(
                    slot.panel_key, slot.client, service_id=slot.service_id, display_name=slot.display_name
                )

        self._init_db()
        self._record_manual_order()
        self._register_manual_links()
        print(
            f"[mp_env] names={sorted(k for k in os.environ if 'MOTH' in k.upper())} "
            f"key_set={bool(os.environ.get('MOTHERPANNEL_API_KEY', '').strip())}",
            flush=True,
        )
        # One-shot drain tugaguncha tanlangan slotlarga oddiy (bo'lakli) zakaz yuborilmaydi
        self._drain_lock = threading.Lock()
        run_id = os.environ.get("DRAIN_RUN_ID", "").strip()
        self._drain_hold = set()
        if run_id and self._get_meta("drain_done", "") != run_id:
            self._drain_hold = {x.strip() for x in os.environ.get("DRAIN_SLOTS", "").split(",") if x.strip()}

    def _active_panel_keys(self) -> List[str]:
        keys = sorted({s.panel_key for s in self.slots.values()})
        return keys or ["spiderpanel", "smmttop", "whalesmm", "smmmain", "sevenpanel"]

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS big5_service_state (
                    slot_id TEXT PRIMARY KEY,
                    panel_key TEXT NOT NULL,
                    service_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ACTIVE',
                    quarantine_reason TEXT NOT NULL DEFAULT '',
                    current_chunk_qty INTEGER NOT NULL DEFAULT 500,
                    consecutive_good INTEGER NOT NULL DEFAULT 0,
                    consecutive_warn INTEGER NOT NULL DEFAULT 0,
                    last_order_ts REAL NOT NULL DEFAULT 0.0,
                    updated_at REAL NOT NULL DEFAULT 0.0
                );

                CREATE TABLE IF NOT EXISTS legacy_panel_state (
                    panel_key TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    api_url TEXT NOT NULL,
                    service_id INTEGER NOT NULL DEFAULT 0,
                    rate_per_1k REAL NOT NULL DEFAULT 0.0,
                    min_qty INTEGER NOT NULL DEFAULT 100,
                    status TEXT NOT NULL DEFAULT 'DRAINING',
                    last_balance_usd REAL NOT NULL DEFAULT 0.0,
                    last_checked_ts REAL NOT NULL DEFAULT 0.0,
                    note TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS big5_runtime_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS big5_refill_log (
                    order_id TEXT PRIMARY KEY,
                    panel_key TEXT NOT NULL,
                    service_id INTEGER NOT NULL,
                    last_refill_ts REAL NOT NULL DEFAULT 0.0,
                    refill_count INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS legacy_365d_orders (
                    order_id TEXT PRIMARY KEY,
                    panel_key TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    service_id INTEGER NOT NULL,
                    service_name TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL,
                    rate_per_1k REAL NOT NULL DEFAULT 0.0,
                    charge_usd REAL NOT NULL DEFAULT 0.0,
                    invite_link TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL DEFAULT 0.0
                );

                CREATE TABLE IF NOT EXISTS legacy_views_drain_orders (
                    order_id TEXT PRIMARY KEY,
                    panel_key TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    service_id INTEGER NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'views',
                    service_name TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL,
                    rate_per_1k REAL NOT NULL DEFAULT 0.0,
                    charge_usd REAL NOT NULL DEFAULT 0.0,
                    target_link TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL DEFAULT 0.0
                );
                """
            )
            # Runtime sozlamalarni DB dan tiklash (lekin explicit DAILY_BUDGET_USD env qiymati eski kichik DB qiymatiga tushib qolmasin!)
            env_budget_raw = os.environ.get("DAILY_BUDGET_USD", "").strip()
            for k, attr, cast in [
                ("target_members", "target_members", int),
                ("daily_budget_usd", "daily_budget_usd", float),
                ("autopilot_enabled", "autopilot_enabled", lambda x: x == "1"),
            ]:
                r = conn.execute("SELECT v FROM big5_runtime_meta WHERE k = ?", (k,)).fetchone()
                if r:
                    val = cast(r["v"])
                    if k == "daily_budget_usd" and env_budget_raw:
                        val = max(val, float(env_budget_raw))
                    setattr(self, attr, val)

            # Chala/o'chirilgan slotlarni DB da DISABLED qilish (#4424 va #117)
            for bp, bsid in BANNED_BIG5_SLOTS:
                conn.execute(
                    "UPDATE big5_service_state SET status = 'DISABLED', quarantine_reason = 'Chala/o''chiq slot' WHERE slot_id = ?",
                    (f"{bp}:{bsid}",),
                )

            for sid, slot in self.slots.items():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO big5_service_state (
                        slot_id, panel_key, service_id, status, current_chunk_qty, updated_at
                    ) VALUES (?, ?, ?, 'ACTIVE', ?, ?)
                    """,
                    (sid, slot.panel_key, slot.service_id, max(500, slot.min_qty), time.time()),
                )

            # WhaleSmm #2339 ni STRICT_BALANCED_5_PANEL ga o'tishda bir marta avto-unpause qilish
            unp = conn.execute("SELECT v FROM big5_runtime_meta WHERE k = 'unpause_whalesmm_2339_v1'").fetchone()
            if not unp:
                conn.execute(
                    "UPDATE big5_service_state SET status = 'ACTIVE', quarantine_reason = '', consecutive_warn = 0 WHERE slot_id = 'whalesmm:2339'"
                )
                conn.execute("INSERT OR REPLACE INTO big5_runtime_meta (k, v) VALUES ('unpause_whalesmm_2339_v1', '1')")

            # 7Panel #21069 ni (Order #7971793 real 1,037 kirish bilan to'liq yopilgach) PAUSED_STUCK dan bir marta avto-unpause qilish
            unp7 = conn.execute("SELECT v FROM big5_runtime_meta WHERE k = 'unpause_sevenpanel_21069_v1'").fetchone()
            if not unp7:
                conn.execute(
                    "UPDATE big5_service_state SET status = 'ACTIVE', quarantine_reason = '', consecutive_warn = 0 WHERE slot_id = 'sevenpanel:21069'"
                )
                conn.execute("INSERT OR REPLACE INTO big5_runtime_meta (k, v) VALUES ('unpause_sevenpanel_21069_v1', '1')")

            # Yangi 4h avto-qayta zakaz qoidasi: eski PAUSED_STUCK holatida qolgan BIG_5+ slotlarni (QUARANTINED ga tegmasdan) ACTIVE ga qaytarish
            unp_stuck = conn.execute("SELECT v FROM big5_runtime_meta WHERE k = 'unpause_all_paused_stuck_v3'").fetchone()
            if not unp_stuck:
                conn.execute(
                    "UPDATE big5_service_state SET status = 'ACTIVE', quarantine_reason = '' WHERE status = 'PAUSED_STUCK'"
                )
                conn.execute("INSERT OR REPLACE INTO big5_runtime_meta (k, v) VALUES ('unpause_all_paused_stuck_v3', '1')")

    def _set_meta(self, k: str, v: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO big5_runtime_meta (k, v) VALUES (?, ?)", (k, str(v)))

    def _get_meta(self, k: str, default: str = "") -> str:
        with self._lock, self._connect() as conn:
            r = conn.execute("SELECT v FROM big5_runtime_meta WHERE k = ?", (k,)).fetchone()
            return str(r["v"]) if r else default

    def _notify(self, msg: str) -> None:
        try:
            if self.tg is not None and hasattr(self.tg, "send"):
                self.tg.send(msg)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # MUHIM (CRITICAL) XABARLAR
    def alert_once(self, key: str, text: str, repeat_sec: float = 0.0) -> None:
        """Bitta hodisa uchun bir marta (repeat_sec > 0 bo'lsa shu oraliqdan keyin yana)."""
        try:
            last = float(self._get_meta(f"crit_{key}", "0") or 0)
            if last and (not repeat_sec or time.time() - last < repeat_sec):
                return
            if self.tg is not None and hasattr(self.tg, "alert") and self.tg.alert(text):
                self._set_meta(f"crit_{key}", str(time.time()))
        except Exception as exc:
            print(f"[alert] xato: {exc!r}", flush=True)

    def _alert_clear(self, key: str) -> None:
        if self._get_meta(f"crit_{key}", ""):
            self._set_meta(f"crit_{key}", "")

    def run_critical_alerts(self) -> None:
        """Faqat yoqilgan slot(lar): panel javob bermasligi, qotgan/xatoli zakaz, balans, katta qoplash navbati."""
        try:
            now = time.time()
            for sid, slot in self.slots.items():
                if (self.active_slots and sid not in self.active_slots) or not slot.client.is_configured:
                    continue
                name = f"{slot.display_name} #{slot.service_id}"
                bal, err = slot.client.get_balance()
                if bal is None:
                    fails = int(self._get_meta(f"balfail_{sid}", "0") or 0) + 1
                    self._set_meta(f"balfail_{sid}", str(fails))
                    if fails >= 3:
                        self.alert_once(f"down_{sid}", f"🚨 PANEL ISHLAMAYAPTI: {name}\n• Xato: {str(err)[:200]}", 6 * 3600)
                else:
                    self._set_meta(f"balfail_{sid}", "0")
                    self._alert_clear(f"down_{sid}")
                    need = slot.rate_per_1k * 5
                    if bal < need:
                        self.alert_once(f"bal_{sid}", f"💸 BALANS YETMAYDI: {name}\n• Qoldiq: ${bal:.2f} (~{int(bal / slot.rate_per_1k * 1000):,} ta)\n• 5,000 talik zakaz uchun ${need:.2f} kerak")
                    else:
                        self._alert_clear(f"bal_{sid}")
                with self._lock, self._connect() as conn:
                    st = conn.execute("SELECT status, quarantine_reason FROM big5_service_state WHERE slot_id = ?", (sid,)).fetchone()
                    orders = [dict(r) for r in conn.execute(
                        "SELECT o.order_id, o.status, o.qty, o.remains, o.created_at, "
                        "(SELECT MAX(m.joined_at) FROM order_link_members m WHERE m.order_id = o.order_id) last_join "
                        "FROM panel_orders o WHERE o.panel = ? AND o.service_id = ? AND o.created_at > ? AND o.order_id NOT LIKE 'DRY_%'",
                        (slot.panel_key, slot.service_id, now - 7 * 86400))]
                if st and str(st["status"]) != "ACTIVE":
                    self.alert_once(f"slot_{sid}", f"🚨 PANEL TO'XTATILDI: {name}\n• Holat: {st['status']} {str(st['quarantine_reason'])[:200]}")
                else:
                    self._alert_clear(f"slot_{sid}")
                for o in orders:
                    status, oid = str(o["status"]).lower(), o["order_id"]
                    age = now - float(o["created_at"])
                    if status in ("pending", "processing", "in progress"):
                        if int(o["remains"] or 0) > 0 and age > 2 * 3600 and now - float(o["last_join"] or 0) > 2 * 3600:
                            self.alert_once(f"stuck_{oid}", f"🚨 ZAKAZ QOTIB QOLDI: {name} #{oid}\n• {age / 3600:.1f} soat bo'ldi, 2 soatdan beri yangi kirish yo'q\n• Holat: {o['status']}, qoldiq {int(o['remains']):,} / {int(o['qty']):,}")
                    elif status in ("partial", "canceled", "cancelled", "refunded") and age < 24 * 3600:
                        self.alert_once(f"bad_{oid}", f"🚨 PANEL XATOSI: {name} #{oid} — {o['status']}\n• Qoldiq {int(o['remains'] or 0):,} / {int(o['qty']):,}")
            # katta qoplash: birinchi marta >= 5,000, keyin har +10,000 da
            queue = self.get_unified_comp_queue_pending()
            last = int(self._get_meta("crit_comp_level", "0") or 0)
            if queue < 5000:
                if last:
                    self._set_meta("crit_comp_level", "0")
            elif (not last or queue >= last + 10000) and self.tg is not None and hasattr(self.tg, "alert"):
                if self.tg.alert(f"♻️ KATTA QOPLASH KERAK: navbatda {queue:,} ta\nBalans yetishini tekshiring."):
                    self._set_meta("crit_comp_level", str(queue))
        except Exception as exc:
            print(f"[alert] tekshiruv xato: {exc!r}", flush=True)

    # ------------------------------------------------------------------
    # 1. BIR MARTALIK 31 TA DB vs API STATUS SINXRONLASH
    # ------------------------------------------------------------------
    def sync_legacy_db_api_mismatches_once(self) -> int:
        if self._get_meta("sync_31_done") == "1":
            return 0
        updated = 0
        creds: Dict[str, Dict[str, str]] = {}
        for f in load_configured_farms():
            key = str(f.get("key") or "")
            url = str(f.get("url") or "")
            if url and key and not key.startswith("API_KEY_"):
                creds[_norm_panel_key(f["name"], url)] = {"url": url, "key": key}

        with self._lock, self._connect() as conn:
            has_fo = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='failover_orders'"
            ).fetchone()
            if not has_fo:
                self._set_meta("sync_31_done", "1")
                return 0
            open_rows = [dict(r) for r in conn.execute(
                "SELECT id, farm_name, order_id, status FROM failover_orders WHERE LOWER(status) NOT IN ('completed', 'canceled', 'refunded')"
            ).fetchall()]

        by_panel: Dict[str, List[Dict[str, Any]]] = {}
        for r in open_rows:
            by_panel.setdefault(_norm_panel_key(str(r["farm_name"])), []).append(r)

        from reconciliation_audit import _fetch_statuses_batch
        for pkey, rows in by_panel.items():
            cred = creds.get(pkey)
            if not cred:
                continue
            st_map, _ = _fetch_statuses_batch(cred["url"], cred["key"], [str(x["order_id"]) for x in rows])
            with self._lock, self._connect() as conn:
                for r in rows:
                    sr = st_map.get(str(r["order_id"]))
                    if isinstance(sr, dict) and sr.get("status"):
                        api_st = str(sr["status"])
                        if api_st.lower() != str(r["status"]).lower():
                            conn.execute("UPDATE failover_orders SET status = ? WHERE id = ?", (api_st, int(r["id"])))
                            updated += 1
        self._set_meta("sync_31_done", "1")
        print(f"[big5_sync] DB vs API status sinxronlandi: {updated} ta qator yangilandi.", flush=True)
        return updated

    # ------------------------------------------------------------------
    # 2. BIG_5 JONLI BALANS + SERVICES + KONVERSIYA + BLENDED NARX
    # ------------------------------------------------------------------
    def sync_all_big5_live(self) -> Dict[str, Any]:
        """Barcha 5 ta BIG_5 panel (7 ta ID) da jonli action=balance va action=services sinxronlaydi."""
        by_panel_done: Dict[str, Tuple[Optional[float], List[Dict[str, Any]]]] = {}
        summary_rows: List[Dict[str, Any]] = []

        for sid, slot in self.slots.items():
            pkey = slot.panel_key
            if not slot.client.is_configured:
                summary_rows.append({"slot_id": sid, "panel": slot.display_name, "service_id": slot.service_id, "configured": False})
                continue

            if pkey not in by_panel_done:
                bal, b_err = slot.client.get_balance()
                if bal is not None:
                    self.panel_balances[pkey] = bal
                    if bal < 5.0 and (time.time() - self.last_balance_alert_ts.get(pkey, 0.0)) > 6 * 3600:
                        self.last_balance_alert_ts[pkey] = time.time()
                        self._notify(f"⚠️ Low Balance: {slot.display_name} balansi ${bal:.2f} (<$5.00)")
                svc_raw = slot.client._raw_post({"action": "services"})
                svc_list = svc_raw if isinstance(svc_raw, list) else []
                by_panel_done[pkey] = (bal, svc_list)
                # Arzon Telegram views / reactions konversiya servislarini topish
                self._discover_conversion_service(pkey, slot.display_name, svc_list)

            bal, svc_list = by_panel_done[pkey]
            slot.client.last_balance_usd = bal
            found = False
            for item in svc_list:
                try:
                    if int(item.get("service")) == slot.service_id:
                        slot.client.meta = {
                            "service_id": slot.service_id,
                            "name": str(item.get("name") or ""),
                            "rate": round(float(item.get("rate") or 0.0), 4),
                            "min": max(1, int(float(item.get("min") or 100))),
                            "max": max(1, int(float(item.get("max") or 100_000))),
                            "refill": bool(item.get("refill")) or str(item.get("refill", "")).lower() in ("true", "1", "yes"),
                            "cancel": bool(item.get("cancel")) or str(item.get("cancel", "")).lower() in ("true", "1", "yes"),
                            "synced_at": time.time(),
                            "synced_ok": True,
                        }
                        found = True
                        break
                except Exception:
                    continue

            ok_rate, err_rate = slot.client.check_rate_guard()
            if not ok_rate:
                self._set_slot_status(sid, "QUARANTINED", err_rate)
                self._notify(f"🚨 TARIF CHEGARASI BLOKI: {err_rate}")
            else:
                with self._lock, self._connect() as conn:
                    qr = conn.execute("SELECT status, quarantine_reason FROM big5_service_state WHERE slot_id = ?", (sid,)).fetchone()
                    if qr and str(qr["status"]) == "QUARANTINED" and str(qr["quarantine_reason"] or "").startswith("RATE_GUARD_BLOCKED"):
                        conn.execute("UPDATE big5_service_state SET status = 'ACTIVE', quarantine_reason = '', updated_at = ? WHERE slot_id = ?", (time.time(), sid))

            with self._lock, self._connect() as conn:
                st_r = conn.execute("SELECT status, current_chunk_qty FROM big5_service_state WHERE slot_id = ?", (sid,)).fetchone()
                db_st = str(st_r["status"]) if st_r else "ACTIVE"
                chunk_q = max(slot.min_qty, int(st_r["current_chunk_qty"])) if st_r else slot.min_qty
                conn.execute("UPDATE big5_service_state SET current_chunk_qty = ? WHERE slot_id = ?", (chunk_q, sid))

            can_afford = (bal is not None and bal >= slot.min_order_cost)
            eff_state = db_st if db_st != "ACTIVE" else ("ACTIVE_READY" if (found and can_afford) else ("WAITING_BALANCE" if found else "SERVICE_NOT_FOUND"))
            summary_rows.append({
                "slot_id": sid,
                "panel": slot.display_name,
                "service_id": slot.service_id,
                "balance_usd": bal,
                "found": found,
                "name": slot.client.meta.get("name", ""),
                "rate": slot.rate_per_1k,
                "min": slot.min_qty,
                "max": slot.max_qty,
                "refill": slot.supports_refill,
                "cancel": bool(slot.client.meta.get("cancel")),
                "min_order_cost": slot.min_order_cost,
                "rate_guard_ok": ok_rate,
                "status": eff_state,
            })

        return {
            "big5_table": summary_rows,
            "conversion_services": self.conversion_services,
            "initial_blended_1k": self.compute_blended_metrics(),
        }

    def _discover_conversion_service(self, panel_key: str, display_name: str, svc_list: List[Dict[str, Any]]) -> None:
        best_view = None
        best_react = None
        for item in svc_list:
            nm = str(item.get("name") or "").lower()
            cat = str(item.get("category") or "").lower()
            blob = f"{nm} {cat}"
            if "telegram" not in blob:
                continue
            try:
                rate = float(item.get("rate") or 999.0)
                sid = int(item.get("service"))
                mn = int(float(item.get("min") or 100))
            except Exception:
                continue
            if rate <= 0 or rate > 0.25 or mn > 500:
                continue
            if "view" in blob and "post" in blob and "story" not in blob:
                if best_view is None or rate < best_view["rate"]:
                    best_view = {"panel": display_name, "panel_key": panel_key, "service_id": sid, "rate": rate, "min": mn, "name": str(item.get("name") or "")[:60]}
            if "reaction" in blob and ("positive" in blob or "👍" in nm or "🔥" in nm or "mix" in blob):
                if best_react is None or rate < best_react["rate"]:
                    best_react = {"panel": display_name, "panel_key": panel_key, "service_id": sid, "rate": rate, "min": mn, "name": str(item.get("name") or "")[:60]}
        if best_view and ("views" not in self.conversion_services or best_view["rate"] < self.conversion_services["views"]["rate"]):
            self.conversion_services["views"] = best_view
        if best_react and ("reactions" not in self.conversion_services or best_react["rate"] < self.conversion_services["reactions"]["rate"]):
            self.conversion_services["reactions"] = best_react

    # ------------------------------------------------------------------
    # 3. ESKI PANELLARNI DRAIN_AND_RETIRE (365D -> VIEWS/CLICK) + REFUND_WATCH
    # ------------------------------------------------------------------
    @staticmethod
    def _find_legacy_365d_service(
        panel_key: str, svc_list: List[Dict[str, Any]], balance_usd: float
    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
        non_member_kw = (
            "view", "reaction", "story", "vote", "poll", "comment",
            "share", "boost", "star", "bot start", "click", "search",
        )
        member_kw = ("member", "subscriber", "channel", "group")
        re_365 = re.compile(r"(?:\b365\s*d(?:ay)?s?\b|\b365d\b|\b1\s*year\b|\b1year\b|non[\s\-]?drop\s*365)", re.I)

        cands: List[Dict[str, Any]] = []
        for item in svc_list:
            try:
                sid = int(item.get("service"))
                rate = round(float(item.get("rate") or 0.0), 4)
                mn = max(1, int(float(item.get("min") or 100)))
                mx = max(mn, int(float(item.get("max") or 0)))
            except Exception:
                continue
            if (panel_key, sid) in BLOCKED_LEGACY_SERVICES:
                continue
            if rate <= 0.0 or rate > 4.00:
                continue
            nm = str(item.get("name") or "")
            cat = str(item.get("category") or "")
            blob = f"{nm} {cat}".lower()
            if "telegram" not in blob:
                continue
            if any(k in blob for k in non_member_kw):
                continue
            if not any(k in blob for k in member_kw):
                continue
            if not re_365.search(blob):
                continue
            min_cost = round((mn / 1000.0) * rate, 4)
            is_nondrop = ("non drop" in blob or "non-drop" in blob or "no drop" in blob or "refill" in blob or bool(item.get("refill")))
            cands.append({
                "service_id": sid, "name": nm[:80], "rate": rate,
                "min": mn, "max": mx, "min_order_cost": min_cost, "is_nondrop": is_nondrop,
            })

        if not cands:
            return None, None
        cands.sort(key=lambda x: (0 if x["is_nondrop"] else 1, x["rate"], x["min_order_cost"]))
        cheapest_any = cands[0]
        affordable = [c for c in cands if balance_usd >= c["min_order_cost"]]
        return (affordable[0] if affordable else None), cheapest_any

    @staticmethod
    def _find_legacy_views_click_service(
        panel_key: str, svc_list: List[Dict[str, Any]], balance_usd: float
    ) -> Optional[Dict[str, Any]]:
        cands: List[Dict[str, Any]] = []
        for item in svc_list:
            try:
                sid = int(item.get("service"))
                rate = round(float(item.get("rate") or 0.0), 5)
                mn = max(1, int(float(item.get("min") or 10)))
                mx = max(mn, int(float(item.get("max") or 0)))
            except Exception:
                continue
            if (panel_key, sid) in BLOCKED_LEGACY_SERVICES:
                continue
            if rate <= 0.0 or rate > 1.00:
                continue
            nm = str(item.get("name") or "")
            cat = str(item.get("category") or "")
            blob = f"{nm} {cat}".lower()
            if "telegram" not in blob:
                continue
            if any(bad in blob for bad in ("story", "live", "auto view", "auto-view", "subscription", "member", "subscriber")):
                continue
            kind = None
            prio = 9
            if "view" in blob and "reaction" not in blob:
                kind = "views"
                prio = 0 if "post" in blob else 1
            elif "search" in blob or "click" in blob:
                kind = "search_click"
                prio = 2
            elif "reaction" in blob and ("positive" in blob or "mix" in blob or "👍" in nm or "🔥" in nm or "❤️" in nm):
                kind = "reactions"
                prio = 3
            if not kind:
                continue
            min_cost = round((mn / 1000.0) * rate, 5)
            if balance_usd < min_cost:
                continue
            cands.append({
                "service_id": sid, "kind": kind, "prio": prio, "name": nm[:80],
                "rate": rate, "min": mn, "max": mx, "min_order_cost": min_cost,
            })

        if not cands:
            return None
        cands.sort(key=lambda x: (x["prio"], x["rate"], x["min_order_cost"]))
        return cands[0]

    def scan_and_drain_legacy_panels(self, execute_orders: bool = True) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        if os.environ.get("ORDER_ALLOW", "").strip():
            return results  # ro'yxatdan tashqari saytlardagi qoldiqqa tegilmaydi
        farms = load_configured_farms()
        seen_panels = set()

        active_big5_keys = set(self._active_panel_keys())
        for f in farms:
            key = str(f.get("key") or "")
            url = str(f.get("url") or "")
            if not url or not key or key.startswith("API_KEY_"):
                continue
            pkey = _norm_panel_key(f["name"], url)
            if pkey in active_big5_keys or pkey in seen_panels:
                continue
            seen_panels.add(pkey)

            tmp_client = ManagedSmmPanelClient(
                panel_key=pkey, display_name=f["name"], short_code=panel_short_code(f["name"], url),
                api_url=url, api_key=key, service_id=0, enabled=True, post_fn=self._post_fn,
            )
            bal, b_err = tmp_client.get_balance()
            if bal is None:
                results.append({"panel": f["name"], "panel_key": pkey, "status": "API_ERR", "balance_usd": None, "note": b_err})
                continue

            chosen_sid = 0
            chosen_rate = 0.0
            chosen_min = 100
            chosen_name = ""
            drain_mode = "none"
            min_cost = 999.0
            status = "RETIRED_DRAINED"
            note = "balans < $0.01"
            order_placed = None

            if bal >= 0.01:
                svc_raw = tmp_client._raw_post({"action": "services"})
                svc_list = svc_raw if isinstance(svc_raw, list) else []

                # ESKI PANEL 365D (oddiy/non-premium) DRAIN O'CHIRILGAN — faqat views/click drain qilinadi!
                allow_legacy_365d = _env_bool("ALLOW_LEGACY_365D_DRAIN", False)
                best_365, any_365 = self._find_legacy_365d_service(pkey, svc_list, bal) if allow_legacy_365d else (None, None)
                if best_365 is not None:
                    chosen_sid = int(best_365["service_id"])
                    chosen_rate = float(best_365["rate"])
                    chosen_min = int(best_365["min"])
                    chosen_name = str(best_365["name"])
                    min_cost = float(best_365["min_order_cost"])
                    drain_mode = "365d"
                    status = "DRAINING_365D"
                    note = f"365D #{chosen_sid} (${chosen_rate:.3f}/1K, min {chosen_min}, min_cost ${min_cost:.2f})"

                    if execute_orders and self.autopilot_enabled and not self.dry_run:
                        if not self._has_active_order(pkey, chosen_sid):
                            max_affordable = int((bal / max(0.01, chosen_rate)) * 1000 * 0.98)
                            qty = min(max_affordable, 1000, int(best_365["max"]))
                            if qty >= chosen_min:
                                order_placed = self._place_legacy_365d_order(
                                    pkey, f["name"], url, key, chosen_sid, chosen_rate, qty, chosen_name
                                )
                                if order_placed and order_placed.get("ok"):
                                    self._notify(
                                        f"♻️ ESKI PANEL 365D DRAIN ({f['name']} ${bal:.2f}): "
                                        f"#{chosen_sid} ({chosen_name[:45]}) -> Order #{order_placed['order_id']} ({qty:,} ta, 1:1 private link)"
                                    )
                else:
                    best_vc = self._find_legacy_views_click_service(pkey, svc_list, bal)
                    if best_vc is not None:
                        chosen_sid = int(best_vc["service_id"])
                        chosen_rate = float(best_vc["rate"])
                        chosen_min = int(best_vc["min"])
                        chosen_name = str(best_vc["name"])
                        min_cost = float(best_vc["min_order_cost"])
                        drain_mode = str(best_vc["kind"])
                        status = "DRAINING_VIEWS"
                        note = f"{drain_mode.upper()} #{chosen_sid} (${chosen_rate:.4f}/1K, min {chosen_min}, min_cost ${min_cost:.4f})"

                        if execute_orders and self.autopilot_enabled and not self.dry_run and self.target_post_link:
                            max_affordable = int((bal / max(0.0001, chosen_rate)) * 1000 * 0.96)
                            qty = min(max_affordable, int(best_vc["max"]), 50_000)
                            if qty >= chosen_min:
                                order_placed = self._place_legacy_views_drain_order(
                                    pkey, f["name"], url, key, chosen_sid, drain_mode, chosen_rate, qty, chosen_name
                                )
                    else:
                        if any_365 is not None:
                            note = f"365D #{any_365['service_id']} min_cost ${any_365['min_order_cost']:.2f} > balans ${bal:.2f}, mos views/click topilmadi"
                        else:
                            note = f"balans ${bal:.2f}: mos 365D yoki views/click servis topilmadi"

            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO legacy_panel_state (
                        panel_key, display_name, api_url, service_id, rate_per_1k, min_qty,
                        status, last_balance_usd, last_checked_ts, note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (pkey, f["name"], url, chosen_sid, chosen_rate, chosen_min, status, bal, time.time(), note),
                )
            results.append({
                "panel": f["name"], "panel_key": pkey, "balance_usd": bal,
                "drain_mode": drain_mode, "service_id": chosen_sid, "service_name": chosen_name,
                "rate": chosen_rate, "min_qty": chosen_min,
                "min_order_cost": min_cost if chosen_sid else None, "status": status,
                "order_placed": order_placed, "note": note,
            })
        self.last_refund_watch_ts = time.time()
        return results

    def _place_legacy_365d_order(
        self, panel_key: str, display_name: str, api_url: str, api_key: str,
        service_id: int, rate: float, qty: int, service_name: str = ""
    ) -> Dict[str, Any]:
        p_code = panel_short_code(display_name, api_url)
        link_info = self.panel_tracker.link_manager.create_order_link(p_code, service_id, qty)
        if not link_info:
            return {"ok": False, "error": "private link yaratilmadi"}
        inv_url = link_info["invite_link"]
        ok_l, err_l = assert_private_invite_link(inv_url, f"DRAIN-365D {display_name} #{service_id}")
        if not ok_l:
            self._notify(f"🚨 {err_l}")
            return {"ok": False, "error": err_l}
        c = ManagedSmmPanelClient(
            panel_key, display_name, p_code, api_url, api_key, service_id,
            enabled=True, fallback_rate=rate, fallback_min=10, max_rate_per_1k=4.00, post_fn=self._post_fn
        )
        res = c.add_order(inv_url, qty, dry_run=self.dry_run)
        if "order" not in res:
            return {"ok": False, "error": str(res.get("error", "API xato"))}
        oid = str(res["order"])
        lname = self.panel_tracker.link_manager.rename_order_link(inv_url, p_code, service_id, oid, qty)
        est_chg = round((qty / 1000.0) * rate, 4)
        self.panel_tracker.record_external_panel_order(panel_key, service_id, oid, inv_url, lname, qty, rate, est_chg)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO legacy_365d_orders (
                    order_id, panel_key, display_name, service_id, service_name,
                    qty, rate_per_1k, charge_usd, invite_link, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (oid, panel_key, display_name, int(service_id), service_name[:120], int(qty), float(rate), est_chg, inv_url, time.time()),
            )
        return {"ok": True, "mode": "365d", "order_id": oid, "invite_link": inv_url, "link_name": lname, "qty": qty, "charge": est_chg}

    def _place_legacy_views_drain_order(
        self, panel_key: str, display_name: str, api_url: str, api_key: str,
        service_id: int, kind: str, rate: float, qty: int, service_name: str = ""
    ) -> Dict[str, Any]:
        target_url = self.target_post_link
        if not target_url:
            return {"ok": False, "error": "TARGET_POST_LINK / TARGET_LINK sozlanmagan"}
        p_code = panel_short_code(display_name, api_url)
        c = ManagedSmmPanelClient(
            panel_key, display_name, p_code, api_url, api_key, service_id,
            enabled=True, fallback_rate=rate, fallback_min=1, max_rate_per_1k=4.00, post_fn=self._post_fn
        )
        if self.dry_run:
            res = {"order": f"DRY_V_{p_code}_{int(time.time())}", "dry_run": True}
        else:
            res = c._raw_post({"action": "add", "service": int(service_id), "link": target_url, "quantity": int(qty)})
        if not isinstance(res, dict) or "order" not in res:
            return {"ok": False, "error": str(res.get("error", "API xato") if isinstance(res, dict) else res)}
        oid = str(res["order"])
        est_chg = round((qty / 1000.0) * rate, 5)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO legacy_views_drain_orders (
                    order_id, panel_key, display_name, service_id, kind, service_name,
                    qty, rate_per_1k, charge_usd, target_link, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (oid, panel_key, display_name, int(service_id), kind, service_name[:120], int(qty), float(rate), est_chg, target_url, time.time()),
            )
        return {"ok": True, "mode": kind, "order_id": oid, "target_link": target_url, "qty": qty, "charge": est_chg}

    def compute_365d_tracker(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            r = conn.execute(
                """
                SELECT COALESCE(SUM(o.qty), 0) AS ord_qty,
                       COALESCE(SUM(o.charge_usd), 0.0) AS spent,
                       COALESCE(SUM(COALESCE(p.joins_total, 0)), 0) AS joined
                FROM legacy_365d_orders o
                LEFT JOIN panel_orders p ON p.order_id = o.order_id AND p.panel = o.panel_key
                WHERE o.order_id NOT LIKE 'DRY_%'
                  AND COALESCE(LOWER(p.status), '') NOT IN ('canceled', 'refunded')
                """
            ).fetchone()
            ord_qty = int(r["ord_qty"] or 0)
            spent = round(float(r["spent"] or 0.0), 4)
            joined = int(r["joined"] or 0)

            leg_rows = conn.execute(
                "SELECT last_balance_usd, rate_per_1k FROM legacy_panel_state WHERE status = 'DRAINING_365D'"
            ).fetchall()
            leg_bal = round(sum(float(x["last_balance_usd"] or 0.0) for x in leg_rows), 4)
            est_cap = sum(
                int((float(x["last_balance_usd"] or 0.0) / max(0.01, float(x["rate_per_1k"] or 1.0))) * 1000)
                for x in leg_rows
                if float(x["rate_per_1k"] or 0.0) > 0
            )
        rem = max(0, self.target_365d - joined)
        shortfall = max(0, rem - est_cap)
        return {
            "target_365d": self.target_365d,
            "ordered_365d": ord_qty,
            "joined_365d": joined,
            "remaining_365d": rem,
            "spent_usd_365d": spent,
            "legacy_365d_balance_usd": leg_bal,
            "est_legacy_365d_capacity": est_cap,
            "shortfall_after_legacy": shortfall,
        }

    def has_active_legacy_views_drain(self) -> bool:
        cutoff = time.time() - 1800.0
        with self._lock, self._connect() as conn:
            r1 = conn.execute(
                "SELECT 1 FROM legacy_panel_state WHERE status = 'DRAINING_VIEWS' AND last_balance_usd >= 0.01 LIMIT 1"
            ).fetchone()
            if r1 is not None:
                return True
            r2 = conn.execute(
                "SELECT 1 FROM legacy_views_drain_orders WHERE created_at >= ? LIMIT 1",
                (cutoff,),
            ).fetchone()
            return r2 is not None

    def should_use_big5_conversion_views(self) -> bool:
        return not self.has_active_legacy_views_drain()

    def dispatch_conversion_views_if_allowed(self, post_link: str, qty: int = 200) -> Optional[Dict[str, Any]]:
        if not self.should_use_big5_conversion_views():
            return {"ok": False, "skipped": True, "reason": "legacy_views_drain_active"}
        svc = self.conversion_services.get("views")
        if not svc or not post_link:
            return None
        pkey = str(svc["panel_key"])
        sid = int(svc["service_id"])
        slot = next((s for s in self.slots.values() if s.panel_key == pkey), None)
        if not slot:
            return None
        q = max(int(svc.get("min", 10)), int(qty))
        c = ManagedSmmPanelClient(
            pkey, slot.display_name, slot.short_code, slot.client.api_url, slot.client.api_key, sid,
            enabled=True, fallback_rate=float(svc["rate"]), fallback_min=int(svc.get("min", 10)),
            max_rate_per_1k=1.00, post_fn=self._post_fn
        )
        if self.dry_run:
            res = {"order": f"DRY_CV_{slot.short_code}_{int(time.time())}", "dry_run": True}
        else:
            res = c._raw_post({"action": "add", "service": int(sid), "link": post_link, "quantity": int(q)})
        if not isinstance(res, dict) or "order" not in res:
            return {"ok": False, "error": str(res.get("error", "API xato") if isinstance(res, dict) else res)}
        return {"ok": True, "panel": slot.display_name, "service_id": sid, "order_id": str(res["order"]), "qty": q}

    def run_refund_watch_if_due(self) -> List[Dict[str, Any]]:
        if (time.time() - self.last_refund_watch_ts) < 1800:
            return []
        return self.scan_and_drain_legacy_panels(execute_orders=True)

    # ------------------------------------------------------------------
    # 4. BLENDED PRICE + 2x FAILOVER + DRIP PACING + DISPATCH
    # ------------------------------------------------------------------
    def compute_blended_metrics(self) -> Dict[str, Any]:
        pkeys = self._active_panel_keys()
        ph = ",".join("?" for _ in pkeys)
        with self._lock, self._connect() as conn:
            r = conn.execute(
                f"""
                SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(joins_total), 0) AS j,
                       COALESCE(SUM(charge), 0.0) AS ch
                FROM panel_orders
                WHERE panel IN ({ph})
                  AND order_id NOT LIKE 'DRY_%'
                  AND LOWER(status) NOT IN ('canceled', 'refunded')
                """,
                tuple(pkeys),
            ).fetchone()
            q = int(r["q"] or 0)
            j = int(r["j"] or 0)
            ch = float(r["ch"] or 0.0)
        nom_1k = round(ch / (q / 1000.0), 4) if q > 0 else 0.0
        real_1k = round(ch / (j / 1000.0), 4) if j > 0 else 0.0

        # Aktiv BIG_5 servislar bo'yicha boshlang'ich nazariy blended $/1K (arzonlarga 2x vazn, 7Panel ga balanslangan ulush)
        w_sum = 0.0
        cost_sum = 0.0
        for s in self.slots.values():
            if s.rate_per_1k > 0:
                w = 1.0 if s.is_high_base else (2.5 if s.rate_per_1k <= 3.00 else 1.5)
                w_sum += w
                cost_sum += w * s.rate_per_1k
        est_blended = round(cost_sum / w_sum, 4) if w_sum > 0 else 0.0
        return {
            "nominal_paid_1k": nom_1k,
            "real_joined_1k": real_1k,
            "est_weighted_blended_1k": est_blended,
            "target_blended_1k": self.target_blended_1k,
            "total_ordered": q,
            "total_joined": j,
            "total_charge_usd": round(ch, 4),
        }

    SHARED_WALLET_MIN_USD = 5.00

    def _is_shared_wallet_panel(self, panel_key: str) -> bool:
        return sum(1 for s in self.slots.values() if s.panel_key == panel_key) > 1

    def _wallet_allows_order(self, slot: Big5ServiceSlot, est_cost: float = 0.0) -> Tuple[bool, str]:
        """Balans tekshiruvi: pul saytda muzlab qolmasligi uchun min_order_cost gacha oxirgi tomchigacha zakazga ruxsat beradi."""
        bal = self.panel_balances.get(slot.panel_key)
        if bal is None:
            return False, "BALANS_NOMA'LUM"
        need = max(slot.min_order_cost, float(est_cost or 0.0))
        if bal < need:
            return False, f"LOW_BAL (${bal:.2f} < ${need:.2f})"
        return True, ""

    def _recent_slot_ordered_qty(self, panel_key: str, service_id: int, hours: float) -> Tuple[int, float]:
        cutoff = time.time() - hours * 3600
        with self._lock, self._connect() as conn:
            r = conn.execute(
                """
                SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(charge), 0.0) AS ch
                FROM panel_orders
                WHERE panel = ? AND service_id = ?
                  AND created_at >= ? AND order_id NOT LIKE 'DRY_%'
                  AND LOWER(status) NOT IN ('canceled', 'refunded')
                """,
                (panel_key, int(service_id), cutoff),
            ).fetchone()
            return int(r["q"] or 0), float(r["ch"] or 0.0)

    def get_failover_status(self) -> Dict[str, Any]:
        """Qaysi BIG_5 servislari faol, qaysilari to'xtagan va 2x Failover yoqilganmi."""
        healthy: List[str] = []
        stopped: List[Dict[str, str]] = []
        primary_stopped: List[Dict[str, str]] = []
        primary_total = 0
        with self._lock, self._connect() as conn:
            st_map = {r["slot_id"]: dict(r) for r in conn.execute("SELECT * FROM big5_service_state").fetchall()}
        for sid, slot in self.slots.items():
            if self.active_slots and sid not in self.active_slots:
                continue
            if not slot.is_elastic_booster:
                primary_total += 1
            db_st = st_map.get(sid, {})
            st = str(db_st.get("status") or "ACTIVE")
            bal = self.panel_balances.get(slot.panel_key)
            ok_w, w_reason = self._wallet_allows_order(slot)
            if not slot.client.is_configured:
                rec = {"slot_id": sid, "reason": "NO_KEY"}
                stopped.append(rec)
                if not slot.is_elastic_booster:
                    primary_stopped.append(rec)
            elif st != "ACTIVE":
                rec = {"slot_id": sid, "reason": f"{st}: {db_st.get('quarantine_reason', '')[:40]}"}
                stopped.append(rec)
                if not slot.is_elastic_booster:
                    primary_stopped.append(rec)
            elif not ok_w:
                rec = {"slot_id": sid, "reason": w_reason}
                stopped.append(rec)
                if not slot.is_elastic_booster:
                    primary_stopped.append(rec)
            else:
                if not slot.is_elastic_booster and bal is not None and bal < self.SHARED_WALLET_MIN_USD:
                    primary_stopped.append({"slot_id": sid, "reason": f"BAL_UNDER_5 (${bal:.2f})"})
                healthy.append(sid)
        primary_healthy = [sid for sid in healthy if not self.slots[sid].is_elastic_booster]
        failover_active = (len(primary_stopped) > 0 and len(healthy) > 0)
        denom = max(1, len(primary_healthy) if primary_healthy else len(healthy))
        mult = min(self.failover_mult, max(1.0, max(1, primary_total) / float(denom))) if failover_active else 1.0
        return {
            "healthy_slots": healthy,
            "stopped_slots": stopped,
            "primary_stopped_slots": primary_stopped,
            "failover_active": failover_active,
            "effective_multiplier": round(mult, 2),
        }

    def get_elastic_booster_mode(self, slot_id: str = "whalesmm:2399") -> Dict[str, Any]:
        """
        WhaleSmm #2399 WARM_ELASTIC_BOOSTER holat mashinasi:
        - CANARY_TEST: dastlabki sinov zakazi zakazi yakunlanmaguncha
        - PAUSED_STUCK / QUARANTINED: Circuit Breaker to'xtatganda
        - LOW_BAL: WhaleSmm umumiy balansi <$5.00 bo'lganda
        - ELASTIC_BOOST: (a) biron BIG_5 asosiy panel pauza/sekin/<$5, (b) soatlik tezlik rejadan orqada,
          yoki (c) #1 Ustuvor Auto-Qoplash navbati >= 200 bo'lganda -> 500-1,000 porsiya (kunlik 20K/Day ichida)
        - WARM_LOW: hamma asosiy panellar sog'lom va reja joyida bo'lganda -> 50-150 porsiya (~5-10% ulush)
        """
        slot = self.slots.get(slot_id)
        if not slot:
            return {"mode": "DISABLED", "reasons": ["slot topilmadi"], "daily_ordered": 0, "daily_cap": 20_000}

        with self._lock, self._connect() as conn:
            st_r = conn.execute("SELECT status, quarantine_reason FROM big5_service_state WHERE slot_id = ?", (slot_id,)).fetchone()
        db_st = str(st_r["status"]) if st_r else "ACTIVE"
        q_reason = str(st_r["quarantine_reason"]) if st_r else ""

        canary_st = self._get_meta(f"booster_canary_state_{slot_id}", "PENDING")
        canary_oid = self._get_meta(f"booster_canary_order_{slot_id}", "")
        day_ord, _ = self._recent_slot_ordered_qty(slot.panel_key, slot.service_id, 24.0)
        day_cap = slot.daily_qty_cap or 20_000
        bal = self.panel_balances.get(slot.panel_key)
        self.whalesmm_orch.sync_slot_state(slot.service_id, day_ord, paused_stuck=(db_st == "PAUSED_STUCK"))

        if db_st in ("PAUSED_STUCK", "QUARANTINED", "DISABLED") or self.whalesmm_orch.is_in_cooldown(slot.service_id):
            mode_out = "COOLDOWN" if self.whalesmm_orch.is_in_cooldown(slot.service_id) else db_st
            return {
                "mode": mode_out,
                "reasons": [q_reason or mode_out],
                "target_qty_range": (0, 0),
                "share_pct": "0%",
                "daily_ordered": day_ord,
                "daily_cap": day_cap,
                "canary_state": canary_st,
                "canary_order_id": canary_oid,
            }

        if bal is not None and bal < slot.min_order_cost:
            return {
                "mode": "LOW_BAL",
                "reasons": [f"WhaleSmm balansi ${bal:.2f} min zakazga (${slot.min_order_cost:.2f}) yetmaydi"],
                "target_qty_range": (0, 0),
                "share_pct": "0%",
                "daily_ordered": day_ord,
                "daily_cap": day_cap,
                "canary_state": canary_st,
                "canary_order_id": canary_oid,
            }

        if canary_st != "PASSED":
            return {
                "mode": "CANARY_TEST",
                "reasons": [f"sinov zakazi ({canary_st}" + (f", Order #{canary_oid}" if canary_oid else "") + ")"],
                "target_qty_range": (5000, 10000),
                "share_pct": "CANARY",
                "daily_ordered": day_ord,
                "daily_cap": day_cap,
                "canary_state": canary_st,
                "canary_order_id": canary_oid,
            }

        reasons: List[str] = []
        fo = self.get_failover_status()
        if fo["primary_stopped_slots"]:
            stopped_names = ", ".join(x["slot_id"] for x in fo["primary_stopped_slots"])
            reasons.append(f"BIG_5 panel pauza/<$5 ({stopped_names})")

        hr_qty, _ = self._recent_ordered_qty(1.0)
        if hr_qty < 3000:
            reasons.append(f"soatlik tezlik rejadan past ({hr_qty:,} < 3,000/soat)")

        comp_q = self.get_unified_comp_queue_pending()
        if comp_q >= 200:
            reasons.append(f"Auto-Qoplash navbati {comp_q:,} ta")

        # Real 1K narx himoyasi (faqat yakunlangan 24h zakazlar bo'yicha, <= $4.00/1K)
        real_1k_2399 = self._completed_slot_real_1k(slot.panel_key, slot.service_id, hours=24.0)
        max_p = self.whalesmm_orch.slots[2399].max_price_1k if slot.service_id == 2399 else slot.max_rate_per_1k
        if real_1k_2399 > 0.0 and real_1k_2399 > max_p:
            return {
                "mode": "PRICE_GUARD",
                "reasons": [f"real $/1K ${real_1k_2399:.3f} > ${max_p:.2f}"],
                "target_qty_range": (0, 0),
                "share_pct": "0%",
                "daily_ordered": day_ord,
                "daily_cap": day_cap,
                "canary_state": canary_st,
                "canary_order_id": canary_oid,
            }

        if reasons:
            return {
                "mode": "ELASTIC_BOOST",
                "reasons": reasons,
                "target_qty_range": (5000, 10000),
                "share_pct": "20–25%",
                "daily_ordered": day_ord,
                "daily_cap": day_cap,
                "canary_state": canary_st,
                "canary_order_id": canary_oid,
            }

        return {
            "mode": "WARM_LOW",
            "reasons": ["Barcha BIG_5 asosiy panellar sog'lom"],
            "target_qty_range": (5000, 10000),
            "share_pct": "5–10%",
            "daily_ordered": day_ord,
            "daily_cap": day_cap,
            "canary_state": canary_st,
            "canary_order_id": canary_oid,
        }

    def dispatch_elastic_booster_canary_if_needed(
        self, slot_id: str = "whalesmm:2399"
    ) -> Optional[Dict[str, Any]]:
        """WhaleSmm #2399 uchun birinchi 500 talik CANARY sinov zakazini 1:1 private linkda yuboradi."""
        if not self.autopilot_enabled:
            return None
        slot = self.slots.get(slot_id)
        if not slot or not slot.is_elastic_booster or not slot.client.is_configured:
            return None
        canary_st = self._get_meta(f"booster_canary_state_{slot_id}", "PENDING")
        if canary_st != "PENDING":
            return None
        if self._has_active_order(slot.panel_key, slot.service_id):
            return None
        with self._lock, self._connect() as conn:
            st_r = conn.execute("SELECT status FROM big5_service_state WHERE slot_id = ?", (slot_id,)).fetchone()
            if st_r and str(st_r["status"]) != "ACTIVE":
                return None

        bal, _ = slot.client.get_balance()
        if bal is not None:
            self.panel_balances[slot.panel_key] = bal
            slot.client.last_balance_usd = bal
        test_qty = self._pick_random_big5_qty(slot, self.panel_balances.get(slot.panel_key, 0.0))
        est_cost = round((test_qty / 1000.0) * slot.rate_per_1k, 4)
        ok_w, w_err = self._wallet_allows_order(slot, est_cost=est_cost)
        if not ok_w:
            return {"ok": False, "slot_id": slot_id, "skipped": True, "error": w_err}

        res = self._execute_slot_order(slot, test_qty, mult=1.0, is_compensation=False)
        if res and res.get("ok"):
            oid = str(res["order_id"])
            self._set_meta(f"booster_canary_state_{slot_id}", "RUNNING")
            self._set_meta(f"booster_canary_order_{slot_id}", oid)
            res["canary"] = True
            self._notify(
                f"🧪 WhaleSmm #{slot.service_id} CANARY SINOV BOSHLANDI:\n"
                f"• Order #{oid} | {test_qty} ta (~${est_cost:.2f}) | 1:1 link: {res.get('link_name', '')}\n"
                f"• Sifat va Remains tasdiqlangach WARM_ELASTIC_BOOSTER avtomatik ochiladi."
            )
        return res

    def _completed_slot_real_1k(self, panel_key: str, service_id: int, hours: float = 24.0) -> float:
        cutoff = time.time() - hours * 3600
        with self._lock, self._connect() as conn:
            r = conn.execute(
                """
                SELECT COALESCE(SUM(joins_total), 0) AS j, COALESCE(SUM(charge), 0.0) AS ch
                FROM panel_orders
                WHERE panel = ? AND service_id = ?
                  AND created_at >= ? AND order_id NOT LIKE 'DRY_%'
                  AND LOWER(status) IN ('completed', 'partial')
                """,
                (panel_key, int(service_id), cutoff),
            ).fetchone()
            j = int(r["j"] or 0)
            ch = float(r["ch"] or 0.0)
            return round(ch / (j / 1000.0), 4) if j >= 100 else 0.0

    SEVENPANEL_FIXED_BATCH_QTY = 20_000
    SEVENPANEL_COOLDOWN_SEC = 14_400.0  # Har 4 soatda (240 daqiqa) 1 ta 20,000 lik zakaz (kuniga 6 ta = 120K)
    BALANCE_DRAIN_FACTOR = 0.998        # yaxlitlash uchun 0.2% zaxira
    BIG5_RANDOM_MIN_QTY = 5000
    BIG5_RANDOM_MAX_QTY = 10_000
    BIG5_RANDOM_STEP = 500
    STUCK_REORDER_HOURS = 4.0           # 4 soat (240 daq): qotgan zakazda slotni muzlatmasdan yangi random zakazga ruxsat + support xabari

    # Auto-Qoplash (drop / 72h pre-renewal) FAQAT tez va 100% Premium ID larga, qat'iy shu tartibda
    COMP_SLOT_PRIORITY = ("smmpanelone:1642", "smmmain:1091", "smmttop:4443")

    def _pick_compensation_slot(self) -> Optional[Tuple[Big5ServiceSlot, int]]:
        healthy = set(self.get_failover_status()["healthy_slots"])
        # qat'iy rejimda qoplash faqat yoqilgan slotlardan
        for sid in (sorted(self.active_slots) if self.active_slots else self.COMP_SLOT_PRIORITY):
            slot = self.slots.get(sid)
            if not slot or sid not in healthy or self._has_active_order(slot.panel_key, slot.service_id):
                continue
            qty = self._pick_random_big5_qty(slot, self.panel_balances.get(slot.panel_key, 0.0))
            if qty >= slot.min_qty:
                return slot, qty
        return None

    def _pick_random_big5_qty(
        self,
        slot: Big5ServiceSlot,
        bal: float,
        daily_cap_remaining: Optional[int] = None,
    ) -> int:
        """
        BIG_5+ slotlar uchun random 1,500–3,000 (50 qadam bilan) zakaz hajmi tanlaydi.
        Agar qolgan balans 1,500 ga yetmasa, pul saytda muzlab qolmasligi uchun
        qolgan balansga sig'adigan maksimal miqdorni (min_qty dan kam bo'lmagan holda) qaytaradi.
        """
        target = random.randrange(self.BIG5_RANDOM_MIN_QTY, self.BIG5_RANDOM_MAX_QTY + self.BIG5_RANDOM_STEP, self.BIG5_RANDOM_STEP)
        max_by_bal = int((max(0.0, float(bal)) / max(0.01, slot.rate_per_1k)) * 1000 * self.BALANCE_DRAIN_FACTOR)
        if slot.slot_id == "smmrz:6674":  # har zakaz 5,000 dan; oxirgi qoldiq to'liq ketadi
            qty = min(5000, max_by_bal, slot.max_qty)
            if daily_cap_remaining is not None:
                qty = min(qty, int(daily_cap_remaining))
            return qty if qty >= slot.min_qty else 0
        if self.active_slots:
            # Qat'iy rejim: 5,000–10,000; qoldiq 5,000 dan kam bo'lib qolmasligi uchun ikkiga mos bo'linadi
            hi, lo = self.BIG5_RANDOM_MAX_QTY, self.BIG5_RANDOM_MIN_QTY
            target = max_by_bal if max_by_bal <= hi else (max_by_bal - lo if max_by_bal - hi < lo else hi)
        # Zakazdan keyin min_qty ga ham yetmaydigan qoldiq muzlab qolmasin
        if not self.active_slots and 0 < max_by_bal - target < self.BIG5_RANDOM_MIN_QTY:
            target = max_by_bal  # keyingi 5,000 ga yetmaydigan qoldiqni alohida zakaz qilmaymiz
        qty = min(target, max_by_bal, slot.max_qty)
        if daily_cap_remaining is not None:
            # Kunlik slot limiti qoldig'i 1,500 dan kam bo'lsa mayda zakaz yubormaymiz (istisno faqat balans qoldig'i)
            if int(daily_cap_remaining) < min(self.BIG5_RANDOM_MIN_QTY, qty):
                return 0
            qty = min(qty, int(daily_cap_remaining))
        if qty < slot.min_qty:
            return 0
        return int(qty)

    def _escalate_stuck_order_to_support(
        self,
        slot: Big5ServiceSlot,
        order_id: str,
        qty: int,
        remains: int,
        joins: int,
        age_h: float,
    ) -> str:
        """
        4 soatdan oshgan qotgan zakaz uchun supportga avto-xabar (deduplikatsiya bilan):
        1) Avval panel ticket API (action=ticket / add_ticket) orqali yuborishga urinadi.
        2) Panel ticket API ni qo'llab-quvvatlamasa, Telegram'ga tayyor 'one-click' support xabarini yuboradi.
        """
        meta_key = f"stuck_support_sent_{order_id}"
        if self._get_meta(meta_key, ""):
            return ""

        site = urllib.parse.urlparse(slot.client.api_url or "").netloc or slot.display_name
        subject = f"Order #{order_id} Stuck ({age_h:.1f}h) - Service #{slot.service_id}"
        en_text = (
            f"Hello Support, Order #{order_id} (Service #{slot.service_id}, qty={qty}, remains={remains}, "
            f"delivered={joins}) has been stuck for {age_h:.1f} hours. Please speed up or cancel & refund remains."
        )

        api_sent = False
        ticket_id = ""
        if not self.dry_run and slot.client.is_configured:
            for act in ("ticket", "add_ticket"):
                try:
                    resp = slot.client._raw_post({
                        "action": act,
                        "subject": subject,
                        "message": en_text,
                        "order": str(order_id),
                    })
                    if isinstance(resp, dict) and not resp.get("error") and any(
                        k in resp for k in ("ticket", "ticket_id", "id", "status", "success")
                    ):
                        st_val = str(resp.get("status", "")).lower()
                        if st_val in ("", "ok", "success", "created", "open") or resp.get("ticket") or resp.get("ticket_id") or resp.get("id"):
                            ticket_id = str(resp.get("ticket") or resp.get("ticket_id") or resp.get("id") or "OK")
                            api_sent = True
                            break
                except Exception:
                    continue

        self._set_meta(meta_key, f"api:{ticket_id}" if api_sent else "telegram_one_click")

        parsed = urllib.parse.urlparse(slot.client.api_url or "")
        support_url = f"{parsed.scheme}://{parsed.netloc}/tickets" if parsed.scheme and parsed.netloc else ""
        requeue_note = "Slot PAUSED_STUCK qilinmadi — yangi zakazga ruxsat berildi."

        if api_sent:
            msg = (
                f"🎫 SUPPORTGA AVTO-TICKET YUBORILDI (API #{ticket_id})\n"
                f"Sayt: {site} | Panel: {slot.display_name} #{slot.service_id} | Order #{order_id}\n"
                f"Miqdor: {qty:,} | Remains: {remains:,} | Kirgan: {joins:,} | Qotgan: {age_h:.1f} soat\n"
                f"Sabab: speed up or cancel & refund remains\n"
                f"Holat: {requeue_note}"
            )
        else:
            url_line = f"\nSupport sahifa: {support_url}" if support_url else ""
            msg = (
                f"🆘 SUPPORTGA TAYYOR ONE-CLICK XABAR (4h+ qotgan zakaz)\n"
                f"Sayt: {site} | Panel: {slot.display_name} #{slot.service_id} | Order #{order_id}\n"
                f"Miqdor: {qty:,} | Remains: {remains:,} | Kirgan: {joins:,} | Qotgan: {age_h:.1f} soat"
                f"{url_line}\n"
                f"Holat: {requeue_note}\n\n"
                f"Nusxa olib yuborish uchun:\n{en_text}"
            )
        print(f"[stuck_support] {slot.display_name} #{slot.service_id} Order #{order_id} | api_sent={api_sent}", flush=True)
        self._notify(msg)
        return msg

    def _last_slot_order_created_at(self, panel_key: str, service_id: int) -> float:
        with self._lock, self._connect() as conn:
            r = conn.execute(
                """
                SELECT COALESCE(MAX(created_at), 0.0) AS ts
                FROM panel_orders
                WHERE panel = ? AND service_id = ?
                  AND order_id NOT LIKE 'DRY_%'
                  AND LOWER(status) NOT IN ('canceled', 'refunded')
                """,
                (panel_key, int(service_id)),
            ).fetchone()
            return float(r["ts"] or 0.0) if r else 0.0

    PANEL_DONE_RATIO = 0.90

    def _has_active_order(self, panel_key: str, service_id: int) -> bool:
        """
        Panel bo'yicha concurrency=1. Zakaz tugagan hisoblanadi: panel yopgan (Completed/Partial/Canceled),
        yoki remains=0, yoki real kirish >=90%. Aks holda panelga yangi zakaz yuborilmaydi.
        """
        sids = sorted({s.service_id for s in self.slots.values() if s.panel_key == panel_key} | {int(service_id)})
        # Qat'iy rejim: panel zakazni yopmaguncha yoki remains=0 bo'lmaguncha band (joins hisobga olinmaydi)
        done_rule = "AND remains > 0" if self.active_slots else "AND remains > 0 AND joins_total < qty * ?"
        extra = () if self.active_slots else (self.PANEL_DONE_RATIO,)
        # SmmMain (qo'lda tanlangan servis): remains=0 bo'lsa "In progress" holatida ham tugagan hisoblanadi
        if panel_key == "smmmain" and os.environ.get("SMMMAIN_SERVICE_ID", "").strip() == str(service_id):
            done_rule, extra = "AND (remains > 0 OR LOWER(status) != 'in progress')", ()
        # SmmRz (SMMRZ_INVITE_LINK berilganda): faqat Completed/Partial/Canceled bo'lgach keyingisi
        if panel_key == "smmrz" and os.environ.get("SMMRZ_INVITE_LINK", "").strip():
            done_rule, extra = "", ()
        ph = ",".join("?" for _ in sids)
        with self._lock, self._connect() as conn:
            r = conn.execute(
                f"""
                SELECT 1 FROM panel_orders
                WHERE panel = ? AND service_id IN ({ph}) AND order_id NOT LIKE 'DRY_%'
                  AND created_at > ?
                  AND LOWER(status) IN ('pending', 'processing', 'in progress')
                  {done_rule}
                LIMIT 1
                """,
                (panel_key, *sids, time.time() - 7 * 86400, *extra),
            ).fetchone()
            return r is not None

    def get_slot_link(self, slot: Big5ServiceSlot) -> str:
        """Slotga qat'iy biriktirilgan doimiy link; yo'q bo'lsa bir marta yaratib bazaga yozadi."""
        manual = self.panel_invite_links.get(slot.slot_id, "")
        if manual:
            return manual
        key = f"slot_link_{slot.slot_id}"
        link = self._get_meta(key, "")
        if link:
            return link
        name = f"{re.sub(r'[^A-Za-z0-9]', '', slot.display_name)}_{slot.service_id}"
        link = self.panel_tracker.link_manager.create_named_link(name) or ""
        if link:
            self._set_meta(key, link)
        return link

    def ensure_all_slot_links(self) -> Dict[str, str]:
        links: Dict[str, str] = {}
        if self.dry_run:
            return links
        for slot in self.slots.values():
            if slot.client.is_configured:
                links[slot.slot_id] = self.get_slot_link(slot)
        print(f"[slot_links] {json.dumps(links)}", flush=True)
        return links

    def _recent_ordered_qty(self, hours: float, exclude_manual_7p: bool = False) -> Tuple[int, float]:
        cutoff = time.time() - hours * 3600
        pkeys = self._active_panel_keys()
        ph = ",".join("?" for _ in pkeys)
        extra_where = " AND NOT (panel = 'sevenpanel' AND service_id = 21069)" if exclude_manual_7p else ""
        with self._lock, self._connect() as conn:
            r = conn.execute(
                f"""
                SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(charge), 0.0) AS ch
                FROM panel_orders
                WHERE panel IN ({ph})
                  AND created_at >= ? AND order_id NOT LIKE 'DRY_%'
                  AND LOWER(status) NOT IN ('canceled', 'refunded')
                  {extra_where}
                """,
                (*pkeys, cutoff),
            ).fetchone()
            return int(r["q"] or 0), float(r["ch"] or 0.0)

    def _guard_slot(self, slot_id: str, order_id: str, status: str, reason: str, msg: str) -> str:
        """auto_pause=True bo'lsa slot to'xtatiladi; aks holda har bir zakaz uchun bir marta faqat ogohlantirish."""
        if self.auto_pause:
            self._set_slot_status(slot_id, status, reason)
        else:
            key = f"guard_alert_{order_id}"
            if self._get_meta(key, ""):
                return ""
            self._set_meta(key, "1")
            msg = f"{msg}\nℹ️ Slot pauza qilinMADI — faqat ogohlantirish, zakazlar davom etadi."
        self._notify(msg)
        return msg

    def dispatch_first_order_for_new_slot(self) -> Optional[Dict[str, Any]]:
        """
        FIRST_ORDER_SPEC="panel:service_id=qty": yangi slot uchun bir martalik darhol sinov zakazi
        (soatlik/kunlik limitni kutmaydi). Shu slotda zakaz bo'lsa qayta yuborilmaydi.
        """
        for part in os.environ.get("FIRST_ORDER_SPEC", "").split(","):
            sid, _, raw_qty = part.strip().partition("=")
            slot = self.slots.get(sid)
            if not slot or not raw_qty.isdigit() or not slot.client.is_configured:
                continue
            if self._get_meta(f"first_order_done_{sid}", ""):
                continue
            with self._lock, self._connect() as conn:
                if conn.execute("SELECT 1 FROM panel_orders WHERE panel = ? AND service_id = ? LIMIT 1", (slot.panel_key, slot.service_id)).fetchone():
                    continue
                st = conn.execute("SELECT status FROM big5_service_state WHERE slot_id = ?", (sid,)).fetchone()
            if st and str(st["status"]) != "ACTIVE":
                continue
            bal, _err = slot.client.get_balance()
            if bal is None:
                continue
            self.panel_balances[slot.panel_key] = bal
            qty = min(int(raw_qty), int(bal / max(0.01, slot.rate_per_1k) * 1000 * self.BALANCE_DRAIN_FACTOR))
            if qty < slot.min_qty:
                continue
            res = self._execute_slot_order(slot, qty)
            if res and res.get("ok"):
                oid = str(res["order_id"])
                self._set_meta(f"first_order_done_{sid}", oid)
                self._set_meta("watch_extra", ",".join(filter(None, [self._get_meta("watch_extra", ""), oid])))
                return res
        return None

    def run_audit_once(self) -> None:
        """AUDIT_RUN_ID berilsa bir marta: ochiq zakazlar (jonli panel holati), tezlik statistikasi va support ticket urinishlari."""
        run_id = os.environ.get("AUDIT_RUN_ID", "").strip()
        if not run_id or self._get_meta("audit_done", "") == run_id:
            return
        self._set_meta("audit_done", run_id)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM panel_orders WHERE created_at >= ? AND order_id NOT LIKE 'DRY_%' ORDER BY id DESC",
                (now_ts - 4 * 86400,),
            ).fetchall()]
            joins_ts: Dict[str, List[float]] = {}
            for m in conn.execute("SELECT order_id, joined_at FROM order_link_members WHERE joined_at >= ? ORDER BY joined_at", (now_ts - 4 * 86400,)):
                joins_ts.setdefault(str(m["order_id"]), []).append(float(m["joined_at"]))
        live: Dict[str, Dict[str, Any]] = {}
        for slot in self.slots.values():
            ids = [str(r["order_id"]) for r in rows if r["panel"] == slot.panel_key and int(r["service_id"]) == slot.service_id]
            for i in range(0, len(ids), 50):
                try:
                    for k, v in (slot.client.get_statuses(ids[i:i + 50]) or {}).items():
                        live[f"{slot.slot_id}#{k}"] = v
                except Exception as exc:
                    print(f"[audit_err] {slot.slot_id} {type(exc).__name__}", flush=True)
        for r in rows:
            sid = f"{r['panel']}:{r['service_id']}"
            slot = self.slots.get(sid)
            if not slot:
                continue
            oid, qty, joins = str(r["order_id"]), max(1, int(r["qty"])), int(r["joins_total"])
            age_h = (now_ts - float(r["created_at"])) / 3600.0
            lv = live.get(f"{sid}#{oid}") or {}
            ts = [t - float(r["created_at"]) for t in joins_ts.get(oid, [])]
            need = int(math.ceil(qty * 0.9))
            status = str(lv.get("status") or r["status"])
            rec = {
                "s": sid, "o": oid, "q": qty, "st": status, "rem": lv.get("remains", r["remains"]), "j": joins,
                "p": int(r["joins_premium"]), "usd": round(float(r["charge"]), 4), "age_m": int(age_h * 60),
                "first_m": int(ts[0] / 60) if ts else None,
                "t90_m": int(ts[need - 1] / 60) if len(ts) >= need else None,
                "j60": sum(1 for t in ts if t <= 3600),
            }
            open_st = status.lower() in ("pending", "processing", "in progress")
            if open_st and joins < need and (age_h >= 4.0 or (joins == 0 and age_h >= 1.0)):
                rec["ticket"] = self._try_ticket(slot, oid, qty, lv.get("remains", r["remains"]), joins, age_h)
            print(f"[audit_row] {json.dumps(rec, ensure_ascii=False)}", flush=True)
        print(f"[audit_end] {run_id} rows={len(rows)}", flush=True)

    def _try_ticket(self, slot: Big5ServiceSlot, oid: str, qty: int, remains: Any, joins: int, age_h: float) -> str:
        """Panel API orqali ticket urinishi. Faqat haqiqiy ticket ID qaytsa muvaffaqiyat hisoblanadi."""
        prev = self._get_meta(f"stuck_support_sent_{oid}", "")
        if prev.startswith("api:"):
            return prev[4:]
        text = (f"Order #{oid} (service {slot.service_id}, qty {qty}, remains {remains}, real joined {joins}) is stuck for "
                f"{age_h:.1f}h. Please speed up, or cancel and refund the remains.")
        last = ""
        for act in ("ticket", "add_ticket"):
            resp = slot.client._raw_post({"action": act, "subject": f"Order #{oid} stuck", "message": text, "order": oid})
            tid = (resp.get("ticket") or resp.get("ticket_id")) if isinstance(resp, dict) else None
            if tid and not resp.get("error"):
                self._set_meta(f"stuck_support_sent_{oid}", f"api:{tid}")
                return str(tid)
            last = str(resp.get("error", "no ticket id") if isinstance(resp, dict) else "bad response")[:60]
        return f"NO_API: {last}"

    def run_drain_once(self) -> List[Dict[str, Any]]:
        """DRAIN_RUN_ID + DRAIN_SLOTS: bir marta, har slotga butun balans BITTA zakazda (soatlik limitsiz, concurrency=1 saqlanadi)."""
        run_id = os.environ.get("DRAIN_RUN_ID", "").strip()
        done: List[Dict[str, Any]] = []
        if not run_id or not self.autopilot_enabled or not self._drain_lock.acquire(blocking=False):
            return done
        try:
            if self._get_meta("drain_done", "") == run_id:
                return done
            self._set_meta("drain_done", run_id)
            self.sync_all_big5_live()  # jonli narx/min/max
            for sid in [x.strip() for x in os.environ.get("DRAIN_SLOTS", "").split(",") if x.strip()]:
                slot = self.slots.get(sid)
                if not slot or not slot.client.is_configured:
                    continue
                bal, err = slot.client.get_balance()
                if bal is None or slot.rate_per_1k <= 0:
                    print(f"[drain] {sid} balans/narx noma'lum: {err}", flush=True)
                    continue
                self.panel_balances[slot.panel_key] = bal
                res: Dict[str, Any] = {"ok": False, "error": "balans min porsiyadan kam"}
                self._set_meta(f"slot_link_{sid}", "")  # drain zakazi doim yangi alohida linkda
                for factor in (1.0, 0.998):
                    qty = min(int(bal / slot.rate_per_1k * 1000 * factor), slot.max_qty)
                    if qty < slot.min_qty:
                        break
                    res = self._execute_slot_order(slot, qty, drain=True)
                    err_l = str(res.get("error", "")).lower()
                    if res.get("ok") or not ("fund" in err_l or "balance" in err_l):
                        break
                    self.panel_balances[slot.panel_key] = bal
                after, _ = slot.client.get_balance()
                if after is not None:
                    self.panel_balances[slot.panel_key] = after
                print(
                    f"[drain] {sid} ok={res.get('ok')} order={res.get('order_id')} qty={res.get('qty')} "
                    f"rate={slot.rate_per_1k} min={slot.min_qty} max={slot.max_qty} bal={bal} after={after} err={res.get('error', '')}",
                    flush=True,
                )
                if res.get("ok"):
                    done.append(res)
                elif bal >= slot.min_order_cost:
                    self._notify(f"⚠️ ZAKAZ KETMADI: {slot.display_name} #{slot.service_id} | balans ${bal:.2f}\n• Xato: {str(res.get('error', ''))[:200]}")
            print(f"[drain_end] {run_id} orders={len(done)} usd={sum(r['charge'] for r in done):.2f}", flush=True)
            return done
        finally:
            self._drain_hold = set()
            self._drain_lock.release()

    def _record_manual_order(self) -> None:
        """Qo'lda berilgan motherpannel zakazini hisob daftariga bir marta yozadi (kirishlar Telegramdan sanaladi)."""
        qty = int(os.environ.get("MOTHERPANNEL_MANUAL_QTY", "0") or 0)
        link = self.panel_invite_links.get("motherpannel:8500", "")
        if qty <= 0 or not link or self.dry_run or self.panel_tracker is None:
            return
        self.panel_tracker.record_external_panel_order(
            "motherpannel", 8500, "MANUAL-1", f"{link}#MANUAL-1", "MotherPannel_manual", qty, 0.0, 0.0
        )
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE panel_orders SET status='Completed', remains=0, alert_state='MANUAL' WHERE order_id='MANUAL-1'")

    def _manual_links(self) -> List[Dict[str, Any]]:
        """MANUAL_TRACK_LINKS='[{"id":"UZBEK","link":"https://t.me/+...","name":"Uzbek","service_id":0,"qty":15000}]'"""
        try:
            items = json.loads(os.environ.get("MANUAL_TRACK_LINKS", "") or "[]")
            return [x for x in items if x.get("id") and x.get("link")]
        except Exception:
            print("[big5_config] MANUAL_TRACK_LINKS JSON xato", flush=True)
            return []

    def _register_manual_links(self) -> None:
        """Qo'lda yaratilgan linklarni faqat kuzatuvga qo'shadi: panel='manual' hech bir slot/byudjet hisobiga kirmaydi."""
        if self.dry_run or self.panel_tracker is None:
            return
        for x in self._manual_links():
            oid = f"MANUAL-{x['id']}"
            self.panel_tracker.record_external_panel_order(
                "manual", int(x.get("service_id") or 0), oid, f"{x['link']}#{oid}", str(x.get("name") or x["id"]), int(x.get("qty") or 0), 0.0, 0.0
            )
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE panel_orders SET status='Completed', remains=0, alert_state='MANUAL' WHERE panel='manual' AND order_id=?", (oid,))

    def _log_manual_links(self) -> None:
        """Har bir qo'lda qo'shilgan link bo'yicha (kuzatuv boshlangandan beri) kirganlar va umumiy dublikatsiz Premium."""
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT order_id, link_name, invite_link FROM panel_orders WHERE panel='manual' ORDER BY id")]
            if not rows:
                return
            total = None
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_joins'").fetchone():
                total = conn.execute("SELECT COUNT(*) FROM user_joins WHERE is_premium = 1 AND status != 'left'").fetchone()[0]
        for r in rows:
            r.update(self.panel_tracker.link_stats(r.pop("invite_link")))
        print(f"[manual_links] {json.dumps({'links': rows, 'total_real_premium': total}, ensure_ascii=False)}", flush=True)

    def _notify_closed_orders(self) -> List[str]:
        """Zakaz Completed/Partial/Canceled bo'lganda bir marta xabar beradi (birinchi ishga tushishda eskilari jim belgilanadi)."""
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT * FROM panel_orders WHERE created_at >= ? AND order_id NOT LIKE 'DRY_%' AND order_id NOT LIKE 'MANUAL%'
                  AND LOWER(status) IN ('completed', 'partial', 'canceled', 'cancelled', 'refunded')
                """,
                (time.time() - 7 * 86400,),
            ).fetchall()]
        first_run = not self._get_meta("closed_notify_init", "")
        lines: List[str] = []
        for r in rows:
            key = f"closed_notified_{r['panel']}_{r['order_id']}"
            if self._get_meta(key, ""):
                continue
            self._set_meta(key, "1")
            if not first_run:
                lines.append(
                    f"• {r['panel']} #{r['service_id']} | Order #{r['order_id']}: {r['status']} | "
                    f"{int(r['qty']):,} ta, remains={int(r['remains']):,}, real kirgan={int(r['joins_total']):,}"
                )
        self._set_meta("closed_notify_init", "1")
        if lines:
            self._notify("🔔 ZAKAZ YOPILDI:\n" + "\n".join(lines))
            print(f"[order_closed] {' || '.join(lines)}", flush=True)
        return lines

    def send_order_watch_updates(self) -> List[str]:
        """Kuzatuvdagi zakaz linki bo'yicha kirganlar soni o'zgarsa Telegram'ga yangi hisobot yuboradi."""
        self._notify_closed_orders()
        sent: List[str] = []
        for oid in self.watch_order_ids + [x for x in self._get_meta("watch_extra", "").split(",") if x]:
            with self._lock, self._connect() as conn:
                r = conn.execute("SELECT * FROM panel_orders WHERE order_id = ? LIMIT 1", (oid,)).fetchone()
            if not r:
                continue
            tot, prem, non = int(r["joins_total"]), int(r["joins_premium"]), int(r["joins_non_premium"])
            left = int(r["left_total"])
            state = f"{tot}:{prem}:{non}:{left}"
            if tot <= 0 or self._get_meta(f"watch_state_{oid}", "") == state:
                continue
            self._set_meta(f"watch_state_{oid}", state)
            msg = (
                f"📊 LINK KUZATUVI | {r['panel']} #{r['service_id']} | Order #{oid}\n"
                f"• Link: {r['invite_link']}\n"
                f"• Jami kirgan: {tot:,} / {int(r['qty']):,}\n"
                f"• ⭐ Premium: {prem:,} | 👤 Oddiy: {non:,} | Premium ulushi: {100.0 * prem / tot:.2f}%\n"
                f"• Chiqib ketgan: {left:,} | Panel: {r['status']}, remains={int(r['remains']):,}"
            )
            self._notify(msg)
            sent.append(msg)
        return sent

    def _set_slot_status(self, slot_id: str, status: str, reason: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE big5_service_state SET status = ?, quarantine_reason = ?, updated_at = ? WHERE slot_id = ?",
                (status, reason[:180], time.time(), slot_id),
            )

    LOW_BALANCE_ALERT_USD = 5.00

    def _check_low_balance(self, slot: Big5ServiceSlot, bal: float) -> None:
        """Balans $5 dan pastga tushganda bir marta aniq ogohlantiradi; $5+ ga to'ldirilsa qayta qurollanadi."""
        key = f"lowbal_alert_{slot.panel_key}"
        sent = self._get_meta(key, "") == "1"
        if bal >= self.LOW_BALANCE_ALERT_USD:
            if sent:
                self._set_meta(key, "")
            return
        if sent:
            return
        self._set_meta(key, "1")
        site = urllib.parse.urlparse(slot.client.api_url or "").netloc or slot.display_name
        ids = ", ".join(f"#{s.service_id}" for s in self.slots.values() if s.panel_key == slot.panel_key)
        print(f"[low_balance] {site} {ids} ${bal:.2f}", flush=True)
        self._notify(
            f"⚠️ BALANS $5 DAN KAM\n• Sayt: {site} ({slot.display_name})\n• Service ID: {ids}\n"
            f"• Qoldiq: ${bal:.2f}\nQoldiq min zakazga yetguncha sarflanadi. To'ldiring."
        )

    def refresh_big5_balances_if_due(self, force: bool = False, send_alerts: bool = True) -> Dict[str, float]:
        """
        Har 5 daqiqada (yoki /holat da force=True bilan) barcha 5 ta BIG_5 panelning JONLI API balansini oladi.
        - panel_tracker.clients[pkey].last_balance_usd ni ham yangilaydi (kesh qotib qolmasligi uchun).
        - Faqat BIG_5 ning 5 ta paneli uchun <$5.00 ogohlantirish yuboradi (eski panellar uchun HECH QACHON yubormaydi).
        """
        now_ts = time.time()
        if not force and (now_ts - self.last_balance_refresh_ts) < 280:
            return dict(self.panel_balances)
        seen = set()
        for slot in self.slots.values():
            pkey = slot.panel_key
            if pkey in seen or not slot.client.is_configured:
                continue
            seen.add(pkey)
            prev_bal = self.panel_balances.get(pkey)
            bal, _ = slot.client.get_balance()
            if bal is not None:
                self.panel_balances[pkey] = bal
                slot.client.last_balance_usd = bal
                if self.panel_tracker and hasattr(self.panel_tracker, "clients") and pkey in self.panel_tracker.clients:
                    self.panel_tracker.clients[pkey].last_balance_usd = bal
                if prev_bal is not None and prev_bal < slot.min_order_cost and bal >= slot.min_order_cost:
                    self._notify(f"💰 {slot.display_name} balansi to'ldirildi (${bal:.2f}) — teng maromga avtomatik qaytdi!")
                self._check_low_balance(slot, bal)
        self.last_balance_refresh_ts = now_ts
        return dict(self.panel_balances)

    def get_unified_comp_queue_pending(self) -> int:
        """compensation_queue (tier_group='prem') + comp_deficit_2x yig'indisini qaytaradi."""
        q_rem = 0
        with self._lock, self._connect() as conn:
            has_cq = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compensation_queue'").fetchone()
            if has_cq:
                r = conn.execute(
                    "SELECT COALESCE(SUM(MAX(0, qty_needed - qty_filled)), 0) AS s FROM compensation_queue WHERE tier_group = 'prem' AND qty_needed > qty_filled"
                ).fetchone()
                q_rem = int(r["s"] or 0)
        d2x = int(self._get_meta("comp_deficit_2x", "0") or 0)
        return q_rem + d2x

    def format_live_big5_panels_block(self, refresh: bool = True) -> str:
        """
        BARCHA BIG_5 panellar + WhaleSmm #2399 WARM_ELASTIC_BOOSTER uchun JONLI API balans + 24h statistika bloki.
        Umumiy hamyonli panellar (WhaleSmm #2339 + #2399) balansi jami yig'indida FAQAT BIR MARTA qo'shiladi!
        """
        if refresh:
            self.refresh_big5_balances_if_due(force=True, send_alerts=False)
        lines: List[str] = []
        total_bal = 0.0
        seen_bal_panels = set()
        cutoff = time.time() - 24 * 3600
        with self._lock, self._connect() as conn:
            st_map = {r["slot_id"]: str(r["status"]) for r in conn.execute("SELECT slot_id, status FROM big5_service_state").fetchall()}
            for slot in self.slots.values():
                bal = self.panel_balances.get(slot.panel_key)
                is_first_for_panel = slot.panel_key not in seen_bal_panels
                if is_first_for_panel:
                    seen_bal_panels.add(slot.panel_key)
                    if bal is not None:
                        total_bal += bal
                bal_s = f"${bal:.2f}" if bal is not None else "N/A"
                agg = conn.execute(
                    """
                    SELECT COALESCE(SUM(qty), 0) AS ord_q, COALESCE(SUM(joins_total), 0) AS j_tot,
                           COALESCE(SUM(joins_premium), 0) AS j_prem, COALESCE(SUM(missing_qty), 0) AS m_tot,
                           COALESCE(SUM(charge), 0.0) AS ch_tot
                    FROM panel_orders
                    WHERE panel = ? AND service_id = ? AND created_at >= ? AND order_id NOT LIKE 'DRY_%'
                    """,
                    (slot.panel_key, slot.service_id, cutoff),
                ).fetchone()
                ord_q = int(agg["ord_q"] or 0)
                j_tot = int(agg["j_tot"] or 0)
                prem_pct = (int(agg["j_prem"] or 0) / float(j_tot) * 100.0) if j_tot > 0 else 0.0
                eff_1k = (float(agg["ch_tot"] or 0.0) / (j_tot / 1000.0)) if j_tot > 0 else slot.rate_per_1k
                db_st = st_map.get(slot.slot_id, "ACTIVE")
                ok_w, _ = self._wallet_allows_order(slot)

                if slot.is_elastic_booster:
                    bm_info = self.get_elastic_booster_mode(slot.slot_id)
                    mode_lbl = bm_info["mode"]
                    st_icon = "⚡" if mode_lbl == "ELASTIC_BOOST" else ("🧪" if mode_lbl == "CANARY_TEST" else ("🟢" if mode_lbl == "WARM_LOW" else "🟡"))
                    wallet_note = "umumiy WhaleSmm hamyoni" if not is_first_for_panel else f"balans {bal_s}"
                    lines.append(
                        f"• {st_icon} {slot.display_name} #{slot.service_id} [{mode_lbl} | {wallet_note}]: "
                        f"24h zakaz {ord_q:,}/{bm_info['daily_cap']:,} | real {j_tot:,} (Prem {prem_pct:.1f}%) | real 1K ${eff_1k:.3f}"
                    )
                else:
                    st_icon = "🟢" if (db_st == "ACTIVE" and ok_w) else "🟡"
                    shared_tag = " (umumiy hamyon)" if self._is_shared_wallet_panel(slot.panel_key) and is_first_for_panel else ""
                    st_suffix = f" [{db_st}]" if db_st != "ACTIVE" else ""
                    lines.append(
                        f"• {st_icon} {slot.display_name} #{slot.service_id}{st_suffix}: balans {bal_s}{shared_tag} | 24h zakaz {ord_q:,} | real {j_tot:,} (Prem {prem_pct:.1f}%) | real 1K ${eff_1k:.3f}"
                    )
        return f"💰 BIG_5 PANELLAR (5/5 + #2399 Booster — JONLI BALANS | Jami: ${total_bal:.2f}):\n" + "\n".join(lines)

    def select_next_big5_slot(self) -> Optional[Tuple[Big5ServiceSlot, int, float]]:
        """
        STRICT_BALANCED_5_PANEL + WARM_ELASTIC_BOOSTER:
        - Asosiy 5 ta panel: blended_price tormozi YO'Q, last_order_ts ASC bo'yicha teng navbat bilan uradi.
        - WhaleSmm #2399 (WARM_ELASTIC_BOOSTER):
          * CANARY_TEST tugamaguncha asosiy navbatdan zakaz olmaydi (dastlabki sinov zakazi alohida ketadi).
          * WARM_LOW: 50-150 porsiya (~5-10% ulush).
          * ELASTIC_BOOST: 500-1,000 porsiya (kunlik 20K/Day limit va WhaleSmm <$5.00 Wallet Guard ichida).
        """
        fo = self.get_failover_status()
        healthy_ids = fo["healthy_slots"]
        if not healthy_ids:
            return None

        total_24h_qty, _ = self._recent_ordered_qty(24.0)
        with self._lock, self._connect() as conn:
            st_map = {r["slot_id"]: dict(r) for r in conn.execute("SELECT * FROM big5_service_state").fetchall()}

        candidates: List[Tuple[float, Big5ServiceSlot, int]] = []
        now_ts = time.time()
        for sid in healthy_ids:
            slot = self.slots[sid]
            is_7p_manual = (slot.slot_id == "sevenpanel:21069") and not self.active_slots
            if self._has_active_order(slot.panel_key, slot.service_id):
                continue

            bal = self.panel_balances.get(slot.panel_key, 0.0)
            st_row = st_map.get(sid, {})
            last_ts = float(st_row.get("last_order_ts") or 0.0)

            if is_7p_manual:
                db_last_ts = max(last_ts, self._last_slot_order_created_at(slot.panel_key, slot.service_id))
                if db_last_ts > 0.0 and (now_ts - db_last_ts) < self.SEVENPANEL_COOLDOWN_SEC:
                    continue
                max_by_bal = int((max(0.0, bal) / max(0.01, slot.rate_per_1k)) * 1000 * self.BALANCE_DRAIN_FACTOR)
                qty = min(self.SEVENPANEL_FIXED_BATCH_QTY, max_by_bal, slot.max_qty)
                if qty < slot.min_qty:
                    continue
                est_c = round((qty / 1000.0) * slot.rate_per_1k, 4)
                ok_w, _ = self._wallet_allows_order(slot, est_cost=est_c)
                if not ok_w:
                    continue
                candidates.append((db_last_ts, slot, qty))
                continue

            if slot.is_elastic_booster:
                bm = self.get_elastic_booster_mode(sid)
                mode = bm["mode"]
                if mode not in ("WARM_LOW", "ELASTIC_BOOST"):
                    continue
                rem_daily = max(0, bm["daily_cap"] - bm["daily_ordered"])
                if rem_daily < slot.min_qty:
                    continue
                if mode == "WARM_LOW":
                    # ~5-10% ulush chegarasi (yoki kamida 45 daqiqa kutish)
                    share_ok = (total_24h_qty >= 500 and (bm["daily_ordered"] / float(max(1, total_24h_qty))) <= 0.09)
                    cooldown_ok = (last_ts <= 0.0) or ((now_ts - last_ts) >= 2700.0)
                    if not (share_ok or cooldown_ok):
                        continue
                qty = self._pick_random_big5_qty(slot, bal, daily_cap_remaining=rem_daily)
                if qty < slot.min_qty:
                    continue
                est_c = round((qty / 1000.0) * slot.rate_per_1k, 4)
                ok_w, _ = self._wallet_allows_order(slot, est_cost=est_c)
                if not ok_w:
                    continue
                # WARM_LOW da asosiy arzon panellarga ustunlik berish (faqat navbati yetganda kiradi)
                sort_ts = last_ts + (600.0 if mode == "WARM_LOW" else 0.0)
                candidates.append((sort_ts, slot, qty))
                continue

            # Barcha faol BIG_5+ slotlar: random 1,500–3,000 (balans yetmasa oxirgi tomchigacha min_qty dan kam bo'lmagan holda)
            qty = self._pick_random_big5_qty(slot, bal)
            if qty < slot.min_qty:
                continue
            est_c = round((qty / 1000.0) * slot.rate_per_1k, 4)
            ok_w, _ = self._wallet_allows_order(slot, est_cost=est_c)
            if not ok_w:
                continue

            # QAT'IY TENG NAVBAT: faqat oxirgi zakaz vaqti (last_order_ts ASC) — narx bo'yicha ustunlik YO'Q!
            candidates.append((last_ts, slot, qty))

        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0], x[1].slot_id))
        _, chosen_slot, chosen_qty = candidates[0]
        return chosen_slot, chosen_qty, fo["effective_multiplier"]

    def _execute_slot_order(
        self, slot: Big5ServiceSlot, qty: int, mult: float = 1.0, is_compensation: bool = False, drain: bool = False
    ) -> Dict[str, Any]:
        if self.active_slots and slot.slot_id not in self.active_slots:
            return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "skipped": True, "error": "slot pauzada"}
        if slot.slot_id in self._drain_hold and not drain:
            return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "skipped": True, "error": "drain kutilmoqda"}
        panel_lock = self._per_service_locks.setdefault(f"panel:{slot.panel_key}", threading.Lock())
        if not panel_lock.acquire(blocking=False):
            return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "skipped": True, "error": "panel lock band"}
        try:
            forced = drain and slot.slot_id in {x.strip() for x in os.environ.get("DRAIN_FORCE", "").split(",")}
            if not self.dry_run and not forced and self._has_active_order(slot.panel_key, slot.service_id):
                return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "skipped": True, "error": "panelda tugamagan zakaz bor"}
            return self._execute_slot_order_locked(slot, qty, mult=mult, is_compensation=is_compensation)
        finally:
            panel_lock.release()

    def _execute_slot_order_locked(
        self, slot: Big5ServiceSlot, qty: int, mult: float = 1.0, is_compensation: bool = False
    ) -> Dict[str, Any]:
        if slot.panel_key == "whalesmm" and slot.service_id in self.whalesmm_orch.slots:
            return self.whalesmm_orch.run_slot_sync(
                slot.service_id,
                lambda: self._execute_slot_order_unlocked(slot, qty, mult=mult, is_compensation=is_compensation),
            ) or {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "error": "whalesmm lock band"}
        svc_lock = self._per_service_locks.setdefault(slot.slot_id, threading.Lock())
        if not svc_lock.acquire(blocking=False):
            return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "skipped": True, "error": f"{slot.slot_id} per_service lock band"}
        try:
            return self._execute_slot_order_unlocked(slot, qty, mult=mult, is_compensation=is_compensation)
        finally:
            svc_lock.release()

    def _execute_slot_order_unlocked(
        self, slot: Big5ServiceSlot, qty: int, mult: float = 1.0, is_compensation: bool = False
    ) -> Dict[str, Any]:
        """Bitta BIG_5 sloti uchun private linkda (panel linki berilgan bo'lsa o'sha) zakaz yuboradi va DB ga yozadi."""
        if self.dry_run:
            hhmm = datetime.now(TASHKENT_TZ).strftime("%H%M")
            inv_url = f"https://t.me/+DRY_{slot.short_code}{slot.service_id}_{int(time.time())}"
            lname = f"{slot.short_code}{slot.service_id}_{qty}_{hhmm}"[:32]
        else:
            inv_url = self.get_slot_link(slot)
            if not inv_url:
                return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "error": "private link yaratilmadi"}
            lname = f"{re.sub(r'[^A-Za-z0-9]', '', slot.display_name)}_{slot.service_id}"[:32]

        ok_l, err_l = assert_private_invite_link(inv_url, f"{slot.display_name} #{slot.service_id}")
        if not ok_l:
            self._notify(f"🚨 {err_l}")
            return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "error": err_l}

        est_pre = round((qty / 1000.0) * slot.rate_per_1k, 4)
        if not self.dry_run and slot.panel_key in self.panel_balances:
            ok_w, w_err = self._wallet_allows_order(slot, est_cost=est_pre)
            if not ok_w:
                return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "error": w_err}

        res = slot.client.add_order(inv_url, qty, dry_run=self.dry_run)
        oid_raw = str(res.get("order") or "").strip() if isinstance(res, dict) else ""
        if (
            not oid_raw
            and not self.dry_run
            and "active order with this link" in str(res).lower()
            and slot.slot_id not in self.panel_invite_links
        ):
            # Panel shu linkda ochiq zakaz borligi uchun rad etdi: o'sha panelga yangi link ochib bir marta qayta urinamiz
            new_url = self.panel_tracker.link_manager.create_named_link(lname)
            if new_url:
                inv_url = new_url
                self._set_meta(f"slot_link_{slot.slot_id}", new_url)
                res = slot.client.add_order(inv_url, qty, dry_run=False)
                oid_raw = str(res.get("order") or "").strip() if isinstance(res, dict) else ""
        if not oid_raw or oid_raw == "0":
            err = str(res.get("error", res) if isinstance(res, dict) else res)
            if "ORDER_BLOCKED" not in err and (not self.active_slots or slot.slot_id in self.active_slots):
                self.alert_once(f"add_{slot.slot_id}", f"🚨 ZAKAZ XATOSI: {slot.display_name} #{slot.service_id}\n• {err[:250]}", 6 * 3600)
            print(f"[big5_order_err] ❌ {slot.display_name} #{slot.service_id} API javob: {err}", flush=True)
            if "balance" in err.lower() or "fund" in err.lower():
                self.panel_balances[slot.panel_key] = 0.0
            # Rad etilgan slot navbat oxiriga o'tadi, aks holda har tick faqat o'zi tanlanib qolganlarni to'sadi
            with self._lock, self._connect() as conn:
                conn.execute("UPDATE big5_service_state SET last_order_ts = ? WHERE slot_id = ?", (time.time(), slot.slot_id))
            return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "error": err}

        oid = oid_raw
        if self.dry_run:
            lname = f"{slot.short_code}{slot.service_id}_{oid}"[:32]

        est_chg = round((qty / 1000.0) * slot.rate_per_1k, 4)
        self.panel_tracker.record_external_panel_order(
            slot.panel_key, slot.service_id, oid, inv_url if self.dry_run else f"{inv_url}#{oid}", lname, qty, slot.rate_per_1k, est_chg
        )
        now_ts = time.time()
        self.last_slot_dispatch_ts = now_ts
        self.last_slot_dispatch_ts_by_slot[slot.slot_id] = now_ts
        if slot.panel_key in self.panel_balances:
            self.panel_balances[slot.panel_key] = max(0.0, round(self.panel_balances[slot.panel_key] - est_chg, 4))
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE big5_service_state SET last_order_ts = ? WHERE slot_id = ?", (now_ts, slot.slot_id))

        print(
            f"[big5_order] ✅ {slot.display_name} #{slot.service_id} | Order #{oid} | {qty:,} ta | ${est_chg:.3f} | {lname} | {inv_url}",
            flush=True,
        )
        if not self.dry_run:
            self._notify(
                f"🆕 YANGI ZAKAZ: {slot.display_name} #{slot.service_id} | Order #{oid}\n"
                f"• {qty:,} ta | ${est_chg:.2f}\n• Link: {inv_url}"
            )
        return {
            "ok": True,
            "slot_id": slot.slot_id,
            "panel": slot.display_name,
            "service_id": slot.service_id,
            "order_id": oid,
            "invite_link": inv_url,
            "link_name": lname,
            "qty": qty,
            "charge": est_chg,
            "failover_mult": mult,
            "is_compensation": is_compensation,
            "dry_run": self.dry_run,
        }

    def dispatch_specific_big5_slot(self, slot_id: str, requested_qty: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Aniq bitta BIG_5 sloti (masalan smmmain:1091, whalesmm:2339, sevenpanel:21069) uchun 1 ta zakaz uradi."""
        if not self.autopilot_enabled:
            return None
        slot = self.slots.get(slot_id)
        if not slot or not slot.client.is_configured:
            return {"ok": False, "slot_id": slot_id, "error": "slot topilmadi yoki sozlanmagan"}
        if self._has_active_order(slot.panel_key, slot.service_id):
            return {"ok": False, "slot_id": slot_id, "skipped": True, "error": "aktiv zakaz bor"}
        bal, _ = slot.client.get_balance()
        if bal is not None:
            self.panel_balances[slot.panel_key] = bal
            slot.client.last_balance_usd = bal
        cur_bal = self.panel_balances.get(slot.panel_key, 0.0)
        if cur_bal < slot.min_order_cost:
            return {"ok": False, "slot_id": slot_id, "error": f"balans yetarli emas (${cur_bal:.2f} < ${slot.min_order_cost:.2f})"}
        qty = self._pick_random_big5_qty(slot, cur_bal)
        if qty < slot.min_qty:
            return {"ok": False, "slot_id": slot_id, "error": "balans min porsiyaga yetmadi"}
        fo = self.get_failover_status()
        res = self._execute_slot_order(slot, qty, mult=fo["effective_multiplier"], is_compensation=False)
        if res and res.get("ok") and not self.dry_run:
            bal_after, _ = slot.client.get_balance()
            res["balance_before"] = round(cur_bal, 4)
            res["balance_after"] = round(bal_after, 4) if bal_after is not None else None
            if bal_after is not None:
                self.panel_balances[slot.panel_key] = bal_after
                slot.client.last_balance_usd = bal_after
            print(
                f"[big5_balance_check] {slot.display_name} #{slot.service_id}: ${cur_bal:.2f} -> ${bal_after if bal_after is not None else -1:.2f}",
                flush=True,
            )
        return res

    def dispatch_big5_drip_tick(self, is_compensation: bool = False, requested_qty: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """
        STRICT_BALANCED_5_PANEL DRIP_PACING_ENGINE:
        - SAFE_HOURLY_CAP va SAFE_DAILY_CAP hamda kunlik byudjetni tekshiradi
        - STAGGERED_SLOT_MODE: panellar 5-10 daqiqa oraliq bilan navbatma-navbat zakaz ochadi
        - 1 zakaz = 1 alohida PRIVATE link + MAX_CONCURRENT_PER_SERVICE=1
        """
        if not self.autopilot_enabled:
            return None
        if not is_compensation:
            first = self.dispatch_first_order_for_new_slot()
            if first:
                return first
        hr_qty, _ = self._recent_ordered_qty(1.0, exclude_manual_7p=True)
        day_qty, day_usd = self._recent_ordered_qty(24.0)
        eff_hr_cap = int(self.safe_hourly_cap * self.pacing_throttle_mult)
        eff_day_cap = int(self.safe_daily_cap * self.pacing_throttle_mult)

        if not is_compensation and hr_qty >= eff_hr_cap:
            print(f"[big5_drip_skip] hr_qty={hr_qty} >= eff_hr_cap={eff_hr_cap}", flush=True)
            return None
        if not is_compensation and (day_qty >= eff_day_cap or day_usd >= self.daily_budget_usd):
            print(
                f"[big5_drip_skip] day_qty={day_qty}/{eff_day_cap} | day_usd=${day_usd:.2f}/${self.daily_budget_usd:.2f}",
                flush=True,
            )
            return None

        if is_compensation:
            comp_key = f"comp_spent_{datetime.now(TASHKENT_TZ).strftime('%Y-%m-%d')}"
            comp_spent = float(self._get_meta(comp_key, "0.0") or 0.0)
            if comp_spent >= self.max_daily_comp_usd:
                print(f"[big5_comp_skip] comp_usd=${comp_spent:.2f}/${self.max_daily_comp_usd:.2f}", flush=True)
                return None
            comp_pick = self._pick_compensation_slot()
            if not comp_pick:
                return None
            (slot, qty), mult = comp_pick, 1.0
        else:
            pick = self.select_next_big5_slot()
            if not pick:
                return None
            slot, qty, mult = pick
        # requested_qty (qoplash/pre-renew ehtiyoji) zakazni maydalamaydi: hajm doim random 1,500–3,000 / balans qoldig'i

        # Per-service stagger (7Panel #21069: qat'iy 60 daq / 3600s; qolganlari 300s / comp 60s) + global anti-burst qavat (45s)
        now_ts = time.time()
        if slot.slot_id == "sevenpanel:21069" and not self.active_slots:
            per_svc_gap = self.SEVENPANEL_COOLDOWN_SEC
        else:
            per_svc_gap = 60.0 if is_compensation else (max(300.0, self.stagger_seconds) if self.staggered_slot_mode else 30.0)
        last_svc_ts = self.last_slot_dispatch_ts_by_slot.get(slot.slot_id, 0.0)
        if last_svc_ts > 0 and (now_ts - last_svc_ts) < per_svc_gap:
            return None
        global_anti_burst = 30.0 if is_compensation else 45.0
        if self.last_slot_dispatch_ts > 0 and (now_ts - self.last_slot_dispatch_ts) < global_anti_burst:
            return None

        res = self._execute_slot_order(slot, qty, mult=mult, is_compensation=is_compensation)
        # WhaleSmm #2399 booster (#2339 ni kutmasdan, alohida service_id lock'ida parallel ulanadi)
        if is_compensation:
            if res and res.get("ok"):
                self._set_meta(comp_key, str(round(comp_spent + float(res["charge"]), 4)))
        elif slot.slot_id != "whalesmm:2399":
            self.dispatch_whalesmm_booster_parallel(is_compensation=is_compensation)
        return res

    def dispatch_whalesmm_booster_parallel(self, is_compensation: bool = False) -> Optional[Dict[str, Any]]:
        """
        WhaleSmm #2399 booster'ni #2339 dan mustaqil lock'da ishga tushiradi:
        - Canary PASSED bo'lishi shart
        - Tezlik < 3,000/soat yoki Auto-Qoplash navbati >= 200
        - Umumiy hamyon > $4.00 zaxira va real $/1K <= $4.00
        """
        slot = self.slots.get("whalesmm:2399")
        if not slot or not self.autopilot_enabled or not slot.client.is_configured:
            return None
        if self._has_active_order(slot.panel_key, slot.service_id):
            return None
        bm_info = self.get_elastic_booster_mode("whalesmm:2399")
        if bm_info.get("mode") != "ELASTIC_BOOST":
            return None
        bal = self.panel_balances.get("whalesmm", 0.0)
        hr_qty, _ = self._recent_ordered_qty(1.0)
        comp_q = self.get_unified_comp_queue_pending()
        real_1k = self._completed_slot_real_1k("whalesmm", 2399, hours=24.0)
        if not self.whalesmm_orch.can_use_booster(bal, hr_qty, comp_q, real_1k):
            return None
        day_ord, _ = self._recent_slot_ordered_qty("whalesmm", 2399, 24.0)
        rem_cap = max(0, (slot.daily_qty_cap or 20_000) - day_ord)
        qty = self._pick_random_big5_qty(slot, bal, daily_cap_remaining=rem_cap)
        if qty < slot.min_qty:
            return None
        return self._execute_slot_order(slot, qty, mult=1.0, is_compensation=is_compensation)

    def log_live_heartbeat(self) -> Dict[str, Any]:
        """Har 5 daqiqada (va boot da) WhaleSmm #2399 canary, Auto-Qoplash navbati va BIG_5 jonli balanslarini logga chiqaradi."""
        self.refresh_big5_balances_if_due(force=True, send_alerts=False)
        self._log_manual_links()
        c_oid = self._get_meta("booster_canary_order_whalesmm:2399", "")
        canary_info: Dict[str, Any] = {"order_id": c_oid}
        with self._lock, self._connect() as conn:
            if c_oid:
                r = conn.execute("SELECT * FROM panel_orders WHERE order_id = ? LIMIT 1", (c_oid,)).fetchone()
                if r:
                    joins = int(r["joins_total"] or 0)
                    jp = int(r["joins_premium"] or 0)
                    ch = float(r["charge"] or 0.0)
                    canary_info.update({
                        "status": str(r["status"]),
                        "qty": int(r["qty"] or 0),
                        "remains": int(r["remains"] or 0),
                        "joins_total": joins,
                        "joins_premium": jp,
                        "prem_pct": round((jp / float(joins) * 100.0), 1) if joins > 0 else 0.0,
                        "real_1k": round(ch / (joins / 1000.0), 3) if joins > 0 else 0.0,
                        "charge": round(ch, 4),
                    })
            cq_agg = conn.execute(
                "SELECT COALESCE(SUM(qty_needed), 0) AS need, COALESCE(SUM(qty_filled), 0) AS filled FROM compensation_queue WHERE tier_group = 'prem'"
            ).fetchone()
            pkeys = self._active_panel_keys()
            ph = ",".join("?" for _ in pkeys)
            active_rows = [
                f"{x['panel']}:{x['service_id']}#{x['order_id']}({x['status']},rem={x['remains']})"
                for x in conn.execute(
                    f"SELECT panel, service_id, order_id, status, remains FROM panel_orders WHERE panel IN ({ph}) AND LOWER(status) IN ('pending','processing','in progress') AND order_id NOT LIKE 'DRY_%' ORDER BY id DESC LIMIT 12",
                    tuple(pkeys),
                ).fetchall()
            ]
        hr_qty, _ = self._recent_ordered_qty(1.0)
        day_qty, day_usd = self._recent_ordered_qty(24.0)
        hb = {
            "canary_2399": canary_info,
            "mode_2399": self.get_elastic_booster_mode("whalesmm:2399")["mode"],
            "comp_prem_needed": int(cq_agg["need"] or 0),
            "comp_prem_filled": int(cq_agg["filled"] or 0),
            "unified_comp_pending": self.get_unified_comp_queue_pending(),
            "hr_qty": hr_qty,
            "day_qty": day_qty,
            "day_usd": round(day_usd, 2),
            "balances": {k: round(v, 4) for k, v in self.panel_balances.items()},
            "active_orders": active_rows,
        }
        print(f"[big5_heartbeat] {json.dumps(hb, ensure_ascii=False)}", flush=True)
        # Faqat o'qish: so'nggi 8 soatdagi zakazlarning real kirish sifati va slot holatlari
        with self._lock, self._connect() as conn:
            quality = [
                f"{x['panel']}:{x['service_id']}#{x['order_id']} {x['status']} j={x['joins_total']} p={x['joins_premium']} np={x['joins_non_premium']} left={x['left_total']} q={x['qty']} rem={x['remains']}"
                for x in conn.execute(
                    "SELECT * FROM panel_orders WHERE created_at >= ? AND order_id NOT LIKE 'DRY_%' AND (joins_total > 0 OR panel = 'snmspeedpanel') ORDER BY id DESC LIMIT 30",
                    (time.time() - 8 * 3600,),
                ).fetchall()
            ]
            slot_states = {x["slot_id"]: x["status"] for x in conn.execute("SELECT slot_id, status FROM big5_service_state").fetchall() if x["slot_id"] in self.slots}
        self.send_order_watch_updates()
        self.ensure_all_slot_links()
        self.run_audit_once()
        self.run_drain_once()
        run_id = os.environ.get("FULL_AUDIT_ID", "").strip()
        if run_id and self._get_meta("full_audit_done", "") != run_id:
            self._set_meta("full_audit_done", run_id)
            try:
                import full_audit
                full_audit.run(self, TASHKENT_TZ)
            except Exception as exc:
                print(f"[fa_err] {type(exc).__name__}: {exc}", flush=True)
        print(f"[big5_quality] {json.dumps({'slots': slot_states, 'orders': quality}, ensure_ascii=False)}", flush=True)
        return hb

    # ------------------------------------------------------------------
    # 5. CIRCUIT BREAKER + ADAPTIVE SCALING + TEKIN ACTION=REFILL (>5% DROP)
    # ------------------------------------------------------------------
    def auto_recover_paused_stuck_slots(self) -> List[str]:
        """
        PAUSED_STUCK bo'lgan slotlar (#167, #2399, #21069 va b.) uchun xavfsiz avto-recovery + exponential cooldown:
        - QUARANTINED (past Premium / fake-complete) slotlarga TEGMAYDI.
        - Cooldown: 1-marta 15 daqiqa (900s), 2-marta 60 daqiqa (3600s), 3+ marta 4 soat (14400s).
        - Qayta ulash sharti:
          (a) Oxirgi zakaz Completed/Partial (>=70% real kirish & >=85% Prem) yoki Canceled/Refunded bo'lgan va cooldown o'tgan; YOKI
          (b) Oxirgi zakaz In progress bo'lib, real kirish >=30% ga chiqib tiklangan (aktiv zakaz tugaguncha _has_active_order himoyalaydi).
        """
        now_ts = time.time()
        events: List[str] = []
        with self._lock, self._connect() as conn:
            stuck_rows = [dict(r) for r in conn.execute(
                "SELECT * FROM big5_service_state WHERE status = 'PAUSED_STUCK'"
            ).fetchall()]

        for st in stuck_rows:
            sid_key = str(st["slot_id"])
            slot = self.slots.get(sid_key)
            if not slot:
                continue
            updated_ts = float(st.get("updated_at") or 0.0)
            # 24h ichidagi recovery urinishlariga qarab exponential cooldown: 15m -> 60m -> 4h
            rec_meta = self._get_meta(f"stuck_rec_{sid_key}", "")
            rec_count = 0
            if rec_meta and ":" in rec_meta:
                try:
                    c_s, t_s = rec_meta.split(":", 1)
                    if (now_ts - float(t_s)) < 86400.0:
                        rec_count = int(c_s)
                except Exception:
                    rec_count = 0
            cooldown_sec = 900.0 if rec_count == 0 else (3600.0 if rec_count == 1 else 14400.0)

            with self._lock, self._connect() as conn:
                last_ord = conn.execute(
                    """
                    SELECT order_id, status, qty, remains, joins_total, joins_premium, created_at
                    FROM panel_orders
                    WHERE panel = ? AND service_id = ? AND order_id NOT LIKE 'DRY_%'
                    ORDER BY id DESC LIMIT 1
                    """,
                    (slot.panel_key, slot.service_id),
                ).fetchone()

            should_recover = False
            reason = ""
            if last_ord is None:
                if (now_ts - updated_ts) >= cooldown_sec:
                    should_recover = True
                    reason = "aktiv stuck zakaz yo'q (cooldown o'tdi)"
            else:
                st_low = str(last_ord["status"] or "").lower()
                qty = max(1, int(last_ord["qty"] or 1))
                joins = int(last_ord["joins_total"] or 0)
                joins_p = int(last_ord["joins_premium"] or 0)
                remains = int(last_ord["remains"] or 0)
                prem_ok = (joins == 0) or ((joins_p / float(joins)) >= 0.85)

                if st_low in ("canceled", "cancelled", "refunded"):
                    if (now_ts - updated_ts) >= cooldown_sec:
                        should_recover = True
                        reason = f"Order #{last_ord['order_id']} {st_low} + {int(cooldown_sec/60)}m cooldown o'tdi"
                elif ("completed" in st_low or "partial" in st_low):
                    if (joins >= int(qty * 0.70) or remains == 0) and prem_ok and (now_ts - updated_ts) >= cooldown_sec:
                        should_recover = True
                        reason = f"Order #{last_ord['order_id']} {st_low} ({joins}/{qty} kirish) + cooldown o'tdi"
                elif st_low in ("pending", "processing", "in progress"):
                    delivered_ratio = max(0.0, (qty - remains) / float(qty))
                    if (joins >= int(qty * 0.30) or delivered_ratio >= 0.30) and prem_ok:
                        should_recover = True
                        reason = f"Order #{last_ord['order_id']} harakatga keldi (joins={joins}/{qty}, remains={remains})"

            if should_recover:
                probe_chunk = self.BIG5_RANDOM_MIN_QTY
                with self._lock, self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE big5_service_state
                        SET status = 'ACTIVE', quarantine_reason = '', consecutive_warn = 0,
                            current_chunk_qty = ?, updated_at = ?
                        WHERE slot_id = ?
                        """,
                        (probe_chunk, now_ts, sid_key),
                    )
                self._set_meta(f"stuck_rec_{sid_key}", f"{rec_count + 1}:{int(now_ts)}")
                if slot.panel_key == "whalesmm" and slot.service_id in self.whalesmm_orch.slots:
                    self.whalesmm_orch.mark_healthy(slot.service_id)
                msg = f"🔄 AUTO-RECOVERY ({slot.display_name} #{slot.service_id}): PAUSED_STUCK -> ACTIVE ({reason} | probe={probe_chunk})"
                events.append(msg)
                print(f"[big5_recovery] {msg}", flush=True)
                self._notify(msg)
        return events

    def run_circuit_breaker_scaling_and_refill(self) -> List[str]:
        """
        - Completed + 40m grace: <70% -> DARHOL QUARANTINED + /proof; 70–85% -> warn + min; 2-marta <90% -> QUARANTINED
        - STUCK_TIMEOUT: 4h da joins=0 & remains=qty YOKI 8h da <30% -> PAUSED + support xabari
        - Past Premium: joins>=50 & prem/joins <85% -> QUARANTINED
        - Adaptive Scaling: 2 ketma-ket >=92% real joins, >=92% Prem, <=3h -> 500->1000->2000->3000->5000
        - 30D Refill: refill=True servisda >5% drop bo'lsa avval tekin action=refill!
        """
        now_ts = time.time()
        events: List[str] = self.auto_recover_paused_stuck_slots()
        pkeys = self._active_panel_keys()
        ph = ",".join("?" for _ in pkeys)
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                f"""
                SELECT * FROM panel_orders
                WHERE panel IN ({ph})
                  AND order_id NOT LIKE 'DRY_%'
                  AND created_at >= ?
                ORDER BY id DESC LIMIT 100
                """,
                (*pkeys, now_ts - 30 * 86400),
            ).fetchall()]

        for r in rows:
            sid_key = f"{r['panel']}:{r['service_id']}"
            slot = self.slots.get(sid_key)
            if not slot:
                continue
            oid = str(r["order_id"])
            qty = max(1, int(r["qty"]))
            joins = int(r["joins_total"])
            joins_p = int(r["joins_premium"])
            left_tot = int(r["left_total"])
            remains = int(r["remains"])
            st_low = str(r["status"] or "").lower()
            age_h = (now_ts - float(r["created_at"])) / 3600.0

            # 0) Elastic Booster CANARY sinovini baholash (masalan WhaleSmm #2399 sinov zakazi)
            if slot.is_elastic_booster:
                c_state = self._get_meta(f"booster_canary_state_{sid_key}", "PENDING")
                c_oid = self._get_meta(f"booster_canary_order_{sid_key}", "")
                if c_state == "RUNNING" and c_oid == oid:
                    prem_r = (joins_p / float(joins)) if joins > 0 else 0.0
                    if st_low in ("canceled", "cancelled", "refunded"):
                        self._set_meta(f"booster_canary_state_{sid_key}", "FAILED")
                        msg = self._guard_slot(sid_key, oid, "PAUSED_STUCK", f"CANARY Canceled/Refunded (Order #{oid})",
                                               f"🚨 CANARY BEKOR QILINDI ({slot.display_name} #{slot.service_id} | Order #{oid}): status={st_low}")
                        if msg:
                            events.append(msg)
                        continue
                    # Ijobiy tasdiq: Remains <= 25% & real joins >= 75% & Prem >= 85% (yoki jonli jarayonda >=70% kirish & Prem >= 88%)
                    canary_done_ok = (
                        ("completed" in st_low or "partial" in st_low)
                        and remains <= int(qty * 0.25)
                        and joins >= int(qty * 0.75)
                        and prem_r >= 0.85
                    )
                    canary_live_ok = (joins >= int(qty * 0.70) and prem_r >= 0.88)
                    if canary_done_ok or canary_live_ok:
                        self._set_meta(f"booster_canary_state_{sid_key}", "PASSED")
                        bm_after = self.get_elastic_booster_mode(sid_key)
                        msg = (
                            f"✅ CANARY TASDIQLANDI ({slot.display_name} #{slot.service_id} | Order #{oid}):\n"
                            f"• Real kirish: {joins:,}/{qty:,} | Prem: {prem_r*100:.1f}% | Remains: {remains:,}\n"
                            f"• Avtomatik rejim ochildi: {bm_after['mode']} ({', '.join(bm_after['reasons'])})"
                        )
                        events.append(msg)
                        self._notify(msg)

            # 1) 30D Refill: >5% drop bo'lsa avval tekin action=refill yuborish
            if slot.supports_refill and joins >= 20 and (left_tot / float(joins)) > 0.05:
                with self._lock, self._connect() as conn:
                    rf = conn.execute("SELECT last_refill_ts FROM big5_refill_log WHERE order_id = ?", (oid,)).fetchone()
                    last_rf = float(rf["last_refill_ts"]) if rf else 0.0
                if (now_ts - last_rf) > 24 * 3600 and not self.dry_run:
                    rf_res = slot.client._raw_post({"action": "refill", "order": oid})
                    with self._lock, self._connect() as conn:
                        conn.execute(
                            "INSERT OR REPLACE INTO big5_refill_log (order_id, panel_key, service_id, last_refill_ts, refill_count) VALUES (?, ?, ?, ?, COALESCE((SELECT refill_count FROM big5_refill_log WHERE order_id = ?), 0) + 1)",
                            (oid, slot.panel_key, slot.service_id, now_ts, oid),
                        )
                    msg = f"♻️ TEKIN REFILL YUBORILDI ({slot.display_name} #{slot.service_id} | Order #{oid}): drop {left_tot}/{joins} (>5%) -> {str(rf_res)[:80]}"
                    events.append(msg)
                    self._notify(msg)

            # 2) Past Premium sifati (<85%)
            if joins >= 50 and (joins_p / float(joins)) < 0.85:
                if slot.is_elastic_booster and self._get_meta(f"booster_canary_order_{sid_key}", "") == oid:
                    self._set_meta(f"booster_canary_state_{sid_key}", "FAILED")
                msg = self._guard_slot(sid_key, oid, "QUARANTINED", f"Past Premium: {joins_p}/{joins} ({100*joins_p/joins:.1f}% < 85%)",
                                       f"🚨 PAST PREMIUM: {slot.display_name} #{slot.service_id} | Order #{oid}: {100*joins_p/joins:.1f}% < 85%")
                if msg:
                    events.append(msg)
                if self.auto_pause:
                    continue

            # 3) STUCK_TIMEOUT:
            #    - BIG_5+ slotlar: 4 soat (240 daq) -> slotni PAUSED_STUCK qilib muzlatmaydi, yangi random zakazga ruxsat beradi + supportga avto-xabar!
            #    - 7Panel #21069: alohida 6 soat manual STUCK_TIMEOUT + supportga avto-xabar.
            if st_low in ("pending", "processing", "in progress"):
                # Panel remains=0 desa ham, real kirish 90% dan kam bo'lsa zakaz qotgan hisoblanadi
                if age_h >= self.STUCK_REORDER_HOURS and joins < qty * 0.90:
                    if slot.is_elastic_booster and self._get_meta(f"booster_canary_order_{sid_key}", "") == oid and joins == 0:
                        self._set_meta(f"booster_canary_state_{sid_key}", "FAILED")
                    # Slotni muzlatib qo'ymaymiz (PAUSED_STUCK yo'q) — yangi zakazga ruxsat beriladi
                    sup_msg = self._escalate_stuck_order_to_support(slot, oid, qty, remains, joins, age_h)
                    if sup_msg:
                        events.append(sup_msg)
                continue

            # 4) Completed + GRACE_MINUTES=40: Circuit Breaker & Adaptive Scaling
            if "completed" in st_low and remains == 0:
                comp_at = float(r["completed_at"] or 0.0)
                if comp_at <= 0 or ((now_ts - comp_at) / 60.0) < self.grace_minutes:
                    continue
                ratio = joins / float(qty)
                prem_ratio = (joins_p / float(joins)) if joins > 0 else 0.0
                dur_h = (comp_at - float(r["created_at"])) / 3600.0 if comp_at > float(r["created_at"]) else 99.0

                low_delivery = None
                with self._lock, self._connect() as conn:
                    st_row = dict(conn.execute("SELECT * FROM big5_service_state WHERE slot_id = ?", (sid_key,)).fetchone())
                    if ratio < 0.85 and not self.auto_pause:
                        low_delivery = (ratio, self.panel_tracker.format_proof_command(oid))
                    elif ratio < 0.70:
                        if slot.is_elastic_booster and self._get_meta(f"booster_canary_order_{sid_key}", "") == oid:
                            self._set_meta(f"booster_canary_state_{sid_key}", "FAILED")
                        conn.execute("UPDATE big5_service_state SET status='QUARANTINED', quarantine_reason=?, current_chunk_qty=?, consecutive_good=0 WHERE slot_id=?",
                                     (f"FAKE_COMPLETE {ratio*100:.1f}% (<70%) Order #{oid}", slot.min_qty, sid_key))
                        proof = self.panel_tracker.format_proof_command(oid)
                        self._notify(f"🚨 DARHOL QUARANTINED ({slot.display_name} #{slot.service_id}): {ratio*100:.1f}% (<70%)\n\n{proof}")
                    elif ratio < 0.85:
                        cw = int(st_row["consecutive_warn"]) + 1
                        new_st = "QUARANTINED" if cw >= 2 else "ACTIVE"
                        conn.execute("UPDATE big5_service_state SET status=?, quarantine_reason=?, current_chunk_qty=?, consecutive_warn=?, consecutive_good=0 WHERE slot_id=?",
                                     (new_st, f"Kam berish {ratio*100:.1f}% (#{oid})", slot.min_qty, cw, sid_key))
                        if new_st == "QUARANTINED":
                            self._notify(f"🚨 QUARANTINED (2x kam berish): {slot.display_name} #{slot.service_id} | Order #{oid}")
                    elif ratio >= 0.92 and prem_ratio >= 0.92 and dur_h <= 3.0:
                        cg = int(st_row["consecutive_good"]) + 1
                        cur_q = int(st_row["current_chunk_qty"])
                        next_q = cur_q
                        if cg >= 2:
                            for step in ADAPTIVE_STEP_LADDER:
                                if step > cur_q and step <= slot.max_qty:
                                    next_q = step
                                    break
                            cg = 0
                        conn.execute("UPDATE big5_service_state SET current_chunk_qty=?, consecutive_good=?, consecutive_warn=0 WHERE slot_id=?",
                                     (max(slot.min_qty, next_q), cg, sid_key))
                if low_delivery:
                    msg = self._guard_slot(sid_key, oid, "QUARANTINED", "kam yetkazish",
                                           f"🚨 KAM KIRISH ({slot.display_name} #{slot.service_id} | Order #{oid}): {low_delivery[0]*100:.1f}%\n\n{low_delivery[1]}")
                    if msg:
                        events.append(msg)
        events.extend(self.reconcile_failed_pre_renew_orders())
        return events

    def reconcile_failed_pre_renew_orders(self) -> List[str]:
        """
        EDGE-CASE HIMOYA: agar 27-kunlik pre_renew_prem buyurtmasi Canceled / 0 kirish / Partial bo'lib qolsa,
        user_joins.pre_renewed=1 belgisini avtomatik yechadi va allaqachon chiqib ketgan/yulduzi o'chganlarni
        compensation_queue ga qaytaradi!
        """
        now_ts = time.time()
        events: List[str] = []
        with self._lock, self._connect() as conn:
            has_uj = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='user_joins'").fetchone()
            if not has_uj:
                return events
            uj_cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
            if "pre_renewed" not in uj_cols or "pre_renew_order_id" not in uj_cols:
                return events
            tagged = conn.execute(
                """
                SELECT pre_renew_order_id AS oid, COUNT(*) AS cnt
                FROM user_joins
                WHERE COALESCE(pre_renewed, 0) = 1 AND COALESCE(pre_renew_order_id, '') != ''
                GROUP BY pre_renew_order_id
                """
            ).fetchall()
            if not tagged:
                return events
            has_cq = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compensation_queue'").fetchone()
            today = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")

            for tr in tagged:
                oid = str(tr["oid"])
                cnt_tagged = int(tr["cnt"] or 0)
                po = conn.execute("SELECT * FROM panel_orders WHERE order_id = ? LIMIT 1", (oid,)).fetchone()
                if not po:
                    continue
                st_low = str(po["status"] or "").lower()
                qty = max(1, int(po["qty"] or 0))
                joins = int(po["joins_total"] or 0)
                remains = int(po["remains"] or 0)
                comp_at = float(po["completed_at"] or 0.0)
                grace_passed = comp_at > 0 and ((now_ts - comp_at) / 60.0) >= self.grace_minutes

                release_n = 0
                reason_tag = ""
                if st_low in ("canceled", "cancelled", "refunded"):
                    release_n = cnt_tagged
                    reason_tag = f"Canceled/Refunded"
                elif "completed" in st_low and grace_passed and joins == 0:
                    release_n = cnt_tagged
                    reason_tag = "0 kirish (Completed)"
                elif "partial" in st_low or ("completed" in st_low and grace_passed and joins < int(qty * 0.85)):
                    shortfall = max(remains, max(0, qty - joins))
                    release_n = min(cnt_tagged, shortfall)
                    reason_tag = f"Partial/kam berish ({joins}/{qty})"

                if release_n <= 0:
                    continue

                rel_rows = conn.execute(
                    """
                    SELECT user_id, status, COALESCE(star_lost, 0) AS star_lost
                    FROM user_joins
                    WHERE pre_renew_order_id = ? AND COALESCE(pre_renewed, 0) = 1
                    ORDER BY pre_renewed_at DESC, joined_ts DESC
                    LIMIT ?
                    """,
                    (oid, release_n),
                ).fetchall()
                if not rel_rows:
                    continue
                rel_uids = [int(x["user_id"]) for x in rel_rows]
                already_lost = sum(
                    1 for x in rel_rows
                    if str(x["status"] or "").lower() == "left" or int(x["star_lost"] or 0) == 1
                )
                ph_u = ",".join("?" for _ in rel_uids)
                conn.execute(
                    f"UPDATE user_joins SET pre_renewed = 0, pre_renew_order_id = '', pre_renewed_at = 0.0 WHERE user_id IN ({ph_u})",
                    tuple(rel_uids),
                )
                if already_lost > 0 and has_cq:
                    conn.execute(
                        "INSERT INTO compensation_queue (date_str, tier_group, qty_needed, qty_filled, source_window, created_ts) VALUES (?, 'prem', ?, 0, ?, ?)",
                        (today, already_lost, f"pre_renew_rollback #{oid} ({reason_tag})", now_ts),
                    )
                msg = (
                    f"↩️ pre_renewed ROLLBACK (Order #{oid}, {reason_tag}): "
                    f"{len(rel_uids)} ta a'zodan belgi yechildi"
                    + (f", {already_lost} ta qoplash navbatiga qaytarildi" if already_lost > 0 else "")
                )
                events.append(msg)
                print(f"[pre_renew_rollback] {msg}", flush=True)
        return events

    # ------------------------------------------------------------------
    # 6. 2x -> 1x DROP QOPLASH VA ADMIN BUYRUQLARI
    # ------------------------------------------------------------------
    def add_drop_compensation_2x(self, left_count: int = 1, live_prem: Optional[int] = None) -> int:
        mult = 1 if (live_prem is not None and int(live_prem) >= self.target_members) else float(os.environ.get("COMP_MULTIPLIER", "") or 2)
        cur = int(self._get_meta("comp_deficit_2x", "0") or 0)
        new_val = cur + math.ceil(int(left_count) * mult)
        self._set_meta("comp_deficit_2x", str(new_val))
        return new_val

    def dispatch_2x_compensation_if_ready(self) -> Optional[Dict[str, Any]]:
        """
        Yagona BIG_5 Auto-Qoplash:
        - compensation_queue (real-time chiqishlar + 27-kun/72h + getChatMember yulduzi o'chganlar)
        - hamda comp_deficit_2x qarzini HAMMASINI to'g'ridan-to'g'ri aktiv BIG_5 panellari orqali qoplaydi!
        """
        deficit_2x = int(self._get_meta("comp_deficit_2x", "0") or 0)
        cq_rows: List[Dict[str, Any]] = []
        cq_pending = 0
        with self._lock, self._connect() as conn:
            has_cq = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='compensation_queue'").fetchone()
            if has_cq:
                cq_rows = [dict(r) for r in conn.execute(
                    "SELECT id, qty_needed, qty_filled FROM compensation_queue WHERE tier_group = 'prem' AND qty_needed > qty_filled ORDER BY id ASC LIMIT 30"
                ).fetchall()]
                cq_pending = sum(max(0, int(r["qty_needed"]) - int(r["qty_filled"])) for r in cq_rows)

        total_need = deficit_2x + cq_pending
        if total_need <= 0:
            return None
        # Navbat kichik bo'lsa ham kutmaydi: tez slotga random 1,500–3,000 ketadi (limit/slot tanlash drip tick ichida)
        res = self.dispatch_big5_drip_tick(is_compensation=True)
        if res and res.get("ok"):
            filled = int(res["qty"])
            # Avval compensation_queue dagi (eski panellardan chiqqan/27-kun/yulduzi o'chgan) navbatni yopamiz
            left_to_credit = filled
            if cq_rows and left_to_credit > 0:
                with self._lock, self._connect() as conn:
                    for r in cq_rows:
                        if left_to_credit <= 0:
                            break
                        gap = max(0, int(r["qty_needed"]) - int(r["qty_filled"]))
                        add = min(gap, left_to_credit)
                        if add > 0:
                            conn.execute("UPDATE compensation_queue SET qty_filled = qty_filled + ? WHERE id = ?", (add, int(r["id"])))
                            left_to_credit -= add
            if left_to_credit > 0 and deficit_2x > 0:
                self._set_meta("comp_deficit_2x", str(max(0, deficit_2x - left_to_credit)))
        return res

    def handle_admin_command(self, cmd: str, args: List[str]) -> Optional[str]:
        if cmd == "/unpause":
            if not args:
                return "Foydalanish: /unpause <panel_yoki_slot_id> (masalan: /unpause spiderpanel yoki /unpause spiderpanel:167)"
            target = args[0].strip().lower()
            cnt = 0
            with self._lock, self._connect() as conn:
                for sid, slot in self.slots.items():
                    if target in (sid.lower(), slot.panel_key.lower(), str(slot.service_id)):
                        conn.execute("UPDATE big5_service_state SET status='ACTIVE', quarantine_reason='', consecutive_warn=0 WHERE slot_id=?", (sid,))
                        cnt += 1
            return f"✅ {cnt} ta servis karantindan chiqarildi ({target})." if cnt else f"❌ '{target}' topilmadi."

        if cmd == "/set_target":
            if not args or not args[0].isdigit():
                return f"Joriy maqsad: {self.target_members:,}. O'zgartirish: /set_target 900000"
            self.target_members = max(10000, int(args[0]))
            self._set_meta("target_members", str(self.target_members))
            return f"✅ Yangi maqsad o'rnatildi: {self.target_members:,} ta a'zo."

        if cmd == "/set_budget":
            if not args:
                return f"Joriy kunlik byudjet: ${self.daily_budget_usd:.2f}. O'zgartirish: /set_budget 200"
            try:
                self.daily_budget_usd = max(5.0, float(args[0]))
                self._set_meta("daily_budget_usd", str(self.daily_budget_usd))
                return f"✅ Yangi kunlik byudjet: ${self.daily_budget_usd:.2f}/kun."
            except Exception:
                return "❌ Noto'g'ri raqam."

        if cmd == "/pause_all":
            self.autopilot_enabled = False
            self._set_meta("autopilot_enabled", "0")
            return "⏸️ BIG_5 avtopilot to'liq PAUZA qilindi (/resume_all bilan davom ettiring)."

        if cmd == "/resume_all":
            self.autopilot_enabled = True
            self._set_meta("autopilot_enabled", "1")
            return "▶️ BIG_5 avtopilot qayta FAOL holatga o'tdi!"

        return None

    def format_legacy_365d_block(self) -> str:
        tr365 = self.compute_365d_tracker()
        leg_views_active = self.has_active_legacy_views_drain()
        conv_line = (
            "♻️ Eski panellar views/click drain qilmoqda (7Panel #4473 & WhaleSmm #480 dublikatsiz kutishda)"
            if leg_views_active
            else "🟢 7Panel #4473 & WhaleSmm #480 konversiya views/reactions faol"
        )
        leg_lines: List[str] = []
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT display_name, status, last_balance_usd, note FROM legacy_panel_state ORDER BY last_balance_usd DESC"
            ).fetchall()
            for r in rows:
                leg_lines.append(
                    f"• {r['display_name']} [{r['status']}]: ${float(r['last_balance_usd'] or 0.0):.2f} ({r['note'] or '-'})"
                )
        lines = [
            f"🛡️ 365D TRACKER (Maqsad: {tr365['target_365d']:,}):",
            f"• Real kirgan (365D): {tr365['joined_365d']:,} / {tr365['target_365d']:,} | Qoldi: {tr365['remaining_365d']:,} | Zakaz: {tr365['ordered_365d']:,} | Sarf: ${tr365['spent_usd_365d']:.2f}",
            f"• Eski panellar 365D zaxirasi: ${tr365['legacy_365d_balance_usd']:.2f} (~{tr365['est_legacy_365d_capacity']:,} ta) | Asosiy panellardan kerak qism: ~{tr365['shortfall_after_legacy']:,} ta",
            f"• Konversiya (Views/Click): {conv_line}",
        ]
        if leg_lines:
            lines.append("")
            lines.append("📦 ESKI PANELLAR DRAIN HOLATI:")
            lines.extend(leg_lines)
        return "\n".join(lines)

    def format_status_block(self, live_members: Optional[int] = None) -> str:
        bm = self.compute_blended_metrics()
        fo = self.get_failover_status()
        tr365 = self.compute_365d_tracker()
        leg_views_active = self.has_active_legacy_views_drain()
        hr_qty, _ = self._recent_ordered_qty(1.0)
        day_qty, day_usd = self._recent_ordered_qty(24.0)
        cur_m = live_members or 0
        rem_500k = max(0, 500_000 - cur_m)
        rem_900k = max(0, self.target_members - cur_m)
        pace_day = max(day_qty, hr_qty * 24)
        eta_500 = f"~{rem_500k / pace_day:.1f} kun" if pace_day > 0 else "hisoblanmoqda"
        eta_900 = f"~{rem_900k / pace_day:.1f} kun" if pace_day > 0 else "hisoblanmoqda"
        total_slots = len(self.slots)
        fo_line = (
            f"⚡ 2× FAILOVER FAOL ({fo['effective_multiplier']}×) | Sog'lom: {len(fo['healthy_slots'])}/{total_slots} | To'xtagan: {len(fo['stopped_slots'])}"
            if fo["failover_active"]
            else f"🟢 Barcha {total_slots}/{total_slots} BIG_5 teng maromda (STRICT_BALANCED_5_PANEL)"
        )
        conv_line = (
            "♻️ Eski panellar views/click drain qilmoqda (7Panel #4473 & WhaleSmm #480 dublikatsiz kutishda)"
            if leg_views_active
            else "🟢 7Panel #4473 & WhaleSmm #480 konversiya views/reactions faol"
        )
        return "\n".join([
            f"🚀 BIG_5 AVTOPILOT — STRICT_BALANCED_5_PANEL ({'▶️ FAOL' if self.autopilot_enabled else '⏸️ PAUZA'} | {'🧪 DRY_RUN' if self.dry_run else '🟢 LIVE'}):",
            f"• Blended $/1K (faqat hisobot): nominal ${bm['nominal_paid_1k']:.3f} | real ${bm['real_joined_1k']:.3f} | nazariy ${bm['est_weighted_blended_1k']:.3f}",
            f"• Tomchilab tezlik: {hr_qty:,}/soat | {day_qty:,}/kun (${day_usd:.2f} / ${self.daily_budget_usd:.2f})",
            f"• Reja: 500K gacha {rem_500k:,} ({eta_500}) | {self.target_members:,} gacha {rem_900k:,} ({eta_900})",
            f"• Failover: {fo_line}",
            f"• Yagona Auto-Qoplash navbati (drop + 27-kun/72h + yulduz o'chgan -> BIG_5): {self.get_unified_comp_queue_pending():,} ta",
            "",
            f"🛡️ 365D TRACKER (Maqsad: {tr365['target_365d']:,}):",
            f"• Real kirgan (365D): {tr365['joined_365d']:,} / {tr365['target_365d']:,} | Qoldi: {tr365['remaining_365d']:,} | Zakaz: {tr365['ordered_365d']:,} | Sarf: ${tr365['spent_usd_365d']:.2f}",
            f"• Eski panellar 365D zaxirasi: ${tr365['legacy_365d_balance_usd']:.2f} (~{tr365['est_legacy_365d_capacity']:,} ta) | Asosiy panellardan kerak qism: ~{tr365['shortfall_after_legacy']:,} ta",
            f"• Konversiya (Views/Click): {conv_line}",
        ])
