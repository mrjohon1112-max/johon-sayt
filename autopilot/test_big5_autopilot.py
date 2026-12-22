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
            eng.panel_balances = {"spiderpanel": 0.0, "smmttop": 0.0, "sevenpanel": 50.0}
            fo = eng.get_failover_status()
            self.assertTrue(fo["failover_active"])
            self.assertEqual(fo["effective_multiplier"], 2.0)
            pick = eng.select_next_big5_slot()
            self.assertIsNotNone(pick)
            slot, qty, mult = pick
            self.assertEqual(slot.slot_id, "sevenpanel:21069")
            self.assertEqual(qty, 2000)  # min 1000 * 2.0x failover!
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
            # 100 leaves -> +200 deficit (< min 500 -> buffered, not dispatched yet)
            self.assertEqual(eng.add_drop_compensation_2x(100), 200)
            self.assertIsNone(eng.dispatch_2x_compensation_if_ready())
            # Another 200 leaves -> +400 -> total 600 >= min 500 -> dispatches 1:1 private link order!
            self.assertEqual(eng.add_drop_compensation_2x(200), 600)
            res = eng.dispatch_2x_compensation_if_ready()
            self.assertIsNotNone(res)
            self.assertTrue(res["ok"] and res["is_compensation"])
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
            eng.panel_balances = {"spiderpanel": 30.0, "smmttop": 30.0, "sevenpanel": 30.0}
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


if __name__ == "__main__":
    unittest.main()
