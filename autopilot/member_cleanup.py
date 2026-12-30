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
import json
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any, Dict, List, Optional, Tuple

from db_utils import DB_WRITE_LOCK

DEFAULTS = {"BATCH": 10, "PAUSE": 3, "BATCH_PAUSE": 60, "HOURLY_LIMIT": 100, "DAILY_LIMIT": 1000}
LINKLESS, UNKNOWN, OTHER = ("username/linksiz", 0), ("noma'lum", 0), ("boshqa link", 0)
MAIN_LINK = "https://t.me/+yN-ams4BCr84ZDRi"
MAIN_SOURCE = ("LordOfPanels", 15553)  # asosiy link; 15553 - LordOfPanels Premium servisi
GONE_ERRORS = ("member not found", "participant_id_invalid")  # Telegram: bu odam guruhda yo'q
# yangi sayt/link uchun kod o'zgartirmasdan: Telegram'da link nomini "sayt #ID" qilib qo'yish kifoya
NAME_RULE = re.compile(r"^\s*([A-Za-z][\w.\-]*)\s*#\s*(\d{1,7})\b")
MANUAL_RULE = re.compile(r"^MANUAL-([A-Za-z]+?)(\d+)$")
# bot/panel qo'ygan link nomlaridagi qisqa kodlar
BIG5_CODES = {"SP": "spiderpanel", "WS": "whalesmm", "ST": "smmttop", "SM": "smmmain", "7P": "sevenpanel"}
P_CODES = {"1X": "1xpanel", "SS": "smmserver", "GF": "growfollows", "SC": "smmcloud", "CS": "caspersmm",
           "LP": "lordofpanels", "SD": "smmdevil", "IG": "igprovider", "PK": "smmpanelking"}
NAME_FORMATS = (  # (regex, sayt guruhi, ID guruhi, kodlar lug'ati)
    (NAME_RULE, 1, 2, None),                                                              # sayt #ID
    (re.compile(r"^(SP|WS|ST|SM|7P)(\d+)_"), 1, 2, BIG5_CODES),                            # 7P21069_8014592
    (re.compile(r"^P(1X|SS|GF|SC|CS|LP|SD|IG|PK)_(\d+)_"), 1, 2, P_CODES),                 # P1X_750_334102
    (re.compile(r"^([A-Za-z0-9]*[A-Za-z]{3}[A-Za-z0-9]*)_(\d+)(?:_|$)"), 1, 2, None),      # SmmRz_5904_1511138
    (re.compile(r"^(\d{2,7})\s+([A-Za-z][\w.]{3,})$"), 2, 1, None),                          # 6674 SmmRz
)


def parse_name(name: Any) -> Optional[Tuple[str, int]]:
    """Link nomidan (sayt, servis ID); tanib bo'lmasa None."""
    for rx, site, sid, codes in NAME_FORMATS:
        m = rx.match(str(name or "").strip())
        if m:
            panel = codes[m.group(site)] if codes else m.group(site).lower()
            return ("sevenpanel" if panel == "7panel" else panel), int(m.group(sid))
    bare = re.fullmatch(r"\d{3,7}", str(name or "").strip())  # nomi faqat ID: sayt taxmin qilinmaydi
    return ("sayt?", int(bare.group())) if bare else None


H48, H72 = 48 * 3600, 72 * 3600
BAN_HOURS = 48


