"""Chiqish jurnali, anti-flood, limitlar va soatlik hisobot testlari."""
import os
import tempfile
import time
import unittest

from anti_raid_cleaner import AntiRaidCleaner
from premium_watch import PremiumWatch

ENV = ("CLEANUP_DRY_RUN", "CLEANUP_BATCH", "CLEANUP_PAUSE", "CLEANUP_HOURLY_LIMIT", "CLEANUP_DAILY_LIMIT", "COMP_MULTIPLIER")


class FakeTG:
    group_id, chat_id = "-100", "1"

    def __init__(self):
        self.calls, self.users, self.flood, self.fail, self.alerts = [], {}, {}, {}, []

    def _call(self, method, p):
        uid = p.get("user_id")
        self.calls.append((method, uid))
        if self.flood.get(method):
            return {"ok": False, "error_code": 429, "parameters": {"retry_after": self.flood.pop(method)}}
        if method in self.fail:
            return {"ok": False, "error_code": 400, "description": self.fail[method]}
        if method == "getChatMember":
            u = {"is_premium": False, "first_name": "Ali", **self.users.get(uid, {})}
            return {"ok": True, "result": {"status": u.pop("status", "member"), "user": {"id": uid, **u}}}
        return {"ok": True, "result": {}}

    def send(self, *a, **k):
        pass

    def alert(self, text):
        self.alerts.append(text)
        return True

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

    def real(self):
        os.environ["CLEANUP_DRY_RUN"] = "false"

    def star_lost(self, *uids, age=7200):
        with self.w._connect() as c:
            for u in uids:
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status, star_lost, star_lost_ts) "
                          "VALUES (?, ?, 0, 'member', 1, ?)", (u, time.time() - 90000, time.time() - age))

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

    def test_dry_run_by_default_lists_20_once_and_removes_nobody(self):
        self.star_lost(*range(1, 31))
        self.assertEqual((self.c.step(), self.c.step()), (0, 0))
        self.assertEqual(self.tg.did("banChatMember"), [])
        self.assertEqual(len(self.tg.alerts), 1)
        self.assertEqual(self.tg.alerts[0].count(". ID "), 20)

    def test_only_formerly_premium_without_star_can_be_removed(self):
        self.real()
        now = time.time()
        with self.w._connect() as c:
            for uid, premium in ((1, 0), (2, 1)):  # 1: oddiy nakrutka, 2: yulduzi bor Premium
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status) VALUES (?, ?, ?, 'member')",
                          (uid, now - 90000, premium))
        self.star_lost(3)             # oldin Premium, yulduzi o'chgan
        self.star_lost(4)             # bazada o'chgan, lekin hozir yulduzi qaytgan
        self.star_lost(5, age=60)     # hali ikkinchi tasdiq vaqti kelmagan
        self.tg.users = {2: {"is_premium": True}, 4: {"is_premium": True}}
        self.assertEqual([r["user_id"] for r in self.c.candidates(100)], [3, 4])
        self.assertEqual(self.c.step(), 1)
        self.assertEqual(self.tg.did("banChatMember"), [3])

    def test_error_timeout_or_endless_floodwait_never_removes(self):
        self.real()
        self.star_lost(1)
        self.tg.fail = {"getChatMember": "Timeout"}
        self.assertEqual(self.c.step(), 0)
        self.star_lost(2)
        self.tg.fail = {}
        real_call = self.tg._call
        self.tg._call = lambda m, p: ({"ok": False, "error_code": 429, "parameters": {"retry_after": 5}}
                                      if m == "getChatMember" else real_call(m, p))
        self.assertEqual(self.c.step(), 0)
        self.assertEqual(self.tg.did("banChatMember"), [])

    def test_floodwait_is_waited_and_removal_is_logged_first(self):
        self.real()
        self.star_lost(1)
        self.tg.flood = {"banChatMember": 17}
        self.assertEqual(self.c.step(), 1)
        self.assertIn(18, self.waits)
        self.assertIn(3, self.waits)
        self.assertEqual((self.tg.did("banChatMember"), self.tg.did("unbanChatMember")), ([1, 1], [1]))
        self.assertEqual((self.log()[1]["reason"], self.status(1)), ("bot_removed", "left"))
        self.event(1, "member", "kicked", premium=False, actor=999)  # botning o'z eventi
        self.assertEqual([r["reason"] for r in self.log().values()], ["bot_removed"])
        with self.w._connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM watch_floods").fetchone()[0], 1)

    def test_batch_hourly_and_daily_limits(self):
        os.environ.update(CLEANUP_DRY_RUN="false", CLEANUP_BATCH="2", CLEANUP_HOURLY_LIMIT="3")
        self.star_lost(*range(1, 11))
        self.assertEqual([self.c.step(), self.c.step(), self.c.step()], [2, 1, 0])
        self.assertEqual(self.c.queue_size(), 7)
        os.environ.update(CLEANUP_HOURLY_LIMIT="100", CLEANUP_DAILY_LIMIT="4")
        self.assertEqual([self.c.step(), self.c.step()], [1, 0])

    def test_admins_and_bots_are_protected(self):
        self.real()
        self.star_lost(1, 2)
        self.tg.users = {1: {"status": "administrator"}, 2: {"is_bot": True}}
        self.assertEqual(self.c.step(), 0)
        self.assertEqual(self.tg.did("banChatMember"), [])

    def test_failed_ban_and_failed_unban(self):
        self.real()
        self.star_lost(1)
        self.tg.fail = {"banChatMember": "not enough rights"}
        self.assertEqual(self.c.step(), 0)
        self.assertEqual((self.log(), self.status(1)), ({}, "member"))
        self.c.stopped = ""
        self.star_lost(2)
        self.tg.fail = {"unbanChatMember": "boom"}
        self.assertEqual(self.c.step(), 1)
        self.tg.fail = {}
        os.environ["CLEANUP_DRY_RUN"] = "true"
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
        for part in ("➕ Kirdi Premium: +2 (link: 1 | @username: 1)", "👤 Kirdi oddiy: +1", "/ 650,000", "≈423,569", "➖ Chiqdi: -1 (o'zi chiqqan: 1 | yulduzi o'chgan: 0)",
                     "🧹 Tozalandi: 0 ta", "24s -1 | 48s -1 | 72s -1", "~", "• smmrz #6674: +1 / -1"):
            self.assertIn(part, text)
        self.assertNotIn("username/linksiz", text)
        quiet = self.w.hourly_report(now + 7200)  # yo'qotishsiz soatda sayt ro'yxati umuman chiqmaydi
        self.assertNotIn("#", quiet)
        self.assertIn("➖ Chiqdi: -0", quiet)

    def test_removed_members_are_not_counted_as_new_losses_and_sample_sends_once(self):
        self.real()
        self.star_lost(1, age=3 * 3600)
        self.w.started = 0
        self.assertEqual(self.c.step(), 1)
        text = self.w.hourly_report(time.time() + 1)
        self.assertIn("➖ Chiqdi: -0", text)
        self.assertIn("48s -1", text)
        self.assertIn("🧹 Tozalandi: 1 ta", text)
        self.w.send_sample()
        self.w.send_sample()
        self.assertEqual(len(self.tg.did("sendMessage")), 1)

    def test_blacklist_unbans_only_after_48_hours(self):
        self.event(5, "member", "kicked", actor=999)  # admin bloklagan
        self.event(6, "member", "kicked", actor=999)
        self.assertEqual(self.c.unban_step(), 0)
        with self.w._connect() as c:
            c.execute("UPDATE banned_users SET blocked_at = blocked_at - 49 * 3600 WHERE user_id = 5")
        self.tg.users = {5: {"status": "kicked"}}
        self.tg.flood = {"unbanChatMember": 9}
        self.assertEqual(self.c.unban_step(), 1)
        self.assertIn(10, self.waits)
        self.assertEqual(set(self.tg.did("unbanChatMember")), {5})
        with self.w._connect() as c:
            self.assertEqual(c.execute("SELECT SUM(unbanned_at > 0), SUM(unbanned_at = 0) FROM banned_users").fetchone()[:], (1, 1))

    def test_old_bans_are_discovered_and_wait_48_hours(self):
        with self.w._connect() as c:
            c.execute("INSERT INTO user_joins (user_id, joined_ts, status, left_ts) VALUES (7, 1, 'left', 2)")
        self.tg.users = {7: {"status": "kicked"}}
        self.assertEqual((self.c.discover_bans(pause=0), self.c.discover_bans(pause=0), self.c.unban_step()), (1, 0, 0))
        with self.w._connect() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM banned_users").fetchone()[0], 1)

    def test_every_site_id_and_new_link_is_credited_in_real_time(self):
        now = time.time()
        with self.w._connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS panel_orders (id INTEGER PRIMARY KEY, panel TEXT, service_id INTEGER, order_id TEXT, "
                      "invite_link TEXT, link_name TEXT, qty INTEGER, remains INTEGER, status TEXT, created_at REAL)")
            for panel, sid, oid, link in (("smmrz", 5904, "1", "https://t.me/+AAAAAAAAlong1"),
                                          ("smmttop", 4443, "2", "https://t.me/+BBBBBBBBlong2"),
                                          ("manual", 0, "MANUAL-SMMMAIN1002", "https://t.me/+CCCCCCCClong3")):
                c.execute("INSERT INTO panel_orders (panel, service_id, order_id, invite_link) VALUES (?, ?, ?, ?)",
                          (panel, sid, oid, f"{link}#{oid}"))
        links = {"smmrz #5904": "https://t.me/+AAAAAAAA...", "smmttop #4443": "https://t.me/+BBBBBBBBlong2",
                 "smmmain #1002": "https://t.me/+CCCCCCCClong3", "newsite #42": "https://t.me/+DDDDDDDD...",
                 "LordOfPanels #15553": "https://t.me/+yN-ams4BCr84ZDRi"}

        def join(uid, site, link):
            upd = {"chat_member": {"chat": {"id": -100}, "from": {"id": uid}, "old_chat_member": {"status": "left"},
                                   "new_chat_member": {"status": "member", "user": {"id": uid, "is_premium": True}},
                                   "invite_link": {"invite_link": link, "name": "newsite #42" if site == "newsite #42" else ""}}}
            self.w.on_update(upd)
            self.cleaner.handle_update(upd)

        for n, (site, link) in enumerate(links.items()):
            join(100 + n, site, link)
        for n in range(len(links)):  # har manbaning a'zosi yulduzini yo'qotadi
            with self.w._connect() as c:
                c.execute("UPDATE user_joins SET is_premium = 0, star_lost = 1, star_lost_ts = ? WHERE user_id = ?", (now + 5, 100 + n))
        table = "\n".join(self.c.source_table())
        for site in links:
            self.assertIn(f"• {site}: 1 | 1 | 1", table)  # kerak 2, qoplandi 1
        for n, (site, link) in enumerate(links.items()):
            join(200 + n, site, link)
        table = "\n".join(self.c.source_table())
        for site in links:
            self.assertIn(f"• {site}: 1 | 2 | 0", table)
        for bad in ("boshqa link", "noma'lum", "https://"):
            self.assertNotIn(bad, table)
        self.assertIn("SAYT #ID", self.w.summary())

    def test_all_existing_link_name_formats_are_recognised(self):
        from member_cleanup import parse_name
        for name, want in (("7P21069_8014592", ("sevenpanel", 21069)), ("7Panel_21069", ("sevenpanel", 21069)),
                           ("SmmRz_5904_1511138", ("smmrz", 5904)), ("SnmSpeedPanel_2060", ("snmspeedpanel", 2060)),
                           ("P1X_750_334102", ("1xpanel", 750)), ("6674 SmmRz", ("smmrz", 6674)), ("newsite #42", ("newsite", 42)),
                           ("Yengi", None), ("6154", ("sayt?", 6154)), ("Test TelekartSMM 1099", None)):
            self.assertEqual(parse_name(name), want, name)

    def test_renamed_link_is_credited_after_next_join(self):
        for uid, name in ((1, "Yengi"), (2, "newsite #7")):
            self.w.on_update({"chat_member": {"chat": {"id": -100}, "from": {"id": uid}, "old_chat_member": {"status": "left"},
                                              "new_chat_member": {"status": "member", "user": {"id": uid, "is_premium": True}},
                                              "invite_link": {"invite_link": "https://t.me/+EEEEEEEElong", "name": name}}})
            self.cleaner.handle_update({"chat_member": {"chat": {"id": -100}, "from": {"id": uid}, "old_chat_member": {"status": "left"},
                                                        "new_chat_member": {"status": "member", "user": {"id": uid, "is_premium": True}}}})
        self.assertIn("• newsite #7: 0 | 2 | 0", "\n".join(self.c.source_table()))

    def test_panel_audit_dedupes_orders_and_counts_losses(self):
        from unittest import mock
        import panel_audit
        with self.w._connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS panel_orders (id INTEGER PRIMARY KEY, panel TEXT, service_id INTEGER, order_id TEXT, "
                      "invite_link TEXT, qty INTEGER, charge REAL, status TEXT, created_at REAL, link_name TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS failover_orders (order_id TEXT, farm_id TEXT, farm_name TEXT, service_id INTEGER, quantity INTEGER, is_premium INTEGER, cost_usd REAL, sent_ts REAL, tier TEXT, status TEXT, link_revoked INTEGER)")
            c.execute("INSERT INTO panel_orders VALUES (1, '1xpanel', 750, '11', 'https://t.me/+one#11', 100, 1.0, 'Pending', 5, 'x')")
            c.execute("INSERT INTO failover_orders (order_id, farm_name, service_id, quantity, cost_usd, sent_ts) VALUES ('11', '2. 1xPanel', 750, 100, 1.0, 5)")
            c.execute("INSERT INTO failover_orders (order_id, farm_name, service_id, quantity, cost_usd, sent_ts) VALUES ('12', '2. 1xPanel', 751, 50, 0.5, 6)")
            c.execute("INSERT INTO failover_orders (order_id, farm_name, service_id, quantity, cost_usd, sent_ts) VALUES ('13', 'SmmMain', 1, 999, 9, 6)")
        self.event(1, "left", "member", link="https://t.me/+one")
        self.event(2, "left", "member", link="https://t.me/+one")
        self.event(2, "member", "left")

        def post(url, key, p):
            if p["action"] == "status":
                return {"11": {"status": "Partial", "charge": "0.8", "remains": "20", "currency": "USD"}}
            return {"balance": "3"} if p["action"] == "balance" else []

        farm = [{"id": "f02", "name": "2. 1xPanel", "url": "https://x/api", "key": "k"}]
        with mock.patch.object(panel_audit, "load_configured_farms", return_value=farm):
            t = panel_audit.audit(self.w, post)["total"]
        self.assertEqual((t["orders"], t["qty"], t["api_charge"], t["delivered"], t["noapi_cost"]), (2, 150, 0.8, 80, 0.5))
        self.assertEqual((t["premium"], t["left"], t["alive"]), (2, 1, 1))

    def test_new_join_is_verified_first_with_exact_time_and_tg_value_updates(self):
        at = int(time.time()) - 30
        upd = {"chat_member": {"date": at, "chat": {"id": -100}, "from": {"id": 9}, "old_chat_member": {"status": "left"},
                               "new_chat_member": {"status": "member", "user": {"id": 9, "is_premium": False}}}}
        self.w.on_update(upd)
        self.cleaner.handle_update(upd)
        self.tg.get_chat_member = lambda uid: self.tg._call("getChatMember", {"user_id": uid})
        self.tg.users = {9: {"is_premium": True}}
        self.w.check_batch(pause=0)
        with self.w._connect() as c:
            row = c.execute("SELECT joined_ts, is_premium FROM user_joins WHERE user_id = 9").fetchone()
        self.assertEqual((row[0], row[1]), (at, 1))
        self.w.set_tg_premium(" 430 000")
        self.assertIn("≈430,000 → qoldi 220,000", "\n".join(self.w.target_lines(1)))

    def test_gap_audit_lists_unrecognised_links_unknown_members_and_unlinked_orders(self):
        from unittest import mock
        import gap_audit
        with self.w._connect() as c:
            c.execute("CREATE TABLE IF NOT EXISTS failover_orders (order_id TEXT, farm_id TEXT, farm_name TEXT, service_id INTEGER, quantity INTEGER, is_premium INTEGER, cost_usd REAL, sent_ts REAL, tier TEXT, status TEXT, link_revoked INTEGER)")
            c.execute("INSERT INTO failover_orders (order_id, farm_name, service_id, quantity) VALUES ('5', '2. 1xPanel [30d]', 750, 100)")
        self.event(1, "left", "member", link="https://t.me/+zzz")
        self.star_lost(2)

        def post(url, key, p):
            if p["action"] == "services":
                return [{"service": 750, "name": "Premium Members"}]
            return {"5": {"status": "Completed"}} if p["action"] == "status" else {"error": "x"}

        farm = [{"name": "2. 1xPanel", "url": "https://1xpanel.com/api/v2", "key": "k"}]
        with mock.patch.object(gap_audit, "load_configured_farms", return_value=farm):
            r = gap_audit.order_gaps(self.w, post)
        g = r["groups"][0]
        self.assertEqual((g["panel"], g["sid"], g["kind"], g["ids"], g["no_api"]), ("1xpanel", 750, "premium", ["5"], 0))
        s = gap_audit.link_stats(self.w)
        self.assertEqual((s["links"][0]["source"], s["links"][0]["premium"], s["links"][0]["remaining"]), ("boshqa link", 1, 1))
        self.assertEqual(sum(x.get("star_lost", 0) for x in s["unknown"]), 1)

    def test_group_purge_runs_once_below_cutoff_and_stops_at_old_messages(self):
        import group_purge
        sent, asked = [], []

        def call(method, p):
            if method == "sendMessage":
                sent.append(p)
                return {"ok": True, "result": {"message_id": 5001}}
            mid = p["message_id"]
            asked.append(mid)
            if mid > 4900:
                return {"ok": True}
            return {"ok": False, "description": "Bad Request: message can't be deleted"}

        self.tg._call = call
        s = group_purge.run(self.w, sleep=lambda x: None)
        self.assertEqual((s["done"], s["cutoff"], s["deleted"]), ("old_blocked", 5000, 100))
        self.assertEqual(max(asked), 5001)  # faqat o'zining belgisi; undan yangi xabarga tegmaydi
        before = (len(sent), len(asked))
        group_purge.run(self.w, sleep=lambda x: None)
        self.assertEqual((len(sent), len(asked)), before)

    def test_loss_alert_fires_once_and_catches_every_kind_of_exit(self):
        os.environ["LOSS_ALERT_MIN"] = "3"
        self.addCleanup(os.environ.pop, "LOSS_ALERT_MIN", None)
        self.event(1, "left", "member", link="https://t.me/+abc")
        self.event(2, "left", "member", premium=False)
        self.event(3, "left", "member")
        self.event(1, "member", "left", link=None)
        self.event(2, "member", "kicked", premium=False, actor=999)
        self.assertEqual(self.w.loss_alert(time.time() + 1), "")  # 2 ta: chegaradan past
        gone = {"chat_member": {"chat": {"id": -100}, "from": {"id": 3}, "old_chat_member": {"status": "restricted", "is_member": True},
                                "new_chat_member": {"status": "restricted", "is_member": False, "user": {"id": 3, "is_premium": True}}}}
        self.w.on_update(gone)
        self.cleaner.handle_update(gone)
        self.assertEqual(self.status(3), "left")
        text = self.w.loss_alert(time.time() + 1)
        for part in ("-3", "Chiqib ketdi: 3 (⭐2 | oddiy 1)", "+3 / -3 = +0", "boshqa link"):
            self.assertIn(part, text)
        self.assertEqual(self.w.loss_alert(time.time() + 2), "")
        with self.w._connect() as c:  # skaner topgan eski chiqishlar "hozirgi minus" emas
            for uid in range(50, 60):
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status, left_ts) VALUES (?, 1, 0, 'left', ?)", (uid, time.time()))
        self.c.sync_exits()
        self.assertEqual(self.w.loss_alert(time.time() + 3), "")

    def test_userbot_purge_stays_below_cutoff_waits_floodwait_and_needs_rights(self):
        import asyncio
        from types import SimpleNamespace as NS
        import userbot_purge
        asked, waits = [], []

        class Flood(Exception):
            seconds = 7

        class Client:
            admin, flooded = True, False

            async def get_permissions(self, e, who):
                return NS(is_admin=self.admin, delete_messages=self.admin)

            async def delete_messages(self, e, ids, revoke):
                if not self.flooded:
                    self.flooded = True
                    raise Flood()
                asked.extend(ids)
                return [NS(pts_count=len(ids))]

            async def get_messages(self, e, max_id, limit):
                return []

        async def sleep(x):
            waits.append(x)

        state = lambda: {"cutoff": 250, "next": 250, "deleted": 0, "done": ""}
        s = asyncio.run(userbot_purge.purge(Client(), "g", self.w, state(), sleep))
        self.assertEqual((s["done"], s["deleted"], s["remaining"], max(asked), min(asked)), ("complete", 250, 0, 250, 1))
        self.assertIn(8, waits)
        c = Client()
        c.admin = False
        asked.clear()
        self.assertEqual(asyncio.run(userbot_purge.purge(c, "g", self.w, state(), sleep))["done"], "no_rights")
        self.assertEqual(asked, [])

    def test_radar_removes_only_new_plain_accounts_during_a_burst(self):
        with self.w._connect() as c:
            c.execute("UPDATE watch_meta SET v = ? WHERE k = 'radar_started'", (str(time.time() - 100),))
            c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status) VALUES (900, ?, 0, 'member')", (time.time() - 200,))
        for uid in range(1, 15):
            self.event(uid, "left", "member", premium=False)
        for uid in (500, 501):
            self.event(uid, "left", "member")
        self.assertEqual(self.w.radar.tick(time.time()), 0)  # 14 ta: chegaradan past
        self.assertEqual(self.tg.did("banChatMember"), [])
        self.event(15, "left", "member", premium=False)
        self.event(16, "left", "member", premium=False)
        self.tg.users = {16: {"is_premium": True}, 500: {"is_premium": True}, 501: {"is_premium": True}}
        self.assertEqual(self.w.radar.tick(time.time()), 15)
        self.assertEqual(sorted(self.tg.did("banChatMember")), list(range(1, 16)))
        self.assertEqual((self.status(900), self.status(500), self.status(16)), ("member", "member", "member"))
        self.event(1, "member", "kicked", premium=False, actor=999)  # botning o'z eventi
        self.assertEqual({r["reason"] for r in self.log().values()}, {"raid_removed"})
        self.w.radar.set(False)
        for uid in range(100, 130):
            self.event(uid, "left", "member", premium=False)
        self.assertEqual(self.w.radar.tick(time.time()), 0)

    def test_analytics_and_manual_tg_and_rank_history(self):
        import analytics
        self.event(1, "left", "member", link="https://t.me/+abc")
        self.event(2, "left", "member", link="https://t.me/+abc")
        self.event(2, "member", "left")
        text = analytics.report(self.w)
        self.assertIn("▪️ JAMI: kirdi 2 | chiqdi 1 | 💫0 | qoldi 1", text)
        self.assertIn("-3,569", self.w.set_tg_premium("420000"))
        self.assertIn("birinchi yozuv", self.w.set_rank("spinbetter 3"))
        self.assertIn("oldin 3-o'rin", self.w.set_rank("spinbetter 1"))

    def test_nothing_is_ever_posted_to_group_or_channel(self):
        from unittest import mock
        from failover_autopilot import TgBotReporter
        tg = TgBotReporter(token="t", chat_id="555", group_id="-100123")
        with mock.patch("urllib.request.urlopen", side_effect=AssertionError("tarmoqqa chiqdi")):
            for method in ("sendMessage", "sendPoll", "sendPhoto", "copyMessage", "forwardMessage", "pinChatMessage"):
                for chat in ("-100123", "-100999", "@kanal", ""):
                    self.assertEqual(tg._call(method, {"chat_id": chat})["description"], "GROUP_SEND_DISABLED")
        sent = []
        with mock.patch("urllib.request.urlopen", side_effect=lambda req, timeout: sent.append(req.full_url) or (_ for _ in ()).throw(OSError())):
            tg.alert("x")
            tg.send("y", chat_id="555")
            tg._call("banChatMember", {"chat_id": "-100123", "user_id": 1})
            tg._call("editChatInviteLink", {"chat_id": "-100123"})
        self.assertEqual(len(sent), 4)

    def test_member_not_found_leaves_the_queue(self):
        self.real()
        self.star_lost(1)
        self.tg.fail = {"getChatMember": "Bad Request: member not found"}
        self.assertEqual((self.c.step(), self.c.queue_size(), self.status(1)), (0, 0, "left"))
        self.assertEqual(self.tg.did("banChatMember"), [])

    def test_hourly_tick_sends_once(self):
        end = time.time() - time.time() % 3600
        self.assertTrue(self.w.hourly_tick(end + 5))
        self.assertFalse(self.w.hourly_tick(end + 65))
        self.assertEqual(len(self.tg.did("sendMessage")), 1)


if __name__ == "__main__":
    unittest.main()
