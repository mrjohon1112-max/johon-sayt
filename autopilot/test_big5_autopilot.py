from unittest import mock
import os
import tempfile
import time
import unittest
from pathlib import Path

from big5_autopilot import Big5AutopilotEngine, Big5ServiceSlot
from invite_link_manager import format_invite_link_name
from order_attribution_tracker import OrderAttributionTracker


class _FakeTg:
    def __init__(self) -> None:
        self.messages = []
        self.links = 0
        self.group_id = "-100123456"

    def send(self, text: str) -> None:
        self.messages.append(text)

    def get_members(self) -> int:
        return 106000

    def create_invite_link(self, name: str, member_limit=None, expire_date=None, creates_join_request=False) -> dict:
        self.links += 1
        return {"ok": True, "result": {"invite_link": f"https://t.me/+FakeLink{self.links:04d}", "name": name}}

    def edit_invite_link(self, invite_link: str, name: str) -> dict:
        return {"ok": True, "result": {"invite_link": invite_link, "name": name}}

    def _call(self, method: str, payload: dict) -> dict:
        if method == "createChatInviteLink":
            self.links += 1
            return {"ok": True, "result": {"invite_link": f"https://t.me/+FakeLink{self.links:04d}", "name": payload.get("name", "")}}
        if method == "editChatInviteLink":
            return {"ok": True, "result": {"invite_link": payload.get("invite_link", ""), "name": payload.get("name", "")}}
        return {"ok": True}


