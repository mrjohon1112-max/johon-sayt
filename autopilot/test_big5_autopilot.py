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


if __name__ == "__main__":
    unittest.main()
