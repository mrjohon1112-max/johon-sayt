import json
import math
import os
import random
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from competitor_spy import CompetitorSpy
from micro_drip import corridor_multiplier, split_into_micro_drips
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

    def send(self, text: str) -> None:
        if self.chat_id:
            self._call("sendMessage", {"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True})

    def get_members(self) -> Optional[int]:
        if not self.group_id:
            return None
        res = self._call("getChatMemberCount", {"chat_id": self.group_id})
        if res.get("ok") and "result" in res:
            return int(res["result"])
        return None


class FailoverAutopilot16:
    """
    16 ta ferma bilan uzluksiz Failover (Zaxira) Avtopilot:
    - Bitta ferma to'xtasa/xato bersa/balansi tugasa -> 0.1 soniyada keyingi zaxira fermaga o'tadi.
    - 48h pishish + 72h oldindan o'rin yopish + 200K+ silliq koridor + Qalqon Radari.
    - 24/7 hech qachon to'xtamasdan aylanadi.
    """

    RAMP_SCHEDULE = [
        (1, 3,   8500,  10000, 1000, 8000,  ("45d", "30d", "base_365d", "search_click", "views")),
        (4, 10,  24000, 18000, 3000, 22000, ("45d", "30d", "base_365d", "search_click", "views")),
        (11, 14, 38000, 20000, 4500, 32000, ("45d", "30d", "20d", "base_365d", "search_click", "views")),
        (15, 18, 52000, 15000, 6000, 42000, ("45d", "30d", "20d", "15d", "base_365d", "search_click", "views")),
        (19, 20, 20000, 5000,  6500, 45000, ("45d", "30d", "search_click", "views")),
    ]
    MONOPOLY_DAILY = (24000, 3500, 5500, 38000, ("45d", "30d", "base_365d", "search_click", "views"))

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
            # Safe migration for existing DBs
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
        Eng arzon 2-3 ta asosiy fermaga yukni bo'ladi; birortasi xato bersa yoki balansi tugasa
        darhol keyingi ZAXIRA fermaga o'tib qolgan miqdorni to'liq urib yuboradi!
        """
        logs: List[str] = []
        failover_notes: List[str] = []
        spent = 0.0
        dispatched_total = 0

        # Narx himoyasi: avval eng arzon PRIMARY ($0.98-$1.20/1K), keyin FAILOVER ($2.50-$4.00/1K)
        ready: List[tuple[Dict[str, Any], int]] = []
        for s in sorted(
            candidates,
            key=lambda x: (0 if x.get("role") == "PRIMARY" else 1, float(x["rate_per_1k"])),
        ):
            cd = conn.execute("SELECT cooldown_until_ts FROM farm_cooldowns WHERE farm_id = ?", (s["farm_id"],)).fetchone()
            if cd and float(cd["cooldown_until_ts"]) > now_ts:
                continue
            used = int(conn.execute("SELECT COALESCE(SUM(quantity), 0) AS c FROM failover_orders WHERE farm_id = ?", (s["farm_id"],)).fetchone()["c"])
            rem_cap = max(0, int(s["max_cap_per_link"]) - used)
            if rem_cap >= int(s.get("min_qty", 10)):
                ready.append((s, rem_cap))

        if not ready or needed_qty <= 0:
            return logs, failover_notes, spent, dispatched_total

        # Bir vaqtning o'zida eng arzon 3 ta asosiy fermaga bo'lamiz, qolganlari ZAXIRA zanjirida turadi
        primary_count = min(3, len(ready))
        qty_left = needed_qty

        for idx, (slot, rem_cap) in enumerate(ready):
            if qty_left < int(slot.get("min_qty", 10)) or (remaining_budget - spent) <= 0.05:
                break

            if idx < primary_count:
                share = math.ceil(qty_left / (primary_count - idx))
            else:
                # Zaxira fermaga o'tildi!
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
                spent += est_cost
                dispatched_total += qty
                qty_left -= qty
                tag = "ZAXIRA" if idx >= primary_count else "ASOSIY"
                logs.append(f"• ✅ [{tag}] {slot['name']} (ID {slot['service_id']}): {qty} ta -> #{oid} (${est_cost:.3f})")
            else:
                err = str(res.get("error", "API xatosi"))
                # Xato bergan fermani 2 soat pauzaga olib, qolgan qty_left ni keyingi zaxira fermaga qoldiramiz!
                self._put_farm_on_cooldown(conn, slot["farm_id"], 120, err)
                failover_notes.append(f"⚡ {slot['name']} to'xtadi ({err}) -> Keyingi zaxira fermaga o'tkazildi!")

        return logs, failover_notes, spent, dispatched_total

    def run_cycle(
        self,
        manual_members: Optional[int] = None,
        detected_rank: Optional[int] = None,
        views_spike_ratio: float = 1.0,
        dry_run: bool = False,
    ) -> str:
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

            # 2-3x Kuchaytirilgan Qalqon Radari + External Pressure Index + Lockdown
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

            # 200K+ S-egri koridor (180K-235K: 0.80x->1.00x, 235K+: 1.00x->1.15x)
            corridor_mult, corridor_stage = corridor_multiplier(members_now)

            day_num = max(1, int((now_ts - float(st["started_ts"])) / 86400.0) + 1)
            if bool(st["monopoly_mode"]) or day_num > 20:
                d_prem, d_base, d_click, d_views, allowed = self.MONOPOLY_DAILY
            else:
                d_prem, d_base, d_click, d_views, allowed = self.MONOPOLY_DAILY
                for d1, d2, p_d, b_d, c_d, v_d, tiers in self.RAMP_SCHEDULE:
                    if d1 <= day_num <= d2:
                        d_prem, d_base, d_click, d_views, allowed = p_d, b_d, c_d, v_d, tiers
                        break

            if not bool(st["short_waves_on"]):
                allowed = tuple(t for t in allowed if t not in ("20d", "15d"))

            # 1 tagacha aniqlikda Premium hisob: pishgan (48h+), pishayotgan (<48h), 72h tugaydigan
            ripe_prem = int(conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS s FROM failover_orders WHERE is_premium = 1 AND ripen_ts <= ? AND expires_ts > ?",
                (now_ts, now_ts),
            ).fetchone()["s"])
            ripening_48h = int(conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS s FROM failover_orders WHERE is_premium = 1 AND ripen_ts > ? AND expires_ts > ?",
                (now_ts, now_ts),
            ).fetchone()["s"])
            exp_72h = int(conn.execute(
                "SELECT COALESCE(SUM(quantity), 0) AS s FROM failover_orders WHERE is_premium = 1 AND expires_ts > ? AND expires_ts <= ?",
                (now_ts, now_ts + 72 * 3600),
            ).fetchone()["s"])

            spent_today = float(conn.execute(
                "SELECT COALESCE(SUM(cost_usd), 0.0) AS s FROM failover_orders WHERE date_str = ?",
                (today,),
            ).fetchone()["s"])
            rem_budget = max(0.0, self.daily_budget_usd - spent_today)

            eff_mult = round(max(shield_mult, comp_boost) * corridor_mult, 3)
            h_prem = round((max(d_prem / 24.0, (exp_72h / 72.0) * 1.05) * eff_mult) + ev.comp_qty)
            h_base = round((d_base / 24.0) * eff_mult)
            h_click = round((d_click / 24.0) * max(1.0, shield_mult))
            h_views = round((d_views / 24.0) * max(1.0, shield_mult))

            # Tomchilab urish (Micro-Drip): soatlik hajmni 4-5 ta porsiyaga bo'lib 12-18 daqiqada uradi
            prem_drips = split_into_micro_drips(h_prem)
            first_prem_qty = prem_drips[0]["quantity"] if prem_drips else h_prem

            all_logs: List[str] = []
            all_failovers: List[str] = status_alerts
            hour_spent = 0.0
            exp_gain_next = 0

            if not dry_run:
                groups = [
                    ("prem", [s for s in slots if s["tier"] in ("45d", "30d", "20d", "15d") and s["tier"] in allowed], first_prem_qty, 1),
                    ("base", [s for s in slots if s["tier"] == "base_365d" and "base_365d" in allowed], max(1, round(h_base / max(1, len(prem_drips)))), 0),
                    ("click", [s for s in slots if s["tier"] == "search_click" and "search_click" in allowed], max(1, round(h_click / max(1, len(prem_drips)))), 0),
                    ("views", [s for s in slots if s["tier"] == "views" and "views" in allowed], max(1, round(h_views / max(1, len(prem_drips)))), 0),
                ]

                for gname, cands, target_q, is_p in groups:
                    if target_q <= 0 or (rem_budget - hour_spent) <= 0.05:
                        continue
                    lgs, fvs, sp, disp = self._dispatch_with_failover(
                        conn, cands, target_q, rem_budget - hour_spent, now_ts, t_str, today, is_p
                    )
                    all_logs.extend(lgs)
                    all_failovers.extend(fvs)
                    hour_spent += sp
                    if gname in ("prem", "base"):
                        exp_gain_next += disp

                conn.execute(
                    """
                    UPDATE autopilot_state
                    SET shield_until_ts = ?, shield_mult = ?, shield_reason = ?,
                        last_members = ?, last_expected_gain = ?, current_rank = ?,
                        lockdown_active = ?, last_epi = ?
                    WHERE id = 1
                    """,
                    (shield_until, shield_mult, shield_reason, members_now, exp_gain_next, rank_now, lockdown_active, ev.external_pressure_index),
                )

        shield_txt = f"🚨 QALQON ({shield_mult:.2f}x | EPI: {ev.external_pressure_index:.1f}/10): {shield_reason}" if shield_active else f"🛡️ Qalqon: Tinch (EPI: {ev.external_pressure_index:.1f}/10)"
        drip_summary = " -> ".join(f"+{d['delay_min']}m: {d['quantity']}" for d in prem_drips)
        return "\n".join([
            "⚙️ 20-FERMALI ZAXIRA (FAILOVER) + MICRO-DRIP AVTOPILOT HISOBOTI",
            f"🕒 Vaqt: {t_str} | {day_num}-kun | {lockdown_note}",
            f"{shield_txt} | Koridor ({corridor_stage}): {corridor_mult:.2f}x | Raqib: {comp_boost:.2f}x ({comp_who})",
            f"👥 A'zolar: {members_now:,} ({delta:+d}) | Pishgan (48h+): {ripe_prem:,} | Pishmoqda: {ripening_48h:,} | 72h tugaydigan: {exp_72h:,}",
            f"💧 Tomchilab urish jadvali (soatlik {h_prem:,} Prem): {drip_summary}",
            "📦 Yuborilgan Buyurtmalar (Asosiy + Zaxira):",
            *(all_logs if all_logs else ["• Buyurtma yuborilmadi (dry_run yoki balans/byudjet tugagan)"]),
            *(["🔄 Avto-Zaxira Almashinuvi:"] + all_failovers if all_failovers else []),
            f"💵 Shu sikl: ${hour_spent:.3f} | Bugun: ${(spent_today + hour_spent):.2f} / ${self.daily_budget_usd:.2f}",
        ])

    def run_forever(self) -> None:
        """24/7 har 12-18 daqiqada tomchilab urish sikli bilan to'xtamasdan ishlaydi."""
        while True:
            try:
                msg = self.run_cycle()
                self.tg.send(msg)
            except Exception as exc:
                self.tg.send(f"⚠️ Avtopilot xatosi: {exc}")
            time.sleep(random.randint(12 * 60, 18 * 60))
