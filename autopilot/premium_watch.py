"""Premium a'zolar nazorati (FAQAT KUZATUV): 48h/72h, chiqish, yulduz o'chishi, linklar kesimida hisobot."""
import json
import os
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from db_utils import DB_WRITE_LOCK, connect_sqlite

TZ = timezone(timedelta(hours=5))
MAIN_LINK = "https://t.me/+yN-ams4BCr84ZDRi"
H48, H72 = 48 * 3600, 72 * 3600


def monitor_only() -> bool:
    return os.environ.get("MONITOR_ONLY", "").strip().lower() in ("1", "true", "yes", "on")


def install_order_block() -> None:
    """Panellarga action=add / action=refill so'rovlarini jarayon darajasida to'sadi."""
    real = urllib.request.urlopen

    def guarded(req: Any, *a: Any, **kw: Any) -> Any:
        body = getattr(req, "data", None) or (a[0] if a else kw.get("data")) or b""
        url = str(getattr(req, "full_url", req))
        blob = (url.encode() + b"&" + (body if isinstance(body, bytes) else b"")).replace(b" ", b"")
        if any(x in blob for x in (b"action=add", b"action=refill", b'"action":"add"', b'"action":"refill"')):
            raise urllib.error.URLError("MONITOR_ONLY: zakaz/refill o'chirilgan")
        return real(req, *a, **kw)

    urllib.request.urlopen = guarded


