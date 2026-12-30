"""Chiqish jurnali, anti-flood, limitlar va soatlik hisobot testlari."""
import os
import tempfile
import time
import unittest

from anti_raid_cleaner import AntiRaidCleaner
from premium_watch import PremiumWatch

ENV = ("CLEANUP_MODE", "CLEANUP_BATCH", "CLEANUP_PAUSE", "CLEANUP_HOURLY_LIMIT", "CLEANUP_DAILY_LIMIT", "COMP_MULTIPLIER")


class FakeTG:
    group_id, chat_id = "-100", "1"

    def __init__(self):
        self.calls, self.users, self.flood, self.fail = [], {}, {}, {}

    def _call(self, method, p):
        uid = p.get("user_id")
        self.calls.append((method, uid))
        if self.flood.get(method):
            return {"ok": False, "error_code": 429, "parameters": {"retry_after": self.flood.pop(method)}}
        if method in self.fail:
            return {"ok": False, "error_code": 400, "description": self.fail[method]}
        if method == "getChatMember":
            u = {"is_premium": False, "first_name": "Ali", **self.users.get(uid, {})}
            return {"ok": True, "result": {"status": u.pop("status", "member"), "user": u}}
        return {"ok": True, "result": {}}

    def send(self, *a, **k):
        pass

    def did(self, method):
        return [u for m, u in self.calls if m == method]


