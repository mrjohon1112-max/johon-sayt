import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from db_utils import DB_WRITE_LOCK, connect_sqlite
from farm_scanner import load_configured_farms, to_usd
from invite_link_manager import PrivateInviteLinkManager, assert_private_invite_link, panel_short_code
from smm_panel_clients import ManagedSmmPanelClient, mask_secret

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

ADAPTIVE_STEP_LADDER = [500, 1000, 2000, 3000, 5000]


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
        post_fn: Optional[Callable[[str, Dict[str, Any], float], Any]] = None,
    ) -> None:
        self.slot_id = slot_id
        self.panel_key = panel_key
        self.display_name = display_name
        self.short_code = short_code
        self.service_id = int(service_id)
        self.is_high_base = bool(is_high_base)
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
    Zaxira yo'q — BARCHA 5 ta yangi panel (7 ta Service ID) birinchi kundan teng AKTIV!
    - SpiderPanel: #117, #167 (max $4.00/1K)
    - SmmTTop: #4443, #4424 (max $4.00/1K)
    - WhaleSmm: #2339 (max $4.00/1K, processing da link immutable)
    - SmmMain: #1091 (max $4.00/1K)
    - 7Panel: #21069 (HIGH_BASE_NITRO, max $4.60/1K, min 1000, max 400K)
    """
    std_max = float(os.environ.get("MAX_PANEL_RATE_PER_1K", "4.00"))
    high_max = float(os.environ.get("SEVENPANEL_MAX_RATE_PER_1K", "4.60"))

    specs = [
        (
            "spiderpanel", "SpiderPanel", "SP",
            os.environ.get("SPIDERPANEL_API_URL", "https://spiderpanel.com/api/v2"),
            os.environ.get("SPIDERPANEL_API_KEY", ""),
            _parse_int_list(os.environ.get("SPIDERPANEL_SERVICE_IDS", "117,167"), [117, 167]),
            _env_bool("ENABLE_SPIDERPANEL", True),
            std_max, 2.70, 500, 200_000, False, False,
        ),
        (
            "smmttop", "SmmTTop", "ST",
            os.environ.get("SMMTTOP_API_URL", "https://smmttop.com/api/v2"),
            os.environ.get("SMMTTOP_API_KEY", ""),
            _parse_int_list(os.environ.get("SMMTTOP_SERVICE_IDS", "4443,4424"), [4443, 4424]),
            _env_bool("ENABLE_SMMTTOP", True),
            std_max, 2.52, 500, 200_000, False, False,
        ),
        (
            "whalesmm", "WhaleSmm", "WS",
            os.environ.get("WHALESMM_API_URL", "https://whalesmm.com/api/v2"),
            os.environ.get("WHALESMM_API_KEY", ""),
            _parse_int_list(os.environ.get("WHALESMM_SERVICE_IDS", "2339"), [2339]),
            _env_bool("ENABLE_WHALESMM", True),
            std_max, 3.39, 500, 200_000, True, False,
        ),
        (
            "smmmain", "SmmMain", "SM",
            os.environ.get("SMMMAIN_API_URL", "https://smmmain.com/api/v2"),
            os.environ.get("SMMMAIN_API_KEY", ""),
            _parse_int_list(os.environ.get("SMMMAIN_SERVICE_IDS", "1091"), [1091]),
            _env_bool("ENABLE_SMMMAIN", True),
            std_max, 2.99, 100, 100_000, False, False,
        ),
        (
            "sevenpanel", "7Panel", "7P",
            os.environ.get("SEVENPANEL_API_URL", "https://7panel.net/api/v2"),
            os.environ.get("SEVENPANEL_API_KEY", ""),
            _parse_int_list(os.environ.get("SEVENPANEL_SERVICE_IDS", "21069"), [21069]),
            _env_bool("ENABLE_SEVENPANEL", True),
            high_max, 4.50, 1000, 400_000, False, True,
        ),
    ]

    slots: Dict[str, Big5ServiceSlot] = {}
    for pkey, dname, scode, url, key, sids, en, mrate, frate, fmin, fmax, imm, hbase in specs:
        for sid in sids:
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
                post_fn=post_fn,
            )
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
        self.target_members = int(os.environ.get("TARGET_MEMBERS", "900000"))
        self.daily_budget_usd = float(os.environ.get("DAILY_BUDGET_USD", "160.0"))
        self.max_daily_comp_usd = float(os.environ.get("MAX_DAILY_COMP_USD", "120.0"))
        self.target_blended_1k = float(os.environ.get("TARGET_BLENDED_RATE_1K", "3.40"))
        self.failover_mult = float(os.environ.get("FAILOVER_MULTIPLIER", "2.0"))
        self.safe_hourly_cap = int(os.environ.get("SAFE_HOURLY_CAP", "4000"))
        self.safe_daily_cap = int(os.environ.get("SAFE_DAILY_CAP", "76000"))
        self.grace_minutes = int(os.environ.get("GRACE_MINUTES", "40"))
        self.staggered_slot_mode = _env_bool("STAGGERED_SLOT_MODE", True)

        self.panel_balances: Dict[str, float] = {}
        self.conversion_services: Dict[str, Dict[str, Any]] = {}
        self.legacy_panels: Dict[str, Dict[str, Any]] = {}
        self.lordofpanels_choice: Dict[str, Any] = {}
        self.last_slot_dispatch_ts: float = 0.0
        self.last_refund_watch_ts: float = 0.0
        self.last_star_scan_ts: float = 0.0
        self.last_balance_alert_ts: Dict[str, float] = {}
        self.pacing_throttle_mult: float = 1.0
        self.last_star_scan_result: Dict[str, Any] = {}

        self._init_db()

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
                """
            )
            # Runtime sozlamalarni DB dan tiklash (agar admin /set_target yoki /set_budget qilgan bo'lsa)
            for k, attr, cast in [
                ("target_members", "target_members", int),
                ("daily_budget_usd", "daily_budget_usd", float),
                ("autopilot_enabled", "autopilot_enabled", lambda x: x == "1"),
            ]:
                r = conn.execute("SELECT v FROM big5_runtime_meta WHERE k = ?", (k,)).fetchone()
                if r:
                    setattr(self, attr, cast(r["v"]))

            for sid, slot in self.slots.items():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO big5_service_state (
                        slot_id, panel_key, service_id, status, current_chunk_qty, updated_at
                    ) VALUES (?, ?, ?, 'ACTIVE', ?, ?)
                    """,
                    (sid, slot.panel_key, slot.service_id, slot.min_qty, time.time()),
                )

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
    # 3. ESKI PANELLARNI DRAIN_AND_RETIRE + REFUND_WATCH
    # ------------------------------------------------------------------
    def scan_and_drain_legacy_panels(self, execute_orders: bool = True) -> List[Dict[str, Any]]:
        """
        Barcha eski panellarni (1xPanel, GrowFollows, SmmServer, MINI_POOL_165K, LordOfPanels $16.46 va b.)
        tekshiradi: balans >= min_order_cost bo'lsa 1:1 private linkda 30D Premium urib 0 gacha tugatadi,
        aks holda RETIRED_DRAINED qiladi.
        """
        results: List[Dict[str, Any]] = []
        farms = load_configured_farms()
        seen_panels = set()

        for f in farms:
            key = str(f.get("key") or "")
            url = str(f.get("url") or "")
            if not url or not key or key.startswith("API_KEY_"):
                continue
            pkey = _norm_panel_key(f["name"], url)
            if pkey in ("spiderpanel", "smmttop", "whalesmm", "smmmain", "sevenpanel") or pkey in seen_panels:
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

            # LordOfPanels ($16.46, #3938 BLOKDA!) uchun toza 30D Premium qidirish
            chosen_sid = 0
            chosen_rate = 0.0
            chosen_min = 500
            chosen_name = ""
            candidates = LEGACY_DRAIN_SERVICES.get(pkey, [])

            if pkey == "lordofpanels" and bal >= 0.50:
                svc_raw = tmp_client._raw_post({"action": "services"})
                svc_list = svc_raw if isinstance(svc_raw, list) else []
                clean_cands = []
                for item in svc_list:
                    try:
                        sid = int(item.get("service"))
                        rate = float(item.get("rate") or 99.0)
                        mn = int(float(item.get("min") or 100))
                        mx = int(float(item.get("max") or 0))
                    except Exception:
                        continue
                    if (pkey, sid) in BLOCKED_LEGACY_SERVICES:
                        continue
                    nm = str(item.get("name") or "")
                    low = nm.lower()
                    has_refill = bool(item.get("refill")) or "refill" in low or "non drop" in low or "non-drop" in low or "guarantee" in low
                    if "telegram" in low and "premium" in low and ("30" in low or "30d" in low) and rate <= 4.00 and mx >= 10000 and has_refill:
                        clean_cands.append({"service_id": sid, "rate": rate, "min": mn, "max": mx, "name": nm[:80]})
                clean_cands.sort(key=lambda x: x["rate"])
                if clean_cands:
                    best = clean_cands[0]
                    chosen_sid, chosen_rate, chosen_min, chosen_name = best["service_id"], best["rate"], best["min"], best["name"]
                    self.lordofpanels_choice = {"found": True, "chosen": best, "total_candidates": len(clean_cands)}
                else:
                    self.lordofpanels_choice = {"found": False, "balance_usd": bal, "note": "Toza 30D Premium (<=$4/1K, refill/non-drop) topilmadi — pul saqlandi"}
                    self._notify(f"⚠️ LordOfPanels (${bal:.2f}): #3938 blokda, toza 30D Premium (<=$4/1K, refill/non-drop) topilmadi. Pul kuydirilmadi!")
            elif candidates:
                # Birinchi bloklanmagan nomzodning jonli rate/min ini olish
                svc_raw = tmp_client._raw_post({"action": "services"})
                svc_map = {}
                if isinstance(svc_raw, list):
                    for item in svc_raw:
                        try:
                            svc_map[int(item.get("service"))] = item
                        except Exception:
                            pass
                for sid in candidates:
                    if (pkey, sid) in BLOCKED_LEGACY_SERVICES:
                        continue
                    it = svc_map.get(sid)
                    if it:
                        chosen_sid = sid
                        chosen_rate = round(float(it.get("rate") or 1.85), 4)
                        chosen_min = max(1, int(float(it.get("min") or 100)))
                        chosen_name = str(it.get("name") or "")[:60]
                        break

            min_cost = round((chosen_min / 1000.0) * chosen_rate, 4) if (chosen_sid and chosen_rate > 0) else 999.0
            status = "DRAINING" if (chosen_sid and bal >= min_cost) else "RETIRED_DRAINED"
            note = f"#{chosen_sid} (${chosen_rate:.2f}/1K, min {chosen_min}, min_cost ${min_cost:.2f})" if chosen_sid else "mos 30D servis yo'q yoki balans yetarli emas"

            order_placed = None
            if status == "DRAINING" and execute_orders and self.autopilot_enabled and not self.dry_run:
                # Bir vaqtda max 1 aktiv zakaz tekshiruvi
                if not self._has_active_order(pkey, chosen_sid):
                    max_affordable = int((bal / max(0.01, chosen_rate)) * 1000 * 0.98)
                    qty = min(max_affordable, 1000)
                    if qty >= chosen_min:
                        order_placed = self._place_legacy_drain_order(pkey, f["name"], url, key, chosen_sid, chosen_rate, qty)
                        if order_placed and order_placed.get("ok") and pkey == "lordofpanels":
                            self._notify(f"♻️ LordOfPanels (${bal:.2f}) drain: toza 30D Premium #{chosen_sid} ({chosen_name}) tanlandi -> Order #{order_placed['order_id']} ({qty} ta)")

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
                "service_id": chosen_sid, "rate": chosen_rate, "min_qty": chosen_min,
                "min_order_cost": min_cost if chosen_sid else None, "status": status,
                "order_placed": order_placed, "note": note,
            })
        self.last_refund_watch_ts = time.time()
        return results

    def _place_legacy_drain_order(
        self, panel_key: str, display_name: str, api_url: str, api_key: str, service_id: int, rate: float, qty: int
    ) -> Dict[str, Any]:
        p_code = panel_short_code(display_name, api_url)
        link_info = self.panel_tracker.link_manager.create_order_link(p_code, service_id, qty)
        if not link_info:
            return {"ok": False, "error": "private link yaratilmadi"}
        inv_url = link_info["invite_link"]
        ok_l, err_l = assert_private_invite_link(inv_url, f"DRAIN {display_name} #{service_id}")
        if not ok_l:
            self._notify(f"🚨 {err_l}")
            return {"ok": False, "error": err_l}
        c = ManagedSmmPanelClient(panel_key, display_name, p_code, api_url, api_key, service_id, enabled=True, fallback_rate=rate, fallback_min=10, max_rate_per_1k=4.00, post_fn=self._post_fn)
        res = c.add_order(inv_url, qty, dry_run=self.dry_run)
        if "order" not in res:
            return {"ok": False, "error": str(res.get("error", "API xato"))}
        oid = str(res["order"])
        lname = self.panel_tracker.link_manager.rename_order_link(inv_url, p_code, service_id, oid, qty)
        est_chg = round((qty / 1000.0) * rate, 4)
        self.panel_tracker.record_external_panel_order(panel_key, service_id, oid, inv_url, lname, qty, rate, est_chg)
        return {"ok": True, "order_id": oid, "invite_link": inv_url, "link_name": lname, "qty": qty, "charge": est_chg}

    def run_refund_watch_if_due(self) -> List[Dict[str, Any]]:
        """Har 30 daqiqada RETIRED_DRAINED panellarda faqat action=balance tekshiradi; pul qaytsa uyg'otadi."""
        if (time.time() - self.last_refund_watch_ts) < 1800:
            return []
        return self.scan_and_drain_legacy_panels(execute_orders=True)

    # ------------------------------------------------------------------
    # 4. BLENDED PRICE + 2x FAILOVER + DRIP PACING + DISPATCH
    # ------------------------------------------------------------------
    def compute_blended_metrics(self) -> Dict[str, Any]:
        with self._lock, self._connect() as conn:
            r = conn.execute(
                """
                SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(joins_total), 0) AS j,
                       COALESCE(SUM(charge), 0.0) AS ch
                FROM panel_orders
                WHERE panel IN ('spiderpanel', 'smmttop', 'whalesmm', 'smmmain', 'sevenpanel')
                  AND order_id NOT LIKE 'DRY_%'
                  AND LOWER(status) NOT IN ('canceled', 'refunded')
                """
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

    def get_failover_status(self) -> Dict[str, Any]:
        """Qaysi BIG_5 servislari faol, qaysilari to'xtagan va 2x Failover yoqilganmi."""
        healthy: List[str] = []
        stopped: List[Dict[str, str]] = []
        with self._lock, self._connect() as conn:
            st_map = {r["slot_id"]: dict(r) for r in conn.execute("SELECT * FROM big5_service_state").fetchall()}
        for sid, slot in self.slots.items():
            db_st = st_map.get(sid, {})
            st = str(db_st.get("status") or "ACTIVE")
            bal = self.panel_balances.get(slot.panel_key)
            if not slot.client.is_configured:
                stopped.append({"slot_id": sid, "reason": "NO_KEY"})
            elif st != "ACTIVE":
                stopped.append({"slot_id": sid, "reason": f"{st}: {db_st.get('quarantine_reason', '')[:40]}"})
            elif bal is None or bal < slot.min_order_cost:
                stopped.append({"slot_id": sid, "reason": f"LOW_BAL (${bal or 0:.2f} < ${slot.min_order_cost:.2f})"})
            else:
                healthy.append(sid)
        failover_active = (len(stopped) > 0 and len(healthy) > 0)
        mult = min(self.failover_mult, max(1.0, len(self.slots) / float(len(healthy)))) if failover_active else 1.0
        return {
            "healthy_slots": healthy,
            "stopped_slots": stopped,
            "failover_active": failover_active,
            "effective_multiplier": round(mult, 2),
        }

    def _has_active_order(self, panel_key: str, service_id: int) -> bool:
        with self._lock, self._connect() as conn:
            r = conn.execute(
                """
                SELECT 1 FROM panel_orders
                WHERE panel = ? AND service_id = ?
                  AND LOWER(status) IN ('pending', 'processing', 'in progress')
                  AND order_id NOT LIKE 'DRY_%'
                LIMIT 1
                """,
                (panel_key, int(service_id)),
            ).fetchone()
            return r is not None

    def _recent_ordered_qty(self, hours: float) -> Tuple[int, float]:
        cutoff = time.time() - hours * 3600
        with self._lock, self._connect() as conn:
            r = conn.execute(
                """
                SELECT COALESCE(SUM(qty), 0) AS q, COALESCE(SUM(charge), 0.0) AS ch
                FROM panel_orders
                WHERE created_at >= ? AND order_id NOT LIKE 'DRY_%'
                  AND LOWER(status) NOT IN ('canceled', 'refunded')
                """,
                (cutoff,),
            ).fetchone()
            return int(r["q"] or 0), float(r["ch"] or 0.0)

    def _set_slot_status(self, slot_id: str, status: str, reason: str = "") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE big5_service_state SET status = ?, quarantine_reason = ?, updated_at = ? WHERE slot_id = ?",
                (status, reason[:180], time.time(), slot_id),
            )

    def select_next_big5_slot(self) -> Optional[Tuple[Big5ServiceSlot, int, float]]:
        """
        Blended Price Controller + Balance-Aware + 2x Failover + MAX_CONCURRENT_PER_SERVICE=1:
        Eng mos keyingi BIG_5 (panel, service_id) va xavfsiz porsiya (qty) ni tanlaydi.
        """
        fo = self.get_failover_status()
        healthy_ids = fo["healthy_slots"]
        if not healthy_ids:
            return None

        bm = self.compute_blended_metrics()
        cur_blended = bm["nominal_paid_1k"] or bm["est_weighted_blended_1k"]
        cheap_healthy = [sid for sid in healthy_ids if not self.slots[sid].is_high_base]

        with self._lock, self._connect() as conn:
            st_map = {r["slot_id"]: dict(r) for r in conn.execute("SELECT * FROM big5_service_state").fetchall()}

        candidates: List[Tuple[float, Big5ServiceSlot, int]] = []
        for sid in healthy_ids:
            slot = self.slots[sid]
            if self._has_active_order(slot.panel_key, slot.service_id):
                continue
            # Blended price himoyasi: agar arzon panellar sog'lom bo'lsa va joriy blended > $3.40 bo'lsa,
            # 7Panel ($4.50) ga faqat failover holatida to'liq quvvat beramiz
            if slot.is_high_base and cheap_healthy and cur_blended > self.target_blended_1k:
                continue

            bal = self.panel_balances.get(slot.panel_key, 0.0)
            st_row = st_map.get(sid, {})
            base_chunk = max(slot.min_qty, int(st_row.get("current_chunk_qty") or slot.min_qty))
            # 2x Failover + Anti-spam throttle qo'llash
            scaled_qty = int(round(base_chunk * fo["effective_multiplier"] * self.pacing_throttle_mult))
            scaled_qty = max(slot.min_qty, min(scaled_qty, 5000, slot.max_qty))
            max_by_bal = int((bal / max(0.01, slot.rate_per_1k)) * 1000 * 0.96)
            qty = min(scaled_qty, max_by_bal)
            if qty < slot.min_qty:
                continue

            # Prioritet: kamroq narx + oxirgi urilganidan uzoqroq vaqt (tekis rotatsiya)
            age_min = (time.time() - float(st_row.get("last_order_ts") or 0.0)) / 60.0
            score = slot.rate_per_1k - min(age_min / 30.0, 2.0)
            candidates.append((score, slot, qty))

        if not candidates:
            return None
        candidates.sort(key=lambda x: x[0])
        _, chosen_slot, chosen_qty = candidates[0]
        return chosen_slot, chosen_qty, fo["effective_multiplier"]

    def dispatch_big5_drip_tick(self, is_compensation: bool = False, requested_qty: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """
        DRIP_PACING_ENGINE:
        - SAFE_HOURLY_CAP va SAFE_DAILY_CAP hamda kunlik byudjetni tekshiradi
        - STAGGERED_SLOT_MODE: slotlar orasida silliq interval (failover da 2x qisqaradi)
        - 1 zakaz = 1 alohida PRIVATE link + MAX_CONCURRENT_PER_SERVICE=1
        """
        if not self.autopilot_enabled:
            return None
        hr_qty, _ = self._recent_ordered_qty(1.0)
        day_qty, day_usd = self._recent_ordered_qty(24.0)
        eff_hr_cap = int(self.safe_hourly_cap * self.pacing_throttle_mult)
        eff_day_cap = int(self.safe_daily_cap * self.pacing_throttle_mult)

        if hr_qty >= eff_hr_cap or day_qty >= eff_day_cap:
            return None
        if not is_compensation and day_usd >= self.daily_budget_usd:
            return None

        pick = self.select_next_big5_slot()
        if not pick:
            return None
        slot, qty, mult = pick
        if requested_qty is not None:
            qty = max(slot.min_qty, min(int(requested_qty), qty))

        # Staggered slot oraliq (standart 6 daqiqa, 2x failover da 3 daqiqa)
        min_gap_sec = (360.0 / max(1.0, mult)) if self.staggered_slot_mode else 30.0
        if self.last_slot_dispatch_ts > 0 and (time.time() - self.last_slot_dispatch_ts) < min_gap_sec:
            return None

        # 1:1 mutlaqo yangi PRIVATE invite link yaratish
        if self.dry_run:
            hhmm = datetime.now(TASHKENT_TZ).strftime("%H%M")
            inv_url = f"https://t.me/+DRY_{slot.short_code}{slot.service_id}_{int(time.time())}"
            lname = f"{slot.short_code}{slot.service_id}_{qty}_{hhmm}"[:32]
        else:
            link_info = self.panel_tracker.link_manager.create_order_link(slot.short_code, slot.service_id, qty)
            if not link_info:
                return {"ok": False, "error": "private link yaratilmadi"}
            inv_url = link_info["invite_link"]
            lname = link_info["link_name"]

        ok_l, err_l = assert_private_invite_link(inv_url, f"{slot.display_name} #{slot.service_id}")
        if not ok_l:
            self._notify(f"🚨 {err_l}")
            return {"ok": False, "error": err_l}

        res = slot.client.add_order(inv_url, qty, dry_run=self.dry_run)
        if "order" not in res:
            err = str(res.get("error", "API xato"))
            if "balance" in err.lower() or "fund" in err.lower():
                self.panel_balances[slot.panel_key] = 0.0
            return {"ok": False, "panel": slot.display_name, "service_id": slot.service_id, "error": err}

        oid = str(res["order"])
        if self.dry_run:
            lname = f"{slot.short_code}{slot.service_id}_{oid}"[:32]
        else:
            lname = self.panel_tracker.link_manager.rename_order_link(inv_url, slot.short_code, slot.service_id, oid, qty)

        est_chg = round((qty / 1000.0) * slot.rate_per_1k, 4)
        self.panel_tracker.record_external_panel_order(
            slot.panel_key, slot.service_id, oid, inv_url, lname, qty, slot.rate_per_1k, est_chg
        )
        self.last_slot_dispatch_ts = time.time()
        if slot.panel_key in self.panel_balances:
            self.panel_balances[slot.panel_key] = max(0.0, round(self.panel_balances[slot.panel_key] - est_chg, 4))
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE big5_service_state SET last_order_ts = ? WHERE slot_id = ?", (time.time(), slot.slot_id))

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

    # ------------------------------------------------------------------
    # 5. CIRCUIT BREAKER + ADAPTIVE SCALING + TEKIN ACTION=REFILL (>5% DROP)
    # ------------------------------------------------------------------
    def run_circuit_breaker_scaling_and_refill(self) -> List[str]:
        """
        - Completed + 40m grace: <70% -> DARHOL QUARANTINED + /proof; 70–85% -> warn + min; 2-marta <90% -> QUARANTINED
        - STUCK_TIMEOUT: 4h da joins=0 & remains=qty YOKI 8h da <30% -> PAUSED + support xabari
        - Past Premium: joins>=50 & prem/joins <85% -> QUARANTINED
        - Adaptive Scaling: 2 ketma-ket >=92% real joins, >=92% Prem, <=3h -> 500->1000->2000->3000->5000
        - 30D Refill: refill=True servisda >5% drop bo'lsa avval tekin action=refill!
        """
        now_ts = time.time()
        events: List[str] = []
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT * FROM panel_orders
                WHERE panel IN ('spiderpanel', 'smmttop', 'whalesmm', 'smmmain', 'sevenpanel')
                  AND order_id NOT LIKE 'DRY_%'
                  AND created_at >= ?
                ORDER BY id DESC LIMIT 100
                """,
                (now_ts - 30 * 86400,),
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
                self._set_slot_status(sid_key, "QUARANTINED", f"Past Premium: {joins_p}/{joins} ({100*joins_p/joins:.1f}% < 85%)")
                msg = f"🚨 QUARANTINED (Past Premium): {slot.display_name} #{slot.service_id} | Order #{oid}: {100*joins_p/joins:.1f}% < 85%"
                events.append(msg)
                self._notify(msg)
                continue

            # 3) STUCK_TIMEOUT (4h da 0 kirish & remains=qty YOKI 8h da <30%)
            if st_low in ("pending", "processing", "in progress"):
                delivered_ratio = max(0.0, (qty - remains) / float(qty))
                if (age_h >= 4.0 and joins == 0 and remains >= qty) or (age_h >= 8.0 and delivered_ratio < 0.30):
                    self._set_slot_status(sid_key, "PAUSED_STUCK", f"STUCK {age_h:.1f}h (joins={joins}, remains={remains})")
                    msg = (
                        f"⏳ STUCK_TIMEOUT ({slot.display_name} #{slot.service_id}): Order #{oid} ({age_h:.1f} soat)\n"
                        f"Supportga tayyor: Hello support, order #{oid} is stuck ({remains}/{qty} remains). Please speed up or cancel & refund remains."
                    )
                    events.append(msg)
                    self._notify(msg)
                continue

            # 4) Completed + GRACE_MINUTES=40: Circuit Breaker & Adaptive Scaling
            if "completed" in st_low and remains == 0:
                comp_at = float(r["completed_at"] or 0.0)
                if comp_at <= 0 or ((now_ts - comp_at) / 60.0) < self.grace_minutes:
                    continue
                ratio = joins / float(qty)
                prem_ratio = (joins_p / float(joins)) if joins > 0 else 0.0
                dur_h = (comp_at - float(r["created_at"])) / 3600.0 if comp_at > float(r["created_at"]) else 99.0

                with self._lock, self._connect() as conn:
                    st_row = dict(conn.execute("SELECT * FROM big5_service_state WHERE slot_id = ?", (sid_key,)).fetchone())
                    if ratio < 0.70:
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
        return events

    # ------------------------------------------------------------------
    # 6. 2x DROP QOPLASH (100 -> 200) VA ADMIN BUYRUQLARI
    # ------------------------------------------------------------------
    def add_drop_compensation_2x(self, left_count: int = 1) -> int:
        cur = int(self._get_meta("comp_deficit_2x", "0") or 0)
        new_val = cur + (int(left_count) * 2)
        self._set_meta("comp_deficit_2x", str(new_val))
        return new_val

    def dispatch_2x_compensation_if_ready(self) -> Optional[Dict[str, Any]]:
        deficit = int(self._get_meta("comp_deficit_2x", "0") or 0)
        if deficit <= 0:
            return None
        pick = self.select_next_big5_slot()
        if not pick:
            return None
        slot, _, _ = pick
        if deficit < slot.min_qty:
            return None
        # Kunlik MAX_DAILY_COMP_USD himoyasi
        today = datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d")
        spent_key = f"comp_spent_{today}"
        spent_today = float(self._get_meta(spent_key, "0.0") or 0.0)
        if spent_today >= self.max_daily_comp_usd:
            return None
        qty = min(deficit, 1000)
        res = self.dispatch_big5_drip_tick(is_compensation=True, requested_qty=qty)
        if res and res.get("ok"):
            self._set_meta("comp_deficit_2x", str(max(0, deficit - int(res["qty"]))))
            self._set_meta(spent_key, str(round(spent_today + float(res["charge"]), 4)))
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

    def format_status_block(self, live_members: Optional[int] = None) -> str:
        bm = self.compute_blended_metrics()
        fo = self.get_failover_status()
        hr_qty, _ = self._recent_ordered_qty(1.0)
        day_qty, day_usd = self._recent_ordered_qty(24.0)
        cur_m = live_members or 0
        rem_500k = max(0, 500_000 - cur_m)
        rem_900k = max(0, self.target_members - cur_m)
        pace_day = max(day_qty, hr_qty * 24)
        eta_500 = f"~{rem_500k / pace_day:.1f} kun" if pace_day > 0 else "hisoblanmoqda"
        eta_900 = f"~{rem_900k / pace_day:.1f} kun" if pace_day > 0 else "hisoblanmoqda"
        fo_line = (
            f"⚡ 2× FAILOVER FAOL ({fo['effective_multiplier']}×) | Sog'lom: {len(fo['healthy_slots'])}/7 | To'xtagan: {len(fo['stopped_slots'])}"
            if fo["failover_active"]
            else f"🟢 Barcha faol BIG_5 normal ({len(fo['healthy_slots'])}/7 sog'lom)"
        )
        return "\n".join([
            f"🚀 BIG_5 AVTOPILOT ({'▶️ FAOL' if self.autopilot_enabled else '⏸️ PAUZA'} | {'🧪 DRY_RUN' if self.dry_run else '🟢 LIVE'}):",
            f"• Blended $/1K: nominal ${bm['nominal_paid_1k']:.3f} | real ${bm['real_joined_1k']:.3f} | nazariy ${bm['est_weighted_blended_1k']:.3f} (maqsad <=${bm['target_blended_1k']:.2f})",
            f"• Tomchilab tezlik: {hr_qty:,}/soat | {day_qty:,}/kun (${day_usd:.2f} / ${self.daily_budget_usd:.2f})",
            f"• Reja: 500K gacha {rem_500k:,} ({eta_500}) | {self.target_members:,} gacha {rem_900k:,} ({eta_900})",
            f"• Failover: {fo_line}",
            f"• 2× Drop Qoplash qarzi: {self._get_meta('comp_deficit_2x', '0')} ta",
        ])