def source_of(link: Optional[str], oid: str, orders: Dict[str, Tuple[str, int]], links: Dict[str, Any]) -> Tuple[Tuple[str, int], str]:
    """(sayt, servis ID), zakaz raqami. link=None -> ma'lumot yo'q, link='' -> linksiz kirgan."""
    if link == "":
        return LINKLESS, ""
    if link and link.rstrip("….") != link:  # Telegram qisqartirgan link -> to'liq linkiga moslaymiz
        base = link.rstrip("….")
        link = next((k for k in [MAIN_LINK, *reversed(list(links))] if k.startswith(base)), link)
    if link == MAIN_LINK:
        return MAIN_SOURCE, ""
    if oid in orders:
        return orders[oid], oid
    if link:
        return links.get(link, (OTHER, ""))
    return UNKNOWN, ""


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
            c.execute("CREATE TABLE IF NOT EXISTS banned_users (user_id INTEGER PRIMARY KEY, blocked_at REAL NOT NULL, "
                      "unbanned_at REAL NOT NULL DEFAULT 0, retry_at REAL NOT NULL DEFAULT 0)")
            c.execute("CREATE TABLE IF NOT EXISTS ban_checked (user_id INTEGER PRIMARY KEY)")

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
        orders, links = self._order_maps()
        for r in rows:
            src, oid = source_of(r["link"], str(r["oid"] or ""), orders, links)
            r.update(src=src, oid=oid)
        return rows

    def _order_maps(self) -> Tuple[Dict[str, Tuple[str, int]], Dict[str, Any]]:
        """Bazadagi BARCHA link -> (sayt, ID) bog'lanishlari; har chaqiriqda qayta o'qiladi."""
        orders: Dict[str, Tuple[str, int]] = {}
        links: Dict[str, Any] = {}

        def add(link: Any, panel: Any, sid: Any, oid: Any = "") -> None:
            link = str(link or "").split("#", 1)[0]
            if not link.startswith("http") or not str(panel or "").strip():
                return
            src = (str(panel).strip().lower(), int(sid or 0))
            links.pop(link, None)  # eng so'nggisi oxirida turadi
            links[link] = (src, str(oid or ""))

        with self.w._connect() as c:
            have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            # nomidan tanilgan linklar (panel zakazi bo'lsa, u ustun)
            for r in c.execute("SELECT link, name FROM watch_links ORDER BY first_seen"):
                src = parse_name(r["name"])
                if src:
                    add(r["link"], *src)
            if "private_invite_links" in have:
                for r in c.execute("SELECT link_key, invite_link FROM private_invite_links ORDER BY created_ts"):
                    panel, _, sid = str(r["link_key"]).rpartition("_")
                    if sid.isdigit():
                        add(r["invite_link"], panel, sid)
            if "big5_runtime_meta" in have:
                for r in c.execute("SELECT k, v FROM big5_runtime_meta WHERE k LIKE 'slot_link_%:%'"):
                    panel, _, sid = str(r["k"])[len("slot_link_"):].partition(":")
                    if sid.isdigit():
                        add(r["v"], panel, sid)
            if "legacy_365d_orders" in have:
                for r in c.execute("SELECT panel_key, service_id, order_id, invite_link FROM legacy_365d_orders ORDER BY created_at"):
                    add(r["invite_link"], r["panel_key"], r["service_id"], r["order_id"])
                    orders[str(r["order_id"])] = (str(r["panel_key"]).lower(), int(r["service_id"] or 0))
            if "panel_orders" in have:
                named = "link_name" in {r[1] for r in c.execute("PRAGMA table_info(panel_orders)")}
                for p in c.execute(f"SELECT panel, service_id, order_id, invite_link{', link_name' if named else ''} FROM panel_orders ORDER BY id"):
                    panel, sid = str(p["panel"]), int(p["service_id"] or 0)
                    m = MANUAL_RULE.match(str(p["order_id"])) if panel == "manual" else None
                    if m:
                        panel, sid = m.group(1).lower(), int(m.group(2))
                    elif panel == "manual" and named and parse_name(p["link_name"]):
                        panel, sid = parse_name(p["link_name"])
                    add(p["invite_link"], panel, sid, p["order_id"])
                    orders[str(p["order_id"])] = (panel, sid)
        return orders, links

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

    def _track_ban(self, upd: Dict[str, Any]) -> None:
        cm = upd.get("chat_member") or {}
        group = str(getattr(self.tg, "group_id", "") or "")
        if not cm or (group and str((cm.get("chat") or {}).get("id", group)) != group):
            return
        new = cm.get("new_chat_member") or {}
        uid = int((new.get("user") or {}).get("id") or 0)
        if not uid:
            return
        if str(new.get("status")) == "kicked" and not self.is_own_removal(upd):
            self._add_ban(uid, time.time())
        elif str((cm.get("old_chat_member") or {}).get("status")) == "kicked":  # qo'lda yechilgan
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute("DELETE FROM banned_users WHERE user_id = ? AND unbanned_at = 0", (uid,))

    def _add_ban(self, uid: int, ts: float) -> None:
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.execute("INSERT INTO banned_users (user_id, blocked_at) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE "
                      "SET blocked_at = excluded.blocked_at, unbanned_at = 0, retry_at = 0 WHERE banned_users.unbanned_at > 0", (uid, ts))

    def discover_bans(self, limit: int = 100, pause: float = 0.3) -> int:
        """Eski bloklar: bazadagi chiqqan (va eski startup-unban ko'rmagan) a'zolardan 'kicked' larini topadi.
        Haqiqiy blok vaqti noma'lum, shuning uchun 48 soat topilgan paytdan sanaladi."""
        with self.w._connect() as c:
            old = c.execute("SELECT 1 FROM sqlite_master WHERE name = 'unban_recovery_done'").fetchone()
            where = "u.status = 'left'" + (" OR u.user_id NOT IN (SELECT user_id FROM unban_recovery_done)" if old else "")
            ids = [r[0] for r in c.execute(f"SELECT u.user_id FROM user_joins u WHERE ({where}) "
                                          "AND u.user_id NOT IN (SELECT user_id FROM ban_checked) LIMIT ?", (limit,))]
        for uid in ids:
            res = self._call("getChatMember", {"chat_id": self.tg.group_id, "user_id": uid})
            if int(res.get("error_code") or 0) == 429:
                break
            if (res.get("result") or {}).get("status") == "kicked":
                self._add_ban(uid, time.time())
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute("INSERT OR IGNORE INTO ban_checked VALUES (?)", (uid,))
            self.sleep(pause)
        return len(ids)

    def unban_step(self) -> int:
        """48 soatdan oshgan bloklarni kichik partiyada yechadi."""
        now = time.time()
        with self.w._connect() as c:
            ids = [r[0] for r in c.execute("SELECT user_id FROM banned_users WHERE unbanned_at = 0 AND blocked_at <= ? "
                                          "AND retry_at <= ? ORDER BY blocked_at LIMIT ?",
                                          (now - BAN_HOURS * 3600, now, int(cfg("BATCH"))))]
        done = 0
        for uid in ids:
            self.sleep(cfg("PAUSE"))
            res = self._call("getChatMember", {"chat_id": self.tg.group_id, "user_id": uid})
            st = str((res.get("result") or {}).get("status") or "")
            ok = bool(res.get("ok") and st)
            if ok and st == "kicked":
                ok = bool(self._call("unbanChatMember", {"chat_id": self.tg.group_id, "user_id": uid, "only_if_banned": "true"}).get("ok"))
                done += ok
                sql, args = "UPDATE banned_users SET unbanned_at = ? WHERE user_id = ?", (time.time(), uid)
            else:  # allaqachon blokda emas
                sql, args = "DELETE FROM banned_users WHERE user_id = ?", (uid,)
            if not ok:
                sql, args = "UPDATE banned_users SET retry_at = ? WHERE user_id = ?", (time.time() + 3600, uid)
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute(sql, args)
        if done:
            print(f"[blacklist] blokdan yechildi={done}", flush=True)
        return done

    def on_update(self, upd: Dict[str, Any]) -> None:
        """O'zi chiqqan / admin chiqargan a'zoni darhol jurnalga yozadi."""
        self._track_ban(upd)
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
        if any(x in str(res.get("description", "")).lower() for x in GONE_ERRORS):
            # allaqachon guruhda yo'q: navbatdan chiqadi (vaqti noma'lum -> yulduz o'chgan vaqt)
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute("UPDATE user_joins SET status = 'left', left_ts = star_lost_ts WHERE user_id = ?", (uid,))
        elif not res.get("ok") or not st or int(user.get("id") or 0) != uid:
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
        def bans() -> None:
            checked = 0
            while True:
                try:
                    n = self.discover_bans()
                    self.unban_step()
                    if n:
                        checked += n
                        if checked % 1000 < n or n < 100:
                            with self.w._connect() as c:
                                found = c.execute("SELECT COUNT(*) FROM banned_users").fetchone()[0]
                            print(f"[blacklist] tekshirildi={checked} topilgan_blok={found}", flush=True)
                except Exception as exc:
                    print(f"[blacklist] xato: {exc!r}", flush=True)
                self.sleep(5 if checked else 30)
        threading.Thread(target=bans, daemon=True).start()
        print(f"[cleanup] dry_run={dry_run()} navbatda={self.queue_size()} " + " ".join(f"{k}={cfg(k):g}" for k in DEFAULTS), flush=True)
        threading.Thread(target=loop, daemon=True).start()

    # ---------------- manba / link kesimi ----------------
    FIELDS = ("joined", "h_joined", "star48", "star72", "left48", "left72", "h_star", "h_left", "lost", "covered", "queue", "h_clean")

    def breakdown(self, a: float, b: float) -> Dict[Tuple[Tuple[str, int], str], Counter]:
        """{(manba, link): sonlar}. [a, b) - 'h_' ustunlari oralig'i. Premium = oldin yoki hozir yulduzli."""
        t, now = self.w.started, time.time()
        prem = "(u.is_premium = 1 OR u.star_lost = 1)"
        removed = "u.user_id IN (SELECT user_id FROM member_exit_log WHERE reason = 'bot_removed')"
        gone = f"(u.status = 'left' AND {prem} AND NOT {removed})"
        star = "(u.star_lost = 1 AND u.joined_ts > 0 AND u.star_lost_ts - u.joined_ts <= {})"
        left = gone[:-1] + " AND u.joined_ts > 0 AND u.left_ts - u.joined_ts <= {})"
        cand = (f"(u.star_lost = 1 AND u.is_premium = 0 AND u.status != 'left' AND u.star_lost_ts > 0 AND u.star_lost_ts <= {now - CONFIRM_AFTER} "
                f"AND u.user_id NOT IN (SELECT user_id FROM cleanup_skip WHERE until > {now}))")
        cov = (f"(u.joined_ts >= {t} AND {prem} AND u.user_id NOT IN (SELECT user_id FROM watch_alerts "
               f"WHERE kind = 'left' AND ts >= {t} AND joined_ts < {t}))")
        lost = f"((u.status = 'left' AND u.left_ts >= {t} AND {prem}) OR (u.star_lost = 1 AND u.star_lost_ts >= {t}))"
        cols = {"joined": "1", "h_joined": f"(u.joined_ts >= {a} AND u.joined_ts < {b})",
                "star48": star.format(H48), "star72": star.format(H72), "left48": left.format(H48), "left72": left.format(H72),
                "h_star": f"(u.star_lost = 1 AND u.star_lost_ts >= {a} AND u.star_lost_ts < {b})",
                "h_left": f"({gone} AND u.left_ts >= {a} AND u.left_ts < {b})", "lost": lost, "covered": cov, "queue": cand}
        with self.w._connect() as c:
            have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            olm = "order_link_members" in have
            sql = (f"SELECT m.link link, {'o.order_id' if olm else 'NULL'} oid, "
                   + ", ".join(f"SUM({v}) {k}" for k, v in cols.items())
                   + " FROM user_joins u LEFT JOIN member_link m ON m.user_id = u.user_id "
                   + ("LEFT JOIN (SELECT user_id, order_id, MAX(joined_at) FROM order_link_members GROUP BY user_id) o "
                      "ON o.user_id = u.user_id " if olm else "")
                   + "GROUP BY 1, 2")
            grouped = [dict(r) for r in c.execute(sql)]
            cleaned = [dict(r) for r in c.execute(
                "SELECT invite_link link, order_id oid, site, service_id, COUNT(*) n FROM member_exit_log "
                "WHERE reason = 'bot_removed' AND ts >= ? AND ts < ? GROUP BY 1, 2, 3, 4", (a, b))]
        orders, links = self._order_maps()
        out: Dict[Tuple[Tuple[str, int], str], Counter] = {}
        for r in grouped:
            src, _ = source_of(r["link"], str(r["oid"] or ""), orders, links)
            out.setdefault((src, r["link"] or ""), Counter()).update({k: r[k] or 0 for k in cols})
        for r in cleaned:
            out.setdefault(((r["site"], r["service_id"]), r["link"] or ""), Counter())["h_clean"] += r["n"]
        return out

    def unmapped(self, limit: int = 40) -> List[Dict[str, Any]]:
        """Sayt/ID si aniqlanmagan linklar: nomi va sonlari (diagnostika)."""
        with self.w._connect() as c:
            names = dict(c.execute("SELECT link, name FROM watch_links").fetchall())
        rows = [{"link": link[:32], "name": names.get(link, ""), "covered": v["covered"], "lost": v["lost"]}
                for (src, link), v in self.breakdown(0, 0).items() if src == OTHER and (v["covered"] or v["lost"])]
        return sorted(rows, key=lambda r: -(r["covered"] + r["lost"]))[:limit]

    @staticmethod
    def _by_source(data: Dict[Any, Counter]) -> Dict[Tuple[str, int], Counter]:
        out: Dict[Tuple[str, int], Counter] = {}
        for (src, _), v in data.items():
            out.setdefault(src, Counter()).update(v)
        return out

    def hourly_lines(self, a: float, b: float) -> List[str]:
        with self.w._connect() as c:
            j = c.execute(
                "SELECT COALESCE(SUM(l), 0) l, COALESCE(SUM(l AND p), 0) lp, COALESCE(SUM(NOT l), 0) o, COALESCE(SUM(NOT l AND p), 0) op "
                "FROM (SELECT COALESCE(m.link, '') != '' l, (u.is_premium = 1 OR u.star_lost = 1) p FROM user_joins u "
                "LEFT JOIN member_link m ON m.user_id = u.user_id WHERE u.joined_ts >= ? AND u.joined_ts < ?)", (a, b)).fetchone()
            ex = {(r[0], r[1]): r[2] for r in c.execute(
                "SELECT reason, is_premium, COUNT(*) FROM member_exit_log WHERE ts >= ? AND ts < ? GROUP BY 1, 2", (a, b))}
            fl = c.execute("SELECT COUNT(*), COALESCE(MAX(seconds), 0) FROM watch_floods WHERE ts >= ? AND ts < ?", (a, b)).fetchone()
            unbanned = c.execute("SELECT COUNT(*) FROM banned_users WHERE unbanned_at >= ? AND unbanned_at < ?", (a, b)).fetchone()[0]
            waiting = c.execute("SELECT COUNT(*) FROM banned_users WHERE unbanned_at = 0").fetchone()[0]
        out = [f"📥 Qo'shildi (1 soatda): link +{j['l']:,} (⭐{j['lp']:,}) | username/linksiz +{j['o']:,} (⭐{j['op']:,})",
               f"🧹 Qat'iy filtr bilan tozalandi: {ex.get(('bot_removed', 1), 0) + ex.get(('bot_removed', 0), 0):,}",
               f"🚶 O'zi chiqdi: Premium {ex.get(('left', 1), 0):,} | oddiy {ex.get(('left', 0), 0):,}",
               f"🔓 Qora ro'yxatdan blokdan yechildi: {unbanned:,} ta (kutmoqda: {waiting:,})"]
        admin = ex.get(("admin", 1), 0) + ex.get(("admin", 0), 0)
        if admin:
            out.append(f"👮 Admin chiqargan: {admin:,}")
        out += ["", *self.source_table()]
        state = "DRY_RUN (hech kim chiqarilmaydi)" if dry_run() else "YOQILGAN (faqat oldin Premium, yulduzi o'chgan)"
        out += ["", f"🤖 FloodWait: {'yo‘q' if not fl[0] else f'{fl[0]} marta (eng uzun {fl[1]:.0f}s)'}",
                f"🧹 Tozalash: {state}{' — TO‘XTAGAN: ' + self.stopped if self.stopped else ''} | navbatda {self.queue_size():,}"]
        return out

    def source_table(self) -> List[str]:
        """SAYT #ID | yo'qotilgan | qoplandi | qoldi (faqat sonlar)."""
        mult = float(os.environ.get("COMP_MULTIPLIER", "") or 2)
        rows = []
        for src, v in self._by_source(self.breakdown(0, 0)).items():
            if v["lost"] or v["covered"]:
                rows.append((src, v["lost"], v["covered"], max(0, math.ceil(v["lost"] * mult) - v["covered"])))
        rows.sort(key=lambda r: (-r[3], -r[1], -r[2]))
        out = [f"🗂 SAYT #ID: yo'qotilgan | qoplandi | qoldi (×{mult:g})"]
        out += [f"• {label(s)}: {l:,} | {c:,} | {r:,}" for s, l, c, r in rows] or ["• yo'q"]
        out.append(f"Σ Jami: {sum(r[1] for r in rows):,} | {sum(r[2] for r in rows):,} | {sum(r[3] for r in rows):,}")
        return out


