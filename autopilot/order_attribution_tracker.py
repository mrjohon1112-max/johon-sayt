import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from db_utils import DB_WRITE_LOCK, connect_sqlite
from invite_link_manager import PrivateInviteLinkManager
from smm_panel_clients import ManagedSmmPanelClient, build_new_panel_clients, resolve_min_qty_dispatch

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


class OrderAttributionTracker:
    """
    1 zakaz = 1 alohida private invite link bo'yicha real kirish/chiqish,
    overlap, is_premium %, FAKE_COMPLETE / LESS_DELIVERY / HIGH_DROP va /proof dalil tizimi.
    """

    def __init__(
        self,
        db_path: str | Path,
        tg: Any,
        clients: Optional[Dict[str, ManagedSmmPanelClient]] = None,
        link_manager: Optional[PrivateInviteLinkManager] = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.tg = tg
        self._lock = DB_WRITE_LOCK
        self.clients: Dict[str, ManagedSmmPanelClient] = clients if clients is not None else build_new_panel_clients()
        self.link_manager = link_manager or PrivateInviteLinkManager(tg, db_path=self.db_path)
        self.dry_run = _env_bool("DRY_RUN", False)
        self.batch_to_min = _env_bool("BATCH_TO_MIN", True)
        self.grace_minutes = max(5, int(os.environ.get("GRACE_MINUTES", "45")))
        self.max_concurrent_per_panel = max(1, int(os.environ.get("MAX_CONCURRENT_ORDERS_PER_PANEL", "1")))
        self.sequential_group_mode = _env_bool("SEQUENTIAL_GROUP_MODE", True)
        self.target_chunk_qty = max(1500, int(os.environ.get("TARGET_CHUNK_QTY", "2000")))
        self._pending_batch_buffer: Dict[str, int] = {}
        self._last_sync_ts: float = 0.0
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS panel_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    panel TEXT NOT NULL,
                    service_id INTEGER NOT NULL,
                    order_id TEXT NOT NULL,
                    invite_link TEXT NOT NULL UNIQUE,
                    link_name TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL,
                    rate_per_1k REAL NOT NULL DEFAULT 0.0,
                    charge REAL NOT NULL DEFAULT 0.0,
                    start_count INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'Pending',
                    remains INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    last_checked_at REAL NOT NULL DEFAULT 0.0,
                    completed_at REAL NOT NULL DEFAULT 0.0,
                    joins_total INTEGER NOT NULL DEFAULT 0,
                    joins_premium INTEGER NOT NULL DEFAULT 0,
                    joins_non_premium INTEGER NOT NULL DEFAULT 0,
                    overlap_joins INTEGER NOT NULL DEFAULT 0,
                    left_total INTEGER NOT NULL DEFAULT 0,
                    left_premium INTEGER NOT NULL DEFAULT 0,
                    missing_qty INTEGER NOT NULL DEFAULT 0,
                    missing_usd REAL NOT NULL DEFAULT 0.0,
                    effective_rate_1k REAL NOT NULL DEFAULT 0.0,
                    alert_state TEXT NOT NULL DEFAULT 'PENDING',
                    refill_eligible INTEGER NOT NULL DEFAULT 1,
                    support_note TEXT NOT NULL DEFAULT '',
                    link_revoked INTEGER NOT NULL DEFAULT 0,
                    alert_sent INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(panel, order_id)
                );

                CREATE TABLE IF NOT EXISTS order_link_members (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    invite_link TEXT NOT NULL,
                    is_premium_on_join INTEGER NOT NULL DEFAULT 0,
                    is_overlap INTEGER NOT NULL DEFAULT 0,
                    joined_at REAL NOT NULL,
                    left_at REAL NOT NULL DEFAULT 0.0,
                    UNIQUE(order_id, user_id)
                );

                CREATE TABLE IF NOT EXISTS unknown_link_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL,
                    is_premium INTEGER NOT NULL DEFAULT 0,
                    event_type TEXT NOT NULL,
                    event_ts REAL NOT NULL
                );
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_panel_orders_link ON panel_orders(invite_link)")
            conn.execute("DELETE FROM panel_orders WHERE order_id LIKE 'DRY_%'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_order_link_members_uid ON order_link_members(user_id)")

    def sync_panels_if_due(self, force: bool = False) -> List[str]:
        """Ishga tushganda va kuniga 1 marta action=services + action=balance sinxronlaydi."""
        now_ts = time.time()
        if not force and (now_ts - self._last_sync_ts) < 24 * 3600:
            return []
        notes: List[str] = []
        for key, client in self.clients.items():
            if not client.is_configured:
                continue
            ok, msg = client.sync_service_meta()
            bal, b_err = client.get_balance()
            bal_str = f"${bal:.2f}" if bal is not None else f"xato ({b_err})"
            state = "FAOL" if client.enabled else "PAUZA (ENABLE=false)"
            line = f"[new_panel_sync] {client.display_name} [{state}] | Balans: {bal_str} | {msg}"
            print(line, flush=True)
            notes.append(line)
        self._last_sync_ts = now_ts
        return notes

    def check_anti_overlap_guards(self, panel_key: str) -> Tuple[bool, str]:
        """
        Anti-overlap himoyasi:
        - MAX_CONCURRENT_ORDERS_PER_PANEL (default 1): panelda aktiv zakaz ketayotganda ustma-ust zakazni bloklaydi.
        - SEQUENTIAL_GROUP_MODE (default true): guruh bo'yicha aktiv zakaz tugaguncha keyingisini ushlab turadi.
        """
        active_sql = "LOWER(status) IN ('pending', 'processing', 'in progress') AND order_id NOT LIKE 'DRY_%'"
        with self._lock, self._connect() as conn:
            p_cnt = int(conn.execute(
                f"SELECT COUNT(*) AS c FROM panel_orders WHERE panel = ? AND {active_sql}",
                (panel_key,),
            ).fetchone()["c"])
            if p_cnt >= self.max_concurrent_per_panel:
                return False, f"PANEL_CONCURRENT_ORDER_ACTIVE: {panel_key} da {p_cnt} ta aktiv zakaz ketmoqda (limit={self.max_concurrent_per_panel})"
            if self.sequential_group_mode:
                g_cnt = int(conn.execute(
                    f"SELECT COUNT(*) AS c FROM panel_orders WHERE {active_sql}"
                ).fetchone()["c"])
                if g_cnt > 0:
                    return False, f"SEQUENTIAL_GROUP_ACTIVE: guruhda {g_cnt} ta aktiv zakaz tugashini kutmoqda"
        return True, ""

    def place_order_with_unique_link(
        self,
        panel_key: str,
        qty: int,
        force_enable: bool = False,
        dry_run: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Har bir zakazdan OLDIN yangi PRIVATE invite link yaratib (1:1), zakaz yuboradi,
        order_id kelgach link nomini SP167_<order_id> / WS2339_<order_id> ga yangilaydi va panel_orders ga saqlaydi.
        """
        client = self.clients.get(panel_key)
        if not client:
            return {"ok": False, "error": f"Noma'lum panel: {panel_key}"}
        if not client.is_configured:
            return {"ok": False, "error": f"{client.display_name} API URL/KEY .env da sozlanmagan"}
        if not force_enable and not client.enabled:
            return {"ok": False, "error": f"{client.display_name} o'chirilgan (ENABLE_{panel_key.upper()}=false)"}

        if not client.meta.get("synced_ok"):
            client.sync_service_meta()

        ok_rate, err_rate = client.check_rate_guard()
        if not ok_rate:
            try:
                if self.tg is not None and hasattr(self.tg, "send"):
                    self.tg.send(f"🚨 TARIF CHEGARASI BLOKI: {err_rate}")
            except Exception:
                pass
            return {"ok": False, "error": err_rate}

        use_dry = self.dry_run if dry_run is None else bool(dry_run)
        if not use_dry:
            ok_ov, err_ov = self.check_anti_overlap_guards(panel_key)
            if not ok_ov:
                return {"ok": False, "error": err_ov}

        min_q = int(client.meta.get("min", 100))
        if int(qty) < min_q:
            return {"ok": False, "error": f"Minimal miqdor himoyasi: {client.display_name} #{client.service_id} min={min_q}, so'ralgan={qty}"}

        # 1. Mutlaqo yangi PRIVATE invite link yaratish (member_limit=None, expire_date=None)
        if use_dry:
            hhmm = datetime.now(TASHKENT_TZ).strftime("%H%M")
            link_info = {
                "invite_link": f"https://t.me/+DRY_{client.short_code}{client.service_id}_{int(time.time())}",
                "link_name": f"{client.short_code}{client.service_id}_{qty}_{hhmm}"[:32],
            }
        else:
            link_info = self.link_manager.create_order_link(
                panel_code=client.short_code,
                service_id=client.service_id,
                qty=int(qty),
            )
        if not link_info:
            return {"ok": False, "error": "Yangi private invite link yaratib bo'lmadi — zakaz yuborilmadi"}

        invite_link = link_info["invite_link"]
        link_name = link_info["link_name"]

        # DB darajasida bitta linkka 2-marta zakaz yuborishni qat'iy taqiqlash
        with self._lock, self._connect() as conn:
            used = conn.execute("SELECT order_id FROM panel_orders WHERE invite_link = ? LIMIT 1", (invite_link,)).fetchone()
            if used:
                return {"ok": False, "error": f"LINK_ALREADY_USED: bu link #{used['order_id']} da ishlatilgan"}

        # 2. Panelga zakaz yuborish
        res = client.add_order(invite_link, int(qty), dry_run=use_dry)
        if "order" not in res:
            err = str(res.get("error", "API xatosi"))
            return {"ok": False, "error": err, "invite_link": invite_link}

        order_id = str(res["order"])
        # 3. Link nomini order_id bilan yangilash (<=32 belgi: SP167_<order_id> / WS2339_<order_id>)
        if use_dry:
            link_name = f"{client.short_code}{client.service_id}_{order_id}"[:32]
        else:
            link_name = self.link_manager.rename_order_link(
                invite_link=invite_link,
                panel_code=client.short_code,
                service_id=client.service_id,
                order_id=order_id,
                qty=int(qty),
            )

        rate = float(client.meta.get("rate", 0.0))
        est_charge = round((int(qty) / 1000.0) * rate, 4)
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO panel_orders (
                    panel, service_id, order_id, invite_link, link_name,
                    qty, rate_per_1k, charge, status, remains, created_at, alert_state, refill_eligible
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, 'PENDING', 1)
                """,
                (
                    client.panel_key,
                    client.service_id,
                    order_id,
                    invite_link,
                    link_name,
                    int(qty),
                    rate,
                    est_charge,
                    int(qty),
                    now_ts,
                ),
            )
        return {
            "ok": True,
            "panel": client.panel_key,
            "display_name": client.display_name,
            "service_id": client.service_id,
            "order_id": order_id,
            "invite_link": invite_link,
            "link_name": link_name,
            "qty": int(qty),
            "rate_per_1k": rate,
            "charge": est_charge,
            "dry_run": use_dry,
        }

    def record_external_panel_order(
        self,
        panel: str,
        service_id: int,
        order_id: str,
        invite_link: str,
        link_name: str,
        qty: int,
        rate_per_1k: float,
        charge: float,
    ) -> None:
        """
        Barcha asosiy panellar (1xPanel, SmmServer, GrowFollows, SmmCloud, CasperSmm, LordOfPanels va b.)
        uchun 1:1 private link zakazini panel_orders jadvaliga yozadi — chat_member kuzatuvi va /proof barchasida ishlaydi!
        """
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO panel_orders (
                    panel, service_id, order_id, invite_link, link_name,
                    qty, rate_per_1k, charge, status, remains, created_at, alert_state, refill_eligible
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, 'PENDING', 1)
                """,
                (
                    str(panel).strip().lower(),
                    int(service_id),
                    str(order_id),
                    str(invite_link),
                    str(link_name),
                    int(qty),
                    float(rate_per_1k),
                    float(charge),
                    int(qty),
                    now_ts,
                ),
            )

    @staticmethod
    def _link_prefix(inv_url: str) -> Tuple[int, str]:
        base = inv_url.rstrip("…").rstrip(".")
        prefix = base if base != inv_url else inv_url + "#"
        return len(prefix), prefix

    def handle_chat_member_update(self, upd: Dict[str, Any]) -> None:
        """
        Telegram chat_member hodisasi orqali:
        - exact invite_link -> exact order_id ni aniqlaydi,
        - (order_id, user_id) UNIQUE qilib yozadi,
        - overlap (oldin boshqa zakazda kirgan user_id) ni belgilaydi,
        - chiqishlarni (left_total, left_premium) 30 kun davomida yangilab boradi.
        """
        cm = upd.get("chat_member")
        if not isinstance(cm, dict):
            return
        old_st = str((cm.get("old_chat_member") or {}).get("status") or "").lower()
        new_cm = cm.get("new_chat_member") or {}
        new_st = str(new_cm.get("status") or "").lower()
        user = new_cm.get("user") or (cm.get("old_chat_member") or {}).get("user") or {}
        try:
            uid = int(user.get("id") or 0)
        except Exception:
            uid = 0
        if uid <= 0:
            return
        is_prem = 1 if bool(user.get("is_premium")) else 0
        inv_obj = cm.get("invite_link") or {}
        inv_url = str(inv_obj.get("invite_link") or "").strip() if isinstance(inv_obj, dict) else ""
        now_ts = time.time()

        # 1. Kirish: left/kicked -> member/restricted
        if old_st in ("left", "kicked") and new_st in ("member", "restricted"):
            with self._lock, self._connect() as conn:
                if not inv_url:
                    conn.execute(
                        "INSERT INTO unknown_link_events (user_id, is_premium, event_type, event_ts) VALUES (?, ?, 'join', ?)",
                        (uid, is_prem, now_ts),
                    )
                    return
                row = conn.execute(
                    "SELECT id, panel, service_id, order_id, link_name, joins_total, joins_premium, joins_non_premium, created_at FROM panel_orders "
                    # doimiy panel linki "link#order_id" ko'rinishida saqlanadi -> eng so'nggi zakazga yoziladi;
                    # boshqa admin yaratgan linkni Telegram "…" bilan qisqartiradi -> boshlanishi bo'yicha moslanadi
                    "WHERE invite_link = ? OR substr(invite_link, 1, ?) = ? ORDER BY (invite_link = ?) DESC, id DESC LIMIT 1",
                    (inv_url, *self._link_prefix(inv_url), inv_url),
                ).fetchone()
                if not row:
                    return
                # 30 kun davomida (Completed bo'lgandan keyin ham) yangilab borish
                if (now_ts - float(row["created_at"])) > 31 * 86400:
                    return
                oid = str(row["order_id"])
                already = conn.execute(
                    "SELECT 1 FROM order_link_members WHERE order_id = ? AND user_id = ?",
                    (oid, uid),
                ).fetchone()
                if already:
                    return
                prior_other = conn.execute(
                    "SELECT 1 FROM order_link_members WHERE user_id = ? AND order_id != ? LIMIT 1",
                    (uid, oid),
                ).fetchone()
                is_overlap = 1 if prior_other else 0
                conn.execute(
                    """
                    INSERT OR IGNORE INTO order_link_members (
                        order_id, user_id, invite_link, is_premium_on_join, is_overlap, joined_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (oid, uid, inv_url, is_prem, is_overlap, now_ts),
                )
                conn.execute(
                    """
                    UPDATE panel_orders
                    SET joins_total = joins_total + 1,
                        joins_premium = joins_premium + ?,
                        joins_non_premium = joins_non_premium + ?,
                        overlap_joins = overlap_joins + ?
                    WHERE id = ?
                    """,
                    (is_prem, 0 if is_prem else 1, is_overlap, int(row["id"])),
                )
                new_tot = int(row["joins_total"] or 0) + 1
                new_prem = int(row["joins_premium"] or 0) + is_prem
                new_non_prem = int(row["joins_non_premium"] or 0) + (0 if is_prem else 1)
                panel_key = str(row["panel"] or "").strip().lower()
                svc_id = int(row["service_id"] or 0)
                lname = str(row["link_name"] or "")

            # REAL-VAQT NON-PREMIUM ALERT SKANER (FAQAT XABAR — slot/zakaz/sozlamaga TEGMAYDI!)
            big5_panels = {"spiderpanel", "smmttop", "whalesmm", "smmmain", "sevenpanel"} | set(self.clients.keys())
            if is_prem == 0 and panel_key in big5_panels and new_non_prem in (1, 5, 20, 50, 100, 250, 500):
                prem_pct = (new_prem / float(max(1, new_tot))) * 100.0
                p_disp = self.clients[panel_key].display_name if panel_key in self.clients else panel_key
                alert_msg = (
                    f"⚠️ BIG_5 NON-PREMIUM ALERT (FAQAT XABAR):\n"
                    f"• Panel: {p_disp} #{svc_id} | Order #{oid}\n"
                    f"• Link: {inv_url}" + (f" ({lname})" if lname else "") + "\n"
                    f"• Kirganlar: Jami {new_tot:,} | ⭐ Premium: {new_prem:,} | 👤 Oddiy: {new_non_prem:,} | Prem: {prem_pct:.1f}%\n"
                    f"• Holat: hech narsa o'zgartirilmadi va bekor qilinmadi."
                )
                try:
                    self.tg.send(alert_msg)
                except Exception:
                    pass
            return

        # 2. Chiqish: -> left/kicked
        if new_st in ("left", "kicked") and old_st not in ("left", "kicked"):
            with self._lock, self._connect() as conn:
                m_row = conn.execute(
                    """
                    SELECT id, order_id, is_premium_on_join, left_at
                    FROM order_link_members
                    WHERE user_id = ? AND left_at = 0.0
                    ORDER BY joined_at DESC LIMIT 1
                    """,
                    (uid,),
                ).fetchone()
                if not m_row:
                    return
                oid = str(m_row["order_id"])
                p_row = conn.execute(
                    "SELECT id, created_at, joins_total, left_total, alert_state FROM panel_orders WHERE order_id = ?",
                    (oid,),
                ).fetchone()
                if not p_row or (now_ts - float(p_row["created_at"])) > 31 * 86400:
                    return
                conn.execute("UPDATE order_link_members SET left_at = ? WHERE id = ?", (now_ts, int(m_row["id"])))
                was_prem = int(m_row["is_premium_on_join"] or is_prem)
                new_left = int(p_row["left_total"]) + 1
                joins_tot = max(1, int(p_row["joins_total"]))
                new_alert = str(p_row["alert_state"])
                if joins_tot >= 10 and (new_left / float(joins_tot)) > 0.05 and new_alert in ("OK", "IN_PROGRESS", "PENDING"):
                    new_alert = "HIGH_DROP"
                conn.execute(
                    """
                    UPDATE panel_orders
                    SET left_total = left_total + 1,
                        left_premium = left_premium + ?,
                        alert_state = ?
                    WHERE id = ?
                    """,
                    (was_prem, new_alert, int(p_row["id"])),
                )

    def evaluate_order_metrics(self, row: Dict[str, Any], now_ts: float) -> Tuple[Dict[str, Any], Optional[str]]:
        """
        Completed + remains==0 bo'lgach GRACE_MINUTES kutib missing_qty, missing_usd,
        effective_rate_1k va FAKE_COMPLETE / LESS_DELIVERY / HIGH_DROP holatini hisoblaydi.
        """
        qty = max(1, int(row["qty"]))
        joins = int(row["joins_total"])
        joins_prem = int(row["joins_premium"])
        left_tot = int(row["left_total"])
        rate = float(row["rate_per_1k"])
        charge = float(row["charge"])
        st = str(row["status"] or "")
        low_st = st.lower()
        remains = int(row["remains"] or 0)
        completed_at = float(row["completed_at"] or 0.0)
        alert_state = str(row["alert_state"] or "PENDING")
        alert_msg: Optional[str] = None

        missing_qty = max(0, qty - joins)
        missing_usd = round((missing_qty / 1000.0) * rate, 4)
        eff_rate = round(charge / (joins / 1000.0), 4) if joins > 0 else 0.0
        prem_pct = (joins_prem / float(joins) * 100.0) if joins > 0 else 0.0

        if "cancel" in low_st:
            alert_state = "CANCELED"
            if not int(row.get("alert_sent") or 0):
                charge_warn = " (⚠️ DIQQAT: charge > 0!)" if charge > 0.001 else " (charge=$0.00 OK)"
                alert_msg = (
                    f"⚠️ CANCELED: {row['panel']} #{row['order_id']} ({row['link_name']})\n"
                    f"• Buyurtma: {qty:,} | Real kirish: {joins:,} | Charge: ${charge:.4f}{charge_warn}"
                )
        elif "partial" in low_st:
            alert_state = "PARTIAL"
            if not int(row.get("alert_sent") or 0):
                alert_msg = (
                    f"⚠️ PARTIAL: {row['panel']} #{row['order_id']} ({row['link_name']})\n"
                    f"• Buyurtma: {qty:,} | Remains: {remains:,} | Real kirish: {joins:,} | Charge: ${charge:.4f}"
                )
        elif "completed" in low_st and remains == 0:
            if completed_at <= 0.0:
                completed_at = now_ts
            waited_min = (now_ts - completed_at) / 60.0
            if waited_min >= self.grace_minutes:
                miss_ratio = missing_qty / float(qty)
                if miss_ratio > 0.05:
                    alert_state = "FAKE_COMPLETE"
                    if not int(row.get("alert_sent") or 0):
                        alert_msg = (
                            f"🚨 FAKE_COMPLETE ({row['panel']} #{row['service_id']}): Order #{row['order_id']}\n"
                            f"• Link: {row['link_name']} | {row['invite_link']}\n"
                            f"• Buyurtma: {qty:,} | Real kirish: {joins:,} (Prem: {prem_pct:.1f}%)\n"
                            f"• Yetishmagan: {missing_qty:,} (${missing_usd:.4f}) | Real 1K: ${eff_rate:.3f}"
                        )
                elif joins >= 10 and (left_tot / float(joins)) > 0.05:
                    alert_state = "HIGH_DROP"
                    if not int(row.get("alert_sent") or 0):
                        drop_pct = (left_tot / float(joins)) * 100.0
                        alert_msg = (
                            f"⚠️ HIGH_DROP ({row['panel']} #{row['order_id']}): {drop_pct:.1f}% ({left_tot}/{joins})\n"
                            f"• Link: {row['link_name']} | {row['invite_link']}"
                        )
                else:
                    alert_state = "OK"
            else:
                alert_state = "IN_PROGRESS"
        else:
            alert_state = "IN_PROGRESS" if ("progress" in low_st or "process" in low_st) else "PENDING"

        updates = {
            "completed_at": completed_at,
            "missing_qty": missing_qty,
            "missing_usd": missing_usd,
            "effective_rate_1k": eff_rate,
            "alert_state": alert_state,
            "alert_sent": 1 if alert_msg else int(row.get("alert_sent") or 0),
        }
        return updates, alert_msg

    def check_panel_orders_status(self) -> List[str]:
        """Faol va 30 kunlik panel_orders holatini batch action=status bilan yangilaydi."""
        now_ts = time.time()
        alerts: List[str] = []
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT * FROM panel_orders
                WHERE created_at >= ?
                  AND (
                      LOWER(status) NOT IN ('completed', 'canceled', 'refunded')
                      OR alert_state IN ('PENDING', 'IN_PROGRESS')
                      OR (alert_state = 'HIGH_DROP' AND alert_sent = 0)
                  )
                ORDER BY (LOWER(status) IN ('pending', 'processing', 'in progress')) DESC, id DESC LIMIT 100
                """,
                (now_ts - 30 * 86400,),
            ).fetchall()]

        by_panel: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            by_panel.setdefault(str(r["panel"]), []).append(r)

        for p_key, p_rows in by_panel.items():
            client = self.clients.get(p_key)
            if not client or not client.is_configured:
                continue
            status_map = client.get_statuses([str(r["order_id"]) for r in p_rows])
            for r in p_rows:
                oid = str(r["order_id"])
                api_st = status_map.get(oid)
                if api_st:
                    r["status"] = str(api_st.get("status") or r["status"])
                    try:
                        r["remains"] = int(float(api_st.get("remains") or 0))
                    except Exception:
                        pass
                    if api_st.get("charge") is not None:
                        try:
                            r["charge"] = round(float(api_st["charge"]), 4)
                        except Exception:
                            pass
                    if api_st.get("start_count") is not None:
                        try:
                            r["start_count"] = int(float(api_st["start_count"]))
                        except Exception:
                            pass
                updates, alert_msg = self.evaluate_order_metrics(r, now_ts)
                with self._lock, self._connect() as conn:
                    conn.execute(
                        """
                        UPDATE panel_orders
                        SET status = ?, remains = ?, charge = ?, start_count = ?,
                            last_checked_at = ?, completed_at = ?, missing_qty = ?,
                            missing_usd = ?, effective_rate_1k = ?, alert_state = ?, alert_sent = ?
                        WHERE id = ?
                        """,
                        (
                            r["status"],
                            int(r["remains"]),
                            float(r["charge"]),
                            int(r["start_count"]),
                            now_ts,
                            float(updates["completed_at"]),
                            int(updates["missing_qty"]),
                            float(updates["missing_usd"]),
                            float(updates["effective_rate_1k"]),
                            str(updates["alert_state"]),
                            int(updates["alert_sent"]),
                            int(r["id"]),
                        ),
                    )
                if alert_msg:
                    alerts.append(alert_msg)
        return alerts

    def link_stats(self, invite_link: str) -> Dict[str, int]:
        """Bitta link bo'yicha (shu linkdagi barcha zakazlar ichida) dublikatsiz kirganlar/Premium/chiqqanlar."""
        base = str(invite_link).split("#", 1)[0]
        with self._lock, self._connect() as conn:
            r = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(p), 0), COALESCE(SUM(l), 0) FROM ("
                "SELECT MAX(is_premium_on_join) p, MIN(left_at) > 0 l FROM order_link_members "
                # boshqa admin linkini Telegram "…" bilan qisqartiradi
                "WHERE instr(?, rtrim(invite_link, '….')) = 1 AND invite_link != '' GROUP BY user_id)",
                (base,),
            ).fetchone()
        return {"joins_total": int(r[0]), "joins_premium": int(r[1]), "left_total": int(r[2])}

    def format_proof_command(self, order_id: str) -> str:
        oid = str(order_id or "").strip().lstrip("#")
        if not oid:
            return "Foydalanish: /proof <order_id>"
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM panel_orders WHERE order_id = ? LIMIT 1", (oid,)).fetchone()
        if not row:
            return f"Order #{oid} panel_orders bazasida topilmadi."
        r = dict(row)
        if str(r["order_id"]).startswith("MANUAL-"):
            s = self.link_stats(r["invite_link"])
            pct = 100.0 * s["joins_premium"] / s["joins_total"] if s["joins_total"] else 0.0
            return "\n".join([
                f"📊 {r['link_name']} | {str(r['invite_link']).split('#', 1)[0]}",
                f"• Kuzatuv boshlangandan beri kirgan: {s['joins_total']:,}",
                f"• ⭐ Real Premium: {s['joins_premium']:,} ({pct:.1f}%)",
                f"• Chiqib ketgan: {s['left_total']:,}",
            ])
        joins = int(r["joins_total"])
        prem_pct = (int(r["joins_premium"]) / float(joins) * 100.0) if joins > 0 else 0.0
        reason = "fake complete" if r["alert_state"] == "FAKE_COMPLETE" else ("refill" if r["alert_state"] == "HIGH_DROP" else "less delivery")
        return "\n".join([
            f"SUPPORT PROOF — {str(r['panel']).upper()} | Service #{r['service_id']} | Order #{r['order_id']}",
            f"Invite link name: {r['link_name']}",
            f"Invite link URL: {r['invite_link']}",
            f"Start count: {int(r['start_count']):,}",
            f"Ordered: {int(r['qty']):,}",
            f"Real joined (via this exact link): {joins:,}",
            f"Premium joined: {int(r['joins_premium']):,} ({prem_pct:.1f}%)",
            f"Overlap: {int(r['overlap_joins']):,}",
            f"Left (30D): {int(r['left_total']):,} (Prem: {int(r['left_premium']):,})",
            f"Missing: {int(r['missing_qty']):,}",
            f"Charge: ${float(r['charge']):.4f} | Missing USD: ${float(r['missing_usd']):.4f}",
            f"Command: {r['order_id']} {reason}",
        ])

    def format_fake_command(self) -> str:
        cutoff = time.time() - 24 * 3600
        with self._lock, self._connect() as conn:
            rows = [dict(r) for r in conn.execute(
                """
                SELECT * FROM panel_orders
                WHERE created_at >= ? AND alert_state IN ('FAKE_COMPLETE', 'LESS_DELIVERY', 'HIGH_DROP')
                ORDER BY panel ASC, id DESC
                """,
                (cutoff,),
            ).fetchall()]
        if not rows:
            return "✅ Oxirgi 24 soatda FAKE_COMPLETE / LESS_DELIVERY / HIGH_DROP zakazlar aniqlanmadi."
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            grouped.setdefault(str(r["panel"]), []).append(r)
        lines = ["🚨 OXIRGI 24 SOATDAGI MUAMMOLI ZAKAZLAR (/proof <order_id> bilan dalil oling):"]
        for p_key, items in grouped.items():
            oids = ", ".join(str(x["order_id"]) for x in items[:25])
            tot_ord = sum(int(x["qty"]) for x in items)
            tot_j = sum(int(x["joins_total"]) for x in items)
            tot_m = sum(int(x["missing_qty"]) for x in items)
            tot_usd = sum(float(x["missing_usd"]) for x in items)
            lines.append(
                f"• {p_key.upper()} ({len(items)} ta): IDs [{oids}] | Ordered: {tot_ord:,} | Joined: {tot_j:,} | Missing: {tot_m:,} (${tot_usd:.3f})"
            )
        return "\n".join(lines)

    def format_newpanels_command(self) -> str:
        lines = ["📡 YANGI PANELLAR HOLATI (1 ZAKAZ = 1 PRIVATE LINK):"]
        with self._lock, self._connect() as conn:
            for key in ("spiderpanel", "whalesmm", "smmttop", "smmmain"):
                c = self.clients.get(key)
                if not c:
                    continue
                bal_str = "sozlanmagan"
                if c.is_configured:
                    bal, _ = c.get_balance()
                    bal_str = f"${bal:.2f}" if bal is not None else (f"${c.last_balance_usd:.2f}" if c.last_balance_usd is not None else "xato")
                st_flag = "🟢 FAOL" if c.is_active else ("🟡 PAUZA (ENABLE=false)" if c.is_configured else "⚪ KALIT YO'Q")
                agg = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS cnt,
                        SUM(CASE WHEN LOWER(status) IN ('pending', 'in progress', 'processing') THEN 1 ELSE 0 END) AS active_cnt,
                        COALESCE(SUM(qty), 0) AS ord_q,
                        COALESCE(SUM(joins_total), 0) AS j_tot,
                        COALESCE(SUM(joins_premium), 0) AS j_prem,
                        COALESCE(SUM(overlap_joins), 0) AS ov_tot,
                        COALESCE(SUM(charge), 0.0) AS ch_tot,
                        AVG(CASE WHEN completed_at > created_at THEN (completed_at - created_at) / 60.0 END) AS avg_min
                    FROM panel_orders WHERE panel = ? AND order_id NOT LIKE 'DRY_%'
                    """,
                    (key,),
                ).fetchone()
                ord_q = int(agg["ord_q"] or 0)
                j_tot = int(agg["j_tot"] or 0)
                j_prem = int(agg["j_prem"] or 0)
                ov_tot = int(agg["ov_tot"] or 0)
                ch_tot = float(agg["ch_tot"] or 0.0)
                prem_pct = (j_prem / float(j_tot) * 100.0) if j_tot > 0 else 0.0
                ov_pct = (ov_tot / float(j_tot) * 100.0) if j_tot > 0 else 0.0
                eff_1k = (ch_tot / (j_tot / 1000.0)) if j_tot > 0 else float(c.meta.get("rate", 0.0))
                avg_m = float(agg["avg_min"]) if agg["avg_min"] is not None else 0.0
                lines.append(
                    f"• {c.display_name} #{c.service_id} [{st_flag}] | Balans: {bal_str} | Min: {c.meta.get('min')} | Rate: ${float(c.meta.get('rate', 0)):.2f}/1K\n"
                    f"  Faol: {int(agg['active_cnt'] or 0)} ta | Ordered/Joined: {ord_q:,}/{j_tot:,} | Prem: {prem_pct:.1f}% | Overlap: {ov_pct:.1f}% | Real 1K: ${eff_1k:.3f} | O'rt. vaqt: {avg_m:.0f} daq"
                )
        return "\n".join(lines)

    def get_service_stats(self, panel: str, service_id: int, hours: float = 24.0) -> Dict[str, Any]:
        """Aniq (panel, service_id) bo'yicha real kirish, is_premium %, yetishmagan va real $/1K ko'rsatkichlari."""
        cutoff = time.time() - hours * 3600
        with self._lock, self._connect() as conn:
            agg = conn.execute(
                """
                SELECT COUNT(*) AS cnt,
                       COALESCE(SUM(qty), 0) AS ord_q,
                       COALESCE(SUM(joins_total), 0) AS j_tot,
                       COALESCE(SUM(joins_premium), 0) AS j_prem,
                       COALESCE(SUM(missing_qty), 0) AS m_tot,
                       COALESCE(SUM(charge), 0.0) AS ch_tot
                FROM panel_orders
                WHERE panel = ? AND service_id = ? AND created_at >= ? AND order_id NOT LIKE 'DRY_%'
                """,
                (str(panel).lower(), int(service_id), cutoff),
            ).fetchone()
        ord_q = int(agg["ord_q"] or 0)
        j_tot = int(agg["j_tot"] or 0)
        j_prem = int(agg["j_prem"] or 0)
        m_tot = int(agg["m_tot"] or 0)
        ch_tot = float(agg["ch_tot"] or 0.0)
        prem_pct = round((j_prem / float(j_tot) * 100.0), 1) if j_tot > 0 else 0.0
        eff_1k = round((ch_tot / (j_tot / 1000.0)), 4) if j_tot > 0 else 0.0
        return {
            "panel": str(panel).lower(),
            "service_id": int(service_id),
            "orders": int(agg["cnt"] or 0),
            "ordered": ord_q,
            "joins_total": j_tot,
            "joins_premium": j_prem,
            "premium_pct": prem_pct,
            "missing_qty": m_tot,
            "charge_usd": round(ch_tot, 4),
            "real_rate_1k": eff_1k,
        }

    def register_panel_client(self, panel_key: str, client: Any, service_id: Optional[int] = None, display_name: str = "") -> None:
        """1-config yangi panel/ID qo'shilganda status polling va hisobotlarga avtomatik ulaydi."""
        pkey = str(panel_key or "").strip().lower()
        if not pkey or client is None:
            return
        if pkey not in self.clients:
            self.clients[pkey] = client
        if not hasattr(self, "registered_service_entries"):
            self.registered_service_entries: List[Tuple[str, int, str, bool]] = []
        if service_id is not None:
            sid = int(service_id)
            if not any(x[0] == pkey and x[1] == sid for x in self.registered_service_entries):
                shared = any(x[0] == pkey for x in self.registered_service_entries)
                self.registered_service_entries.append((pkey, sid, display_name or getattr(client, "display_name", pkey), shared))

    def format_hourly_newpanels_block(self) -> str:
        """SOATLIK ANIQ HISOBOT ga qo'shiladigan qisqa blok (1-config barcha ro'yxatdagi panellar/ID lar)."""
        parts: List[str] = []
        service_entries = list(getattr(self, "registered_service_entries", []) or [])
        if not service_entries:
            service_entries = [
                ("spiderpanel", 167, "SpiderPanel", False),
                ("whalesmm", 2339, "WhaleSmm", False),
                ("whalesmm", 2399, "WhaleSmm", True),
                ("smmttop", 4443, "SmmTTop", False),
                ("smmmain", 1091, "SmmMain", False),
                ("sevenpanel", 21069, "7Panel", False),
            ]
        for key, sid, label, shared_wallet in service_entries:
            c = self.clients.get(key)
            if not c:
                continue
            st = self.get_service_stats(key, sid, hours=24.0)
            if not c.is_configured and st["ordered"] == 0:
                continue
            eff_1k = st["real_rate_1k"] if st["joins_total"] > 0 else float(c.meta.get("rate", 0.0))
            bal_s = "umumiy hamyon" if shared_wallet else (f"${c.last_balance_usd:.2f}" if c.last_balance_usd is not None else "N/A")
            parts.append(
                f"• {label} #{sid}: balans {bal_s} | zakaz {st['ordered']:,} | real {st['joins_total']:,} (Prem {st['premium_pct']:.1f}%) | yetishmagan {st['missing_qty']:,} | real 1K ${eff_1k:.3f}"
            )
        if not parts:
            return ""
        return "🆕 YANGI PANELLAR (1:1 PRIVATE LINK):\n" + "\n".join(parts)

    def handle_test_order_command(self, args: List[str]) -> str:
        """/test_order <spiderpanel|whalesmm|smmttop|smmmain> [qty] — bitta alohida yangi link bilan qo'lda minimal test zakaz."""
        if not args:
            return "Foydalanish: /test_order <spiderpanel|whalesmm|smmttop|smmmain> [qty]"
        p_key = args[0].strip().lower()
        client = self.clients.get(p_key)
        if not client:
            return "Panel faqat spiderpanel, whalesmm, smmttop yoki smmmain bo'lishi kerak."
        if not client.is_configured:
            return f"⚠️ {client.display_name} API kaliti (.env) hali kiritilmagan."
        if not client.meta.get("synced_ok"):
            client.sync_service_meta()
        min_q = int(client.meta.get("min", 500 if p_key == "smmttop" else 100))
        qty = int(args[1]) if (len(args) > 1 and args[1].isdigit()) else min_q
        if qty < min_q:
            return f"⚠️ {client.display_name} #{client.service_id} uchun minimal miqdor {min_q} ta (siz {qty} kiritdingiz)."
        res = self.place_order_with_unique_link(p_key, qty, force_enable=True)
        if not res.get("ok"):
            return f"❌ Test zakaz xatosi ({client.display_name}): {res.get('error')}"
        tag = "🧪 DRY_RUN" if res.get("dry_run") else "✅ REAL"
        return (
            f"{tag} TEST ZAKAZ YUBORILDI — {res['display_name']} #{res['service_id']}\n"
            f"• Order ID: #{res['order_id']} | Miqdor: {res['qty']:,} ta (${res['charge']:.3f})\n"
            f"• Private Link: {res['link_name']} -> {res['invite_link']}"
        )
