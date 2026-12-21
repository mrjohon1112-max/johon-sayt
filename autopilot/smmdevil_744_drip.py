import json
import os
import sqlite3
import threading
import time
from db_utils import DB_WRITE_LOCK, connect_sqlite
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

TASHKENT_TZ = timezone(timedelta(hours=5))
SMMDEVIL_SERVICE_ID = 744
SMMDEVIL_RATE_PER_1K = 0.4275
DEFAULT_CHUNK_QTY = 750  # 500-1000 oralig'ida xavfsiz porsiya


def _now_tashkent() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _api_post(url: str, key: str, params: Dict[str, Any], timeout: float = 20.0) -> Dict[str, Any]:
    data = urllib.parse.urlencode({"key": key, **params}).encode("utf-8")
    req = urllib.request.Request(
        url.strip(),
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Mozilla/5.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"error": str(exc)}


def _find_smmdevil_creds() -> tuple[str, str]:
    for idx in range(1, 51):
        url = os.environ.get(f"FARM_API_URL_{idx}", "").strip()
        key = os.environ.get(f"FARM_API_KEY_{idx}", "").strip()
        name = os.environ.get(f"FARM_NAME_{idx}", "").strip()
        if "smmdevil" in f"{name} {url}".lower() and url and key:
            return url, key
    return "", ""