class TestBig5Autopilot(unittest.TestCase):
    def _make_engine(self, td: str, post_fn=None):
        db = Path(td) / "big5.db"
        tg = _FakeTg()
        tracker = OrderAttributionTracker(db, tg, clients={})
        slots = {
            "spiderpanel:167": Big5ServiceSlot("spiderpanel:167", "spiderpanel", "SpiderPanel", "SP", 167, "https://spiderpanel.com/api/v2", "k1", True, 4.00, 2.70, 500, 200000, post_fn=post_fn),
            "smmttop:4443": Big5ServiceSlot("smmttop:4443", "smmttop", "SmmTTop", "ST", 4443, "https://smmttop.com/api/v2", "k2", True, 4.00, 2.52, 500, 200000, post_fn=post_fn),
            "sevenpanel:21069": Big5ServiceSlot("sevenpanel:21069", "sevenpanel", "7Panel", "7P", 21069, "https://7panel.net/api/v2", "k5", True, 4.60, 4.50, 1000, 400000, is_high_base=True, post_fn=post_fn),
        }
        for s in slots.values():
            s.client.meta["refill"] = True
            s.client.meta["synced_ok"] = True
        eng = Big5AutopilotEngine(db, tg, tracker, slots=slots, post_fn=post_fn)
        eng.dry_run = False
        eng.autopilot_enabled = True
        eng.staggered_slot_mode = False
        return eng, tg, tracker

    def test_7panel_link_naming_and_rate_limits(self) -> None:
        self.assertEqual(format_invite_link_name("7P", 21069, 1000, hhmm="2359"), "7P21069_1000_2359")
        self.assertEqual(format_invite_link_name("7P", 21069, 1000, order_id="554433"), "7P21069_554433")
        self.assertEqual(format_invite_link_name("ST", 4443, 500, order_id="12345"), "ST4443_12345")
        self.assertEqual(format_invite_link_name("SM", 1091, 500, order_id="67890"), "SM1091_67890")

    def test_2x_failover_and_blended_price_and_7panel_rescue(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, _, _ = self._make_engine(td)
            # Only 7Panel has balance -> 2x failover activates & 7Panel steps in at full power!
            eng.panel_balances = {"spiderpanel": 0.0, "smmttop": 0.0, "sevenpanel": 100.0}
            fo = eng.get_failover_status()
            self.assertTrue(fo["failover_active"])
            self.assertEqual(fo["effective_multiplier"], 2.0)
            pick = eng.select_next_big5_slot()
            self.assertIsNotNone(pick)
            slot, qty, mult = pick
            self.assertEqual(slot.slot_id, "sevenpanel:21069")
            self.assertEqual(qty, 20000)  # 7Panel #21069 qat'iy 20,000 manual batch!
            self.assertEqual(mult, 2.0)

    def test_circuit_breaker_adaptive_scaling_and_free_refill(self) -> None:
        refill_calls = []

        def fake_post(url, payload, timeout):
            if payload.get("action") == "refill":
                refill_calls.append(payload["order"])
                return {"refill": "999"}
            return {"order": "777001"}

        with tempfile.TemporaryDirectory() as td:
            eng, tg, tracker = self._make_engine(td, post_fn=fake_post)
            eng.grace_minutes = 0
            # Insert a completed order with >5% drop -> triggers free action=refill AND <70% joins -> DARHOL QUARANTINED
            tracker.record_external_panel_order("smmttop", 4443, "9001", "https://t.me/+DropLink1", "ST4443_9001", 1000, 2.52, 2.52)
            with eng._connect() as c:
                c.execute(
                    "UPDATE panel_orders SET status='Completed', remains=0, completed_at=?, joins_total=500, joins_premium=490, left_total=60 WHERE order_id='9001'",
                    (time.time() - 3600,),
                )
            eng.auto_pause = True
            eng.run_circuit_breaker_scaling_and_refill()
            self.assertIn("9001", refill_calls)
            with eng._connect() as c:
                st = c.execute("SELECT status FROM big5_service_state WHERE slot_id='smmttop:4443'").fetchone()["status"]
            self.assertEqual(st, "QUARANTINED")

            # Admin /unpause restores it
            msg = eng.handle_admin_command("/unpause", ["smmttop"])
            self.assertIn("chiqarildi", msg)

    def test_2x_drop_compensation_and_min_batching(self) -> None:
        def fake_post(url, payload, timeout):
            return {"order": "888001"}

        with tempfile.TemporaryDirectory() as td:
            eng, _, _ = self._make_engine(td, post_fn=fake_post)
            eng.panel_balances = {"spiderpanel": 20.0, "smmttop": 20.0, "sevenpanel": 0.0}
            # Qoplash kutmaydi: kichik deficit ham darhol 1,500–3,000 lik zakaz bo'ladi
            self.assertEqual(eng.add_drop_compensation_2x(100), 200)
            res = eng.dispatch_2x_compensation_if_ready()
            self.assertIsNotNone(res)
            self.assertTrue(res["ok"] and res["is_compensation"])
            self.assertTrue(res["qty"] >= 5000)
            self.assertTrue(res["invite_link"].startswith("https://t.me/+"))

    def test_strict_balanced_5_panel_no_price_brake_and_clean_slots(self) -> None:
        from big5_autopilot import build_big5_slots
        clean_slots = build_big5_slots()
        self.assertEqual(
            set(clean_slots.keys()),
            {"spiderpanel:167", "smmttop:4443", "whalesmm:2339", "smmmain:1091", "sevenpanel:21069"},
        )
        self.assertNotIn("smmttop:4424", clean_slots)
        self.assertNotIn("spiderpanel:117", clean_slots)

        calls = []
        def fake_post(url, payload, timeout):
            calls.append((url, payload))
            return {"order": f"BAL_{len(calls)}"}

        with tempfile.TemporaryDirectory() as td:
            eng, _, _ = self._make_engine(td, post_fn=fake_post)
            eng.panel_balances = {"spiderpanel": 30.0, "smmttop": 30.0, "sevenpanel": 100.0}
            eng.safe_hourly_cap = 100_000
            eng.last_slot_dispatch_ts = 0.0
            # Round-robin must pick ALL 3 panels (including $4.50 7Panel!) without any blended price brake
            picked = []
            for _ in range(3):
                eng.last_slot_dispatch_ts = 0.0
                r = eng.dispatch_big5_drip_tick(is_compensation=False)
                self.assertIsNotNone(r)
                self.assertTrue(r["ok"])
                picked.append(r["slot_id"])
            self.assertEqual(set(picked), {"spiderpanel:167", "smmttop:4443", "sevenpanel:21069"})

    def test_legacy_365d_and_views_fallback_selection(self) -> None:
        svcs = [
            {"service": 3938, "name": "Telegram Members 365D Non-Drop", "category": "Telegram", "rate": "0.50", "min": "100", "max": "50000", "refill": True},
            {"service": 9001, "name": "Telegram Post Views Instant", "category": "Telegram Views", "rate": "0.01", "min": "100", "max": "100000"},
            {"service": 9002, "name": "Telegram Channel Members 365 Days Non-Drop", "category": "Telegram", "rate": "1.20", "min": "500", "max": "100000", "refill": True},
            {"service": 9003, "name": "Telegram Positive Reactions Mix 👍", "category": "Telegram", "rate": "0.05", "min": "50", "max": "50000"},
        ]
        best_365, any_365 = Big5AutopilotEngine._find_legacy_365d_service("lordofpanels", svcs, balance_usd=5.00)
        self.assertIsNotNone(best_365)
        self.assertEqual(best_365["service_id"], 9002)
        self.assertEqual(any_365["service_id"], 9002)

        best_365_low, _ = Big5AutopilotEngine._find_legacy_365d_service("lordofpanels", svcs, balance_usd=0.20)
        self.assertIsNone(best_365_low)
        best_vc = Big5AutopilotEngine._find_legacy_views_click_service("lordofpanels", svcs, balance_usd=0.20)
        self.assertIsNotNone(best_vc)
        self.assertEqual(best_vc["service_id"], 9001)
        self.assertEqual(best_vc["kind"], "views")

    def test_365d_tracker_and_conversion_dedup(self) -> None:
        calls = []

        def fake_post(url, payload, timeout):
            calls.append((url, payload))
            return {"order": f"ORD_{len(calls)}"}

        with tempfile.TemporaryDirectory() as td:
            eng, _, tracker = self._make_engine(td, post_fn=fake_post)
            eng.target_365d = 200_000
            eng.conversion_services["views"] = {"panel": "7Panel", "panel_key": "sevenpanel", "service_id": 4473, "rate": 0.00098, "min": 10}

            tracker.record_external_panel_order("lordofpanels", 9002, "365_1", "https://t.me/+365Link", "PLP_9002_365_1", 1000, 1.20, 1.20)
            with eng._connect() as c:
                c.execute(
                    "INSERT INTO legacy_365d_orders (order_id, panel_key, display_name, service_id, service_name, qty, rate_per_1k, charge_usd, invite_link, created_at) VALUES ('365_1', 'lordofpanels', 'LordOfPanels', 9002, '365D', 1000, 1.20, 1.20, 'https://t.me/+365Link', ?)",
                    (time.time(),),
                )
                c.execute("UPDATE panel_orders SET joins_total = 420 WHERE order_id = '365_1'")
            tr = eng.compute_365d_tracker()
            self.assertEqual(tr["joined_365d"], 420)
            self.assertEqual(tr["remaining_365d"], 199_580)
            self.assertEqual(tr["ordered_365d"], 1000)

            with eng._connect() as c:
                c.execute(
                    "INSERT INTO legacy_panel_state (panel_key, display_name, api_url, service_id, rate_per_1k, min_qty, status, last_balance_usd, last_checked_ts, note) VALUES ('smmserver', 'SmmServer', 'https://x', 9001, 0.01, 100, 'DRAINING_VIEWS', 0.35, ?, 'views')",
                    (time.time(),),
                )
            self.assertTrue(eng.has_active_legacy_views_drain())
            skip_res = eng.dispatch_conversion_views_if_allowed("https://t.me/testgroup/1", 200)
            self.assertTrue(skip_res["skipped"])

            with eng._connect() as c:
                c.execute("UPDATE legacy_panel_state SET status = 'RETIRED_DRAINED', last_balance_usd = 0.0 WHERE panel_key = 'smmserver'")
            self.assertFalse(eng.has_active_legacy_views_drain())
            ok_res = eng.dispatch_conversion_views_if_allowed("https://t.me/testgroup/1", 200)
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["service_id"], 4473)

            st_txt = eng.format_status_block(live_members=106_000)
            self.assertIn("365D TRACKER", st_txt)
            self.assertIn("420 / 200,000", st_txt)

    def test_whalesmm_2399_warm_elastic_booster_wallet_guard_and_canary(self) -> None:
        calls = []

        def fake_post(url, payload, timeout):
            calls.append((url, payload))
            if payload.get("action") == "balance":
                return {"balance": "19.83", "currency": "USD"}
            return {"order": f"WS_{len(calls)}"}

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "t_ws.db"
            tg = _FakeTg()
            tracker = OrderAttributionTracker(db, tg, clients={})
            slots = {
                "spiderpanel:167": Big5ServiceSlot("spiderpanel:167", "spiderpanel", "SpiderPanel", "SP", 167, "https://sp", "k1", True, fallback_rate=2.70, fallback_min=500, post_fn=fake_post),
                "whalesmm:2339": Big5ServiceSlot("whalesmm:2339", "whalesmm", "WhaleSmm", "WS", 2339, "https://ws", "k2", True, fallback_rate=3.39, fallback_min=500, immutable_link_on_processing=True, post_fn=fake_post),
                "whalesmm:2399": Big5ServiceSlot("whalesmm:2399", "whalesmm", "WhaleSmm", "WS", 2399, "https://ws", "k2", True, fallback_rate=3.55, fallback_min=50, fallback_max=100_000, immutable_link_on_processing=True, is_elastic_booster=True, daily_qty_cap=20_000, post_fn=fake_post),
                "sevenpanel:21069": Big5ServiceSlot("sevenpanel:21069", "sevenpanel", "7Panel", "7P", 21069, "https://7p", "k3", True, max_rate_per_1k=4.60, fallback_rate=4.50, fallback_min=1000, is_high_base=True, post_fn=fake_post),
            }
            eng = Big5AutopilotEngine(db, tg, tracker, slots=slots, post_fn=fake_post)
            eng.dry_run = False
            eng.panel_balances = {"spiderpanel": 20.0, "whalesmm": 19.83, "sevenpanel": 25.49}

            # 1) /holat balance block must NOT double-count WhaleSmm ($20 + $19.83 + $25.49 = $65.32)
            holat_blk = eng.format_live_big5_panels_block(refresh=False)
            self.assertIn("Jami: $65.32", holat_blk)
            self.assertIn("WhaleSmm #2399 [CANARY_TEST | umumiy WhaleSmm hamyoni]", holat_blk)

            # 2) First 500-member CANARY order on #2399 gets its own 1:1 private link
            c_res = eng.dispatch_elastic_booster_canary_if_needed("whalesmm:2399")
            self.assertIsNotNone(c_res)
            self.assertTrue(c_res["ok"] and c_res["canary"])
            self.assertTrue(c_res["qty"] >= 5000)
            self.assertTrue(c_res["invite_link"].startswith("https://t.me/+"))
            c_oid = c_res["order_id"]
            eng.panel_balances["whalesmm"] = 19.83
            self.assertEqual(eng.get_elastic_booster_mode("whalesmm:2399")["mode"], "CANARY_TEST")

            # 3) Simulate canary passing (480/500 joined, 100% Premium) -> unlocks ELASTIC_BOOST when 7Panel is PAUSED_STUCK
            eng._set_slot_status("sevenpanel:21069", "PAUSED_STUCK", "STUCK 4.1h")
            with eng._connect() as conn:
                conn.execute(
                    "UPDATE panel_orders SET status='Completed', remains=0, joins_total=qty, joins_premium=qty, completed_at=? WHERE order_id=?",
                    (time.time() - 3000, c_oid),
                )
            eng.run_circuit_breaker_scaling_and_refill()
            bm_boost = eng.get_elastic_booster_mode("whalesmm:2399")
            self.assertEqual(bm_boost["mode"], "ELASTIC_BOOST")

            # 4) Once 7Panel recovers + hourly pace >= 50% + no comp queue -> auto-reverts to WARM_LOW (50-150 qty)
            eng._set_slot_status("sevenpanel:21069", "ACTIVE", "")
            tracker.record_external_panel_order("spiderpanel", 167, "PACE_1", "https://t.me/+Pace1", "SP167_PACE_1", 2500, 2.70, 6.75)
            bm_warm = eng.get_elastic_booster_mode("whalesmm:2399")
            self.assertEqual(bm_warm["mode"], "WARM_LOW")
            self.assertEqual(bm_warm["target_qty_range"], (5000, 10000))

            # 5) Last-drop balance drain: $4.20 (>= min_order_cost) allowed so funds never freeze; $0.10 (< min_order_cost) blocked
            eng.panel_balances["whalesmm"] = 4.20
            self.assertTrue(eng._wallet_allows_order(slots["whalesmm:2339"])[0])
            self.assertTrue(eng._wallet_allows_order(slots["whalesmm:2399"])[0])
            eng.panel_balances["whalesmm"] = 0.10
            self.assertFalse(eng._wallet_allows_order(slots["whalesmm:2339"])[0])
            self.assertFalse(eng._wallet_allows_order(slots["whalesmm:2399"])[0])
            self.assertEqual(eng.get_elastic_booster_mode("whalesmm:2399")["mode"], "LOW_BAL")

    def test_four_audit_fixes_star_scanner_pre_renew_2x_lock_and_1config(self) -> None:
        from failover_autopilot import FailoverAutopilot16
        from invite_link_manager import panel_short_code
        from big5_autopilot import build_big5_slots

        class _ScanTg(_FakeTg):
            def __init__(self) -> None:
                super().__init__()
                self.group_id = "-100999"
                self.calls = []
                self.fail_uid = None

            def get_chat_member(self, user_id: int):
                self.calls.append(user_id)
                if self.fail_uid == user_id:
                    return {"ok": False, "error_code": 429, "parameters": {"retry_after": 12}}
                # user 101 lost star, user 102 is pre_renewed and lost star, user 103 ok
                if user_id in (101, 102):
                    return {"ok": True, "result": {"status": "member", "user": {"id": user_id, "is_premium": False}}}
                return {"ok": True, "result": {"status": "member", "user": {"id": user_id, "is_premium": True}}}

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "audit4.db"
            farms_json = Path(td) / "farms.json"
            farms_json.write_text("[]", encoding="utf-8")
            tg = _ScanTg()
            # Pre-create user_joins & member_leaves so _init_db migrates pre_renewed columns
            import sqlite3
            with sqlite3.connect(db) as c:
                c.executescript(
                    """
                    CREATE TABLE user_joins (
                        user_id INTEGER PRIMARY KEY,
                        joined_ts REAL NOT NULL,
                        is_premium INTEGER NOT NULL DEFAULT 1,
                        status TEXT NOT NULL DEFAULT 'member',
                        left_ts REAL NOT NULL DEFAULT 0.0
                    );
                    CREATE TABLE member_leaves (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        user_id INTEGER NOT NULL,
                        is_premium INTEGER NOT NULL DEFAULT 1,
                        left_ts REAL NOT NULL
                    );
                    """
                )
            bot = FailoverAutopilot16(db, farms_json, "https://t.me/+Main", tg=tg)
            bot._star_scan_delay_sec = 0.0
            now_ts = time.time()
            d28 = now_ts - 28 * 86400
            with bot._connect() as c:
                # 3 users in 27-30d window
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status) VALUES (101, ?, 1, 'member')", (d28,))
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status) VALUES (102, ?, 1, 'member')", (d28 + 10,))
                c.execute("INSERT INTO user_joins (user_id, joined_ts, is_premium, status) VALUES (103, ?, 1, 'member')", (d28 + 20,))

            # 1) Mark user 102 as pre_renewed=1 via Order PR_1
            with bot._connect() as c:
                c.execute("UPDATE user_joins SET pre_renewed = 1, pre_renew_order_id = 'PR_1', pre_renewed_at = ? WHERE user_id = 102", (now_ts,))
            # expiring_72h must exclude pre_renewed=1 (2 left: 101, 103)
            self.assertEqual(bot.drip_engine.get_exact_ripen_stats()["expiring_72h"], 2)

            # 2) Star scanner: user 101 queued at 2x GROWTH (+2), user 102 skipped (pre_renewed=1), no `reason` column error!
            self.assertEqual(bot.get_comp_multiplier_mode(live_prem=150_000)["label"], "2× GROWTH")
            self.assertEqual(bot.get_comp_multiplier_mode(live_prem=900_000)["label"], "1× HOLD")
            sc = bot.scan_premium_star_loss_batch(max_checks=10, dry_run=False)
            self.assertEqual(sc["star_lost"], 2)
            self.assertEqual(sc["skipped_pre_renewed"], 1)
            self.assertEqual(sc["queued"], 2)  # 1 unrenewed * 2x GROWTH

            # 3) Edge-case rollback: Order PR_1 Canceled -> clears pre_renewed=0 on user 102 and re-enqueues +1!
            bot.panel_tracker.record_external_panel_order("spiderpanel", 167, "PR_1", "https://t.me/+Pr1", "SP167_PR1", 500, 2.70, 1.35)
            with bot._connect() as c:
                c.execute("UPDATE panel_orders SET status = 'Canceled' WHERE order_id = 'PR_1'")
            rb_ev = bot.big5.reconcile_failed_pre_renew_orders()
            self.assertTrue(any("ROLLBACK" in e for e in rb_ev))
            with bot._connect() as c:
                pr_val = c.execute("SELECT pre_renewed FROM user_joins WHERE user_id = 102").fetchone()["pre_renewed"]
            self.assertEqual(pr_val, 0)

            # 4) FloodWait backoff preserves unchecked users
            tg.fail_uid = 103
            with bot._connect() as c:
                c.execute("UPDATE user_joins SET last_star_check_ts = 0.0 WHERE user_id = 103")
            sc_fw = bot.scan_premium_star_loss_batch(max_checks=10, dry_run=False)
            self.assertTrue(sc_fw["flood_wait"])
            self.assertGreater(bot._star_scan_cooldown_until, time.time())

            # 5) 1-config extra 600K panel via BIG5_EXTRA_SLOTS_JSON
            import json as _json
            import os as _os
            old_env = _os.environ.get("BIG5_EXTRA_SLOTS_JSON")
            try:
                _os.environ["BIG5_EXTRA_SLOTS_JSON"] = _json.dumps([
                    {"panel_key": "megabaza600k", "display_name": "MegaBaza600K", "short_code": "MB", "api_url": "https://mega.test/api/v2", "api_key": "k_mega", "service_id": 7777, "rate": 2.85, "min": 500, "max": 600000}
                ])
                ext_slots = build_big5_slots()
                self.assertIn("megabaza600k:7777", ext_slots)
                self.assertEqual(panel_short_code("MegaBaza600K"), "MB")
                eng2 = Big5AutopilotEngine(db, tg, bot.panel_tracker, slots=ext_slots)
                self.assertIn("megabaza600k", eng2._active_panel_keys())
                self.assertIn("megabaza600k", bot.panel_tracker.clients)
            finally:
                if old_env is None:
                    _os.environ.pop("BIG5_EXTRA_SLOTS_JSON", None)
                else:
                    _os.environ["BIG5_EXTRA_SLOTS_JSON"] = old_env


    def test_global1_shield_default_off_commands_filter_and_raid_alert(self) -> None:
        from global1_shield import Global1Shield

        class ShieldTg:
            def __init__(self) -> None:
                self.target_chat_id = "-1001234567890"
                self.calls = []
                self.sent = []

            def _call(self, method, params):
                self.calls.append((method, params))
                return {"ok": True}

            def send(self, text, chat_id=None):
                self.sent.append(text)
                return {"ok": True}

        with tempfile.TemporaryDirectory() as td:
            db = str(Path(td) / "shield.db")
            tg = ShieldTg()
            sh = Global1Shield(db, tg)
            # Default O'CHIQ -> aralashmaydi
            self.assertFalse(sh.shield_active)
            self.assertIn("O'CHIQ", sh.handle_command("/himoya_holat"))
            self.assertIsNone(sh.handle_update({
                "chat_join_request": {"chat": {"id": -1001234567890}, "from": {"id": 1, "is_premium": False}}
            }, dry_run=True))

            # /himoya_on
            self.assertIn("YOQILDI", sh.handle_command("/himoya_on"))
            self.assertTrue(sh.shield_active)
            # Persists across restart
            sh2 = Global1Shield(db, tg)
            self.assertTrue(sh2.shield_active)

            # Premium -> approved / allowed
            self.assertEqual(sh.handle_update({
                "chat_join_request": {"chat": {"id": -1001234567890}, "from": {"id": 10, "is_premium": True}}
            }, dry_run=True), "approved_premium")
            self.assertEqual(sh.handle_update({
                "chat_member": {
                    "chat": {"id": -1001234567890},
                    "old_chat_member": {"status": "left"},
                    "new_chat_member": {"status": "member", "user": {"id": 11, "is_premium": True}},
                }
            }, dry_run=True), "allowed_premium")

            # 50 non-premium joins -> RAID alert on 50th
            for uid in range(100, 150):
                res = sh.handle_update({
                    "chat_member": {
                        "chat": {"id": -1001234567890},
                        "old_chat_member": {"status": "left"},
                        "new_chat_member": {"status": "member", "user": {"id": uid, "is_premium": False}},
                    }
                }, dry_run=True)
                self.assertEqual(res, "kicked_non_premium")
            self.assertTrue(any("RAID ANIQLANDI" in m for m in tg.sent))

            # /himoya_off
            self.assertIn("O'CHIRILDI", sh.handle_command("/himoya_off"))
            self.assertFalse(sh.shield_active)
            self.assertEqual(len(sh.non_premium_joins), 0)

    def test_whalesmm_orchestrator_parallel_locks_reserve_price_and_stuck_cooldown(self) -> None:
        import asyncio
        from whalesmm_orchestrator import WhaleSmmOrchestrator

        orch = WhaleSmmOrchestrator(reserve_usd=4.0)
        # Reserve & price guards
        self.assertFalse(orch.can_use_booster(wallet_balance=4.0, current_speed_per_hour=1000, auto_refill_queue=500, real_1k_2399=3.55))
        self.assertFalse(orch.can_use_booster(wallet_balance=20.0, current_speed_per_hour=1000, auto_refill_queue=500, real_1k_2399=4.50))
        self.assertFalse(orch.can_use_booster(wallet_balance=20.0, current_speed_per_hour=3500, auto_refill_queue=50, real_1k_2399=3.55))
        self.assertTrue(orch.can_use_booster(wallet_balance=20.0, current_speed_per_hour=2500, auto_refill_queue=50, real_1k_2399=3.55))
        self.assertTrue(orch.can_use_booster(wallet_balance=20.0, current_speed_per_hour=3500, auto_refill_queue=250, real_1k_2399=3.55))

        calls = []

        async def fake_send(provider, service_id, link, quantity):
            calls.append((provider, service_id, quantity))
            if service_id == 2399:
                return {"status": "stuck"}
            return {"status": "ok"}

        asyncio.run(orch.dispatch_batch(fake_send, "https://t.me/+Test", 25.0, 2000, 300, 3.55))
        self.assertEqual(sorted(c[1] for c in calls), [2339, 2399])
        # #2399 hit stuck -> 15 min cooldown, #2339 stays healthy!
        self.assertTrue(orch.is_in_cooldown(2399))
        self.assertFalse(orch.is_in_cooldown(2339))
        self.assertEqual(orch.slots[2339].sent_24h, 1000)

    def test_smmttop_batch_1500_2000_and_paused_stuck_auto_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, tg, tracker = self._make_engine(td)
            eng.slots["whalesmm:2399"] = Big5ServiceSlot(
                "whalesmm:2399", "whalesmm", "WhaleSmm", "WS", 2399,
                "https://whalesmm.com/api/v2", "k4", True, 4.00, 3.55, 50, 100000,
                is_elastic_booster=True, daily_qty_cap=20000,
            )
            eng._init_db()
            eng.panel_balances = {"smmttop": 35.0, "spiderpanel": 37.0, "whalesmm": 22.0, "sevenpanel": 21.0}

            # 1) SmmTTop #4443 gets 1,500-2,000 batch (not 500)
            with eng._connect() as c:
                c.execute("UPDATE big5_service_state SET last_order_ts = 1000 WHERE slot_id != 'smmttop:4443'")
                c.execute("UPDATE big5_service_state SET last_order_ts = 1, current_chunk_qty = 500 WHERE slot_id = 'smmttop:4443'")
            pick = eng.select_next_big5_slot()
            self.assertIsNotNone(pick)
            self.assertEqual(pick[0].slot_id, "smmttop:4443")
            self.assertGreaterEqual(pick[1], 5000)

            # 2) PAUSED_STUCK auto-recovery when In progress resumes (>=30% delivered)
            eng._set_slot_status("whalesmm:2399", "PAUSED_STUCK", "STUCK 8h")
            tracker.record_external_panel_order("whalesmm", 2399, "9415590", "https://t.me/+Rec1", "WS2399_9415590", 500, 3.55, 1.775)
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status = 'In progress', remains = 55, joins_total = 445, joins_premium = 445 WHERE order_id = '9415590'")
            # QUARANTINED slot must NEVER auto-recover
            eng._set_slot_status("spiderpanel:167", "QUARANTINED", "Low Premium")
            evs = eng.auto_recover_paused_stuck_slots()
            self.assertTrue(any("WhaleSmm #2399" in e for e in evs))
            with eng._connect() as c:
                st_2399 = c.execute("SELECT status FROM big5_service_state WHERE slot_id = 'whalesmm:2399'").fetchone()["status"]
                st_167 = c.execute("SELECT status FROM big5_service_state WHERE slot_id = 'spiderpanel:167'").fetchone()["status"]
            self.assertEqual(st_2399, "ACTIVE")
            self.assertEqual(st_167, "QUARANTINED")

    def test_realtime_big5_non_premium_alert_only_no_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, tg, tracker = self._make_engine(td)
            inv = "https://t.me/+AlertTestLink01"
            tracker.record_external_panel_order("smmttop", 4443, "991001", inv, "ST4443_991001", 1500, 2.39, 3.585)
            # 1) Premium join -> NO alert
            tracker.handle_chat_member_update({
                "chat_member": {
                    "old_chat_member": {"status": "left"},
                    "new_chat_member": {"status": "member", "user": {"id": 5001, "is_premium": True}},
                    "invite_link": {"invite_link": inv},
                }
            })
            self.assertEqual(len(tg.messages), 0)

            # 2) First non-premium join -> IMMEDIATE ALERT with panel/service/order/link/counts/Prem%
            tracker.handle_chat_member_update({
                "chat_member": {
                    "old_chat_member": {"status": "left"},
                    "new_chat_member": {"status": "member", "user": {"id": 5002, "is_premium": False}},
                    "invite_link": {"invite_link": inv},
                }
            })
            self.assertEqual(len(tg.messages), 1)
            msg = tg.messages[0]
            self.assertIn("NON-PREMIUM ALERT", msg)
            self.assertIn("#4443", msg)
            self.assertIn("Order #991001", msg)
            self.assertIn(inv, msg)
            self.assertIn("Jami 2", msg)
            self.assertIn("Prem: 50.0%", msg)
            # Slot status untouched (still ACTIVE)
            with eng._connect() as c:
                st = c.execute("SELECT status FROM big5_service_state WHERE slot_id = 'smmttop:4443'").fetchone()["status"]
            self.assertEqual(st, "ACTIVE")

    def test_sevenpanel_21069_manual_20000_every_4h_and_6h_stuck_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, tg, tracker = self._make_engine(td)
            eng.panel_balances = {"sevenpanel": 100.0, "smmttop": 35.0, "spiderpanel": 37.0}
            with eng._connect() as c:
                c.execute("UPDATE big5_service_state SET last_order_ts = 9999999999 WHERE slot_id != 'sevenpanel:21069'")
                c.execute("UPDATE big5_service_state SET last_order_ts = 0 WHERE slot_id = 'sevenpanel:21069'")

            # 1) Closed, delivered order older than 4h (240m) allows a new 20,000 batch
            tracker.record_external_panel_order("sevenpanel", 21069, "7P_OLD", "https://t.me/+Old7p", "7P21069_OLD", 20000, 3.80, 76.0)
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status = 'Completed', joins_total = 20000, created_at = ? WHERE order_id = '7P_OLD'", (time.time() - 14_500.0,))
            pick = eng.select_next_big5_slot()
            self.assertIsNotNone(pick)
            self.assertEqual(pick[0].slot_id, "sevenpanel:21069")
            self.assertEqual(pick[1], 20000)

            # 2) Within 4h (240m) cooldown (e.g. 3.5h ago) -> 7Panel #21069 skipped cleanly
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET created_at = ? WHERE order_id = '7P_OLD'", (time.time() - 3.5 * 3600.0,))
            pick_cd = eng.select_next_big5_slot()
            self.assertTrue(pick_cd is None or pick_cd[0].slot_id != "sevenpanel:21069")

            # 3) 4h+ stuck 7Panel order never pauses the slot, only escalates to support
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status = 'Pending', created_at = ?, joins_total = 0, remains = 20000 WHERE order_id = '7P_OLD'", (time.time() - 4.2 * 3600.0,))
            eng.run_circuit_breaker_scaling_and_refill()
            with eng._connect() as c:
                st = c.execute("SELECT status FROM big5_service_state WHERE slot_id = 'sevenpanel:21069'").fetchone()["status"]
            self.assertEqual(st, "ACTIVE")
            self.assertTrue(any("7P_OLD" in m for m in tg.messages))

            # 4) Low balance: 7Panel orders whatever fits instead of freezing
            eng.panel_balances = {"sevenpanel": 18.44}
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status = 'Canceled' WHERE order_id = '7P_OLD'")
            pick_low = eng.select_next_big5_slot()
            self.assertEqual(pick_low[0].slot_id, "sevenpanel:21069")
            self.assertEqual(pick_low[1], int(18.44 / pick_low[0].rate_per_1k * 1000 * 0.998))

            # 5) No unorderable leftover: balance for 1,800 never leaves < min_qty behind
            sp = eng.slots["spiderpanel:167"]
            bal = 1800 * sp.rate_per_1k / 1000
            for _ in range(30):
                q = eng._pick_random_big5_qty(sp, bal)
                left = int(1800 * 0.998) - q
                self.assertTrue(left == 0 or left >= sp.min_qty)

    def test_random_1500_3000_balance_drain_4h_reorder_and_support_escalation(self) -> None:
        ticket_calls = []

        def fake_post(url, payload, timeout):
            act = payload.get("action")
            if act in ("ticket", "add_ticket"):
                ticket_calls.append((url, payload))
                if "smmttop" in url:
                    return {"ticket": "TK991"}
                return {"error": "Invalid action"}
            return {"order": "NEW_ORD_1"}

        with tempfile.TemporaryDirectory() as td:
            eng, tg, tracker = self._make_engine(td, post_fn=fake_post)
            eng.panel_balances = {"spiderpanel": 30.0, "smmttop": 30.0, "sevenpanel": 10.0}

            # 1) Random 1,500 - 3,000 qty on BIG_5+ slots (50-unit steps)
            sp_slot = eng.slots["spiderpanel:167"]
            for _ in range(15):
                q = eng._pick_random_big5_qty(sp_slot, 100.0)
                self.assertTrue(5000 <= q <= 10000)
                self.assertEqual(q % 500, 0)
            # remainder below 5,000 is folded into the same order
            self.assertEqual(eng._pick_random_big5_qty(sp_slot, 24.0), int(24.0 / sp_slot.rate_per_1k * 1000 * 0.998))

            # 2) Low balance drain down to min_qty (never freezes balance!)
            # $2.00 at $2.70/1K -> int(2.0/2.7 * 1000 * 0.99) = 733 (>= min 500)
            q_drain = eng._pick_random_big5_qty(sp_slot, 2.00)
            self.assertGreaterEqual(q_drain, 500)
            self.assertLess(q_drain, 1500)
            self.assertEqual(q_drain, int(2.00 / sp_slot.rate_per_1k * 1000 * 0.998))

            # 3) 4h+ stuck order on BIG_5+ does NOT pause slot, allows fresh re-order, AND sends support escalation
            tracker.record_external_panel_order("spiderpanel", 167, "SP_STUCK", "https://t.me/+SpStuck", "SP167_STUCK", 2000, 2.70, 5.40)
            tracker.record_external_panel_order("smmttop", 4443, "ST_STUCK", "https://t.me/+StStuck", "ST4443_STUCK", 1800, 2.52, 4.54)
            with eng._connect() as c:
                c.execute(
                    "UPDATE panel_orders SET status='Processing', remains=2000, joins_total=0, created_at=? WHERE order_id='SP_STUCK'",
                    (time.time() - 4.2 * 3600.0,),
                )
                c.execute(
                    "UPDATE panel_orders SET status='In progress', remains=1200, joins_total=600, joins_premium=600, created_at=? WHERE order_id='ST_STUCK'",
                    (time.time() - 4.5 * 3600.0,),
                )
            # Delivered (In progress, remains=0) order older than 20m must not block either
            tracker.record_external_panel_order("whalesmm", 2339, "WS_DONE", "https://t.me/+WsDone", "WS2339_DONE", 2000, 3.39, 6.78)
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status='In progress', remains=0, created_at=? WHERE order_id='WS_DONE'", (time.time() - 1500.0,))
            self.assertFalse(eng._has_active_order("whalesmm", 2339))  # remains=0 -> bo'sh
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET remains=500 WHERE order_id='WS_DONE'")
            self.assertTrue(eng._has_active_order("whalesmm", 2339))

            # Stale (>4h) order must NOT block _has_active_order!
            self.assertTrue(eng._has_active_order("spiderpanel", 167))  # concurrency=1
            self.assertTrue(eng._has_active_order("smmttop", 4443))

            eng.run_circuit_breaker_scaling_and_refill()
            with eng._connect() as c:
                st_sp = c.execute("SELECT status FROM big5_service_state WHERE slot_id = 'spiderpanel:167'").fetchone()["status"]
                st_st = c.execute("SELECT status FROM big5_service_state WHERE slot_id = 'smmttop:4443'").fetchone()["status"]
            self.assertEqual(st_sp, "ACTIVE")
            self.assertEqual(st_st, "ACTIVE")
            # SmmTTop accepted ticket API (#TK991); SpiderPanel fell back to Telegram one-click support message
            self.assertTrue(any("TK991" in m for m in tg.messages))
            self.assertTrue(any("ONE-CLICK" in m and "SP_STUCK" in m and "speed up or cancel & refund remains" in m for m in tg.messages))

            # Deduplication: second run does not re-send support alert for same orders
            prev_n = len(tg.messages)
            eng.run_circuit_breaker_scaling_and_refill()
            self.assertEqual(len(tg.messages), prev_n)

    def test_compensation_only_fast_slots_random_qty_and_bypasses_hourly_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, _, _ = self._make_engine(td, post_fn=lambda u, p, t: {"order": f"C{time.time_ns()}"})
            eng.safe_hourly_cap = 0
            eng.panel_balances = {"spiderpanel": 50.0, "smmttop": 50.0, "sevenpanel": 50.0}
            eng.last_slot_dispatch_ts = 0.0
            r = eng.dispatch_big5_drip_tick(is_compensation=True, requested_qty=4)
            self.assertEqual(r["slot_id"], "smmttop:4443")
            self.assertTrue(r["qty"] >= 5000)
            eng.last_slot_dispatch_ts = 0.0
            # SmmTTop busy -> comp must NOT fall back to slow panels
            self.assertIsNone(eng.dispatch_big5_drip_tick(is_compensation=True, requested_qty=900))

    def test_no_auto_pause_low_balance_alert_and_order_watch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, tg, tracker = self._make_engine(td)
            self.assertFalse(eng.auto_pause)
            tracker.record_external_panel_order("smmttop", 4443, "9314439", "https://t.me/+W", "ST_W", 2000, 2.4, 4.8)
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status='In progress', remains=0, joins_total=100, joins_premium=50, joins_non_premium=50, created_at=? WHERE order_id='9314439'", (time.time() - 4.2 * 3600,))
            eng.run_circuit_breaker_scaling_and_refill()
            eng.run_circuit_breaker_scaling_and_refill()
            with eng._connect() as c:
                st = c.execute("SELECT status FROM big5_service_state WHERE slot_id='smmttop:4443'").fetchone()["status"]
            self.assertEqual(st, "ACTIVE")
            self.assertEqual(sum("PAST PREMIUM" in m for m in tg.messages), 1)
            # remains=0 but only 100/2000 real joins after 4h -> support message
            self.assertTrue(any("ONE-CLICK" in m and "9314439" in m for m in tg.messages))
            slot = eng.slots["smmttop:4443"]
            for bal in (4.0, 3.0, 9.0, 2.0):
                eng._check_low_balance(slot, bal)
            self.assertEqual(sum("BALANS $5 DAN KAM" in m for m in tg.messages), 2)
            self.assertEqual(len(eng.send_order_watch_updates()), 1)
            self.assertEqual(eng.send_order_watch_updates(), [])

    def test_one_open_order_per_panel_and_fixed_panel_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, _, tracker = self._make_engine(td, post_fn=lambda u, p, t: {"order": f"L{time.time_ns()}"})
            eng.panel_balances = {"smmttop": 100.0}
            link = "https://t.me/+AbCdEfGhIjKlMnOp"
            eng.panel_invite_links = {"smmttop:4443": link}
            slot = eng.slots["smmttop:4443"]
            first = eng._execute_slot_order(slot, 6000)
            self.assertTrue(first["ok"])
            self.assertFalse(eng._execute_slot_order(slot, 6000)["ok"])
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status='In progress', joins_total=100, created_at=? WHERE order_id=?", (time.time() - 600, first["order_id"]))
            self.assertTrue(eng._has_active_order("smmttop", 4443))
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET joins_total=5400 WHERE order_id=?", (first["order_id"],))
            second = eng._execute_slot_order(slot, 6000)
            self.assertTrue(second["ok"])
            for uid, url in ((1, link), (2, link[:22] + "…")):
                tracker.handle_chat_member_update({"chat_member": {
                    "old_chat_member": {"status": "left"}, "invite_link": {"invite_link": url},
                    "new_chat_member": {"status": "member", "user": {"id": uid, "is_premium": True}}}})
            with eng._connect() as c:
                self.assertEqual(c.execute("SELECT joins_total FROM panel_orders WHERE order_id=?", (second["order_id"],)).fetchone()[0], 2)

    def test_first_order_for_new_slot_is_sent_once_despite_hourly_cap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, _, _ = self._make_engine(td, post_fn=lambda u, p, t: {"balance": "25.67"} if p.get("action") == "balance" else {"order": "F1"})
            eng.safe_hourly_cap = 0
            with mock.patch.dict(os.environ, {"FIRST_ORDER_SPEC": "smmttop:4443=1000"}):
                r = eng.dispatch_big5_drip_tick()
                self.assertEqual((r["slot_id"], r["qty"]), ("smmttop:4443", 1000))
                self.assertIsNone(eng.dispatch_big5_drip_tick())

    def test_drain_once_spends_balance_only_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            bal = {"v": 20.0}
            def post(u, p, t):
                if p.get("action") == "balance":
                    return {"balance": str(bal["v"])}
                if p.get("action") != "add":
                    return {}
                bal["v"] = round(bal["v"] - int(p["quantity"]) / 1000.0 * eng.slots["smmttop:4443"].rate_per_1k, 4)
                return {"order": f"D{time.time_ns()}"}
            eng, _, _ = self._make_engine(td, post_fn=post)
            with mock.patch.dict(os.environ, {"DRAIN_RUN_ID": "d", "DRAIN_SLOTS": "smmttop:4443"}), mock.patch("time.sleep"):
                self.assertTrue(eng.run_drain_once())
                self.assertLess(bal["v"], eng.slots["smmttop:4443"].min_order_cost)
                self.assertEqual(eng.run_drain_once(), [])

    def test_link_rotates_when_panel_rejects_active_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            seen = []
            def post(u, p, t):
                if p.get("action") != "add":
                    return {}
                seen.append(p["link"])
                return {"error": "You have active order with this link."} if len(seen) == 1 else {"order": "R1"}
            eng, _, _ = self._make_engine(td, post_fn=post)
            eng.panel_balances = {"smmttop": 50.0}
            r = eng._execute_slot_order(eng.slots["smmttop:4443"], 5000)
            self.assertTrue(r["ok"])
            self.assertNotEqual(seen[0], seen[1])
            self.assertEqual(eng.get_slot_link(eng.slots["smmttop:4443"]), seen[1])

    def test_strict_mode_only_active_slots_wait_for_close(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"ACTIVE_SLOTS": "sevenpanel:21069"}):
                eng, _, tracker = self._make_engine(td, post_fn=lambda u, p, t: {"order": f"S{time.time_ns()}"})
            eng.panel_balances = {"spiderpanel": 90.0, "smmttop": 90.0, "sevenpanel": 500.0}
            self.assertEqual(eng.get_failover_status()["healthy_slots"], ["sevenpanel:21069"])
            self.assertFalse(eng._execute_slot_order(eng.slots["smmttop:4443"], 5000)["ok"])
            r = eng.dispatch_big5_drip_tick()
            self.assertEqual((r["slot_id"], r["qty"]), ("sevenpanel:21069", 10000))
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status='In progress', remains=100, joins_total=qty")
            self.assertTrue(eng._has_active_order("sevenpanel", 21069))
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET remains=0")
            self.assertFalse(eng._has_active_order("sevenpanel", 21069))
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET remains=100")
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status='Partial'")
            self.assertFalse(eng._has_active_order("sevenpanel", 21069))
            slot = eng.slots["sevenpanel:21069"]
            self.assertAlmostEqual(eng._pick_random_big5_qty(slot, 12.0 * slot.rate_per_1k / 0.998 + 0.01) + 5000, 12000, delta=5)

    def test_motherpannel_slot_manual_record_and_close_notice(self) -> None:
        from big5_autopilot import build_big5_slots
        link = "https://t.me/+MotherLink"
        env = {"MOTHERPANNEL_API_KEY": "k", "MOTHERPANNEL_MANUAL_QTY": "2000",
               "PANEL_INVITE_LINKS": '{"motherpannel:8500": "%s"}' % link}
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, env):
            self.assertIn("motherpannel:8500", build_big5_slots())
            eng, tg, tracker = self._make_engine(td)
            self.assertFalse(eng._has_active_order("motherpannel", 8500))
            eng._notify_closed_orders()
            tracker.record_external_panel_order("smmttop", 4443, "N1", "https://t.me/+N1", "n", 1000, 2.5, 2.5)
            with eng._connect() as c:
                c.execute("UPDATE panel_orders SET status='Partial' WHERE order_id='N1'")
            self.assertEqual(len(eng._notify_closed_orders()), 1)
            self.assertEqual(eng._notify_closed_orders(), [])

    def test_drain_force_bypasses_open_order_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, _, tracker = self._make_engine(td, post_fn=lambda u, p, t: {"balance": "20"} if p.get("action") == "balance" else ({"order": f"F{time.time_ns()}"} if p.get("action") == "add" else {}))
            tracker.record_external_panel_order("smmttop", 4443, "OPEN", "https://t.me/+Open", "o", 5000, 2.5, 12.5)
            env = {"DRAIN_RUN_ID": "f1", "DRAIN_SLOTS": "smmttop:4443"}
            with mock.patch.dict(os.environ, env):
                self.assertEqual(eng.run_drain_once(), [])
            with mock.patch.dict(os.environ, {**env, "DRAIN_RUN_ID": "f2", "DRAIN_FORCE": "smmttop:4443"}):
                self.assertEqual(len(eng.run_drain_once()), 1)
                self.assertFalse(eng._execute_slot_order(eng.slots["smmttop:4443"], 1000)["ok"])

    def test_smmrz_fixed_5000_batches(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"SMMRZ_API_KEY": "k"}):
            eng, _, _ = self._make_engine(td)
            from big5_autopilot import build_big5_slots
            slot = build_big5_slots()["smmrz:6674"]
            slot.client.meta.update({"rate": 4.078, "min": 10})
            self.assertEqual(eng._pick_random_big5_qty(slot, 40.844), 5000)
            self.assertEqual(eng._pick_random_big5_qty(slot, 0.84), 205)

    def test_each_slot_gets_its_own_persistent_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            eng, _, _ = self._make_engine(td)
            links = eng.ensure_all_slot_links()
            self.assertEqual(len(set(links.values())), len(links))
            self.assertEqual(eng.ensure_all_slot_links(), links)


if __name__ == "__main__":
    unittest.main()
