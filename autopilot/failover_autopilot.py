import json
import math
import os
import random
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from competitor_spy import CompetitorSpy
from farm_scanner import api_post, load_configured_farms, to_usd
from micro_drip_engine import MicroDripAntiSpamEngine
from shield_radar import ShieldRadar

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


def now_tashkent() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S (Toshkent)")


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

    def add(self, service_id: int, link: str, qty: int) -> Dict[str, Any]:
        return self.post({"action": "add", "service": int(service_id), "link": link, "quantity": int(qty)})

    def status(self, order_id: str) -> Dict[str, Any]:
        return self.post({"action": "status", "order": str(order_id)})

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
            with urllib.request.urlopen(req, timeout=15.0) as r:
                return json.loads(r.read().decode("utf-8", errors="replace"))
        except Exception:
            return {"ok": False}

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


class FailoverAutopilot16:
    """
    20+ Fermali 100% Avtopilot:
    - MicroDripAntiSpamEngine: har soat boshida 4-5 ta tomchiga bo'lib (11-17 daq, ±18%),
      har 60 soniyada pop_due_drops() orqali yuboradi.
    - Cheksiz aylana (Infinite Loop): max_cap_per_link limitida faqat tirik (expires_ts > now)
      buyurtmalar hisoblanadi — 30d/45d muddati tugagan obunachilar o'rniga o'sha arzon Primary
      fermalardan 1M+ dan keyin ham to'xtamasdan o'rin yopib boraveradi.
    - 2M Sig'im Kafolati va Qimmatlashuvdan Himoya: 50% yuklama/sekinlashuvda keyingi arzon
      fermaga o'tadi; $0.98-$1.40/1K Primary har doim $2.50-$4.00/1K Failoverdan ustun.
    - $5.00 Low Balance Watchdog: har 30 daqiqada barcha fermalar balansini tekshiradi (4 soatlik anti-spam).
    - TOP-1 Monopoliya Qulfi (1.15x): 1-o'ringa chiqqanda yoki /rank1 bilan darhol 1.15x va 45d+30d+Click+Views.
    - 2-3x Qalqon Radari (1.40x-1.85x) + setChatPermissions Lockdown + /holat, /rank1, /hujum, /comp.
    """

    LOW_BALANCE_THRESHOLD_USD = 5.00
    BALANCE_ALERT_COOLDOWN_SEC = 4 * 3600  # 4 soat (spam qilmaslik uchun)
    TARGET_TOTAL_CAPACITY = 2_000_000
    TARGET_PREM_CAPACITY = 950_000

    RAMP_ALLOWED_TIERS = [
        (1, 3,   ("45d", "30d", "base_365d", "search_click", "views")),
        (4, 10,  ("45d", "30d", "base_365d", "search_click", "views")),
        (11, 14, ("45d", "30d", "20d", "base_365d", "search_click", "views")),
        (15, 18, ("45d", "30d", "20d", "15d", "base_365d", "search_click", "views")),
        (19, 20, ("45d", "30d", "search_click", "views")),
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
        self._lock = threading.RLock()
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
                    last_epi REAL NOT NULL DEFAULT 0.0
                );

                CREATE TABLE IF NOT EXISTS farm_cooldowns (
                    farm_id TEXT PRIMARY KEY,
                    cooldown_until_ts REAL NOT NULL DEFAULT 0.0,
                    fail_reason TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS balance_alert_log (
                    farm_key TEXT PRIMARY KEY,
                    farm_name TEXT NOT NULL,
                    last_balance_usd REAL NOT NULL DEFAULT 0.0,
                    last_alert_ts REAL NOT NULL DEFAULT 0.0,
                    checked_at TEXT NOT NULL DEFAULT ''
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
                    sent_tashkent TEXT NOT NULL
                );
                """
            )
            if conn.execute("SELECT id FROM autopilot_state WHERE id = 1").fetchone() is None:
                conn.execute(
                    "INSERT INTO autopilot_state (id, started_ts, monopoly_mode, short_waves_on, shield_until_ts, shield_mult, shield_reason, last_members, last_expected_gain, current_rank, lockdown_active, last_epi) VALUES (1, ?, 0, 1, 0.0, 1.0, 'NORMAL', 0, 0, 0, 0, 0.0)",
                    (time.time(),),
                )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(autopilot_state)").fetchall()}
            if "lockdown_active" not in cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN lockdown_active INTEGER NOT NULL DEFAULT 0")
            if "last_epi" not in cols:
                conn.execute("ALTER TABLE autopilot_state ADD COLUMN last_epi REAL NOT NULL DEFAULT 0.0")

    def _load_slots(self) -> List[Dict[str, Any]]:
        if not self.farms_json_path.exists():
            return []
        try:
            data = json.loads(self.farms_json_path.read_text(encoding="utf-8"))
            return [s for s in data if s.get("enabled", True)]
        except Exception:
            return []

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
        """
        Cheksiz aylana (Infinite Loop): max_cap_per_link limitini tekshirganda
        jami tarixiy buyurtmalarni emas, FAQAT hali muddati tugamagan tirik buyurtmalarni (expires_ts > now) hisoblaydi.
        """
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
        """2,000,000 umumiy va 950,000+ Premium sig'im zaxirasini tirik (expires_ts > now) hisobda tekshiradi."""
        all_slots = slots if slots is not None else self._load_slots()
        now_ts = time.time()
        total_cap = 0
        prem_cap = 0
        active_live = 0
        with self._lock, self._connect() as conn:
            for s in all_slots:
                max_c = int(s.get("max_cap_per_link", 0))
                used = self.get_active_farm_usage(conn, s["farm_id"], now_ts)
                avail = max(0, max_c - used)
                active_live += used
                total_cap += avail
                if s.get("tier") in ("45d", "30d", "20d", "15d"):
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
            "ok_2m": total_cap >= self.TARGET_TOTAL_CAPACITY,
            "ok_950k_prem": prem_cap >= self.TARGET_PREM_CAPACITY,
            "warnings": warnings,
        }

    def check_low_balances(self, send_alerts: bool = True) -> Dict[str, Any]:
        """
        $5.00 Low Balance Watchdog:
        - Barcha ulangan fermalar balansini parallel tekshiradi (RUB/EUR -> USD).
        - $5.00 dan past bo'lgan har bir ferma uchun 4 soatda 1 marta Telegram ogohlantirish yuboradi.
        """
        farms = [f for f in load_configured_farms() if f["key"] and not f["key"].startswith("API_KEY_")]
        now_ts = time.time()
        t_str = now_tashkent()

        def _fetch_one(f: Dict[str, str]) -> Dict[str, Any]:
            res = api_post(f["url"], f["key"], {"action": "balance"}, timeout=15.0)
            if isinstance(res, dict) and "balance" in res:
                raw_bal = float(res.get("balance") or 0.0)
                cur = str(res.get("currency") or "USD").upper()
                usd = round(to_usd(raw_bal, cur), 2)
                return {"id": f["id"], "name": f["name"], "ok": True, "usd": usd, "currency": cur, "raw": raw_bal}
            return {"id": f["id"], "name": f["name"], "ok": False, "usd": None, "error": str(res.get("error", "API xato")) if isinstance(res, dict) else "API xato"}

        results: List[Dict[str, Any]] = []
        if farms:
            with ThreadPoolExecutor(max_workers=min(10, len(farms))) as ex:
                futs = [ex.submit(_fetch_one, f) for f in farms]
                for fut in as_completed(futs):
                    results.append(fut.result())
        results.sort(key=lambda x: x["id"])

        low_farms: List[Dict[str, Any]] = []
        alerts_sent: List[str] = []

        with self._lock, self._connect() as conn:
            for r in results:
                if not r["ok"] or r["usd"] is None:
                    continue
                usd = float(r["usd"])
                prev = conn.execute("SELECT last_alert_ts FROM balance_alert_log WHERE farm_key = ?", (r["id"],)).fetchone()
                last_alert_ts = float(prev["last_alert_ts"]) if prev else 0.0

                if usd < self.LOW_BALANCE_THRESHOLD_USD:
                    low_farms.append(r)
                    if send_alerts and (now_ts - last_alert_ts) >= self.BALANCE_ALERT_COOLDOWN_SEC:
                        msg = f"⚠️ DIQQAT: {r['name']} balansi $5.00 dan tushdi (${usd:.2f} qoldi)! Uzluksiz ishlash uchun to'ldiring."
                        alerts_sent.append(msg)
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

        if send_alerts and alerts_sent:
            self.tg.send("\n".join(alerts_sent))

        return {
            "checked": len(results),
            "total_usd": round(sum(float(r["usd"]) for r in results if r["ok"] and r["usd"] is not None), 2),
            "low_farms": low_farms,
            "alerts_sent": alerts_sent,
            "results": results,
        }

    def activate_rank1_lock(self, reason: str = "Qo'lda /rank1 komandasi") -> str:
        """
        TOP-1 Monopoliya Qulfi (MONOPOLY_RANK1_LOCK):
        - Umumiy ushlab turish tezligini 1.15x ga oshiradi
        - 20d/15d qisqa to'lqinlarni o'chirib, barcha oqimni 45d + 30d Premium + Search Click + Post Views ga yo'naltiradi
        """
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE autopilot_state SET monopoly_mode = 1, short_waves_on = 0, current_rank = 1 WHERE id = 1"
            )
        return (
            "👑 TOP-1 MONOPOLIYA QULFI YOQILDI (MONOPOLY_RANK1_LOCK)!\n"
            f"• Sabab: {reason}\n"
            "• Tezlik: avtomatik 1.15x ushlab turish rejimi\n"
            "• Oqim: 20d/15d qisqa to'lqinlar o'chirildi -> 45d + 30d Premium + Global Search Click + Post Views\n"
            "• Himoya: 48h pishish va 72h oldindan o'rin yopish 24/7 faol."
        )

    def activate_manual_shield(self, mult: float = 1.85, hours: int = 12, dry_run: bool = False) -> str:
        """Qo'lda /hujum komandasi orqali Qalqon radarini 1.85x ga ko'tarish va lockdown yoqish."""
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

    def _check_recent_orders_and_trigger_failover(self, conn: sqlite3.Connection, slots: List[Dict[str, Any]]) -> List[str]:
        """Oxirgi buyurtmalarni tekshiradi: Canceled/Partial bo'lsa o'sha fermani 3 soat zaxiraga oladi."""
        slot_map = {s["farm_id"]: s for s in slots}
        rows = conn.execute(
            "SELECT * FROM failover_orders WHERE status NOT IN ('Completed', 'Canceled', 'Refunded') ORDER BY id DESC LIMIT 25"
        ).fetchall()
        alerts: List[str] = []
        for r in rows:
            s = slot_map.get(r["farm_id"])
            if not s:
                continue
            res = SmmFailoverClient(s["api_url"], s["api_key"]).status(r["order_id"])
            if "status" in res:
                new_st = str(res["status"])
                conn.execute("UPDATE failover_orders SET status = ? WHERE id = ?", (new_st, r["id"]))
                if any(k in new_st.lower() for k in ("cancel", "partial", "fail", "error")):
                    self._put_farm_on_cooldown(conn, r["farm_id"], 180, f"Buyurtma #{r['order_id']} -> {new_st}")
                    alerts.append(f"🔄 {r['farm_name']} buyurtmani '{new_st}' qildi -> 3 soat pauzaga olindi, ZAXIRA ferma ishga tushdi!")
        return alerts

    def _dispatch_with_failover(
        self,
        conn: sqlite3.Connection,
        candidates: List[Dict[str, Any]],
        needed_qty: int,
        remaining_budget: float,
        now_ts: float,
        t_str: str,
        today: str,
        is_prem: int,
    ) -> tuple[List[str], List[str], float, int]:
        """
        - Cheksiz aylana (Infinite Loop): max_cap_per_link limitini tekshirganda faqat tirik
          (expires_ts > now) buyurtmalarni hisoblaydi.
        - 2M Anti-Surge Guard: agar ferma tirik limitning 50% dan oshsa yoki oxirgi 1 soatda
          navbatga tiqilgan (>= 4 Pending) bo'lsa, yukni keyingi arzon fermaga o'tkazadi.
        - Narx himoyasi: $0.98-$1.40/1K Primary har doim $2.50-$4.00/1K Failoverdan oldin tanlanadi.
        """
        logs: List[str] = []
        failover_notes: List[str] = []
        spent = 0.0
        dispatched_total = 0

        enriched: List[tuple[tuple[int, int, int, float], Dict[str, Any], int]] = []
        for s in candidates:
            cd = conn.execute("SELECT cooldown_until_ts FROM farm_cooldowns WHERE farm_id = ?", (s["farm_id"],)).fetchone()
            if cd and float(cd["cooldown_until_ts"]) > now_ts:
                continue

            max_cap = max(1, int(s.get("max_cap_per_link", 0)))
            active_used = self.get_active_farm_usage(conn, s["farm_id"], now_ts)
            rem_cap = max(0, max_cap - active_used)
            if rem_cap < int(s.get("min_qty", 10)):
                continue

            # 50% yuklama va soatlik navbat (orders_per_hour) tekshiruvi
            pending_1h = int(conn.execute(
                """
                SELECT COUNT(*) AS c FROM failover_orders
                WHERE farm_id = ? AND sent_ts >= ? AND status IN ('Pending', 'In progress', 'Processing')
                """,
                (s["farm_id"], now_ts - 3600),
            ).fetchone()["c"])
            load_ratio = active_used / float(max_cap)
            congested = 1 if (load_ratio >= 0.50 or pending_1h >= 4) else 0

            rate = float(s["rate_per_1k"])
            is_primary_role = 0 if s.get("role") == "PRIMARY" else 1
            is_cheap_band = 0 if rate <= 1.40 else (1 if rate <= 2.49 else 2)
            sort_key = (is_cheap_band, is_primary_role, congested, rate)
            enriched.append((sort_key, s, rem_cap))

        enriched.sort(key=lambda item: item[0])
        ready: List[tuple[Dict[str, Any], int]] = [(s, rem_cap) for _, s, rem_cap in enriched]

        if not ready or needed_qty <= 0:
            return logs, failover_notes, spent, dispatched_total

        primary_count = min(3, len(ready))
        qty_left = needed_qty

        for idx, (slot, rem_cap) in enumerate(ready):
            if qty_left < int(slot.get("min_qty", 10)) or (remaining_budget - spent) <= 0.05:
                break

            if idx < primary_count:
                share = math.ceil(qty_left / (primary_count - idx))
            else:
                share = qty_left

            jitter_q = max(int(slot.get("min_qty", 10)), round(share * random.uniform(0.88, 1.12)))
            qty = min(qty_left, rem_cap, jitter_q)

            rate = float(slot["rate_per_1k"])
            est_cost = round((qty / 1000.0) * rate, 4)
            if est_cost > (remaining_budget - spent):
                qty = int(((remaining_budget - spent) / rate) * 1000)
                est_cost = round((qty / 1000.0) * rate, 4)
            if qty < int(slot.get("min_qty", 10)):
                continue

            client = SmmFailoverClient(slot["api_url"], slot["api_key"])
            res = client.add(int(slot["service_id"]), self.target_link, qty)

            if "order" in res:
                oid = str(res["order"])
                ripen_ts = now_ts + (48 * 3600 if is_prem else 0)
                dur = int(slot.get("duration_days", 30)) if is_prem else 365
                expires_ts = now_ts + max(1, dur) * 86400
                conn.execute(
                    """
                    INSERT INTO failover_orders (
                        date_str, farm_id, farm_name, tier, service_id, order_id,
                        quantity, is_premium, cost_usd, status, sent_ts, ripen_ts, expires_ts, sent_tashkent
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?, ?)
                    """,
                    (today, slot["farm_id"], slot["name"], slot["tier"], int(slot["service_id"]), oid, qty, is_prem, est_cost, now_ts, ripen_ts, expires_ts, t_str),
                )
                if is_prem:
                    self.drip_engine.record_ripen_batch(
                        order_id=oid,
                        farm_name=slot["name"],
                        tier=slot["tier"],
                        qty=qty,
                        duration_days=dur,
                        farm_id=slot["farm_id"],
                        sent_ts=now_ts,
                    )
                spent += est_cost
                dispatched_total += qty
                qty_left -= qty
                tag = "ZAXIRA" if idx >= primary_count else "ASOSIY"
                logs.append(f"• ✅ [{tag}] {slot['name']} (ID {slot['service_id']}): {qty} ta -> #{oid} (${est_cost:.3f})")
            else:
                err = str(res.get("error", "API xatosi"))
                self._put_farm_on_cooldown(conn, slot["farm_id"], 120, err)
                failover_notes.append(f"⚡ {slot['name']} to'xtadi ({err}) -> Keyingi zaxira fermaga o'tkazildi!")

        return logs, failover_notes, spent, dispatched_total

    def plan_and_schedule_hour(
        self,
        manual_members: Optional[int] = None,
        detected_rank: Optional[int] = None,
        views_spike_ratio: float = 1.0,
        dry_run: bool = False,
    ) -> str:
        """
        Har soat boshida ishlaydi:
        - Qalqon Radari, TOP-1 Monopoliya Qulfi (1.15x), 200K+ koridorini baholaydi
        - schedule_hourly_drops() orqali soatlik hajmni 4-5 ta tomchiga (11-17 daq, ±18%) bo'lib navbatga qo'yadi
        - Telegram bot hisobotida pishgan Premium (48h+), pishayotgan Premium va keyingi tomchilar jadvalini chiqaradi.
        """
        now_ts = time.time()
        t_str = now_tashkent()
        today = today_str()
        slots = self._load_slots()

        live_m = manual_members if (manual_members and manual_members > 0) else self.tg.get_members()
        comp_boost, comp_who = self.comp_spy.get_competitor_boost()

        with self._lock, self._connect() as conn:
            status_alerts = [] if dry_run else self._check_recent_orders_and_trigger_failover(conn, slots)
            st = dict(conn.execute("SELECT * FROM autopilot_state WHERE id = 1").fetchone())

            members_now = int(live_m) if (live_m and live_m > 0) else int(st["last_members"])
            prev_members = int(st["last_members"])
            prev_rank = int(st["current_rank"])
            rank_now = int(detected_rank) if (detected_rank and detected_rank > 0) else prev_rank
            delta = (members_now - prev_members) if prev_members > 0 else 0

            # Avtomatik TOP-1 Monopoliya Qulfi
            monopoly_locked = bool(st["monopoly_mode"])
            short_waves_on = bool(st["short_waves_on"])
            rank1_note = ""
            if rank_now == 1 and not monopoly_locked:
                monopoly_locked = True
                short_waves_on = False
                rank1_note = "👑 1-O'RINGA CHIQILDI! MONOPOLY_RANK1_LOCK (1.15x) avtomatik yoqildi!"

            ev = self.shield.evaluate(
                delta=delta,
                prev_members=prev_members,
                last_expected_gain=int(st["last_expected_gain"]),
                prev_rank=prev_rank,
                rank_now=rank_now,
                views_spike_ratio=views_spike_ratio,
                competitor_boost=comp_boost,
            )

            shield_until = float(st["shield_until_ts"])
            shield_mult = float(st["shield_mult"])
            shield_reason = str(st["shield_reason"])
            lockdown_active = int(st.get("lockdown_active", 0))
            lockdown_note = "🔓 Oddiy rejim"

            if ev.active:
                shield_until = max(shield_until, now_ts + 12 * 3600)
                shield_mult = max(shield_mult, ev.multiplier)
                shield_reason = " | ".join(ev.reasons)
                if ev.lockdown_needed and not lockdown_active:
                    self.shield.apply_lockdown(self.tg, dry_run=dry_run)
                    lockdown_active = 1
                    lockdown_note = "🔒 LOCKDOWN YOQILDI (xabar/silka bloklandi)"
                elif lockdown_active:
                    lockdown_note = "🔒 LOCKDOWN FAOL"
            elif shield_until <= now_ts:
                shield_mult = 1.0
                shield_reason = "NORMAL"
                if lockdown_active:
                    self.shield.release_lockdown(self.tg, dry_run=dry_run)
                    lockdown_active = 0
                    lockdown_note = "🔓 LOCKDOWN YECHILDI (guruh ochildi)"

            shield_active = shield_until > now_ts
            eff_shield = max(shield_mult if shield_active else 1.0, comp_boost)
            day_num = max(1, int((now_ts - float(st["started_ts"])) / 86400.0) + 1)

            targets = self.drip_engine.get_hourly_targets(
                day_num=day_num,
                current_members=members_now,
                monopoly_rank1_locked=monopoly_locked,
                shield_mult=eff_shield,
                comp_qty=ev.comp_qty,
            )
            scheduled = self.drip_engine.schedule_hourly_drops(targets)
            ripen_stats = self.drip_engine.get_exact_ripen_stats()
            upcoming = self.drip_engine.get_upcoming_drops(limit=10)
            cap_info = self.get_2m_capacity_summary(slots)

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
                        1 if monopoly_locked else 0,
                        1 if short_waves_on else 0,
                        shield_until,
                        shield_mult,
                        shield_reason,
                        members_now,
                        targets["prem_hourly"] + targets["base_hourly"],
                        rank_now,
                        lockdown_active,
                        ev.external_pressure_index,
                    ),
                )

        prem_drops = [d for d in scheduled if d["tier_group"] == "prem"]
        drop_lines = [
            f"• +{d['in_minutes']:04.1f} daq -> {d['tier_group']}: {d['qty']:,} ta"
            for d in upcoming[:8]
        ] or ["• Navbat bo'sh"]

        shield_txt = f"🚨 QALQON ({eff_shield:.2f}x | EPI: {ev.external_pressure_index:.1f}/10): {shield_reason}" if shield_active else f"🛡️ Qalqon: Tinch (EPI: {ev.external_pressure_index:.1f}/10)"
        monopoly_txt = "👑 MONOPOLY_RANK1_LOCK (1.15x | faqat 45d+30d+Click+Views)" if monopoly_locked else f"📈 {day_num}-kun Ramp rejimi"

        lines = [
            f"💧 SOATLIK TOMCHILAB URISH (MICRO-DRIP) REJASI{' [DRY-RUN]' if dry_run else ''}",
            f"🕒 Vaqt: {t_str} | {lockdown_note}",
            f"{monopoly_txt}",
            *([rank1_note] if rank1_note else []),
            f"{shield_txt} | {targets['zone_label']} | Raqib: {comp_boost:.2f}x ({comp_who})",
            "",
            "🧬 PREMIUM PISHISH HISOBI (1 tagacha aniq):",
            f"• ✅ Pishgan Premium (48h+): {ripen_stats['ripe_48h_plus']:,} ta",
            f"• ⏳ Pishayotgan Premium (<48h): {ripen_stats['ripening_in_progress']:,} ta",
            f"• ♻️ 72 soatda tugaydigan (oldindan yopiladi): {ripen_stats['expiring_72h']:,} ta",
            "",
            f"📦 2M SIG'IM KAFOLATI (Cheksiz aylana / faqat tirik expires_ts > now):",
            f"• Bo'sh umumiy sig'im: {cap_info['total_available_cap']:,} / 2,000,000 | Premium: {cap_info['prem_available_cap']:,} / 950,000",
            *cap_info["warnings"],
            "",
            f"⏱️ KEYINGI TOMCHILAR JADVALI (Prem: {targets['prem_hourly']:,}/soat -> {len(prem_drops)} porsiya, 11-17 daq, ±18%):",
            *drop_lines,
            *(["🔄 Avto-Zaxira Almashinuvi:"] + status_alerts if status_alerts else []),
            f"\n💵 Bugungi sarf: ${spent_today:.2f} / ${self.daily_budget_usd:.2f}",
        ]
        return "\n".join(lines)

    def process_due_drops(self, dry_run: bool = False) -> Optional[str]:
        """Har 60 soniyada pop_due_drops() ni tekshirib, vaqti yetgan tomchilarni darhol uradi."""
        due = self.drip_engine.pop_due_drops()
        if not due:
            return None

        now_ts = time.time()
        t_str = now_tashkent()
        today = today_str()
        slots = self._load_slots()

        if dry_run:
            summary = ", ".join(f"{d['tier_group']}:{d['qty']}" for d in due)
            print(f"[micro_drip][dry_run] Vaqti yetgan {len(due)} ta tomchi simulyatsiya qilindi: {summary}", flush=True)
            return None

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
            rem_budget = max(0.0, self.daily_budget_usd - spent_today)

            for drop in due:
                tg_name = drop["tier_group"]
                qty = int(drop["qty"])
                if qty <= 0 or (rem_budget - spent) <= 0.05:
                    continue

                if tg_name == "prem":
                    cands = [s for s in slots if s["tier"] in ("45d", "30d", "20d", "15d") and s["tier"] in allowed]
                    is_p = 1
                elif tg_name == "base_365d":
                    cands = [s for s in slots if s["tier"] == "base_365d" and "base_365d" in allowed]
                    is_p = 0
                elif tg_name == "search_click":
                    cands = [s for s in slots if s["tier"] == "search_click" and "search_click" in allowed]
                    is_p = 0
                else:
                    cands = [s for s in slots if s["tier"] == "views" and "views" in allowed]
                    is_p = 0

                lgs, fvs, sp, _ = self._dispatch_with_failover(
                    conn, cands, qty, rem_budget - spent, now_ts, t_str, today, is_p
                )
                all_logs.extend(lgs)
                all_failovers.extend(fvs)
                spent += sp

        if not all_logs and not all_failovers:
            return None

        ripen = self.drip_engine.get_exact_ripen_stats()
        upcoming = self.drip_engine.get_upcoming_drops(limit=4)
        next_txt = ", ".join(f"+{u['in_minutes']:.0f}m {u['tier_group']}:{u['qty']}" for u in upcoming) or "keyingi soatda"
        lines = [
            f"💧 TOMCHI YUBORILDI ({t_str})",
            *all_logs,
            *(["🔄 Avto-Zaxira:"] + all_failovers if all_failovers else []),
            f"🧬 Pishgan (48h+): {ripen['ripe_48h_plus']:,} | Pishmoqda: {ripen['ripening_in_progress']:,} | 72h: {ripen['expiring_72h']:,}",
            f"⏭️ Keyingi tomchilar: {next_txt} | Sarf: ${spent:.3f}",
        ]
        return "\n".join(lines)

    def format_holat_report(self, check_balances: bool = True) -> str:
        """/holat komandasi uchun to'liq jonli monitoring hisoboti."""
        slots = self._load_slots()
        cap_info = self.get_2m_capacity_summary(slots)
        ripen = self.drip_engine.get_exact_ripen_stats()
        upcoming = self.drip_engine.get_upcoming_drops(limit=8)
        comp_boost, comp_who = self.comp_spy.get_competitor_boost()
        bal = self.check_low_balances(send_alerts=False) if check_balances else {"checked": 0, "total_usd": 0.0, "low_farms": []}

        with self._lock, self._connect() as conn:
            st = dict(conn.execute("SELECT * FROM autopilot_state WHERE id = 1").fetchone())
            spent_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ?",
                (today_str(),),
            ).fetchone()["s"])

        now_ts = time.time()
        shield_active = float(st["shield_until_ts"]) > now_ts
        shield_line = f"🚨 FAOL ({float(st['shield_mult']):.2f}x | {st['shield_reason']})" if shield_active else "🛡️ Tinch (1.00x)"
        rank1_line = "👑 YOQILGAN (MONOPOLY_RANK1_LOCK 1.15x | 45d+30d+Click+Views)" if bool(st["monopoly_mode"]) else "📈 Ramp rejimi (1-o'ringa chiqish jarayonida)"

        low_lines = [
            f"• ⚠️ {f['name']}: ${f['usd']:.2f} (< $5.00!)"
            for f in bal.get("low_farms", [])
        ] or ["• ✅ Barcha ulangan fermalar balansi $5.00 dan yuqori"]

        drop_lines = [
            f"• +{u['in_minutes']:04.1f} daq -> {u['tier_group']}: {u['qty']:,} ta"
            for u in upcoming
        ] or ["• Navbat bo'sh (keyingi soat boshida to'ldiriladi)"]

        return "\n".join([
            f"📊 JONLI AVTOPILOT HOLATI ({now_tashkent()})",
            f"• TOP-1 Monopoliya Qulfi: {rank1_line}",
            f"• Qalqon Radari: {shield_line} | Raqib: {comp_boost:.2f}x ({comp_who})",
            f"• Bugungi sarf: ${spent_today:.2f} / ${self.daily_budget_usd:.2f}",
            "",
            "🧬 PREMIUM HISOBI:",
            f"• ✅ Pishgan (48h+): {ripen['ripe_48h_plus']:,} ta",
            f"• ⏳ Pishayotgan (<48h): {ripen['ripening_in_progress']:,} ta",
            f"• ♻️ 72 soatda tugaydigan: {ripen['expiring_72h']:,} ta",
            "",
            f"📦 2M SIG'IM (Cheksiz aylana / tirik expires_ts > now):",
            f"• Bo'sh umumiy: {cap_info['total_available_cap']:,} / 2,000,000 | Premium: {cap_info['prem_available_cap']:,} / 950,000",
            "",
            f"💰 BALANSLAR (Jami: ${bal.get('total_usd', 0.0):.2f} | $5.00 Watchdog):",
            *low_lines[:10],
            "",
            "💧 KEYINGI TOMCHILAR JADVALI:",
            *drop_lines,
        ])

    def handle_command(self, text: str, dry_run: bool = False) -> Optional[str]:
        cmd = text.strip().split()[0].lower().split("@")[0] if text.strip() else ""
        if cmd == "/holat":
            return self.format_holat_report(check_balances=True)
        if cmd == "/rank1":
            return self.activate_rank1_lock(reason="Telegram /rank1 komandasi")
        if cmd == "/hujum":
            return self.activate_manual_shield(mult=1.85, hours=12, dry_run=dry_run)
        if cmd == "/comp":
            return self.comp_spy.handle_command(text)
        return None

    def run_forever(self) -> None:
        """
        24/7 asosiy sikl:
        - Har soat boshida schedule_hourly_drops() orqali buyurtmalarni 4-5 ta tomchiga bo'lib navbatga qo'yadi
          va Telegram hisobot yuboradi.
        - Har 60 soniyada pop_due_drops() ni tekshirib, vaqti yetgan tomchilarni yuboradi.
        - Har 30 daqiqada $5.00 Low Balance Watchdog barcha fermalar balansini tekshiradi.
        """
        last_hour_ts = 0.0
        last_bal_ts = 0.0
        while True:
            now_ts = time.time()
            try:
                if (now_ts - last_hour_ts) >= 3600:
                    report = self.plan_and_schedule_hour(dry_run=False)
                    self.tg.send(report)
                    last_hour_ts = now_ts

                drop_msg = self.process_due_drops(dry_run=False)
                if drop_msg:
                    self.tg.send(drop_msg)

                if (now_ts - last_bal_ts) >= 1800:
                    self.check_low_balances(send_alerts=True)
                    last_bal_ts = now_ts
            except Exception as exc:
                self.tg.send(f"⚠️ Avtopilot xatosi: {exc}")
            time.sleep(60)
