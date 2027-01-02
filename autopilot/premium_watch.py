"""Premium a'zolar nazorati: 48h/72h, chiqish, yulduz o'chishi, qoplash hisobi, linklar kesimida hisobot."""
import json
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from db_utils import DB_WRITE_LOCK, connect_sqlite
from member_cleanup import GONE_ERRORS, MemberCleanup, api_check, label as source_label, split_message
import group_purge
import minus_report
import userbot_purge
import analytics
from radar import Radar

TZ = timezone(timedelta(hours=5))
MAIN_LINK = "https://t.me/+yN-ams4BCr84ZDRi"
H48, H72 = 48 * 3600, 72 * 3600
# Telegram statistikasidagi rasmiy "Premium-участники" (botga API orqali berilmaydi, /tg <son> bilan yangilanadi)
TG_PREMIUM_SEED = (423569, datetime(2026, 12, 30, 21, 38, tzinfo=TZ).timestamp())
# doimiy kuzatuvdagi linklar: alohida blok, barcha a'zolar (oddiy + Premium) va bir martalik to'liq skaner
TRACKED_LINKS = {"https://t.me/+o8cL2J-aaBJmMDMy": "🎯 o8cL2J LINK", MAIN_LINK: "⭐ ASOSIY LINK (ID 15553)"}
# SmmRz'da qo'lda berilgan #5904 zakazlar (panel API linklar ro'yxatini bermaydi)
MANUAL_ORDERS = (("1511381", 5904, "https://t.me/+1g5scWmO_JRjOGE6", 5300),
                 ("1511366", 5904, "https://t.me/+8BbLrBDcdsYyNWJi", 2750),
                 ("1511138", 5904, "https://t.me/+sD_EwZuh_fE1NzMy", 9650))


def monitor_only() -> bool:
    return os.environ.get("MONITOR_ONLY", "").strip().lower() in ("1", "true", "yes", "on")


def order_allow() -> set:
    """ORDER_ALLOW="smmrz.com:6674,..." — faqat shu (sayt, service_id) ga zakaz ketadi. Bo'sh bo'lsa cheklov yo'q."""
    return {x.strip().lower() for x in os.environ.get("ORDER_ALLOW", "").split(",") if x.strip()}


def _host(url: str) -> str:
    return (urllib.parse.urlparse(url).hostname or "").lower().removeprefix("www.")


def order_allowed(url: str, service_id: Any = None) -> bool:
    allow = order_allow()
    if not allow:
        return True
    if service_id is None:  # refill: servis raqami yo'q, sayt bo'yicha
        return any(x.split(":")[0] == _host(url) for x in allow)
    return f"{_host(url)}:{service_id}" in allow


def _order_fields(body: bytes) -> Dict[str, str]:
    try:
        data = json.loads(body)
    except Exception:
        data = dict(urllib.parse.parse_qsl(body.decode("utf-8", "replace")))
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def install_order_block() -> None:
    """Jarayon darajasida: MONITOR_ONLY da hamma, ORDER_ALLOW da ro'yxatdan tashqari add/refill to'siladi."""
    real = urllib.request.urlopen

    def guarded(req: Any, *a: Any, **kw: Any) -> Any:
        body = getattr(req, "data", None) or (a[0] if a else kw.get("data")) or b""
        url = str(getattr(req, "full_url", req))
        f = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        f.update(_order_fields(body) if isinstance(body, bytes) and body else {})
        action = f.get("action")
        if action in ("add", "refill") and (monitor_only() or not order_allowed(url, f.get("service", "") if action == "add" else None)):
            raise urllib.error.URLError(f"ORDER_BLOCKED: {_host(url)} zakaz/refill o'chirilgan")
        return real(req, *a, **kw)

    urllib.request.urlopen = guarded


