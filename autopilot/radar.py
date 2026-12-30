"""Nakrutka radari: qisqa vaqtda ko'p ODDIY akkaunt kirsa ogohlantiradi va FAQAT shu hujumda kirgan oddiylarni chiqaradi.
Premium (hozir yoki oldin), admin, bot va radar yoqilishidan oldin kirganlarga tegmaydi. /radar off bilan o'chadi.

Sozlamalar: RAID_JOINS (15), RAID_WINDOW_MINUTES (5)."""
import os
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, List

from db_utils import DB_WRITE_LOCK
from member_cleanup import label

TZ = timezone(timedelta(hours=5))
QUIET = 600          # shuncha soniya burst bo'lmasa hujum tugagan hisoblanadi
BATCH = 30
PLAIN = "is_premium = 0 AND star_lost = 0"


class Radar:
    def __init__(self, watch: Any) -> None:
        self.w, self.tg = watch, watch.tg
        self.limit = int(os.environ.get("RAID_JOINS", "") or 15)
        self.window = int(os.environ.get("RAID_WINDOW_MINUTES", "") or 5) * 60
        self.raid_since, self.raid_until, self.removed = 0.0, 0.0, 0
        self.skip: set = set()
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.execute("INSERT OR IGNORE INTO watch_meta VALUES ('radar_on', '1')")
            c.execute("INSERT OR IGNORE INTO watch_meta VALUES ('radar_started', ?)", (str(time.time()),))

    def _meta(self, key: str) -> str:
        with self.w._connect() as c:
            return str(c.execute("SELECT v FROM watch_meta WHERE k = ?", (key,)).fetchone()[0])

    @property
    def on(self) -> bool:
        return self._meta("radar_on") == "1"

    def set(self, on: bool) -> str:
        with DB_WRITE_LOCK, self.w._connect() as c:
            c.execute("UPDATE watch_meta SET v = ? WHERE k = 'radar_on'", ("1" if on else "0",))
            c.execute("UPDATE watch_meta SET v = ? WHERE k = 'radar_started'", (str(time.time()),))
        self.raid_until = 0.0
        return self.status()

    def send(self, text: str) -> None:
        chat = self.w._alert_chat()
        if chat:
            self.tg._call("sendMessage", {"chat_id": chat, "text": text})
        print(f"[radar] {text.replace(chr(10), ' | ')}", flush=True)

    def status(self) -> str:
        chat = self.tg._call("getChat", {"chat_id": self.tg.group_id}).get("result") or {}
        me = (self.tg._call("getMe", {}).get("result") or {}).get("id")
        rights = self.tg._call("getChatMember", {"chat_id": self.tg.group_id, "user_id": me}).get("result") or {}
        with self.w._connect() as c:
            n = c.execute("SELECT COUNT(*) FROM member_exit_log WHERE reason = 'raid_removed' AND ts > ?", (time.time() - 86400,)).fetchone()[0]
        return "\n".join([
            f"🛡 RADAR: {'✅ YOQILGAN' if self.on else '⛔ O‘CHIQ'}",
            f"• Hujum chegarasi: {self.window // 60} daqiqada {self.limit}+ oddiy akkaunt",
            "• Faqat hujumda yangi kirgan oddiylar chiqariladi (48 soatdan keyin blok yechiladi); Premium'ga tegilmaydi",
            f"• Botda a'zo chiqarish huquqi: {'bor' if rights.get('can_restrict_members') else 'YO‘Q'}",
            f"• Zayavka rejimi: {'yoqilgan' if chat.get('join_by_request') else 'o‘chiq (bot yoqa olmaydi, faqat admin qo‘lda)'}",
            f"• Hozir hujum: {'HA' if time.time() < self.raid_until else 'yo‘q'} | 24 soatda chiqarilgan: {n:,}",
            "Boshqarish: /radar on | /radar off",
        ])

    def tick(self, now: float) -> int:
        if not self.on:
            return 0
        start = max(now - self.window, float(self._meta("radar_started")))
        with self.w._connect() as c:
            burst = c.execute(f"SELECT COUNT(*), MIN(joined_ts) FROM user_joins WHERE joined_ts >= ? AND {PLAIN}", (start,)).fetchone()
        if burst[0] >= self.limit:
            if not self.raid_until:
                self.raid_since, self.removed = burst[1], 0
                self.skip.clear()
                self._alert_start(burst[0])
            self.raid_until = now + QUIET
        if not self.raid_until:
            return 0
        done = self._remove()
        if now >= self.raid_until:
            self._alert_end()
            self.raid_until = 0.0
        return done

    def _alert_start(self, n: int) -> None:
        rows = self.w.cleanup._rows(f"u.joined_ts >= {float(self.raid_since)} AND u.is_premium = 0 AND u.star_lost = 0", ())
        src = Counter(r["src"] for r in rows).most_common(5)
        closed = (self.tg._call("getChat", {"chat_id": self.tg.group_id}).get("result") or {}).get("join_by_request")
        self.send("\n".join([
            f"🚨 NAKRUTKA HUJUMI | {datetime.now(TZ):%d.%m %H:%M}",
            f"{self.window // 60} daqiqada {n:,} ta oddiy akkaunt kirdi. Chiqarish boshlandi (Premium'ga tegilmaydi).",
            *[f"• {label(s)}: {k:,}" for s, k in src],
            "" if closed else "⚠️ Zayavka rejimini o'zingiz yoqing: Guruh → Tahrirlash → Guruh turi → «Yangi a'zolarni tasdiqlash».",
            "To'xtatish: /radar off",
        ]))

    def _alert_end(self) -> None:
        with self.w._connect() as c:
            prem = c.execute("SELECT COUNT(*) FROM user_joins WHERE joined_ts >= ? AND is_premium = 1", (self.raid_since,)).fetchone()[0]
        self.send(f"✅ Hujum tugadi. Chiqarilgan oddiy: {self.removed:,}. Shu vaqtda kirgan Premium (qoldirildi): {prem:,}.")

    def _remove(self) -> int:
        with self.w._connect() as c:
            ids = [r[0] for r in c.execute(
                f"SELECT user_id FROM user_joins WHERE joined_ts >= ? AND {PLAIN} AND status != 'left' ORDER BY joined_ts",
                (self.raid_since,))]
        done = 0
        call = self.w.cleanup._call
        for uid in [i for i in ids if i not in self.skip][:BATCH]:
            if not self.on:
                break
            res = call("getChatMember", {"chat_id": self.tg.group_id, "user_id": uid})
            cm = res.get("result") or {}
            st, user = str(cm.get("status") or ""), cm.get("user") or {}
            if not res.get("ok") or not st:
                continue  # aniq emas -> chiqarilmaydi, keyingi aylanishda qayta tekshiriladi
            if user.get("is_premium"):
                with DB_WRITE_LOCK, self.w._connect() as c:
                    c.execute("UPDATE user_joins SET is_premium = 1 WHERE user_id = ?", (uid,))
                continue
            if st not in ("member", "restricted") or user.get("is_bot"):
                self.skip.add(uid)
                continue
            row = self.w.cleanup._rows("u.user_id = %d" % uid, ())
            now = time.time()
            self.w.cleanup._log_exit(row, "raid_removed", now)  # chiqarishdan OLDIN
            if not call("banChatMember", {"chat_id": self.tg.group_id, "user_id": uid, "revoke_messages": "false"}).get("ok"):
                with DB_WRITE_LOCK, self.w._connect() as c:
                    c.execute("DELETE FROM member_exit_log WHERE user_id = ? AND ts = ?", (uid, now))
                self.skip.add(uid)
                continue
            self.w.cleanup._add_ban(uid, now)  # 48 soatdan keyin avtomatik yechiladi
            with DB_WRITE_LOCK, self.w._connect() as c:
                c.execute("UPDATE user_joins SET status = 'left', left_ts = ? WHERE user_id = ?", (now, uid))
            done += 1
        self.removed += done
        return done

    def start(self) -> None:
        def loop() -> None:
            while True:
                try:
                    self.tick(time.time())
                except Exception as exc:
                    print(f"[radar] xato: {exc!r}", flush=True)
                time.sleep(3)
        threading.Thread(target=loop, daemon=True).start()