class SmmDevil744DripRunner:
    """
    smmdevil.com balansini FAQAT ID 744 (30d Premium, $0.4275/1K) ga
    500-1000 talik kichik porsiyalarda ketma-ket (oldin porsiya Completed bo'lgach) sarflaydi.
    Asosiy avtopilot (LordOfPanels + 1xPanel) ga umuman ta'sir qilmaydi.
    """

    def __init__(self, db_path: str, target_link: str, tg: Any, chunk_qty: int = DEFAULT_CHUNK_QTY) -> None:
        self.db_path = db_path
        self.target_link = target_link.strip()
        self.tg = tg
        self.chunk_qty = max(500, min(1000, int(chunk_qty)))
        self.api_url, self.api_key = _find_smmdevil_creds()
        self._lock = DB_WRITE_LOCK
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS smmdevil_744_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL UNIQUE,
                    service_id INTEGER NOT NULL DEFAULT 744,
                    quantity INTEGER NOT NULL,
                    charge_usd REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'Pending',
                    start_count TEXT NOT NULL DEFAULT '',
                    remains INTEGER NOT NULL DEFAULT 0,
                    delivered INTEGER NOT NULL DEFAULT 0,
                    sent_ts REAL NOT NULL,
                    completed_ts REAL NOT NULL DEFAULT 0.0,
                    sent_tashkent TEXT NOT NULL,
                    report_24h_sent INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS smmdevil_744_meta (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    done_notified INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            if conn.execute("SELECT id FROM smmdevil_744_meta WHERE id = 1").fetchone() is None:
                conn.execute("INSERT INTO smmdevil_744_meta (id, done_notified) VALUES (1, 0)")

    def _get_live_balance(self) -> Optional[float]:
        res = _api_post(self.api_url, self.api_key, {"action": "balance"})
        if isinstance(res, dict) and "balance" in res:
            try:
                return float(res["balance"])
            except Exception:
                return None
        return None

    def _poll_active_chunks(self) -> bool:
        """Faol porsiyalar statusini yangilaydi. Agar hali faol porsiya bo'lsa True qaytaradi."""
        with self._lock, self._connect() as conn:
            active = conn.execute(
                "SELECT * FROM smmdevil_744_chunks WHERE status IN ('Pending', 'In progress', 'Processing') ORDER BY id ASC"
            ).fetchall()

        still_active = False
        for row in active:
            oid = str(row["order_id"])
            qty = int(row["quantity"])
            st = _api_post(self.api_url, self.api_key, {"action": "status", "order": oid})
            if not isinstance(st, dict) or "status" not in st:
                still_active = True
                continue

            new_status = str(st.get("status", row["status"]))
            try:
                remains = int(float(st.get("remains", row["remains"])))
            except Exception:
                remains = int(row["remains"])
            try:
                charge = float(st.get("charge", row["charge_usd"]) or row["charge_usd"])
            except Exception:
                charge = float(row["charge_usd"])
            start_cnt = str(st.get("start_count", row["start_count"]) or "")
            delivered = max(0, qty - remains)
            is_terminal = new_status.lower() in ("completed", "partial", "canceled", "cancelled", "refunded")
            comp_ts = time.time() if (is_terminal and float(row["completed_ts"] or 0) == 0.0) else float(row["completed_ts"] or 0.0)

            with self._lock, self._connect() as conn:
                conn.execute(
                    """
                    UPDATE smmdevil_744_chunks
                    SET status = ?, remains = ?, delivered = ?, charge_usd = ?, start_count = ?, completed_ts = ?
                    WHERE order_id = ?
                    """,
                    (new_status, remains, delivered, charge, start_cnt, comp_ts, oid),
                )

            if is_terminal:
                bal = self._get_live_balance()
                bal_txt = f"${bal:.3f}" if bal is not None else "?"
                elapsed_min = round((time.time() - float(row["sent_ts"])) / 60.0, 1)
                msg = (
                    f"✅ SmmDevil ID 744 — Porsiya #{row['id']} ({new_status})\n"
                    f"• Order #{oid}: yetkazildi {delivered:,}/{qty:,} ta (qoldiq: {remains:,})\n"
                    f"• Xarajat: ${charge:.4f} | Vaqt: {elapsed_min} daq | Qoldiq balans: {bal_txt}"
                )
                print(f"[smmdevil_744] {msg}", flush=True)
                try:
                    self.tg.send(msg)
                except Exception:
                    pass
            else:
                still_active = True

        return still_active

    def _check_24h_summary(self) -> None:
        """24 soat o'tgan yakunlangan porsiyalar bo'yicha 24h nazorat hisoboti yuboradi."""
        cutoff = time.time() - 24 * 3600
        with self._lock, self._connect() as conn:
            due = conn.execute(
                """
                SELECT * FROM smmdevil_744_chunks
                WHERE completed_ts > 0 AND completed_ts <= ? AND report_24h_sent = 0
                ORDER BY id ASC
                """,
                (cutoff,),
            ).fetchall()
            if not due:
                return
            has_ml = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='member_leaves'").fetchone()
            leaves_24h = 0
            prem_leaves_24h = 0
            if has_ml:
                r = conn.execute(
                    "SELECT COUNT(*) AS tot, COALESCE(SUM(is_premium), 0) AS prem FROM member_leaves WHERE left_ts >= ?",
                    (cutoff,),
                ).fetchone()
                if r:
                    leaves_24h = int(r["tot"])
                    prem_leaves_24h = int(r["prem"])
            ids = [int(x["id"]) for x in due]
            conn.execute(
                f"UPDATE smmdevil_744_chunks SET report_24h_sent = 1 WHERE id IN ({','.join('?' for _ in ids)})",
                ids,
            )

        tot_deliv = sum(int(x["delivered"]) for x in due)
        tot_cost = sum(float(x["charge_usd"]) for x in due)
        msg = (
            f"📊 SmmDevil ID 744 — 24 SOATLIK NAZORAT HISOBOTI ({_now_tashkent()})\n"
            f"• 24h o'tgan porsiyalar: {len(due)} ta | Yetkazilgan: {tot_deliv:,} ta (${tot_cost:.3f})\n"
            f"• Guruh bo'yicha oxirgi 24h chiqib ketganlar: {leaves_24h:,} ta (Premium: {prem_leaves_24h:,} ta)\n"
            f"• Batafsil real is_premium holati: /holat va /48h"
        )
        print(f"[smmdevil_744] {msg}", flush=True)
        try:
            self.tg.send(msg)
        except Exception:
            pass

    def _dispatch_next_chunk(self) -> None:
        bal = self._get_live_balance()
        if bal is None:
            print("[smmdevil_744] Balans olinmadi, keyingi siklda qayta tekshiriladi.", flush=True)
            return

        # Nechta ID 744 sotib olish mumkin (0.5% zaxira bilan)
        max_affordable = int((bal * 0.995) / SMMDEVIL_RATE_PER_1K * 1000)
        if max_affordable < 100:
            with self._lock, self._connect() as conn:
                row = conn.execute("SELECT done_notified FROM smmdevil_744_meta WHERE id = 1").fetchone()
                if row and int(row["done_notified"]) == 0:
                    tot = conn.execute(
                        "SELECT COUNT(*) AS cnt, COALESCE(SUM(delivered), 0) AS deliv, COALESCE(SUM(charge_usd), 0) AS cost FROM smmdevil_744_chunks"
                    ).fetchone()
                    conn.execute("UPDATE smmdevil_744_meta SET done_notified = 1 WHERE id = 1")
                    msg = (
                        f"🏁 SmmDevil ID 744 balans to'liq sarflandi ({_now_tashkent()})\n"
                        f"• Jami porsiyalar: {int(tot['cnt'])} ta | Yetkazilgan: {int(tot['deliv']):,} ta | Sarf: ${float(tot['cost']):.3f}\n"
                        f"• Qoldiq balans: ${bal:.4f} (min 100 ta uchun yetarli emas)"
                    )
                    print(f"[smmdevil_744] {msg}", flush=True)
                    try:
                        self.tg.send(msg)
                    except Exception:
                        pass
            return

        qty = self.chunk_qty if max_affordable >= self.chunk_qty else max_affordable
        # 500-1000 oralig'ini saqlash (oxirgi qoldiq <500 bo'lsa min 100 gacha tozalab yuboradi)
        if max_affordable >= 500:
            qty = max(500, min(1000, qty))

        from invite_link_manager import PrivateInviteLinkManager, assert_private_invite_link

        link_mgr = PrivateInviteLinkManager(self.tg, db_path=self.db_path)
        linfo = link_mgr.create_order_link("SD", SMMDEVIL_SERVICE_ID, qty)
        if not linfo:
            print("[smmdevil_744] Private invite link yaratib bo'lmadi — zakaz yuborilmadi.", flush=True)
            return None
        order_link = linfo["invite_link"]
        ok_g, err_g = assert_private_invite_link(order_link, "SmmDevil #744")
        if not ok_g:
            print(f"[smmdevil_744] {err_g}", flush=True)
            return None

        res = _api_post(
            self.api_url,
            self.api_key,
            {
                "action": "add",
                "service": SMMDEVIL_SERVICE_ID,
                "link": order_link,
                "quantity": qty,
            },
        )
        if isinstance(res, dict) and "order" in res:
            oid = str(res["order"])
            link_mgr.rename_order_link(order_link, "SD", SMMDEVIL_SERVICE_ID, oid, qty)
            est_cost = round((qty / 1000.0) * SMMDEVIL_RATE_PER_1K, 4)
            now_ts = time.time()
            now_str = _now_tashkent()
            with self._lock, self._connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO smmdevil_744_chunks
                    (order_id, service_id, quantity, charge_usd, status, remains, delivered, sent_ts, sent_tashkent)
                    VALUES (?, ?, ?, ?, 'Pending', ?, 0, ?, ?)
                    """,
                    (oid, SMMDEVIL_SERVICE_ID, qty, est_cost, qty, now_ts, now_str),
                )
                chunk_no = int(cur.lastrowid or 0)
                conn.execute("UPDATE smmdevil_744_meta SET done_notified = 0 WHERE id = 1")
            bal_after = self._get_live_balance()
            bal_txt = f"${bal_after:.3f}" if bal_after is not None else f"~${max(0.0, bal - est_cost):.3f}"
            msg = (
                f"🚀 SmmDevil ID 744 — Porsiya #{chunk_no} yuborildi ({now_str})\n"
                f"• Order #{oid}: {qty:,} ta Premium (~${est_cost:.4f}, $0.4275/1K)\n"
                f"• Qoldiq balans: {bal_txt} | Keyingi porsiya bu tugagach avtomatik ketadi"
            )
            print(f"[smmdevil_744] {msg}", flush=True)
            try:
                self.tg.send(msg)
            except Exception:
                pass
        else:
            err = res.get("error", "API xato") if isinstance(res, dict) else str(res)
            print(f"[smmdevil_744] Porsiya yuborishda xato: {err}", flush=True)

    def tick(self) -> None:
        if not self.api_url or not self.api_key or not self.target_link:
            return
        has_active = self._poll_active_chunks()
        self._check_24h_summary()
        if not has_active:
            self._dispatch_next_chunk()


def start_smmdevil_744_drip(db_path: str, target_link: str, tg: Any, chunk_qty: int = DEFAULT_CHUNK_QTY) -> None:
    enabled = os.environ.get("SMMDEVIL_744_DRIP_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")
    if not enabled:
        print("[smmdevil_744] SMMDEVIL_744_DRIP_ENABLED=false — o'chirilgan.", flush=True)
        return
    runner = SmmDevil744DripRunner(db_path=db_path, target_link=target_link, tg=tg, chunk_qty=chunk_qty)
    if not runner.api_url or not runner.api_key:
        print("[smmdevil_744] smmdevil.com kaliti topilmadi.", flush=True)
        return

    def _loop() -> None:
        print(f"[smmdevil_744] ID 744 ketma-ket porsiya oqimi ishga tushdi (porsiya={runner.chunk_qty} ta, faqat ID 744).", flush=True)
        while True:
            try:
                runner.tick()
            except Exception as exc:
                print(f"[smmdevil_744] loop xato: {exc}", flush=True)
            time.sleep(300)

    threading.Thread(target=_loop, daemon=True).start()