def split_message(text: str, size: int = 3800) -> List[str]:
    """Telegram limiti uchun qator chegarasida bo'ladi."""
    parts, cur = [], ""
    for line in text.split("\n"):
        if cur and len(cur) + len(line) + 1 > size:
            parts.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line[:size]
    return parts + [cur]


def api_check(tg: Any, orders: List[Tuple[str, int]]) -> None:
    """Faqat o'qish: ikkala panel ulanganini va bot huquqini logga yozadi (kalitlar chiqarilmaydi)."""
    def post(url: str, key: str, payload: Dict[str, Any]) -> Any:
        data = urllib.parse.urlencode({**payload, "key": key}).encode()
        req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=40) as r:
                return json.loads(r.read().decode("utf-8", "replace"))
        except Exception as exc:
            return {"error": type(exc).__name__}
    panels = (("smmrz", os.environ.get("SMMRZ_API_URL", "https://smmrz.com/api/v2"), os.environ.get("SMMRZ_API_KEY", ""), 5904),
              ("lordofpanels", os.environ.get("FARM_API_URL_7", "") or "https://thelordofthepanels.com/api/v2",
               os.environ.get("FARM_API_KEY_7", ""), 15553))
    for name, url, key, sid in panels:
        bal, services = post(url, key, {"action": "balance"}), post(url, key, {"action": "services"})
        svc = next((x for x in services if str(x.get("service")) == str(sid)), None) if isinstance(services, list) else None
        res = {"panel": name, "balance": str(bal.get("balance", bal.get("error")))[:60] if isinstance(bal, dict) else "?",
               "service": sid, "service_name": str(svc.get("name"))[:90] if svc else None}
        if name == "smmrz":
            res["statuses"] = {o: post(url, key, {"action": "status", "order": o}) for o, _ in orders}
            res["orders_list_api"] = str(post(url, key, {"action": "orders"}))[:200]
        print(f"[api_check] {json.dumps(res)}", flush=True)
    me = (tg._call("getMe", {}).get("result") or {}).get("id")
    cm = tg._call("getChatMember", {"chat_id": tg.group_id, "user_id": me}).get("result") or {}
    print(f"[api_check] bot_status={cm.get('status')} can_restrict_members={cm.get('can_restrict_members')}", flush=True)
