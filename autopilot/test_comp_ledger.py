"""Qoplash hisobi ssenariylari: link / linksiz kirish, yulduz o'chishi, chiqish, 20k+ qayta hisoblash."""
import os
import tempfile
import time
import unittest

from anti_raid_cleaner import AntiRaidCleaner
from premium_watch import PremiumWatch

GROUP = -100


class FakeTG:
    group_id, chat_id = str(GROUP), "1"

    def __init__(self):
        self.premium = {}

    def _call(self, method, payload):
        return {"ok": True, "result": {}}

    def get_chat_member(self, uid):
        return {"ok": True, "result": {"status": "member", "user": {"is_premium": self.premium.get(uid, True)}}}

    def send(self, *a, **k):
        pass


class LedgerTest(unittest.TestCase):
    def setUp(self):
        os.environ["COMP_MULTIPLIER"] = "1.5"
        os.environ["MONITOR_ONLY"] = "1"  # hisob avto-zakaz o'chiq bo'lsa ham yurishi kerak
        os.environ.pop("ACTIVE_SLOTS", None)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in ("COMP_MULTIPLIER", "MONITOR_ONLY")])
        self.tg = FakeTG()
        db = tempfile.mktemp()
        self.cleaner = AntiRaidCleaner(db_path=db, tg=self.tg)
        self.w = PremiumWatch(db, self.tg)
        with self.w._connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS compensation_queue (id INTEGER PRIMARY KEY, date_str TEXT, tier_group TEXT, "
                      "qty_needed INTEGER, qty_filled INTEGER, source_window TEXT, created_ts REAL)")

    def event(self, uid, old, new, link=None, premium=True):
        upd = {"chat_member": {"chat": {"id": GROUP}, "old_chat_member": {"status": old},
                               "new_chat_member": {"status": new, "user": {"id": uid, "is_premium": premium}},
                               "invite_link": {"invite_link": link} if link else None}}
        self.w.on_update(upd)
        self.cleaner.handle_update(upd)
        self.w.collect()

    def old_member(self, *uids):
        with self.w._connect() as c:
            for u in uids:
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status) VALUES (?, ?, 1, 'member')",
                          (u, self.w.started - 1000))

    def star_off(self, uid):
        self.tg.premium[uid] = False
        for _ in range(2):
            self.w.check_batch(size=100, pause=0)

    def queue(self):
        with self.w._connect() as c:
            return c.execute("SELECT COALESCE(SUM(qty_needed - qty_filled), 0) FROM compensation_queue "
                             "WHERE qty_needed > qty_filled").fetchone()[0]

    def test_loss_then_link_and_username_joins(self):
        self.old_member(1, 2)
        self.star_off(1)
        self.event(2, "member", "left")
        d = self.w.ledger()
        self.assertEqual((d["lost"], d["need"], d["covered"], d["left"]), (2, 3, 0, 3))
        self.assertEqual(self.w.sync_queue(), 3)
        self.event(10, "left", "member", link="https://t.me/+abc")
        d = self.w.ledger()
        self.assertEqual((d["covered"], d["covered_link"], d["left"]), (1, 1, 2))
        self.event(11, "left", "member", link=None)  # ochiq @username
        d = self.w.ledger()
        self.assertEqual((d["covered"], d["covered_open"], d["left"]), (2, 1, 1))
        self.assertEqual((self.w.sync_queue(), self.queue()), (1, 1))
        self.event(12, "left", "member", premium=False)  # oddiy a'zo qoplamaydi
        self.assertEqual(self.w.ledger()["covered"], 2)
        for u in (13, 14):
            self.event(u, "left", "member")
        d = self.w.ledger()
        self.assertEqual((d["left"], d["extra"]), (0, 1))
        self.assertEqual((self.w.sync_queue(), self.queue()), (0, 0))

    def test_new_joiner_losing_star_and_regaining(self):
        self.event(20, "left", "member")
        self.assertEqual(self.w.ledger()["extra"], 1)
        self.star_off(20)
        d = self.w.ledger()
        self.assertEqual((d["lost"], d["covered"], d["left"]), (1, 1, 1))
        with self.w._connect() as c:  # soatlik qayta tekshiruv vaqti kelgan
            c.execute("UPDATE user_joins SET last_star_check_ts = 0")
        self.tg.premium[20] = True
        self.w.check_batch(size=100, pause=0)
        self.assertEqual((self.w.ledger()["lost"], self.w.ledger()["left"]), (0, 0))

    def test_old_member_leave_and_return_is_not_counted_twice(self):
        self.old_member(30)
        self.event(30, "member", "left")
        self.assertEqual(self.w.ledger()["left"], 2)
        self.event(30, "left", "member")
        d = self.w.ledger()
        self.assertEqual((d["lost"], d["covered"], d["left"], d["extra"]), (0, 0, 0, 0))

    def test_old_queue_is_replaced_and_open_order_subtracted(self):
        with self.w._connect() as c:
            c.execute("INSERT INTO compensation_queue (tier_group, qty_needed, qty_filled, source_window) VALUES ('prem', 23804, 0, 'nazorat')")
            c.execute("CREATE TABLE IF NOT EXISTS panel_orders (id INTEGER PRIMARY KEY, panel TEXT, service_id INTEGER, order_id TEXT, "
                      "invite_link TEXT, remains INTEGER, status TEXT, created_at REAL)")
        self.old_member(*range(100, 110))
        for u in range(100, 110):
            self.event(u, "member", "left")
        self.assertEqual((self.w.sync_queue(), self.queue()), (15, 15))
        with self.w._connect() as c:
            c.execute("INSERT INTO panel_orders (panel, service_id, remains, status, created_at) VALUES ('smmrz', 6674, 5, 'In progress', ?)", (time.time(),))
        self.assertEqual((self.w.sync_queue(), self.queue()), (10, 10))

    def test_recalculate_large_data(self):
        t = self.w.started
        rows = []
        for u in range(1, 25001):  # 25,000 yangi Premium: yarmi link, yarmi linksiz
            rows.append((u, t + 1, 1, "member", 0, 0, 0))
        for u in range(30001, 50001):  # 20,000 eski a'zoning yulduzi o'chgan
            rows.append((u, t - 1000, 0, "member", 1, t + 2, 0))
        with self.w._connect() as c:
            c.executemany("INSERT INTO user_joins (user_id, joined_ts, is_premium, status, star_lost, star_lost_ts, left_ts) "
                          "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            c.executemany("INSERT INTO member_link VALUES (?, 'https://t.me/+abc', ?)", [(u, t) for u in range(1, 12501)])
        start = time.time()
        d = self.w.ledger()
        self.assertEqual((d["lost"], d["need"], d["covered"], d["covered_link"], d["covered_open"], d["left"]),
                         (20000, 30000, 25000, 12500, 12500, 5000))
        self.assertLess(time.time() - start, 10)
        self.assertEqual(self.w.sync_queue(), 5000)
        self.assertIn("Qoldi: 5,000", self.w.hourly_report(time.time()))
        self.assertIn("Qoldi: 5,000", self.w.report())


if __name__ == "__main__":
    unittest.main()