class CleanupTest(unittest.TestCase):
    def setUp(self):
        for k in ENV:
            os.environ.pop(k, None)
        os.environ.update(CLEANUP_PAUSE="3", COMP_MULTIPLIER="1.5")
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ENV])
        self.tg = FakeTG()
        db = tempfile.mktemp()
        self.cleaner = AntiRaidCleaner(db_path=db, tg=self.tg)
        self.w = PremiumWatch(db, self.tg)
        self.c = self.w.cleanup
        self.waits = []
        self.c.sleep = self.waits.append

    def star_lost(self, *uids):
        with self.w._connect() as c:
            for u in uids:
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status, star_lost, star_lost_ts) "
                          "VALUES (?, ?, 0, 'member', 1, ?)", (u, time.time() - 100, time.time()))

    def status(self, uid):
        with self.w._connect() as c:
            return c.execute("SELECT status FROM user_joins WHERE user_id = ?", (uid,)).fetchone()[0]

    def log(self):
        with self.w._connect() as c:
            return {r["user_id"]: dict(r) for r in c.execute("SELECT * FROM member_exit_log")}

    def event(self, uid, old, new, link=None, premium=True, actor=None):
        upd = {"chat_member": {"chat": {"id": -100}, "from": {"id": actor or uid},
                               "old_chat_member": {"status": old},
                               "new_chat_member": {"status": new, "user": {"id": uid, "username": f"u{uid}", "is_premium": premium}},
                               "invite_link": {"invite_link": link} if link else None}}
        self.w.on_update(upd)
        self.cleaner.handle_update(upd)

    def test_off_by_default_removes_nobody(self):
        self.star_lost(1, 2)
        self.assertEqual(self.c.step(), 0)
        self.assertEqual(self.tg.did("banChatMember"), [])

    def test_floodwait_is_waited_and_removal_is_logged_first(self):
        os.environ["CLEANUP_MODE"] = "nopremium"
        self.star_lost(1)
        self.tg.flood = {"banChatMember": 17}
        self.assertEqual(self.c.step(), 1)
        self.assertIn(18, self.waits)
        self.assertIn(3, self.waits)
        self.assertEqual((self.tg.did("banChatMember"), self.tg.did("unbanChatMember")), ([1, 1], [1]))
        self.assertEqual((self.log()[1]["reason"], self.status(1)), ("bot_removed", "left"))
        self.event(1, "member", "kicked", premium=False, actor=999)  # botning o'z eventi
        self.assertEqual([r["reason"] for r in self.log().values()], ["bot_removed"])
        self.assertIn("FloodWait: 1 marta", "\n".join(self.c.hourly_lines(time.time() - 60, time.time() + 60)))

    def test_batch_hourly_and_daily_limits(self):
        os.environ.update(CLEANUP_MODE="nopremium", CLEANUP_BATCH="2", CLEANUP_HOURLY_LIMIT="3")
        self.star_lost(*range(1, 11))
        self.assertEqual([self.c.step(), self.c.step(), self.c.step()], [2, 1, 0])
        self.assertEqual(self.c.queue_size(), 7)
        os.environ.update(CLEANUP_HOURLY_LIMIT="100", CLEANUP_DAILY_LIMIT="4")
        self.assertEqual([self.c.step(), self.c.step()], [1, 0])

    def test_protected_users_and_deleted_mode(self):
        os.environ["CLEANUP_MODE"] = "deleted"
        self.star_lost(1, 2, 3, 4)
        self.tg.users = {1: {"first_name": ""}, 3: {"status": "administrator"}, 4: {"is_premium": True}}
        self.assertEqual(self.c.step(), 1)
        self.assertEqual(self.tg.did("banChatMember"), [1])
        self.assertEqual([self.status(u) for u in (2, 3, 4)], ["member"] * 3)

    def test_failed_ban_and_failed_unban(self):
        os.environ["CLEANUP_MODE"] = "nopremium"
        self.star_lost(1)
        self.tg.fail = {"banChatMember": "not enough rights"}
        self.assertEqual(self.c.step(), 0)
        self.assertEqual((self.log(), self.status(1)), ({}, "member"))
        self.c.stopped = ""
        self.star_lost(2)
        self.tg.fail = {"unbanChatMember": "boom"}
        self.assertEqual(self.c.step(), 1)
        self.tg.fail = {}
        os.environ["CLEANUP_MODE"] = "off"
        self.c.step()
        self.assertEqual(self.tg.did("unbanChatMember"), [2, 2])
        with self.w._connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM cleanup_unban").fetchone()[0], 0)

    def test_exit_log_and_hourly_report_by_source(self):
        with self.w._connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS panel_orders (id INTEGER PRIMARY KEY, panel TEXT, service_id INTEGER, order_id TEXT, "
                      "invite_link TEXT, link_name TEXT, qty INTEGER, remains INTEGER, status TEXT, created_at REAL)")
            c.execute("INSERT INTO panel_orders (panel, service_id, order_id, invite_link, link_name) "
                      "VALUES ('smmrz', 6674, '77', 'https://t.me/+abc#77', 'x')")
        self.event(1, "left", "member", link="https://t.me/+abc")
        self.event(2, "left", "member")                       # oddiy @username
        self.event(3, "left", "member", premium=False)
        self.event(1, "member", "left")
        self.event(3, "member", "left", premium=False)
        log = self.log()
        self.assertEqual((log[1]["site"], log[1]["service_id"], log[1]["invite_link"], log[1]["username"], log[1]["is_premium"]),
                         ("smmrz", 6674, "https://t.me/+abc", "u1", 1))
        self.assertEqual((log[3]["site"], log[3]["invite_link"], log[3]["is_premium"]), ("username/linksiz", None, 0))
        now = time.time()
        text = self.w.hourly_report(now + 1)
        for part in ("link +1 (⭐1) | username/linksiz +2 (⭐1)", "O'zi chiqdi: Premium 1 | oddiy 1",
                     "smmrz #6674: 0 | 1", "smmrz #6674: 1 | 1 | 1", "FloodWait: yo‘q", "O'CHIQ | navbatda 0"):
            self.assertIn(part, text)

    def test_hourly_tick_sends_once(self):
        end = time.time() - time.time() % 3600
        self.assertTrue(self.w.hourly_tick(end + 5))
        self.assertFalse(self.w.hourly_tick(end + 65))
        self.assertEqual(len(self.tg.did("sendMessage")), 1)


if __name__ == "__main__":
    unittest.main()
