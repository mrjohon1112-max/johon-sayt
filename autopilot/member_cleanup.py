"""Chiqish jurnali, yulduzi o'chganlarni xavfsiz tozalash (default O'CHIQ) va manbalar kesimida soatlik hisob.

Sozlamalar (Railway Variables):
  CLEANUP_DRY_RUN       true (default: hech kim chiqarilmaydi, 20 ta nomzod ro'yxati yuboriladi) | false (real tozalash)

Qat'iy filtr: bazada oldin PREMIUM bo'lgan (star_lost=1) VA hozirgi getChatMember javobida yulduzi yo'qligi
aniq tasdiqlangan a'zogina chiqariladi. Xato/timeout/FloodWait bo'lsa chiqarilmaydi.
  CLEANUP_BATCH         bir partiyada nechta (10)
  CLEANUP_PAUSE         har amal orasidagi pauza, soniya (3)
  CLEANUP_BATCH_PAUSE   partiyalar orasidagi pauza, soniya (60)
  CLEANUP_HOURLY_LIMIT  soatiga ko'pi bilan (100)
  CLEANUP_DAILY_LIMIT   24 soatda ko'pi bilan (1000)
"""
import math
import os
import threading
import time
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from db_utils import DB_WRITE_LOCK

DEFAULTS = {"BATCH": 10, "PAUSE": 3, "BATCH_PAUSE": 60, "HOURLY_LIMIT": 100, "DAILY_LIMIT": 1000}
LINKLESS, UNKNOWN, OTHER = ("username/linksiz", 0), ("noma'lum", 0), ("boshqa link", 0)


def dry_run() -> bool:
    # faqat aniq "false" real tozalashni yoqadi
    return os.environ.get("CLEANUP_DRY_RUN", "").strip().lower() not in ("false", "0", "no", "off")


# oldin Premium (star_lost faqat is_premium=1 bo'lganlarga qo'yiladi), 1 soat oldin ham yulduzsiz deb topilgan
CANDIDATE = "star_lost = 1 AND is_premium = 0 AND status != 'left' AND star_lost_ts > 0 AND star_lost_ts <= ?"
CONFIRM_AFTER = 3600
PREVIEW_SIZE = 20


def cfg(name: str) -> float:
    try:
        return max(0.0, float(os.environ.get(f"CLEANUP_{name}", "") or DEFAULTS[name]))
    except ValueError:
        print(f"[cleanup] CLEANUP_{name} noto'g'ri, default {DEFAULTS[name]} olindi", flush=True)
        return float(DEFAULTS[name])


def label(src: Tuple[str, int]) -> str:
    return f"{src[0]} #{src[1]}" if src[1] else src[0]


