import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from invite_link_manager import PrivateInviteLinkManager, TELEGRAM_LINK_NAME_MAX, format_invite_link_name
from micro_drip_engine import MicroDripAntiSpamEngine
from order_attribution_tracker import OrderAttributionTracker
from smm_panel_clients import ManagedSmmPanelClient, resolve_min_qty_dispatch


class FakeTg:
    def __init__(self, fail_429_times: int = 0) -> None:
        self.group_id = "-1002056866876"
        self.calls = []
        self.fail_429_times = fail_429_times
        self._counter = 0

    def _call(self, method: str, payload: dict) -> dict:
        self.calls.append((method, dict(payload)))
        if method == "createChatInviteLink" and self.fail_429_times > 0:
            self.fail_429_times -= 1
            return {"ok": False, "error_code": 429, "description": "Too Many Requests", "parameters": {"retry_after": 2}}
        if method == "createChatInviteLink":
            self._counter += 1
            return {"ok": True, "result": {"invite_link": f"https://t.me/+TESTLINK{self._counter}"}}
        if method == "editChatInviteLink":
            return {"ok": True, "result": {"invite_link": payload.get("invite_link"), "name": payload.get("name")}}
        if method == "revokeChatInviteLink":
            return {"ok": True}
        return {"ok": True}