class PremiumWatch:
    def __init__(self, db_path: Any, tg: Any, main_link: str = MAIN_LINK) -> None:
        self.db_path, self.tg, self.main = db_path, tg, main_link
        self._init_db()
        self.cleanup = MemberCleanup(self)
        self.radar = Radar(self)

    def _connect(self):
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with DB_WRITE_LOCK, self._connect() as c:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(user_joins)")}
            for col, typ in (("star_lost", "INTEGER"), ("star_lost_ts", "REAL"), ("last_star_check_ts", "REAL"), ("star_on_ts", "REAL")):
                if col not in cols:
                    c.execute(f"ALTER TABLE user_joins ADD COLUMN {col} {typ} NOT NULL DEFAULT 0")
            c.execute("CREATE TABLE IF NOT EXISTS member_link (user_id INTEGER PRIMARY KEY, link TEXT NOT NULL, ts REAL NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS watch_alerts (user_id INTEGER, kind TEXT, ts REAL, joined_ts REAL, sent INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, kind, ts))")
            c.execute("CREATE TABLE IF NOT EXISTS watch_links (link TEXT PRIMARY KEY, name TEXT NOT NULL, first_seen REAL NOT NULL)")
            if "queued" not in {r["name"] for r in c.execute("PRAGMA table_info(watch_alerts)")}:
                c.execute("ALTER TABLE watch_alerts ADD COLUMN queued INTEGER NOT NULL DEFAULT 0")
            c.execute("CREATE INDEX IF NOT EXISTS idx_wa_unqueued ON watch_alerts(ts) WHERE queued = 0")
            c.execute("CREATE TABLE IF NOT EXISTS watch_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            c.execute("INSERT OR IGNORE INTO watch_meta VALUES ('tg_premium', ?)", ("%d|%f" % TG_PREMIUM_SEED,))
            c.execute("CREATE INDEX IF NOT EXISTS idx_uj_check ON user_joins(last_star_check_ts)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_uj_joined ON user_joins(joined_ts)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_uj_left ON user_joins(left_ts) WHERE status = 'left'")
            c.execute("CREATE INDEX IF NOT EXISTS idx_uj_star ON user_joins(star_lost_ts) WHERE star_lost = 1")
            c.execute("CREATE INDEX IF NOT EXISTS idx_wa_unsent ON watch_alerts(ts) WHERE sent = 0")
            first = not c.execute("SELECT 1 FROM sqlite_master WHERE name='watch_started'").fetchone()
            if first and c.execute("SELECT 1 FROM sqlite_master WHERE name='order_link_members'").fetchone():
                # tarix: kuzatilgan linklardan kirganlar (eng so'nggi kirishi)
                c.execute("INSERT OR IGNORE INTO member_link SELECT user_id, invite_link, joined_at FROM order_link_members ORDER BY joined_at DESC")
        if first:
            self.collect()
            with DB_WRITE_LOCK, self._connect() as c:
                c.execute("UPDATE watch_alerts SET sent = 1")  # eski hodisalar haqida xabar yuborilmaydi
                c.execute("CREATE TABLE watch_started (ts REAL)")
                c.execute("INSERT INTO watch_started VALUES (?)", (time.time(),))
        with DB_WRITE_LOCK, self._connect() as c:
            self.started = float(c.execute("SELECT ts FROM watch_started").fetchone()[0])
            c.execute("UPDATE watch_alerts SET queued = 1 WHERE queued = 0 AND ts <= ?", (self.started,))
            # mavjud linklar "yangi" deb xabar qilinmaydi
            c.execute("INSERT OR IGNORE INTO watch_links SELECT link, '', MIN(ts) FROM member_link WHERE link != '' GROUP BY link")
        self._import_tracked()
        self._import_orders()

    def _import_tracked(self) -> None:
        """Eski yozuvlardagi (to'liq yoki "…" bilan qisqargan) kirishlarni TRACKED_LINKS ostiga yig'adi."""
        cut = "rtrim({0}, '….')"
        with DB_WRITE_LOCK, self._connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS link_scans (link TEXT PRIMARY KEY, ts REAL NOT NULL, result TEXT NOT NULL)")
            has_orders = c.execute("SELECT 1 FROM sqlite_master WHERE name='order_link_members'").fetchone()
            for link in TRACKED_LINKS:
                c.execute(f"UPDATE member_link SET link = ? WHERE link != '' AND instr(?, {cut.format('link')}) = 1", (link, link))
                if has_orders:
                    c.execute(
                        "INSERT INTO member_link SELECT user_id, ?, MAX(joined_at) FROM order_link_members "
                        f"WHERE invite_link != '' AND instr(?, {cut.format('invite_link')}) = 1 GROUP BY user_id "
                        "ON CONFLICT(user_id) DO UPDATE SET link = excluded.link, ts = excluded.ts WHERE excluded.ts >= member_link.ts",
                        (link, link))
                c.execute("INSERT OR IGNORE INTO watch_links VALUES (?, ?, ?)", (link, TRACKED_LINKS[link], time.time()))

    def _import_orders(self) -> None:
        with DB_WRITE_LOCK, self._connect() as c:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='panel_orders'").fetchone():
                return
            for oid, sid, link, qty in MANUAL_ORDERS:
                c.execute("INSERT OR IGNORE INTO panel_orders (panel, service_id, order_id, invite_link, link_name, qty, status, remains, created_at) "
                          "VALUES ('smmrz', ?, ?, ?, ?, ?, 'Pending', ?, ?)",
                          (sid, oid, f"{link}#{oid}", f"SmmRz_{sid}_{oid}", qty, qty, time.time()))
                c.execute("UPDATE member_link SET link = ? WHERE link != ? AND link != '' AND instr(?, rtrim(link, '….')) = 1", (link, link, link))

    def scan_link(self, link: str, pause: float = 0.2) -> Dict[str, int]:
        """Shu linkdan kirgani ma'lum BARCHA a'zolarni bir marta getChatMember bilan tekshiradi."""
        had_premium = "u.is_premium = 1 OR u.star_lost = 1"
        with self._connect() as c:
            has_orders = c.execute("SELECT 1 FROM sqlite_master WHERE name='order_link_members'").fetchone()
            prem_join = ("EXISTS (SELECT 1 FROM order_link_members o WHERE o.user_id = m.user_id AND o.is_premium_on_join = 1)"
                         if has_orders else "0")
            rows = [dict(r) for r in c.execute(
                f"SELECT m.user_id, m.ts, u.user_id known, u.status, COALESCE({had_premium}, 0) OR {prem_join} prem "
                "FROM member_link m LEFT JOIN user_joins u ON u.user_id = m.user_id WHERE m.link = ?", (link,))]
        out = {"aniqlangan": len(rows), "guruhda": 0, "chiqqan": 0, "premium_bor": 0, "yulduzi_ochgan": 0, "tekshirib_bolmadi": 0}
        for r in rows:
            res = self.tg.get_chat_member(r["user_id"])
            for _ in range(3):
                wait = (res.get("parameters") or {}).get("retry_after")
                if not wait:
                    break
                time.sleep(float(wait) + 1)
                res = self.tg.get_chat_member(r["user_id"])
            time.sleep(pause)
            cm = res.get("result") or {}
            st = str(cm.get("status") or "")
            if not res.get("ok") or not st:
                out["tekshirib_bolmadi"] += 1
                continue
            now = time.time()
            with DB_WRITE_LOCK, self._connect() as c:
                if st in ("left", "kicked") or (st == "restricted" and cm.get("is_member") is False):
                    out["chiqqan"] += 1
                    c.execute("UPDATE user_joins SET status='left', left_ts=?, last_star_check_ts=? WHERE user_id=? AND status!='left'",
                              (now, now, r["user_id"]))
                    continue
                out["guruhda"] += 1
                premium = bool((cm.get("user") or {}).get("is_premium"))
                if r["known"] is None:
                    c.execute("INSERT OR IGNORE INTO user_joins (user_id, username, full_name, joined_ts, is_premium, status) "
                              "VALUES (?, '', '', ?, ?, 'member')", (r["user_id"], r["ts"], int(premium or r["prem"])))
                elif r["status"] == "left":
                    c.execute("UPDATE user_joins SET status='member', left_ts=0 WHERE user_id=?", (r["user_id"],))
                if premium:
                    out["premium_bor"] += 1
                elif r["prem"]:
                    out["yulduzi_ochgan"] += 1
                    c.execute("UPDATE user_joins SET is_premium=0, star_lost=1, star_lost_ts=? WHERE user_id=? AND star_lost=0",
                              (now, r["user_id"]))
        return out

    def scan_tracked(self) -> None:
        for link in TRACKED_LINKS:
            with self._connect() as c:
                if c.execute("SELECT 1 FROM link_scans WHERE link = ?", (link,)).fetchone():
                    continue
            out = self.scan_link(link)
            print(f"[link_scan] {json.dumps({'link': link, **out})}", flush=True)
            with DB_WRITE_LOCK, self._connect() as c:
                c.execute("INSERT OR REPLACE INTO link_scans VALUES (?, ?, ?)", (link, time.time(), json.dumps(out)))

    def link_detail(self, link: str) -> Dict[str, int]:
        now = time.time()
        live = "u.status != 'left'"
        with self._connect() as c:
            r = c.execute(
                f"""SELECT COUNT(*) joined, SUM({live}) active, SUM(u.status = 'left') gone,
                    SUM({live} AND u.is_premium = 1 AND u.star_lost = 0) prem, SUM(u.star_lost = 1) star,
                    SUM({live} AND u.joined_ts <= ?) p72,
                    SUM({live} AND u.joined_ts > ? AND u.joined_ts <= ?) p48,
                    SUM({live} AND u.joined_ts > ?) young
                    FROM member_link m LEFT JOIN user_joins u ON u.user_id = m.user_id WHERE m.link = ?""",
                (now - H72, now - H72, now - H48, now - H48, link)).fetchone()
        return {k: r[k] or 0 for k in r.keys()}

    # ---------------- link ----------------
    def _known_links(self) -> Dict[str, str]:
        names = {}
        with self._connect() as c:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='panel_orders'").fetchone():
                for r in c.execute("SELECT invite_link, link_name FROM panel_orders ORDER BY id"):
                    names[str(r["invite_link"]).split("#", 1)[0]] = str(r["link_name"])
            for r in c.execute("SELECT link, name FROM watch_links WHERE name != ''"):
                names.setdefault(str(r["link"]), str(r["name"]))
        names[self.main] = "⭐ ASOSIY LINK"
        names.update(TRACKED_LINKS)
        return names

    def resolve(self, url: str) -> str:
        """Boshqa admin linkini Telegram "…" bilan qisqartiradi -> ma'lum to'liq linkka moslaymiz."""
        base = url.rstrip("….")
        if not base or base == url:
            return url
        if self.main.startswith(base):
            return self.main
        return next((k for k in self._known_links() if k.startswith(base)), url)

    def on_update(self, upd: Dict[str, Any]) -> None:
        self.cleanup.on_update(upd)
        cm = upd.get("chat_member") or {}
        group = str(getattr(self.tg, "group_id", "") or "")
        if not cm or (group and str((cm.get("chat") or {}).get("id", group)) != group):
            return
        old = str((cm.get("old_chat_member") or {}).get("status") or "")
        new = cm.get("new_chat_member") or {}
        uid = int((new.get("user") or {}).get("id") or 0)
        if not uid or old not in ("left", "kicked") or str(new.get("status")) not in ("member", "restricted"):
            return
        inv = cm.get("invite_link") or {}
        link = self.resolve(str(inv.get("invite_link") or ""))
        known = self._known_links() if link else {}
        with DB_WRITE_LOCK, self._connect() as c:
            c.execute("INSERT OR REPLACE INTO member_link VALUES (?, ?, ?)", (uid, link, float(cm.get("date") or time.time())))
            new = bool(link) and c.execute("INSERT OR IGNORE INTO watch_links VALUES (?, ?, ?)",
                                           (link, str(inv.get("name") or ""), time.time())).rowcount == 1
            if link and inv.get("name") and link not in TRACKED_LINKS:  # nom o'zgartirilsa ("sayt #ID") yangilanadi
                c.execute("UPDATE watch_links SET name = ? WHERE link = ?", (str(inv["name"]), link))
        if new and link not in known and self._alert_chat():
            self.tg._call("sendMessage", {"chat_id": self._alert_chat(), "disable_web_page_preview": True,
                                          "text": f"🆕 YANGI INVITE LINK aniqlandi: {inv.get('name') or 'nomsiz'}\n{link}\nKuzatuvga avtomatik qo'shildi (48h/72h, chiqish, yulduz)."})

    # ---------------- hodisalar ----------------
    def collect(self) -> None:
        with DB_WRITE_LOCK, self._connect() as c:
            c.execute("INSERT OR IGNORE INTO watch_alerts (user_id, kind, ts, joined_ts) SELECT user_id, 'left', left_ts, joined_ts "
                      "FROM user_joins WHERE status = 'left' AND left_ts > 0 AND (is_premium = 1 OR star_lost = 1)")
            c.execute("INSERT OR IGNORE INTO watch_alerts (user_id, kind, ts, joined_ts) SELECT user_id, 'star', star_lost_ts, joined_ts "
                      "FROM user_joins WHERE star_lost = 1 AND star_lost_ts > 0 "
                      # qayta o'chsa ikkinchi marta qoplanmaydi
                      "AND user_id NOT IN (SELECT user_id FROM watch_alerts WHERE kind = 'star')")

    # ---------------- qoplash hisobi ----------------
    def ledger(self) -> Dict[str, int]:
        """Qoplash hisobi har safar user_joins dan qayta hisoblanadi (kuzatuv boshlangan vaqtdan).

        yo'qotilgan = chiqqan yoki yulduzi o'chgan Premium (har biri bir marta)
        qoplandi    = shu davrda kirgan Premium: link orqali ham, linksiz (@username) ham
        qoldi       = max(0, ceil(yo'qotilgan x COMP_MULTIPLIER) - qoplandi)
        """
        t = self.started
        mult = float(os.environ.get("COMP_MULTIPLIER", "") or 2)
        with self._connect() as c:
            lost = c.execute(
                "SELECT COUNT(*) FROM user_joins WHERE (status = 'left' AND left_ts >= ? AND (is_premium = 1 OR star_lost = 1)) "
                "OR (star_lost = 1 AND star_lost_ts >= ?)", (t, t)).fetchone()[0]
            r = c.execute(
                "SELECT COUNT(*) n, COALESCE(SUM(COALESCE(m.link, '') != ''), 0) linked "
                "FROM user_joins u LEFT JOIN member_link m ON m.user_id = u.user_id "
                "WHERE u.joined_ts >= ? AND (u.is_premium = 1 OR u.star_lost = 1) "
                # chiqib qayta kirgan eski a'zo "yangi" emas: faqat uning yo'qotishi bekor bo'ladi
                "AND NOT EXISTS (SELECT 1 FROM watch_alerts a WHERE a.user_id = u.user_id AND a.kind = 'left' "
                "AND a.ts >= ? AND a.joined_ts < ?)", (t, t, t)).fetchone()
        need = math.ceil(lost * mult)
        return {"lost": lost, "need": need, "covered": r["n"], "covered_link": r["linked"], "covered_open": r["n"] - r["linked"],
                "left": max(0, need - r["n"]), "extra": max(0, r["n"] - need)}

    def ledger_lines(self) -> List[str]:
        d = self.ledger()
        mult = os.environ.get("COMP_MULTIPLIER") or 2
        return [f"♻️ Qoplash ({datetime.fromtimestamp(self.started, TZ):%d.%m %H:%M} dan):",
                f"💔 Yo'qotilgan: {d['lost']:,} → kerak (×{mult}): {d['need']:,}",
                f"✅ Qoplandi: {d['covered']:,} (link: {d['covered_link']:,} | linksiz: {d['covered_open']:,})",
                f"⏳ Qoldi: {d['left']:,} | ➕ Ortiqcha: {d['extra']:,}"]

    def sync_queue(self) -> int:
        """Zakaz navbatini "qoldi" ga tenglaydi (yo'ldagi ochiq zakaz ayiriladi). O'zi hech narsa buyurtma qilmaydi."""
        now = time.time()
        need = self.ledger()["left"]
        slots = {x.strip() for x in os.environ.get("ACTIVE_SLOTS", "").split(",") if x.strip()}
        with DB_WRITE_LOCK, self._connect() as c:
            have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if "compensation_queue" not in have:
                return 0
            if "panel_orders" in have:
                for r in c.execute("SELECT panel, service_id, remains FROM panel_orders WHERE created_at > ? "
                                   "AND LOWER(status) IN ('pending','processing','in progress')", (now - 86400,)):
                    if not slots or f"{r['panel']}:{r['service_id']}" in slots:
                        need -= max(0, int(r["remains"] or 0))
            need = max(0, need)
            old = c.execute("SELECT COALESCE(SUM(qty_needed - qty_filled), 0) FROM compensation_queue "
                            "WHERE tier_group = 'prem' AND qty_needed > qty_filled").fetchone()[0]
            deficit = 0
            if "big5_runtime_meta" in have:
                d = c.execute("SELECT v FROM big5_runtime_meta WHERE k = 'comp_deficit_2x'").fetchone()
                deficit = int(d[0] or 0) if d else 0
            if old + deficit == need:
                return need
            c.execute("UPDATE compensation_queue SET qty_needed = qty_filled WHERE tier_group = 'prem' "
                      "AND qty_needed > qty_filled AND source_window != 'ledger'")
            if not c.execute("UPDATE compensation_queue SET qty_needed = ?, qty_filled = 0 WHERE source_window = 'ledger'", (need,)).rowcount:
                c.execute("INSERT INTO compensation_queue (date_str, tier_group, qty_needed, qty_filled, source_window, created_ts) "
                          "VALUES (?, 'prem', ?, 0, 'ledger', ?)", (f"{datetime.now(TZ):%Y-%m-%d}", need, now))
            if deficit:
                c.execute("UPDATE big5_runtime_meta SET v = '0' WHERE k = 'comp_deficit_2x'")
        return need

    def _alert_chat(self) -> str:
        chat, group = str(getattr(self.tg, "chat_id", "")), str(getattr(self.tg, "group_id", ""))
        # foydalanuvchi ID lari guruhning o'ziga ketmasin
        return os.environ.get("ADMIN_ID", "").strip() if chat == group else chat

    # ---------------- getChatMember tekshiruvi ----------------
    def check_batch(self, size: int = 400, pause: float = 0.05) -> Dict[str, int]:
        now = time.time()
        alive = "u.status != 'left' AND u.is_premium = 1 AND u.star_lost = 0"
        with self._connect() as c:
            marks = ",".join("?" * len(TRACKED_LINKS))
            tracked = [r[0] for r in c.execute(
                f"SELECT u.user_id FROM member_link m JOIN user_joins u ON u.user_id = m.user_id WHERE m.link IN ({marks}) "
                "AND u.status != 'left' AND u.last_star_check_ts < ? ORDER BY u.last_star_check_ts LIMIT ?",
                (*TRACKED_LINKS, now - 600, size // 4))]
            ids: List[int] = [r[0] for r in c.execute(
                f"SELECT u.user_id FROM member_link m JOIN user_joins u ON u.user_id = m.user_id WHERE m.link = ? AND {alive} "
                "AND u.last_star_check_ts < ? ORDER BY u.last_star_check_ts LIMIT ?", (self.main, now - 600, size // 2))]
            for cond, args, limit in (("u.joined_ts > ?", (now - H72,), size * 4 // 5), ("u.joined_ts <= ?", (now - H72,), size)):
                for r in c.execute(f"SELECT u.user_id FROM user_joins u WHERE {alive} AND {cond} AND u.last_star_check_ts < ? "
                                   "ORDER BY u.last_star_check_ts LIMIT ?", (*args, now - 600, limit)):
                    if len(ids) < limit and r[0] not in ids:
                        ids.append(r[0])
        with self._connect() as c:
            # yangi kirganlar (oddiy ham) birinchi; oddiy a'zolar ham kichik ulushda qayta tekshiriladi
            fresh = [r[0] for r in c.execute(
                "SELECT user_id FROM user_joins WHERE joined_ts > ? AND last_star_check_ts < joined_ts AND status != 'left' "
                "ORDER BY joined_ts LIMIT ?", (now - 3600, size // 4))]
            plain = [r[0] for r in c.execute(
                "SELECT user_id FROM user_joins WHERE status != 'left' AND is_premium = 0 AND star_lost = 0 AND last_star_check_ts < ? "
                "ORDER BY last_star_check_ts LIMIT ?", (now - 3600, size // 10))]
        ids = list(dict.fromkeys(fresh + tracked + ids + plain))
        with self._connect() as c:
            # yulduzi qaytganlarni ("Yondi") soatda bir marta qayta tekshirish
            ids += [r[0] for r in c.execute(
                "SELECT user_id FROM user_joins WHERE star_lost = 1 AND status != 'left' AND last_star_check_ts < ? "
                "ORDER BY last_star_check_ts LIMIT ?", (now - 3600, max(1, size // 20))) if r[0] not in ids]
        stats = {"checked": 0, "left": 0, "star": 0}
        flood: List[float] = []

        def fetch(uid: int):
            if flood:
                return uid, None
            res = self.tg.get_chat_member(uid)
            wait = (res.get("parameters") or {}).get("retry_after")
            if wait:
                flood.append(float(wait))
                return uid, None
            return uid, res

        # parallel so'rovlar, lekin boshlanishlar orasida pause (~16/s) — Telegram limitidan past
        with ThreadPoolExecutor(max_workers=12) as pool:
            jobs = []
            for uid in ids:
                jobs.append(pool.submit(fetch, uid))
                time.sleep(pause)
            results = [j.result() for j in jobs]
        ts = time.time()
        with DB_WRITE_LOCK, self._connect() as c:
            for uid, res in results:
                if res is None:
                    continue
                cm = res.get("result") or {}
                st, user = str(cm.get("status") or ""), cm.get("user") or {}
                gone = st in ("left", "kicked") or (st == "restricted" and cm.get("is_member") is False)
                missing = any(x in str(res.get("description", "")).lower() for x in GONE_ERRORS)
                if (res.get("ok") and gone) or missing:
                    c.execute("UPDATE user_joins SET status='left', left_ts=?, last_star_check_ts=? WHERE user_id=? AND status!='left'", (ts, ts, uid))
                    stats["left"] += 1
                elif res.get("ok") and st and not user.get("is_premium"):
                    c.execute("UPDATE user_joins SET is_premium=0, star_lost=1, star_lost_ts=?, last_star_check_ts=? WHERE user_id=? AND is_premium=1", (ts, ts, uid))
                    stars = c.execute("SELECT changes()").fetchone()[0]
                    if not stars:
                        c.execute("UPDATE user_joins SET last_star_check_ts=? WHERE user_id=?", (ts, uid))
                    stats["star"] += stars
                else:
                    if res.get("ok") and st and user.get("is_premium"):
                        c.execute("UPDATE user_joins SET is_premium=1, star_lost=0, star_on_ts=? WHERE user_id=? AND (star_lost=1 OR is_premium=0)", (ts, uid))
                    c.execute("UPDATE user_joins SET last_star_check_ts=? WHERE user_id=?", (ts, uid))
                stats["checked"] += 1
        if flood:
            self.cleanup.flood(flood[0], "skaner")
            time.sleep(flood[0] + 1)
        return stats

    # ---------------- hisobot ----------------
    def stats(self) -> Dict[str, Any]:
        now = time.time()
        ok = "u.status != 'left' AND u.is_premium = 1 AND u.star_lost = 0"
        with self._connect() as c:
            links = [dict(r) for r in c.execute(
                f"""SELECT COALESCE(m.link, '') link,
                    SUM({ok} AND u.joined_ts <= ?) p72,
                    SUM({ok} AND u.joined_ts > ? AND u.joined_ts <= ?) p48,
                    SUM({ok} AND u.joined_ts > ?) young,
                    SUM(u.status = 'left') gone,
                    SUM(u.status != 'left' AND u.star_lost = 1) star
                    FROM user_joins u LEFT JOIN member_link m ON m.user_id = u.user_id
                    WHERE u.is_premium = 1 OR u.star_lost = 1 GROUP BY 1""",
                (now - H72, now - H72, now - H48, now - H48))]
            plan: Dict[str, List[int]] = {}
            for i, sec in enumerate((H48, H72)):
                for r in c.execute(f"SELECT date(u.joined_ts + ? + 18000, 'unixepoch') d, COUNT(*) n FROM user_joins u "
                                   f"WHERE {ok} AND u.joined_ts > ? GROUP BY 1", (sec, now - sec)):
                    plan.setdefault(r["d"], [0, 0])[i] = r["n"]
        total = {k: sum(x[k] or 0 for x in links) for k in ("p72", "p48", "young", "gone", "star")}
        return {"total": total, "links": links, "plan": dict(sorted(plan.items()))}

    def totals(self) -> Dict[str, int]:
        """Faol Premium: kuzatuv boshlanishidan oldin va keyin kirganlarga bo'lingan."""
        prem = "is_premium = 1 AND star_lost = 0"
        with self._connect() as c:
            r = c.execute(
                f"SELECT SUM(status != 'left' AND {prem}) active, SUM(status != 'left' AND {prem} AND joined_ts >= ?) new, "
                "SUM(joined_ts >= ? AND (is_premium = 1 OR star_lost = 1)) new_all, SUM(status != 'left') members FROM user_joins",
                (self.started, self.started)).fetchone()
            removed = c.execute("SELECT COUNT(*) FROM member_exit_log WHERE reason = 'bot_removed'").fetchone()[0]
        out = {k: r[k] or 0 for k in r.keys()}
        out.update(old=out["active"] - out["new"], removed=removed)
        return out

    def summary(self) -> str:
        """/nazorat: faqat sonlar va SAYT #ID jadvali."""
        t, x = self.stats()["total"], self.totals()
        since = f"{datetime.fromtimestamp(self.started, TZ):%d.%m %H:%M}"
        return "\n".join([
            f"🛡 NAZORAT — {datetime.now(TZ):%d.%m %H:%M}",
            *self.target_lines(x["active"]),
            f"• {since} gacha kirgan: {x['old']:,}",
            f"• {since} dan keyin kirgan: {x['new']:,}",
            f"✅ Pishgan 48h+ / 72h+: {t['p72'] + t['p48']:,} / {t['p72']:,} | ⏳<48h: {t['young']:,}",
            "",
            *self.cleanup.source_table(),
        ])

    def report(self) -> str:
        s, names = self.stats(), self._known_links()
        t = s["total"]
        active = t["p72"] + t["p48"] + t["young"]
        out = [f"🛡 PREMIUM NAZORAT — {datetime.now(TZ):%d.%m %H:%M}",
               f"Faol Premium (dublikatsiz): {active:,}",
               f"✅ Pishgan 48h+: {t['p72'] + t['p48']:,} (shundan 72h+: {t['p72']:,}; 48–72h: {t['p48']:,})",
               f"⏳ Pishmoqda <48h: {t['young']:,}",
               f"❌ Chiqqan: {t['gone']:,} | 💫 Yulduzi o'chgan: {t['star']:,}",
               "", *self.ledger_lines(),
               "", "📅 Ochilish jadvali (hozirgi a'zolar, chiqmasa):"]
        out += [f"• {d[8:]}.{d[5:7]}: 48h → +{v[0]:,} | 72h → +{v[1]:,}" for d, v in s["plan"].items()] or ["• kutilayotgani yo'q"]
        for link, label in TRACKED_LINKS.items():
            d = self.link_detail(link)
            out += ["", f"{label}: {link}",
                    f"• Kirgan: {d['joined']:,} | Faol: {d['active']:,} | ❌Chiqqan: {d['gone']:,}",
                    f"• ⭐Premium: {d['prem']:,} | 💫Yulduzi o'chgan: {d['star']:,}",
                    f"• 72h+: {d['p72']:,} | 48–72h: {d['p48']:,} | <48h: {d['young']:,}"]
        out += ["", "🔗 Linklar: ✅48h+ | ⏳<48h | ❌chiqdi | 💫o'chdi"]
        def row(label: str, x: Dict[str, Any]) -> str:
            return f"• {label}: {(x['p72'] or 0) + (x['p48'] or 0):,} | {x['young'] or 0:,} | {x['gone'] or 0:,} | {x['star'] or 0:,}"
        by = {x["link"]: x for x in s["links"]}
        zero = {"p72": 0, "p48": 0, "young": 0, "gone": 0, "star": 0}
        out.append(row(names[self.main], by.pop(self.main, zero)))
        unknown = by.pop("", zero)
        for link in TRACKED_LINKS:
            by.pop(link, None)
        rest = sorted(by.items(), key=lambda kv: -((kv[1]["p72"] or 0) + (kv[1]["p48"] or 0) + (kv[1]["young"] or 0)))
        out += [row(names.get(k, k), v) for k, v in rest[:12]]
        if rest[12:]:
            out.append(row(f"boshqa {len(rest) - 12} link", {k: sum(v[k] or 0 for _, v in rest[12:]) for k in zero}))
        out.append(row("link noma'lum", unknown))
        out.append("\nRejim: faqat kuzatuv, avto-zakaz va qoplash O'CHIQ." if monitor_only()
                   else f"\nAvto-zakaz: {', '.join(sorted(order_allow())) or 'barcha panellar'} | qoplash {os.environ.get('COMP_MULTIPLIER') or 2}×")
        return "\n".join(out)[:4000]

    # bitta odam bir marta: yulduzi o'chgan vaqt, aks holda Premium a'zo chiqqan vaqt (bot chiqarganlari qayta sanalmaydi)
    LOSSES = ("SELECT user_id, star_lost_ts ts, 1 star FROM user_joins WHERE star_lost = 1 AND star_lost_ts > 0 UNION ALL "
              "SELECT user_id, left_ts, 0 FROM user_joins WHERE status = 'left' AND left_ts > 0 AND is_premium = 1 AND star_lost = 0 "
              "AND user_id NOT IN (SELECT user_id FROM member_exit_log WHERE reason = 'bot_removed')")

    def set_tg_premium(self, text: str) -> str:
        """/tg 430000 — Telegram statistikasidagi Premium sonini yozib qo'yadi."""
        digits = "".join(ch for ch in text if ch.isdigit())
        if not digits or not 0 < int(digits) < 100_000_000:
            return "Format: /tg 423569 (Telegram statistikasidagi Premium soni)"
        now, value = time.time(), int(digits)
        with DB_WRITE_LOCK, self._connect() as c:
            old, ts = c.execute("SELECT v FROM watch_meta WHERE k = 'tg_premium'").fetchone()[0].split("|")
            self._history(c, "tg", float(ts), int(old))
            self._history(c, "tg", now, value)
            c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('tg_premium', ?)", (f"{value}|{now}",))
        return (f"✅ Telegram Premium soni yozildi: {value:,}\n↕️ O'zgarish: {value - int(old):+,} "
                f"(oldingi {int(old):,}, {datetime.fromtimestamp(float(ts), TZ):%d.%m %H:%M})")

    @staticmethod
    def _history(c: Any, key: str, ts: float, value: int) -> None:
        c.execute("CREATE TABLE IF NOT EXISTS rank_history (key TEXT, ts REAL, value INTEGER, PRIMARY KEY (key, ts))")
        c.execute("INSERT OR IGNORE INTO rank_history VALUES (?, ?, ?)", (key, ts, value))

    def set_rank(self, text: str) -> str:
        """/orin spinbetter 3 — Global Search'dagi o'rin (0 = topilmadi). Botning o'zi qidiruvni ko'ra olmaydi."""
        parts = text.split()
        if len(parts) != 2 or not parts[1].isdigit():
            return "Format: /orin spinbetter 3 (guruhga a'zo bo'lmagan akkauntdan qidirib; topilmasa 0)"
        word, pos, now = parts[0].lower()[:40], int(parts[1]), time.time()
        with DB_WRITE_LOCK, self._connect() as c:
            self._history(c, f"rank:{word}", now, pos)
            prev = c.execute("SELECT value, ts FROM rank_history WHERE key = ? AND ts < ? ORDER BY ts DESC LIMIT 1",
                             (f"rank:{word}", now)).fetchone()
        name = lambda p: f"{p}-o'rin" if p else "topilmadi"
        if not prev:
            return f"✅ «{word}»: {name(pos)} (birinchi yozuv)"
        return f"✅ «{word}»: {name(pos)} (oldin {name(prev[0])}, {datetime.fromtimestamp(prev[1], TZ):%d.%m %H:%M})"

    def target_lines(self, active: int) -> List[str]:
        target = int(os.environ.get("TARGET_PREMIUM", "") or 650_000)
        with self._connect() as c:
            value, ts = c.execute("SELECT v FROM watch_meta WHERE k = 'tg_premium'").fetchone()[0].split("|")
        return [f"🎯 Real Premium (bot skaneri): {active:,} / {target:,}",
                f"➡️ {target // 1000}k gacha qoldi: {max(0, target - active):,}",
                f"📌 Telegram statistikasi: ≈{int(value):,} → qoldi {max(0, target - int(value)):,} "
                f"({datetime.fromtimestamp(float(ts), TZ):%d.%m %H:%M} holati)"]

    def hourly_report(self, end: float) -> str:
        start = end - 3600
        self.cleanup.sync_exits()
        goal = max(1, int(os.environ.get('TARGET_PREMIUM') or 650000))
        with self._connect() as c:
            c.execute('BEGIN')
            def sums(sql, args=()):
                return tuple(int(v or 0) for v in c.execute(sql,args).fetchone())
            members, active, mature, pending = sums('''SELECT COUNT(*), SUM(is_premium=1 AND star_lost=0),
                SUM(is_premium=1 AND star_lost=0 AND joined_ts<=?), SUM(star_lost=1 AND is_premium=0)
                FROM user_joins WHERE status!='left' ''',(time.time()-H48,))
            total, plus, linked, unknown = sums('''WITH incoming AS (
                SELECT user_id,ts,premium FROM interval_joins WHERE ts>=? AND ts<? UNION ALL
                SELECT user_id,joined_ts,is_premium=1 OR star_lost=1 FROM user_joins u WHERE joined_ts>=? AND joined_ts<?
                AND NOT EXISTS (SELECT 1 FROM interval_joins j WHERE j.user_id=u.user_id AND j.ts=u.joined_ts))
                SELECT COUNT(*),SUM(i.premium),SUM(m.link!=''),SUM(m.user_id IS NULL) FROM incoming i
                LEFT JOIN member_link m ON m.user_id=i.user_id AND ABS(m.ts-i.ts)<5''',(start,end,start,end))
            cleaned, removed = sums("SELECT SUM(ts>=? AND ts<?),COUNT(*) FROM member_exit_log WHERE reason='bot_removed'",(start,end))
            queue, = sums("SELECT SUM(qty_needed-qty_filled) FROM compensation_queue WHERE tier_group='prem' AND qty_needed>qty_filled")
            history = c.execute('''SELECT e.user_id,e.ts,e.is_premium,e.site,e.service_id,e.reason,u.star_lost_ts,u.joined_ts,u.star_lost
                FROM member_exit_log e LEFT JOIN user_joins u ON u.user_id=e.user_id
                WHERE e.ts>=? AND e.ts<? AND e.reason!='bot_removed' ORDER BY e.ts''',(end-H72,end)).fetchall()
            events = {uid:(ts,'star',None) for uid,ts in c.execute('SELECT user_id,star_lost_ts FROM user_joins WHERE star_lost=1 AND star_lost_ts>=? AND star_lost_ts<?',(end-H72,end))}
        for uid,ts,p,site,sid,reason,lost,joined,flag in history:
            if flag and lost and (joined or 0)<=lost<=ts:
                continue
            if uid not in events or (events[uid][1]!='star' and reason!='scan'):
                events[uid]=(ts,'premium' if p else 'plain',(site,sid))
        stars = {r['user_id']:r['src'] for r in self.cleanup._rows('u.star_lost=1 AND u.star_lost_ts>=? AND u.star_lost_ts<?',(start,end))}
        counts, sources = Counter(), Counter()
        for uid,(ts,kind,src) in events.items():
            if ts<start:
                continue
            counts[kind]+=1
            src=src or stars.get(uid)
            name=source_label(src) if src and src[0] and src[0] not in ('username/linksiz','boshqa link') else 'Noma’lum'
            sources[name]+=1
        minus=counts['premium']+counts['star']
        delta=plus-minus
        all_loss=minus+counts['plain']
        d=self.ledger()
        def stamp(t):
            return datetime.fromtimestamp(t,TZ)
        out=['📊 SOATLIK HISOBOT',f'📅 {stamp(start):%d.%m.%Y | %H:%M} – {stamp(end):%H:%M}', '',
             f"{'🟢' if delta>=0 else '🔴'} NATIJA  {delta:+,} PREMIUM",
             (f'✅ YOPILDI · Sof o‘sish {delta:,} ta' if delta>=0 else f'❌ QOLDI · Yana {-delta:,} ta Premium kerak'),
             '', '👥 GURUH HOLATI · skaner', f'Jami a’zolar — {members:,}', f'⭐ Real Premium — {active:,}',
             f'✅ Pishgan (48h+) — {mature:,}', f'⏳ Pishayotgan (<48h) — {active-mature:,}', f'👤 Oddiy — {members-active:,}',
             '',f'🎯 Maqsad — {goal:,}', f'Bajarildi — {active*100/goal:.2f}%', f'Qoldi — {max(0,goal-active):,} ta',
             '',f'📥 KIRGANLAR — {total:,} TA',f'⭐ Premium — {plus:,}',f'👤 Oddiy — {total-plus:,}',
             f'🔗 Link orqali — {linked:,}', f'🌐 Username / linksiz — {total-linked-unknown:,}']
        if unknown:
            out.append(f'Manbasi noma’lum — {unknown:,}')
        out += ['',f'📤 MINUS — {all_loss:,} TA',f"⭐ Premium chiqib ketdi — {counts['premium']:,}",
                f"💔 Yulduzi o‘chdi — {counts['star']:,}",f"👤 Oddiy chiqib ketdi — {counts['plain']:,}",
                f'🔴 Sof Premium minus — {minus:,} ta','', '⚖️ PREMIUM BALANSI',f'{plus:,} − {minus:,} = {delta:+,} ta',
                '', '🧹 TOZALASH', f'1 soatda tozalandi — {cleaned:,}',f'Jami tozalandi — {removed:,}',f'Yulduzi o‘chgan, guruhda — {pending:,}',
                '', '🔄 UMUMIY AVTO-QOPLASH',f"Qoplash hisobiga kirgan — {d['covered']:,}", f'Navbatda — {queue:,}',
                (f"🟠 QOLDI — {d['left']:,}" if d['left'] else '🟢 YOPILGAN'),'', '📉 MINUS DINAMIKASI',f'1 soat — {all_loss:,}']
        for hours in (24,48,72):
            n=sum(ts>=end-hours*3600 for ts,_,_ in events.values())
            out.append(f'{hours} soat — {n:,}')
        out += ['', '🏆 TOP 3 MINUS MANBASI']
        out += [f'{medal} {name} — {n:,}' for medal,(name,n) in zip(('🥇','🥈','🥉'),sources.most_common(3))] or ['Minus yo‘q']
        return '\n'.join(out)

    def loss_alert(self, now: float, sample: bool = False) -> str:
        """Oxirgi LOSS_ALERT_MINUTES ichida LOSS_ALERT_MIN+ minus bo'lsa darhol xabar; bir hodisa ikki marta sanalmaydi."""
        minutes = int(os.environ.get("LOSS_ALERT_MINUTES", "") or 15)
        limit = int(os.environ.get("LOSS_ALERT_MIN", "") or 20)
        with self._connect() as c:
            r = c.execute("SELECT v FROM watch_meta WHERE k = 'loss_alert'").fetchone()
        since = max(now - minutes * 60, 0 if sample or not r else float(r[0]))
        with self._connect() as c:
            exits = c.execute("SELECT user_id, is_premium, site, service_id FROM member_exit_log "
                              "WHERE reason IN ('left', 'admin') AND ts >= ? AND ts < ?", (since, now)).fetchall()
            joined, joined_prem = c.execute(
                "SELECT COUNT(*), COALESCE(SUM(is_premium = 1 OR star_lost = 1), 0) FROM user_joins WHERE joined_ts >= ? AND joined_ts < ?",
                (since, now)).fetchone()
        left = {x["user_id"]: x for x in exits}
        where = "u.user_id IN (SELECT user_id FROM user_joins WHERE star_lost = 1 AND star_lost_ts >= %f AND star_lost_ts < %f)"
        stars = [x for x in self.cleanup._rows(where % (since, now), ()) if x["user_id"] not in left]
        total = len(left) + len(stars)
        if not sample and total < limit:
            return ""
        prem = sum(int(bool(x["is_premium"])) for x in left.values())
        src = Counter((x["site"], x["service_id"]) for x in left.values()) + Counter(x["src"] for x in stars)
        text = "\n".join([
            f"{'🧪 NAMUNA' if sample else '🚨 MINUS OGOHLANTIRISH'} | {datetime.fromtimestamp(now, TZ):%d.%m %H:%M}",
            f"Oxirgi {max(1, round((now - since) / 60))} daqiqa: -{total:,}",
            f"• Chiqib ketdi: {len(left):,} (⭐{prem:,} | oddiy {len(left) - prem:,})",
            f"• Yulduzi o'chgani aniqlandi: {len(stars):,}",
            "", "📍 Minus manbalari:",
            *([f"• {source_label(s)}: -{n:,}" for s, n in src.most_common(5)] or ["• yo'q"]),
            "",
            f"↕️ Sof o'zgarish: +{joined:,} / -{len(left):,} = {joined - len(left):+,}",
            f"⭐ Premium: +{joined_prem:,} / -{prem + len(stars):,} = {joined_prem - prem - len(stars):+,}",
        ])
        chat = self._alert_chat()
        if not chat or not self.tg._call("sendMessage", {"chat_id": chat, "text": text}).get("ok"):
            return ""
        if not sample:
            with DB_WRITE_LOCK, self._connect() as c:
                c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('loss_alert', ?)", (str(now),))
        print(f"[loss_alert] sample={sample} {json.dumps(text, ensure_ascii=False)}", flush=True)
        return text

    def _top_sources(self, a: float, b: float, limit: int = 5) -> List[str]:
        """Oxirgi soatda eng faol SAYT #ID lar: Premium kirgan / yo'qotilgan."""
        window = (float(a), float(b))
        joined = self.cleanup._rows("u.joined_ts >= %f AND u.joined_ts < %f AND (u.is_premium = 1 OR u.star_lost = 1)" % window, ())
        lost = self.cleanup._rows(f"u.user_id IN (SELECT user_id FROM ({self.LOSSES}) WHERE ts >= %f AND ts < %f)" % window, ())
        plus, minus = (Counter(r["src"] for r in rows if r["src"][1]) for rows in (joined, lost))
        top = sorted(set(plus) | set(minus), key=lambda s: -(plus[s] + minus[s]))[:limit]
        return [f"• {source_label(s)}: +{plus[s]:,} / -{minus[s]:,}" for s in top]

    def day_report(self, since: float) -> Dict[str, Any]:
        """since dan beri kirganlar: link bilan / linksiz, Premium / oddiy (kirgan kun kesimida)."""
        prem = "u.is_premium = 1 AND u.star_lost = 0 AND u.status != 'left'"
        linked = "COALESCE(m.link, '') != ''"
        sql = f"""SELECT date(u.joined_ts + 18000, 'unixepoch') day, COUNT(*) joined,
            SUM({prem} AND {linked}) prem_link, SUM({prem} AND NOT {linked}) prem_open,
            SUM(u.status != 'left' AND u.is_premium = 0 AND u.star_lost = 0) plain,
            SUM(u.status = 'left') gone, SUM(u.status != 'left' AND u.star_lost = 1) star_off,
            SUM(m.user_id IS NULL) no_event
            FROM user_joins u LEFT JOIN member_link m ON m.user_id = u.user_id WHERE u.joined_ts >= ? GROUP BY 1 ORDER BY 1"""
        with self._connect() as c:
            days = [dict(r) for r in c.execute(sql, (since,))]
            every = c.execute("SELECT COUNT(*), SUM(status != 'left') FROM user_joins").fetchone()
        t = self.stats()["total"]
        return {"days": days, "db_all": every[0], "db_active": every[1], "active_premium": t["p72"] + t["p48"] + t["young"]}

    def joins_between(self, a: float, b: float) -> int:
        with self._connect() as c:
            return c.execute("SELECT COUNT(*) FROM user_joins WHERE joined_ts >= ? AND joined_ts < ?", (a, b)).fetchone()[0]

    def log_day_report(self) -> None:
        """Bir martalik tekshiruv logga: kecha+bugun filtri va linksiz kirishlar yozilayotganini solishtirish."""
        def at(d: int, h: int, m: int) -> float:
            return datetime(2026, 12, d, h, m, tzinfo=TZ).timestamp()
        data = self.day_report(at(28, 0, 0))
        group = str(getattr(self.tg, "group_id", ""))
        info = (self.tg._call("getChat", {"chat_id": group}).get("result") or {})
        data.update(
            now=f"{datetime.now(TZ):%d.%m %H:%M}", username=info.get("username"),
            members=self.tg._call("getChatMemberCount", {"chat_id": group}).get("result"),
            pending_updates=(self.tg._call("getWebhookInfo", {}).get("result") or {}).get("pending_update_count"),
            # guruh a'zolari 27.12 22:01 da 689,168 -> 29.12 08:00 da 749,725 edi
            rec_joins_window=self.joins_between(at(27, 22, 1), at(29, 8, 0)))
        print(f"[day_report] {json.dumps(data)}", flush=True)

    def hourly_tick(self, now: float) -> bool:
        """Har soat boshida (dastlabki 10 daqiqada) bir marta; qayta ishga tushsa takrorlanmaydi."""
        end = now - now % 3600  # Toshkent UTC+5: soat boshi UTC bilan bir xil
        if now - end >= 600:
            return False
        with self._connect() as c:
            r = c.execute("SELECT v FROM watch_meta WHERE k = 'hourly'").fetchone()
        chat = self._alert_chat()
        if (r and float(r[0]) >= end) or not chat:
            return False
        for i, part in enumerate(split_message(self.hourly_report(end))):
            if not self.tg._call("sendMessage", {"chat_id": chat, "text": part}).get("ok") and not i:
                return False
            self.cleanup.sleep(1)
        with DB_WRITE_LOCK, self._connect() as c:
            c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('hourly', ?)", (str(end),))
        print("[hourly] yuborildi", flush=True)
        return True

    def send_sample(self) -> None:
        """Yangi shablon namunasi: bir marta adminga yuboriladi."""
        with self._connect() as c:
            if c.execute("SELECT 1 FROM watch_meta WHERE k = 'hourly_sample_v4'").fetchone():
                return
        chat, text = self._alert_chat(), self.hourly_report(time.time())
        ok = bool(chat) and self.tg._call("sendMessage", {"chat_id": chat, "text": "🧪 YANGI SOATLIK HISOBOT · NAMUNA\n\n" + text}).get("ok")
        print(f"[hourly_sample] ok={bool(ok)} {json.dumps(text, ensure_ascii=False)}", flush=True)
        if ok:
            with DB_WRITE_LOCK, self._connect() as c:
                c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('hourly_sample_v4', ?)", (str(time.time()),))

    def phase2_once(self) -> None:
        """2-bosqich tasdig'i: radar holati va tahlil bir marta adminga yuboriladi."""
        with self._connect() as c:
            if c.execute("SELECT 1 FROM watch_meta WHERE k = 'phase2_sent'").fetchone():
                return
        chat = self._alert_chat()
        status, table = self.radar.status(), analytics.report(self)
        ok = bool(chat)
        for part in [status, *split_message(table)] if chat else []:
            ok = bool(self.tg._call("sendMessage", {"chat_id": chat, "text": part}).get("ok")) and ok
        print(f"[phase2] ok={ok} {json.dumps(status, ensure_ascii=False)}", flush=True)
        print(f"[tahlil] {json.dumps(table[:6000], ensure_ascii=False)}", flush=True)
        if ok:
            with DB_WRITE_LOCK, self._connect() as c:
                c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('phase2_sent', ?)", (str(time.time()),))

    def probe(self, hours: int = 10) -> None:
        """Bir martalik: oxirgi N soatda har bir panel/servisning soatbay kirishlari va ochiq zakazlari logga."""
        now = time.time()
        rows: Dict[str, Dict[str, Any]] = {}
        def rec(k: str) -> Dict[str, Any]:
            return rows.setdefault(k, {"k": k, "h": [0] * hours, "p": 0, "last": 0.0, "open": [], "orders": []})
        with self._connect() as c:
            for r in c.execute(
                "SELECT o.panel, o.service_id, m.joined_at, m.is_premium_on_join p FROM order_link_members m "
                "JOIN panel_orders o ON o.order_id = m.order_id WHERE m.joined_at > ?", (now - hours * 3600,)):
                x = rec(f"{r['panel']}:{r['service_id']}")
                x["h"][hours - 1 - min(hours - 1, int((now - r["joined_at"]) // 3600))] += 1
                x["p"] += r["p"]
                x["last"] = max(x["last"], r["joined_at"])
            for r in c.execute("SELECT * FROM panel_orders WHERE panel != 'manual' AND order_id NOT LIKE 'DRY_%' AND (created_at > ? "
                               "OR (created_at > ? AND LOWER(status) IN ('pending','processing','in progress'))) ORDER BY created_at",
                               (now - 24 * 3600, now - 7 * 86400)):
                x = rec(f"{r['panel']}:{r['service_id']}")
                item = [r["order_id"], r["status"], r["qty"], r["remains"], r["joins_total"], round((now - r["created_at"]) / 3600, 1)]
                (x["open"] if str(r["status"]).lower() in ("pending", "processing", "in progress") else x["orders"]).append(item)
            meta = dict(c.execute("SELECT k, v FROM big5_runtime_meta WHERE k IN ('comp_deficit_2x')").fetchall())
            comp = c.execute("SELECT COALESCE(SUM(qty_needed - qty_filled), 0) FROM compensation_queue WHERE qty_needed > qty_filled").fetchone()[0]
            drip = [list(r) for r in c.execute("SELECT tier_group, COUNT(*), SUM(qty) FROM drip_queue WHERE executed = 0 GROUP BY 1")]
        for x in rows.values():
            x["last"] = round((now - x["last"]) / 60) if x["last"] else None
            x["orders"] = x["orders"][-6:]
            x["open"] = x["open"][-6:]
            print(f"[probe] {json.dumps(x)}", flush=True)
        print(f"[probe_q] {json.dumps({'comp_queue': comp, 'meta': meta, 'drip': drip})}", flush=True)

    # ---------------- ishga tushirish ----------------
    def start(self) -> None:
        def scan() -> None:
            done = {"checked": 0, "left": 0, "star": 0}
            last_log = time.time()
            while True:
                try:
                    for k, v in self.check_batch().items():
                        done[k] += v
                    if time.time() - last_log >= 600:
                        with self._connect() as c:
                            young = c.execute("SELECT COUNT(*) FROM user_joins WHERE status!='left' AND is_premium=1 AND joined_ts > ?", (time.time() - H72,)).fetchone()[0]
                        print(f"[nazorat_scan] {json.dumps({**done, 'under72h': young, 'sec': int(time.time() - last_log)})}", flush=True)
                        done, last_log = {"checked": 0, "left": 0, "star": 0}, time.time()
                except Exception as exc:
                    print(f"[nazorat] scan xato: {exc!r}", flush=True)
                    time.sleep(30)
                time.sleep(1)

        def alerts() -> None:
            n = 0
            while True:
                try:
                    self.collect()
                    self.cleanup.sync_exits()
                    queued = self.sync_queue()
                    if n % 10 == 0:
                        print(f"[ledger] {json.dumps({**self.ledger(), 'queue': queued})}", flush=True)
                        print(f"[totals] {json.dumps({**self.totals(), 'telegram_members': self.tg._call('getChatMemberCount', {'chat_id': getattr(self.tg, 'group_id', '')}).get('result')})}", flush=True)
                    self.loss_alert(time.time())
                    self.hourly_tick(time.time())
                    if n % 30 == 0:
                        print(f"[nazorat] {json.dumps(self.report(), ensure_ascii=False)}", flush=True)
                except Exception as exc:
                    print(f"[nazorat] alert xato: {exc!r}", flush=True)
                n += 1
                time.sleep(60)

        chat = self._alert_chat()
        info = self.tg._call("getChat", {"chat_id": chat}) if chat else {}
        print(f"[nazorat] boshlandi | monitor_only={monitor_only()} | alert_chat_type={(info.get('result') or {}).get('type')} ok={info.get('ok')}", flush=True)
        def tracked_once() -> None:
            try:
                api_check(self.tg, [(o[0], o[1]) for o in MANUAL_ORDERS])
                print(f"[summary] {json.dumps(self.summary(), ensure_ascii=False)}", flush=True)
                print(f"[unmapped] {json.dumps(self.cleanup.unmapped(), ensure_ascii=False)}", flush=True)
                self.send_sample()
                self.phase2_once()
                with self._connect() as c:
                    sent = c.execute("SELECT 1 FROM watch_meta WHERE k = 'loss_sample'").fetchone()
                if not sent and self.loss_alert(time.time(), sample=True):
                    with DB_WRITE_LOCK, self._connect() as c:
                        c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('loss_sample', ?)", (str(time.time()),))
                self.scan_tracked()
                time.sleep(120)  # restartdan keyingi update navbati bo'shasin
                self.log_day_report()
            except Exception as exc:
                print(f"[link_scan] xato: {exc!r}", flush=True)

        self.cleanup.start()
        self.radar.start()

        def minus() -> None:
            try:
                minus_report.run_once(self)
            except Exception as exc:
                print(f"[minus_report] xato: {exc!r}", flush=True)

        threading.Thread(target=minus, daemon=True).start()

        def purge() -> None:
            try:
                group_purge.run(self)
                userbot_purge.run(self)
            except Exception as exc:
                print(f"[purge] xato: {exc!r}", flush=True)

        threading.Thread(target=purge, daemon=True).start()
        for fn in (scan, alerts, tracked_once):
            threading.Thread(target=fn, daemon=True).start()