class MemberCleanup:
    def __init__(self, watch: Any) -> None:
        self.w, self.tg = watch, watch.tg
        self.sleep = time.sleep
        self.stopped = ""
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS member_exit_log (user_id INTEGER, ts REAL, reason TEXT, username TEXT, full_name TEXT, "
                      "invite_link TEXT, site TEXT, service_id INTEGER, order_id TEXT, is_premium INTEGER, PRIMARY KEY (user_id, ts, reason))")
            c.execute("CREATE INDEX IF NOT EXISTS idx_exit_ts ON member_exit_log(ts)")
            c.execute("CREATE TABLE IF NOT EXISTS cleanup_skip (user_id INTEGER PRIMARY KEY, until REAL NOT NULL, why TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS cleanup_unban (user_id INTEGER PRIMARY KEY)")
            c.execute("CREATE TABLE IF NOT EXISTS watch_floods (ts REAL, seconds REAL, source TEXT)")

    # ---------------- manba (sayt / servis ID) ----------------
    def _rows(self, where: str, args: tuple) -> List[Dict[str, Any]]:
        """user_joins qatorlari + ularning manbasi (sayt, servis ID, zakaz, link)."""
        with self.w._connect() as c:
            have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            olm = "panel_orders" in have and "order_link_members" in have
            join = (" LEFT JOIN (SELECT user_id, order_id, MAX(joined_at) FROM order_link_members WHERE user_id IN "
                    f"(SELECT user_id FROM user_joins u WHERE {where}) GROUP BY user_id) o ON o.user_id = u.user_id") if olm else ""
            rows = [dict(r) for r in c.execute(
                f"SELECT u.user_id, u.username, u.full_name, u.left_ts, u.is_premium, u.star_lost, m.link link, {'o.order_id' if olm else 'NULL'} oid FROM user_joins u "
                f"LEFT JOIN member_link m ON m.user_id = u.user_id{join} WHERE {where}", (args + args) if olm else args)]
            orders, links = {}, {}
            if "panel_orders" in have:
                for p in c.execute("SELECT panel, service_id, order_id, invite_link FROM panel_orders ORDER BY id"):
                    src = (str(p["panel"]), int(p["service_id"] or 0))
                    orders[str(p["order_id"])] = src
                    links[str(p["invite_link"]).split("#", 1)[0]] = (src, str(p["order_id"]))
        for r in rows:
            link, oid = r["link"], str(r["oid"] or "")
            if link == "":
                src, oid = LINKLESS, ""
            elif oid in orders:
                src = orders[oid]
            elif link:
                src, oid = links.get(link, (OTHER, ""))
            else:
                src, oid = UNKNOWN, ""
            r.update(src=src, oid=oid)
        return rows

    def _log_exit(self, rows: List[Dict[str, Any]], reason: str, ts: Optional[float] = None) -> None:
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.executemany("INSERT OR IGNORE INTO member_exit_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (r["user_id"], ts or r["left_ts"], reason, r.get("username") or "", r.get("full_name") or "",
                 r["link"] or None, r["src"][0], r["src"][1], r["oid"], int(bool(r.get("is_premium") or r.get("star_lost"))))
                for r in rows])

    def sync_exits(self) -> None:
        """Eventsiz (skaner topgan) yoki eski chiqishlarni ham jurnalga yozadi."""
        rows = self._rows("u.status = 'left' AND u.left_ts > 0 AND NOT EXISTS (SELECT 1 FROM member_exit_log e "
                          "WHERE e.user_id = u.user_id AND e.ts >= u.left_ts - 600)", ())
        self._log_exit(rows, "left")

    def is_own_removal(self, upd: Dict[str, Any]) -> bool:
        cm = upd.get("chat_member") or {}
        new = cm.get("new_chat_member") or {}
        uid = (new.get("user") or {}).get("id")
        if str(new.get("status")) not in ("left", "kicked") or not uid:
            return False
        with self.w._connect() as c:
            return bool(c.execute("SELECT 1 FROM member_exit_log WHERE user_id = ? AND reason = 'bot_removed' AND ts > ?",
                                  (uid, time.time() - 600)).fetchone())

    def on_update(self, upd: Dict[str, Any]) -> None:
        """O'zi chiqqan / admin chiqargan a'zoni darhol jurnalga yozadi."""
        cm = upd.get("chat_member") or {}
        group = str(getattr(self.tg, "group_id", "") or "")
        if not cm or (group and str((cm.get("chat") or {}).get("id", group)) != group):
            return
        old = str((cm.get("old_chat_member") or {}).get("status") or "")
        new = cm.get("new_chat_member") or {}
        user = new.get("user") or {}
        uid = int(user.get("id") or 0)
        if not uid or str(new.get("status")) not in ("left", "kicked") or old in ("left", "kicked") or self.is_own_removal(upd):
            return
        actor = int((cm.get("from") or {}).get("id") or uid)
        rows = self._rows("u.user_id = ?", (uid,))
        if not rows:  # bazada yo'q (kuzatuvdan oldin kirgan)
            rows = [{"user_id": uid, "link": None, "src": UNKNOWN, "oid": ""}]
        rows[0]["username"] = user.get("username") or rows[0].get("username")
        rows[0]["is_premium"] = user.get("is_premium") or rows[0].get("is_premium")
        self._log_exit(rows[:1], "left" if actor == uid else "admin", time.time())

    # ---------------- tozalash ----------------
    def flood(self, seconds: float, source: str) -> None:
        print(f"[floodwait] {source}: {seconds:.0f}s kutilmoqda", flush=True)
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.execute("INSERT INTO watch_floods VALUES (?, ?, ?)", (time.time(), seconds, source))

    def _call(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """FloodWait bo'lsa Telegram aytgan vaqtni kutib davom etadi."""
        for _ in range(5):
            res = self.tg._call(method, payload)
            wait = (res.get("parameters") or {}).get("retry_after")
            if not wait:
                break
            self.flood(float(wait), method)
            self.sleep(float(wait) + 1)
        if not res.get("ok"):
            print(f"[cleanup] {method} xato user={payload.get('user_id')}: {res.get('error_code')} {res.get('description')}", flush=True)
        return res

    def _removed_since(self, sec: float) -> int:
        with self.w._connect() as c:
            return c.execute("SELECT COUNT(*) FROM member_exit_log WHERE reason = 'bot_removed' AND ts > ?", (time.time() - sec,)).fetchone()[0]

    def queue_size(self) -> int:
        with self.w._connect() as c:
            return c.execute(f"SELECT COUNT(*) FROM user_joins WHERE {CANDIDATE} AND user_id NOT IN "
                             "(SELECT user_id FROM cleanup_skip WHERE until > ?)",
                             (time.time() - CONFIRM_AFTER, time.time())).fetchone()[0]

    def candidates(self, limit: int) -> List[Dict[str, Any]]:
        now = time.time()
        return self._rows(f"u.user_id IN (SELECT user_id FROM user_joins WHERE {CANDIDATE} AND user_id NOT IN "
                          "(SELECT user_id FROM cleanup_skip WHERE until > ?) ORDER BY star_lost_ts LIMIT ?)",
                          (now - CONFIRM_AFTER, now, limit))

    def verify(self, uid: int) -> bool:
        """True faqat Telegram aniq javob bergan va a'zo guruhda, yulduzsiz bo'lsa. Shubha bo'lsa False."""
        res = self._call("getChatMember", {"chat_id": self.tg.group_id, "user_id": uid})
        cm = res.get("result") or {}
        st, user = str(cm.get("status") or ""), cm.get("user") or {}
        now = time.time()
        if not res.get("ok") or not st or int(user.get("id") or 0) != uid:
            self._skip(uid, 3600, "tekshirib bo'lmadi")
        elif st in ("left", "kicked") or (st == "restricted" and cm.get("is_member") is False):
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute("UPDATE user_joins SET status = 'left', left_ts = ? WHERE user_id = ?", (now, uid))
        elif st not in ("member", "restricted") or user.get("is_bot"):
            self._skip(uid, 365 * 86400, "admin/bot")
        elif user.get("is_premium"):  # yulduzi bor -> hech qachon chiqarilmaydi
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute("UPDATE user_joins SET is_premium = 1, star_lost = 0, star_on_ts = ? WHERE user_id = ?", (now, uid))
        else:
            return True
        return False

    def preview(self) -> int:
        """DRY_RUN: birinchi nomzodlar ro'yxatini bir marta yuboradi, hech kimni chiqarmaydi."""
        with self.w._connect() as c:
            if c.execute("SELECT 1 FROM watch_meta WHERE k = 'cleanup_preview'").fetchone():
                return 0
        found: List[Dict[str, Any]] = []
        for r in self.candidates(PREVIEW_SIZE * 2):
            self.sleep(cfg("PAUSE"))
            if len(found) < PREVIEW_SIZE and self.verify(r["user_id"]):
                found.append(r)
        if not found:
            return 0
        lines = [f"🧪 DRY_RUN: tozalash nomzodlari (hech kim chiqarilmadi)", f"Jami navbatda: {self.queue_size():,}. Birinchi {len(found)} tasi:"]
        for i, r in enumerate(found, 1):
            name = f"@{r['username']}" if r.get("username") else "username yo'q"
            via = r["link"] or ("@username/linksiz" if r["link"] == "" else "link noma'lum")
            lines.append(f"{i}. ID {r['user_id']} | {name} | {label(r['src'])} | {via}")
        lines.append("\nTasdiqlasangiz chatda (Replit) «tozalashni yoq» deb yozing.")
        text = "\n".join(lines)
        print(f"[cleanup_preview] {' || '.join(lines)}", flush=True)
        if self.tg.alert(text):
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('cleanup_preview', ?)", (str(time.time()),))
        return len(found)

    def _skip(self, uid: int, sec: float, why: str) -> None:
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.execute("INSERT OR REPLACE INTO cleanup_skip VALUES (?, ?, ?)", (uid, time.time() + sec, why))

    def _unban(self, uid: int) -> bool:
        """Chiqarilgan odam keyin qayta kira olishi uchun; muvaffaqiyatsiz bo'lsa navbatda qoladi."""
        res = self._call("unbanChatMember", {"chat_id": self.tg.group_id, "user_id": uid, "only_if_banned": "true"})
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.execute("DELETE FROM cleanup_unban WHERE user_id = ?" if res.get("ok") else "INSERT OR IGNORE INTO cleanup_unban VALUES (?)", (uid,))
        return bool(res.get("ok"))

    def step(self) -> int:
        """Bitta kichik partiya. Qaytaradi: chiqarilganlar soni."""
        with self.w._connect() as c:
            pending = [r[0] for r in c.execute("SELECT user_id FROM cleanup_unban LIMIT 20")]
        for uid in pending:  # tozalash o'chirilsa ham chala qolgan unban tugatiladi
            self._unban(uid)
            self.sleep(cfg("PAUSE"))
        if self.stopped or not self.tg.group_id:
            return 0
        if dry_run():
            self.preview()
            return 0
        room = int(min(cfg("BATCH"), cfg("HOURLY_LIMIT") - self._removed_since(3600), cfg("DAILY_LIMIT") - self._removed_since(86400)))
        if room <= 0:
            return 0
        removed = 0
        for r in self.candidates(room):
            uid = r["user_id"]
            self.sleep(cfg("PAUSE"))
            if self.verify(uid):
                now = time.time()
                self._log_exit([r], "bot_removed", now)  # chiqarishdan OLDIN saqlanadi
                ban = self._call("banChatMember", {"chat_id": self.tg.group_id, "user_id": uid, "revoke_messages": "false"})
                if not ban.get("ok"):
                    with DB_WRITE_LOCK, self.w._connect() as c:
                        c.execute("DELETE FROM member_exit_log WHERE user_id = ? AND ts = ? AND reason = 'bot_removed'", (uid, now))
                    self._skip(uid, 86400, str(ban.get("description"))[:100])
                    if "rights" in str(ban.get("description", "")).lower():
                        self.stopped = "botda a'zo chiqarish huquqi yo'q"
                        if hasattr(self.tg, "alert"):
                            self.tg.alert(f"🚨 TOZALASH TO'XTADI: {self.stopped}")
                        break
                    continue
                with DB_WRITE_LOCK, self.w._connect() as c:
                    c.execute("INSERT OR IGNORE INTO cleanup_unban VALUES (?)", (uid,))
                    c.execute("UPDATE user_joins SET status = 'left', left_ts = ? WHERE user_id = ?", (now, uid))
                self._unban(uid)
                removed += 1
        if removed:
            print(f"[cleanup] chiqarildi={removed} navbatda={self.queue_size()}", flush=True)
        return removed

    def start(self) -> None:
        def loop() -> None:
            while True:
                try:
                    self.step()
                except Exception as exc:
                    print(f"[cleanup] xato: {exc!r}", flush=True)
                self.sleep(max(5.0, cfg("BATCH_PAUSE")))
        print(f"[cleanup] dry_run={dry_run()} navbatda={self.queue_size()} " + " ".join(f"{k}={cfg(k):g}" for k in DEFAULTS), flush=True)
        threading.Thread(target=loop, daemon=True).start()

    # ---------------- soatlik hisobot qatorlari ----------------
    def hourly_lines(self, a: float, b: float) -> List[str]:
        with self.w._connect() as c:
            j = c.execute(
                "SELECT COALESCE(SUM(l), 0) l, COALESCE(SUM(l AND p), 0) lp, COALESCE(SUM(NOT l), 0) o, COALESCE(SUM(NOT l AND p), 0) op "
                "FROM (SELECT COALESCE(m.link, '') != '' l, (u.is_premium = 1 OR u.star_lost = 1) p FROM user_joins u "
                "LEFT JOIN member_link m ON m.user_id = u.user_id WHERE u.joined_ts >= ? AND u.joined_ts < ?)", (a, b)).fetchone()
            ex = {(r[0], r[1]): r[2] for r in c.execute(
                "SELECT reason, is_premium, COUNT(*) FROM member_exit_log WHERE ts >= ? AND ts < ? GROUP BY 1, 2", (a, b))}
            gone = Counter({(r[0], r[1]): r[2] for r in c.execute(
                "SELECT site, service_id, COUNT(*) FROM member_exit_log WHERE ts >= ? AND ts < ? AND is_premium = 1 "
                "AND reason != 'bot_removed' GROUP BY 1, 2", (a, b))})
            fl = c.execute("SELECT COUNT(*), COALESCE(MAX(seconds), 0) FROM watch_floods WHERE ts >= ? AND ts < ?", (a, b)).fetchone()
        off = Counter(r["src"] for r in self._rows("u.star_lost = 1 AND u.star_lost_ts >= ? AND u.star_lost_ts < ?", (a, b)))
        out = [f"📥 Qo'shildi (1 soatda): link +{j['l']:,} (⭐{j['lp']:,}) | username/linksiz +{j['o']:,} (⭐{j['op']:,})",
               f"🧹 Qat'iy filtr bilan tozalandi: {ex.get(('bot_removed', 1), 0) + ex.get(('bot_removed', 0), 0):,}",
               f"🚶 O'zi chiqdi: Premium {ex.get(('left', 1), 0):,} | oddiy {ex.get(('left', 0), 0):,}"]
        admin = ex.get(("admin", 1), 0) + ex.get(("admin", 0), 0)
        if admin:
            out.append(f"👮 Admin chiqargan: {admin:,}")
        top = sorted(set(off) | set(gone), key=lambda s: -(off[s] + gone[s]))[:5]
        out += ["", "🔻 Muammoli manbalar (1 soat): 💫o'chdi | 📤Premium chiqdi"]
        out += [f"• {label(s)}: {off[s]:,} | {gone[s]:,}" for s in top] or ["• yo'q"]

        t = self.w.started
        mult = float(os.environ.get("COMP_MULTIPLIER", "") or 2)
        lost = Counter(r["src"] for r in self._rows(
            "((u.status = 'left' AND u.left_ts >= ? AND (u.is_premium = 1 OR u.star_lost = 1)) OR (u.star_lost = 1 AND u.star_lost_ts >= ?))", (t, t)))
        cov = Counter(r["src"] for r in self._rows(
            "u.joined_ts >= ? AND (u.is_premium = 1 OR u.star_lost = 1) AND NOT EXISTS (SELECT 1 FROM watch_alerts a "
            "WHERE a.user_id = u.user_id AND a.kind = 'left' AND a.ts >= ? AND a.joined_ts < ?)", (t, t, t)))
        out += ["", "♻️ Manba bo'yicha: yo'qotilgan | qoplandi | qoldi"]
        out += [f"• {label(s)}: {n:,} | {cov[s]:,} | {max(0, math.ceil(n * mult) - cov[s]):,}" for s, n in lost.most_common(5)] or ["• yo'q"]

        state = "DRY_RUN (hech kim chiqarilmaydi)" if dry_run() else "YOQILGAN (faqat oldin Premium, yulduzi o'chgan)"
        out += ["", f"🤖 FloodWait: {'yo‘q' if not fl[0] else f'{fl[0]} marta (eng uzun {fl[1]:.0f}s)'}",
                f"🧹 Tozalash: {state}{' — TO‘XTAGAN: ' + self.stopped if self.stopped else ''} | navbatda {self.queue_size():,}"]
        return out