class TestNewPanelsAnd900K(unittest.TestCase):
    def test_link_name_32_char_limit(self) -> None:
        n1 = format_invite_link_name("ST", 4443, 500, hhmm="2115")
        self.assertEqual(n1, "PST_4443_500_2115")
        self.assertLessEqual(len(n1), TELEGRAM_LINK_NAME_MAX)

        n2 = format_invite_link_name("ST", 4443, 500, order_id="334102")
        self.assertEqual(n2, "PST_4443_334102")
        self.assertLessEqual(len(n2), TELEGRAM_LINK_NAME_MAX)

        n_long = format_invite_link_name("SMMTTOP", 44431234, 10000, order_id="999888777666555444333222111")
        self.assertLessEqual(len(n_long), TELEGRAM_LINK_NAME_MAX)

    def test_global_private_link_guard(self) -> None:
        from invite_link_manager import assert_private_invite_link
        ok1, _ = assert_private_invite_link("https://t.me/+AbCdEf12345", "1xPanel")
        self.assertTrue(ok1)
        ok2, err2 = assert_private_invite_link("https://t.me/XBET_SPINBETTER_APK", "1xPanel")
        self.assertFalse(ok2)
        self.assertIn("PRIVATE_LINK_GUARD_BLOCKED", err2)
        ok3, _ = assert_private_invite_link("@XBET_SPINBETTER_APK", "SmmServer")
        self.assertFalse(ok3)

    def test_create_link_no_member_limit_and_retry_after(self) -> None:
        tg = FakeTg(fail_429_times=2)
        slept = []
        mgr = PrivateInviteLinkManager(tg, sleep_fn=lambda s: slept.append(s), max_retries=4)
        res = mgr.create_order_link("ST", 4443, 500)
        self.assertIsNotNone(res)
        self.assertEqual(len(slept), 2)
        self.assertTrue(all(s >= 3.0 for s in slept))
        method, payload = tg.calls[-1]
        self.assertEqual(method, "createChatInviteLink")
        self.assertEqual(payload.get("creates_join_request"), "false")
        self.assertNotIn("member_limit", payload)
        self.assertNotIn("expire_date", payload)

    def test_min_qty_guard_batch_and_reroute(self) -> None:
        c_ttop = ManagedSmmPanelClient("smmttop", "SmmTTop", "ST", "https://smmttop.com/api/v2", "k1", 4443, enabled=True, fallback_rate=2.52, fallback_min=500)
        c_main = ManagedSmmPanelClient("smmmain", "SmmMain", "SM", "https://smmmain.com/api/v2", "k2", 1091, enabled=True, fallback_rate=2.99, fallback_min=100)
        clients = {"smmttop": c_ttop, "smmmain": c_main}

        # Direct API guard blocks < min and blocks non-private links
        self.assertIn("BELOW_MIN_QTY", c_ttop.add_order("https://t.me/+AbCdEf12345", 200)["error"])
        self.assertIn("PRIVATE_LINK_GUARD_BLOCKED", c_ttop.add_order("https://t.me/publicgroup", 500)["error"])

        # BATCH_TO_MIN=True accumulates until >= 500
        buf = {}
        r1 = resolve_min_qty_dispatch(200, clients, "smmttop", buf, batch_to_min=True)
        self.assertEqual(r1["action"], "queued")
        self.assertEqual(buf["smmttop"], 200)
        r2 = resolve_min_qty_dispatch(350, clients, "smmttop", buf, batch_to_min=True)
        self.assertEqual(r2["action"], "dispatch")
        self.assertEqual(r2["panel"], "smmttop")
        self.assertEqual(r2["qty"], 550)

        # BATCH_TO_MIN=False reroutes to smaller-min panel (smmmain min=100)
        r3 = resolve_min_qty_dispatch(200, clients, "smmttop", {}, batch_to_min=False)
        self.assertEqual(r3["action"], "dispatch")
        self.assertEqual(r3["panel"], "smmmain")
        self.assertEqual(r3["qty"], 200)

    def test_unique_user_overlap_and_fake_complete_and_proof(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "test.db"
            tg = FakeTg()
            calls = []

            def fake_post(url: str, payload: dict, timeout: float) -> dict:
                calls.append(payload)
                act = payload.get("action")
                if act == "services":
                    return [{"service": 4443, "name": "Prem", "rate": "2.52", "min": "500", "max": "200000", "refill": True, "cancel": False}]
                if act == "add":
                    return {"order": str(334100 + len(calls))}
                return {"status": "Completed", "remains": "0", "charge": "1.26", "start_count": "1000"}

            c_ttop = ManagedSmmPanelClient("smmttop", "SmmTTop", "ST", "https://smmttop.com/api/v2", "secret", 4443, enabled=True, fallback_rate=2.52, fallback_min=500, post_fn=fake_post)
            tracker = OrderAttributionTracker(db, tg, clients={"smmttop": c_ttop})
            tracker.dry_run = False
            tracker.grace_minutes = 45
            tracker.max_concurrent_per_panel = 2
            tracker.sequential_group_mode = False

            o1 = tracker.place_order_with_unique_link("smmttop", 500)
            o2 = tracker.place_order_with_unique_link("smmttop", 500)
            self.assertTrue(o1["ok"] and o2["ok"])
            self.assertNotEqual(o1["invite_link"], o2["invite_link"])

            # Join user 101 (Premium) to o1 twice -> counted ONCE
            upd1 = {
                "chat_member": {
                    "old_chat_member": {"status": "left", "user": {"id": 101, "is_premium": True}},
                    "new_chat_member": {"status": "member", "user": {"id": 101, "is_premium": True}},
                    "invite_link": {"invite_link": o1["invite_link"]},
                }
            }
            tracker.handle_chat_member_update(upd1)
            tracker.handle_chat_member_update(upd1)

            # Join same user 101 to o2 -> overlap = 1
            upd2 = {
                "chat_member": {
                    "old_chat_member": {"status": "left", "user": {"id": 101, "is_premium": True}},
                    "new_chat_member": {"status": "member", "user": {"id": 101, "is_premium": True}},
                    "invite_link": {"invite_link": o2["invite_link"]},
                }
            }
            tracker.handle_chat_member_update(upd2)

            # Unknown link join -> ignored in order stats
            tracker.handle_chat_member_update({
                "chat_member": {
                    "old_chat_member": {"status": "left", "user": {"id": 999, "is_premium": False}},
                    "new_chat_member": {"status": "member", "user": {"id": 999, "is_premium": False}},
                }
            })

            with sqlite3.connect(db) as conn:
                conn.row_factory = sqlite3.Row
                r1 = dict(conn.execute("SELECT * FROM panel_orders WHERE order_id = ?", (o1["order_id"],)).fetchone())
                r2 = dict(conn.execute("SELECT * FROM panel_orders WHERE order_id = ?", (o2["order_id"],)).fetchone())
                self.assertEqual(r1["joins_total"], 1)
                self.assertEqual(r1["joins_premium"], 1)
                self.assertEqual(r1["overlap_joins"], 0)
                self.assertEqual(r2["joins_total"], 1)
                self.assertEqual(r2["overlap_joins"], 1)

                # Evaluate FAKE_COMPLETE after GRACE_MINUTES (45m)
                r1["status"] = "Completed"
                r1["remains"] = 0
                r1["completed_at"] = time.time() - 50 * 60
                updates, alert = tracker.evaluate_order_metrics(r1, time.time())
                self.assertEqual(updates["alert_state"], "FAKE_COMPLETE")
                self.assertEqual(updates["missing_qty"], 499)
                self.assertIsNotNone(alert)

                # Update DB and verify /proof and /fake
                conn.execute("UPDATE panel_orders SET alert_state='FAKE_COMPLETE', missing_qty=499, missing_usd=1.2575 WHERE order_id=?", (o1["order_id"],))
            proof = tracker.format_proof_command(o1["order_id"])
            self.assertIn("SUPPORT PROOF", proof)
            self.assertIn(o1["invite_link"], proof)
            self.assertIn("fake complete", proof)
            fake_out = tracker.format_fake_command()
            self.assertIn(o1["order_id"], fake_out)

    def test_900k_target_drop_cap_1000_and_27d_timestamp_renewal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "drip.db"
            eng = MicroDripAntiSpamEngine(db)
            now_ts = time.time()
            with sqlite3.connect(db) as conn:
                conn.execute(
                    """
                    CREATE TABLE user_joins (
                        user_id INTEGER PRIMARY KEY,
                        joined_ts REAL NOT NULL,
                        is_premium INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'member',
                        star_lost INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                # 30 users at 28 days old (inside 27-30d pre_renew_prem window), 10 users star_lost=1
                for i in range(30):
                    conn.execute("INSERT INTO user_joins VALUES (?, ?, 1, 'member', 0)", (i + 1, now_ts - 28 * 86400))
                for i in range(10):
                    conn.execute("INSERT INTO user_joins VALUES (?, ?, 0, 'member', 1)", (100 + i, now_ts - 26 * 86400))

            stats = eng.get_exact_ripen_stats()
            self.assertEqual(stats["ripe_48h_plus"], 30)
            self.assertEqual(stats["expiring_72h"], 30)
            self.assertEqual(stats["star_lost_total"], 10)

            # Premium hourly drops strictly <= 1,000 per drop
            drops = eng.schedule_hourly_drops({"pre_renew_hourly": 1294, "prem_hourly": 4200, "base_hourly": 0, "click_hourly": 0, "views_hourly": 0})
            prem_drops = [d for d in drops if d["tier_group"] in ("prem", "pre_renew_prem")]
            self.assertTrue(len(prem_drops) >= 6)
            for d in prem_drops:
                self.assertLessEqual(d["qty"], 1000)


    def test_spiderpanel_and_whalesmm_guards(self) -> None:
        # 1) Exact link naming <=32 chars for SpiderPanel & WhaleSmm
        self.assertEqual(format_invite_link_name("SP", 167, 500, hhmm="2130"), "SP167_500_2130")
        self.assertEqual(format_invite_link_name("SP", 167, 500, order_id="998877"), "SP167_998877")
        self.assertEqual(format_invite_link_name("WS", 2339, 500, hhmm="2130"), "WS2339_500_2130")
        self.assertEqual(format_invite_link_name("WS", 2339, 500, order_id="445566"), "WS2339_445566")

        # 2) $4.00/1K tariff guard blocks overpriced service
        c_over = ManagedSmmPanelClient("spiderpanel", "SpiderPanel", "SP", "https://spiderpanel.com/api/v2", "k", 167, enabled=True, fallback_rate=4.50, fallback_min=500, max_rate_per_1k=4.00)
        self.assertIn("RATE_GUARD_BLOCKED", c_over.add_order("https://t.me/+AbCdEf12345", 500)["error"])

        # 3) Anti-overlap concurrency guard (MAX_CONCURRENT_ORDERS_PER_PANEL=1 & SEQUENTIAL_GROUP_MODE=true) + DRY_RUN
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "sp_ws.db"
            c_sp = ManagedSmmPanelClient("spiderpanel", "SpiderPanel", "SP", "https://spiderpanel.com/api/v2", "k", 167, enabled=False, fallback_rate=2.70, fallback_min=500)
            c_sp.meta["synced_ok"] = True
            c_ws = ManagedSmmPanelClient("whalesmm", "WhaleSmm", "WS", "https://whalesmm.com/api/v2", "k", 2339, enabled=False, fallback_rate=2.50, fallback_min=500, immutable_link_on_processing=True)
            c_ws.meta["synced_ok"] = True
            tracker = OrderAttributionTracker(db, FakeTg(), clients={"spiderpanel": c_sp, "whalesmm": c_ws})

            # DRY_RUN test works even when ENABLE=false via force_enable=True
            d1 = tracker.place_order_with_unique_link("spiderpanel", 500, force_enable=True, dry_run=True)
            self.assertTrue(d1["ok"] and d1["dry_run"] and d1["link_name"].startswith("SP167_DRY_SP"))

            # Real active order blocks concurrent order on same panel AND sequential group order on other panel
            tracker.record_external_panel_order("whalesmm", 2339, "888111", "https://t.me/+LiveOrderLink1", "WS2339_888111", 500, 2.50, 1.25)
            ok_same, err_same = tracker.check_anti_overlap_guards("whalesmm")
            self.assertFalse(ok_same)
            self.assertIn("PANEL_CONCURRENT_ORDER_ACTIVE", err_same)
            ok_other, err_other = tracker.check_anti_overlap_guards("spiderpanel")
            self.assertFalse(ok_other)
            self.assertIn("SEQUENTIAL_GROUP_ACTIVE", err_other)


if __name__ == "__main__":
    unittest.main()