class PremiumWatch:
    def __init__(self, db_path: Any, tg: Any, main_link: str = MAIN_LINK) -> None:
        self.db_path, self.tg, self.main = db_path, tg, main_link
        self._init_db()

    def _connect(self):
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with DB_WRITE_LOCK, self._connect() as c:
            cols = {r["name"] for r in c.execute("PRAGMA table_info(user_joins)")}
            for col, typ in (("star_lost", "INTEGER"), ("star_lost_ts", "REAL"), ("last_star_check_ts", "REAL")):
                if col not in cols:
                    c.execute(f"ALTER TABLE user_joins ADD COLUMN {col} {typ} NOT NULL DEFAULT 0")
            c.execute("CREATE TABLE IF NOT EXISTS member_link (user_id INTEGER PRIMARY KEY, link TEXT NOT NULL, ts REAL NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS watch_alerts (user_id INTEGER, kind TEXT, ts REAL, joined_ts REAL, sent INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, kind, ts))")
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

    # ---------------- link ----------------
    def _known_links(self) -> Dict[str, str]:
        names = {}
        with self._connect() as c:
            if c.execute("SELECT 1 FROM sqlite_master WHERE name='panel_orders'").fetchone():
                for r in c.execute("SELECT invite_link, link_name FROM panel_orders ORDER BY id"):
                    names[str(r["invite_link"]).split("#", 1)[0]] = str(r["link_name"])
        names[self.main] = "⭐ ASOSIY LINK"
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
        cm = upd.get("chat_member") or {}
        group = str(getattr(self.tg, "group_id", "") or "")
        if not cm or (group and str((cm.get("chat") or {}).get("id", group)) != group):
            return
        old = str((cm.get("old_chat_member") or {}).get("status") or "")
        new = cm.get("new_chat_member") or {}
        uid = int((new.get("user") or {}).get("id") or 0)
        if not uid or old not in ("left", "kicked") or str(new.get("status")) not in ("member", "restricted"):
            return
        link = self.resolve(str((cm.get("invite_link") or {}).get("invite_link") or ""))
        with DB_WRITE_LOCK, self._connect() as c:
            c.execute("INSERT OR REPLACE INTO member_link VALUES (?, ?, ?)", (uid, link, time.time()))

    # ---------------- hodisalar ----------------
    def collect(self) -> None:
        with DB_WRITE_LOCK, self._connect() as c:
            c.execute("INSERT OR IGNORE INTO watch_alerts (user_id, kind, ts, joined_ts) SELECT user_id, 'left', left_ts, joined_ts "
                      "FROM user_joins WHERE status = 'left' AND left_ts > 0 AND (is_premium = 1 OR star_lost = 1)")
            c.execute("INSERT OR IGNORE INTO watch_alerts (user_id, kind, ts, joined_ts) SELECT user_id, 'star', star_lost_ts, joined_ts "
                      "FROM user_joins WHERE star_lost = 1 AND star_lost_ts > 0")

    def _alert_chat(self) -> str:
        chat, group = str(getattr(self.tg, "chat_id", "")), str(getattr(self.tg, "group_id", ""))
        # foydalanuvchi ID lari guruhning o'ziga ketmasin
        return os.environ.get("ADMIN_ID", "").strip() if chat == group else chat

    def send_alerts(self) -> int:
        with self._connect() as c:
            rows = [dict(r) for r in c.execute(
                "SELECT a.user_id, a.kind, a.ts, a.joined_ts, COALESCE(m.link, '') link FROM watch_alerts a "
                "LEFT JOIN member_link m ON m.user_id = a.user_id WHERE a.sent = 0 ORDER BY (m.link = ?) DESC, a.ts LIMIT 75", (self.main,))]
            pending = c.execute("SELECT COUNT(*) FROM watch_alerts WHERE sent = 0").fetchone()[0]
        chat = self._alert_chat()
        if not rows or not chat:
            return 0
        names, sent = self._known_links(), 0
        for i in range(0, len(rows), 25):
            part = rows[i:i + 25]
            lines = [f"🚨 PREMIUM NAZORAT (navbatda jami {pending - sent:,})"]
            for r in part:
                what = "❌ chiqdi" if r["kind"] == "left" else "💫 yulduzi o'chdi"
                if 0 < r["joined_ts"] < r["ts"] - 1:
                    h = (r["ts"] - r["joined_ts"]) / 3600
                    since = f"kirgan {datetime.fromtimestamp(r['joined_ts'], TZ):%d.%m %H:%M}, {int(h // 24)} kun {int(h % 24)} soat"
                else:
                    since = "kirgan vaqti noma'lum"
                label = names.get(r["link"], r["link"]) if r["link"] else "link noma'lum"
                lines.append(f"• ID {r['user_id']} | {what} | {label} | {since}")
            res = self.tg._call("sendMessage", {"chat_id": chat, "text": "\n".join(lines)[:4000]})
            if not res.get("ok"):
                break
            with DB_WRITE_LOCK, self._connect() as c:
                c.executemany("UPDATE watch_alerts SET sent = 1 WHERE user_id = ? AND kind = ? AND ts = ?",
                              [(r["user_id"], r["kind"], r["ts"]) for r in part])
            sent += len(part)
        return sent

    # ---------------- getChatMember tekshiruvi ----------------
    def check_batch(self, size: int = 400, pause: float = 0.06) -> Dict[str, int]:
        now = time.time()
        alive = "u.status != 'left' AND u.is_premium = 1 AND u.star_lost = 0"
        with self._connect() as c:
            ids: List[int] = [r[0] for r in c.execute(
                f"SELECT u.user_id FROM member_link m JOIN user_joins u ON u.user_id = m.user_id WHERE m.link = ? AND {alive} "
                "AND u.last_star_check_ts < ? ORDER BY u.last_star_check_ts LIMIT ?", (self.main, now - 600, size // 2))]
            for cond, args, limit in (("u.joined_ts > ?", (now - H72,), size * 4 // 5), ("u.joined_ts <= ?", (now - H72,), size)):
                for r in c.execute(f"SELECT u.user_id FROM user_joins u WHERE {alive} AND {cond} AND u.last_star_check_ts < ? "
                                   "ORDER BY u.last_star_check_ts LIMIT ?", (*args, now - 600, limit)):
                    if len(ids) < limit and r[0] not in ids:
                        ids.append(r[0])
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
                if res.get("ok") and gone:
                    c.execute("UPDATE user_joins SET status='left', left_ts=?, last_star_check_ts=? WHERE user_id=? AND status!='left'", (ts, ts, uid))
                    stats["left"] += 1
                elif res.get("ok") and st and not user.get("is_premium"):
                    c.execute("UPDATE user_joins SET is_premium=0, star_lost=1, star_lost_ts=?, last_star_check_ts=? WHERE user_id=?", (ts, ts, uid))
                    stats["star"] += 1
                else:
                    c.execute("UPDATE user_joins SET last_star_check_ts=? WHERE user_id=?", (ts, uid))
                stats["checked"] += 1
        if flood:
            print(f"[nazorat] FloodWait {flood[0]:.0f}s", flush=True)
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

    def report(self) -> str:
        s, names = self.stats(), self._known_links()
        t = s["total"]
        active = t["p72"] + t["p48"] + t["young"]
        out = [f"🛡 PREMIUM NAZORAT — {datetime.now(TZ):%d.%m %H:%M}",
               f"Faol Premium (dublikatsiz): {active:,}",
               f"✅ Pishgan 48h+: {t['p72'] + t['p48']:,} (shundan 72h+: {t['p72']:,}; 48–72h: {t['p48']:,})",
               f"⏳ Pishmoqda <48h: {t['young']:,}",
               f"❌ Chiqqan: {t['gone']:,} | 💫 Yulduzi o'chgan: {t['star']:,}",
               "", "📅 Ochilish jadvali (hozirgi a'zolar, chiqmasa):"]
        out += [f"• {d[8:]}.{d[5:7]}: 48h → +{v[0]:,} | 72h → +{v[1]:,}" for d, v in s["plan"].items()] or ["• kutilayotgani yo'q"]
        out += ["", "🔗 Linklar: ✅48h+ | ⏳<48h | ❌chiqdi | 💫o'chdi"]
        def row(label: str, x: Dict[str, Any]) -> str:
            return f"• {label}: {(x['p72'] or 0) + (x['p48'] or 0):,} | {x['young'] or 0:,} | {x['gone'] or 0:,} | {x['star'] or 0:,}"
        by = {x["link"]: x for x in s["links"]}
        zero = {"p72": 0, "p48": 0, "young": 0, "gone": 0, "star": 0}
        out.append(row(names[self.main], by.pop(self.main, zero)))
        unknown = by.pop("", zero)
        rest = sorted(by.items(), key=lambda kv: -((kv[1]["p72"] or 0) + (kv[1]["p48"] or 0) + (kv[1]["young"] or 0)))
        out += [row(names.get(k, k), v) for k, v in rest[:12]]
        if rest[12:]:
            out.append(row(f"boshqa {len(rest) - 12} link", {k: sum(v[k] or 0 for _, v in rest[12:]) for k in zero}))
        out.append(row("link noma'lum", unknown))
        out.append("\nRejim: faqat kuzatuv, avto-zakaz va qoplash O'CHIQ." if monitor_only() else "")
        return "\n".join(out)[:4000]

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
                    sent = self.send_alerts()
                    if sent:
                        print(f"[nazorat_alert] yuborildi={sent}", flush=True)
                    if n % 30 == 0:
                        print(f"[nazorat] {json.dumps(self.report(), ensure_ascii=False)}", flush=True)
                except Exception as exc:
                    print(f"[nazorat] alert xato: {exc!r}", flush=True)
                n += 1
                time.sleep(60)

        chat = self._alert_chat()
        info = self.tg._call("getChat", {"chat_id": chat}) if chat else {}
        print(f"[nazorat] boshlandi | monitor_only={monitor_only()} | alert_chat_type={(info.get('result') or {}).get('type')} ok={info.get('ok')}", flush=True)
        def probe_once() -> None:
            try:
                self.probe()
            except Exception as exc:
                print(f"[probe] xato: {exc!r}", flush=True)

        for fn in (scan, alerts, probe_once):
            threading.Thread(target=fn, daemon=True).start()
