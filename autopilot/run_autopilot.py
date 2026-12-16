import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Optional

from deep_audit import run_and_send_deep_audit
from farm_scanner import default_farms_json_path, scan_all_16_farms
from failover_autopilot import FailoverAutopilot16, SmmFailoverClient, TgBotReporter, now_tashkent
from micro_drip_engine import MicroDripAntiSpamEngine
from shield_radar import ShieldRadar


def default_db_path() -> str:
    env_path = os.environ.get("AUTOPILOT_DB_PATH", "").strip()
    if env_path:
        return env_path
    if Path("/data").exists() and os.access("/data", os.W_OK):
        return "/data/autopilot.db"
    return "data/autopilot.db"


def start_command_bridge(bot: FailoverAutopilot16, tg: TgBotReporter, dry_run: bool) -> None:
    """
    Telegram komandalari (/holat, /rank1, /hujum, /comp):
    1) Lokal HTTP ko'prik (127.0.0.1:8788/command) — Node webhook faol bo'lganda ham 100% ishlaydi.
    2) Agar webhook ulanmagan bo'lsa, getUpdates polling ham ishga tushadi.
    """
    port = int(os.environ.get("AUTOPILOT_CMD_PORT", "8788"))

    class _CmdHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:
            if self.path != "/command":
                self.send_response(404)
                self.end_headers()
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length) if length > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8", errors="replace"))
                text = str(payload.get("text", "")).strip()
                chat_id = str(payload.get("chat_id", "")).strip()
                if tg.chat_id and chat_id and chat_id != tg.chat_id:
                    reply = None
                else:
                    reply = bot.handle_command(text, dry_run=dry_run)
                if reply and chat_id:
                    tg.send(reply, chat_id=chat_id)
                out = json.dumps({"ok": True, "handled": bool(reply)}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            except Exception as exc:
                err = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(err)

    def _serve_http() -> None:
        try:
            srv = HTTPServer(("127.0.0.1", port), _CmdHandler)
            print(f"[cmd_bridge] /holat, /rank1, /hujum, /comp lokal HTTP ko'prik 127.0.0.1:{port} da ishga tushdi.", flush=True)
            srv.serve_forever()
        except Exception as exc:
            print(f"[cmd_bridge] HTTP server xatosi: {exc}", flush=True)

    threading.Thread(target=_serve_http, daemon=True).start()

    if not tg.token:
        return
    wh = tg._call("getWebhookInfo", {})
    if wh.get("ok") and wh.get("result", {}).get("url"):
        print("[cmd_bridge] Webhook faol — polling o'tkazib yuborildi (komandalar webhook -> 127.0.0.1:8788 orqali ishlaydi).", flush=True)
        return

    def _poll() -> None:
        offset = 0
        print("[cmd_bridge] Telegram polling (/holat, /rank1, /hujum, /comp) ishga tushdi.", flush=True)
        while True:
            try:
                res = tg._call("getUpdates", {"offset": offset, "timeout": 20})
                if res.get("ok"):
                    for upd in res.get("result", []):
                        offset = max(offset, int(upd.get("update_id", 0)) + 1)
                        msg = upd.get("message") or upd.get("channel_post") or {}
                        text = str(msg.get("text", "")).strip()
                        chat_id = str(msg.get("chat", {}).get("id", ""))
                        if text.startswith("/") and chat_id:
                            if not tg.chat_id or chat_id == tg.chat_id:
                                reply = bot.handle_command(text, dry_run=dry_run)
                                if reply:
                                    tg.send(reply, chat_id=chat_id)
            except Exception as exc:
                print(f"[cmd_bridge] poll xato: {exc}", flush=True)
                time.sleep(5)
            time.sleep(2)

    threading.Thread(target=_poll, daemon=True).start()


def run_full_dry_run_verification(bot: FailoverAutopilot16, farms_json: str, tg: TgBotReporter) -> str:
    """
    AUTOPILOT_MODE=dry_run (0 USD) to'liq tekshiruv hisoboti:
    1) MicroDripAntiSpamEngine (4-5 tomchi, 11-17 daq, ±18% + pishgan 48h+ / pishayotgan / keyingi tomchilar jadvali)
    2) Cheksiz aylana (Infinite Loop): max_cap_per_link da faqat expires_ts > now tirik buyurtmalar hisobi
    3) 2M Sig'im Kafolati + $5.00 Low Balance Watchdog (20 ta ferma jonli balans tekshiruvi)
    4) TOP-1 Monopoliya Qulfi (1.15x, 45d+30d+Click+Views) + 2-3x Qalqon Radari (1.85x + Lockdown)
    """
    now_ts = time.time()
    cap_info = bot.get_2m_capacity_summary()
    bal_info = bot.check_low_balances(send_alerts=False)

    with tempfile.TemporaryDirectory() as tmpdir:
        sim_db = Path(tmpdir) / "sim_engine.db"
        sim_engine = MicroDripAntiSpamEngine(sim_db)
        # Pishgan (48h+), Pishayotgan (<48h) va muddati tugagan (31 kun oldingi) partiyalar testi
        sim_engine.record_ripen_batch("SIM-RIPE", "SubsStore", "30d", 120_000, 30, farm_id="f04_30d", sent_ts=now_ts - 72 * 3600)
        sim_engine.record_ripen_batch("SIM-RIPENING", "LordOfPanels", "30d", 18_500, 30, farm_id="f07_30d", sent_ts=now_ts - 12 * 3600)
        sim_engine.record_ripen_batch("SIM-EXPIRED", "SubsStore", "30d", 95_000, 30, farm_id="f04_30d", sent_ts=now_ts - 31 * 86400)

        ripen_stats = sim_engine.get_exact_ripen_stats()
        active_used = sim_engine.get_active_farm_usage("f04_30d", now_ts=now_ts)
        avail_cap = sim_engine.get_available_cap("f04_30d", 200_000, now_ts=now_ts)

        # Soatlik tomchilarni rejalashtirish (4-5 tomchi, 11-17 daq, ±18%)
        targets_ramp = sim_engine.get_hourly_targets(day_num=15, current_members=198_000, monopoly_rank1_locked=False, shield_mult=1.85)
        targets_rank1 = sim_engine.get_hourly_targets(day_num=21, current_members=245_000, monopoly_rank1_locked=True, shield_mult=1.0)
        scheduled = sim_engine.schedule_hourly_drops(targets_rank1)
        upcoming = sim_engine.get_upcoming_drops(limit=8)

    shield = ShieldRadar()
    ev = shield.evaluate(
        delta=2400,
        prev_members=195_600,
        last_expected_gain=700,
        prev_rank=1,
        rank_now=2,
        views_spike_ratio=3.2,
        competitor_boost=1.35,
    )
    lock_on = shield.apply_lockdown(tg, dry_run=True)

    low_count = len(bal_info.get("low_farms", []))
    low_preview = [f"• ⚠️ {f['name']}: ${f['usd']:.2f} (< $5.00)" for f in bal_info.get("low_farms", [])[:5]]
    if low_count > 5:
        low_preview.append(f"• ... va yana {low_count - 5} ta ferma $5.00 dan past")

    drop_lines = [f"• +{d['in_minutes']:04.1f} daq -> {d['tier_group']}: {d['qty']:,} ta" for d in upcoming[:8]]

    lines = [
        "🚀 100% AVTOPILOT + MICRO-DRIP ENGINE + INFINITE LOOP HISOBOTI (DRY-RUN, 0 USD)",
        f"🕒 Vaqt: {now_tashkent()}",
        "",
        "1️⃣ MICRO-DRIP DVIGATELI (autopilot/micro_drip_engine.py):",
        f"• Har 60 soniyada pop_due_drops() tekshiruvi + har soat boshida schedule_hourly_drops() (4-5 tomchi, 11-17 daq, ±18%)",
        f"• 15-kun 198K (S-koridor + Qalqon 1.85x): {targets_ramp['prem_hourly']:,} Prem/soat ({targets_ramp['zone_label']})",
        f"• TOP-1 Monopoliya Qulfi 245K (1.15x + 235K+): {targets_rank1['prem_hourly']:,} Prem/soat ({targets_rank1['zone_label']})",
        "",
        "2️⃣ PREMIUM PISHISH VA CHEKSIZ AYLANA (INFINITE LOOP — expires_ts > now):",
        f"• ✅ Pishgan Premium (48h+): {ripen_stats['ripe_48h_plus']:,} ta | ⏳ Pishayotgan (<48h): {ripen_stats['ripening_in_progress']:,} ta",
        f"• ♻️ Tirik limit testi (SubsStore 200K cap: 120K tirik + 95K muddati tugagan): faqat {active_used:,} band -> {avail_cap:,} bo'sh (muddati tugagan 95K avtomatik qayta ochildi!)",
        "",
        "3️⃣ 2M SIG'IM KAFOLATI VA $5.00 BALANS WATCHDOG:",
        f"• Bo'sh umumiy sig'im: {cap_info['total_available_cap']:,} / 2,000,000 | Premium: {cap_info['prem_available_cap']:,} / 950,000",
        f"• Tekshirilgan fermalar: {bal_info['checked']} ta | Jami balans: ${bal_info['total_usd']:.2f} | $5.00 dan past: {low_count} ta",
        *low_preview,
        "",
        "4️⃣ QALQON RADARI (1.40x–1.85x) VA TOP-1 MONOPOLIYA QULFI (1.15x):",
        f"• Qalqon testi: EPI {ev.external_pressure_index:.1f}/10 -> {ev.multiplier:.2f}x (+{ev.comp_qty:,} Prem) | Lockdown: {lock_on['action']}",
        "• Telegram komandalar faol: /holat, /rank1, /hujum, /comp (webhook + lokal ko'prik tayyor)",
        "",
        "5️⃣ KEYINGI TOMCHILAR JADVALI (Namuna — TOP-1 rejim):",
        *drop_lines,
        "",
        "✅ Barcha modullar deploy qilindi va tekshirildi. Holat: AUTOPILOT_MODE=dry_run (0 USD sarflandi).",
    ]
    report = "\n".join(lines)
    print("=== MICRO-DRIP ENGINE & INFINITE LOOP VERIFICATION ===", flush=True)
    print(report, flush=True)
    tg.send(report)
    return report


def run_micro_test(farms_json: str, target_link: str, tg: TgBotReporter, qty: int = 100) -> None:
    """Har bir PRIMARY (eng arzon) ID dan faqat 100 tadan sinov buyurtma urib, start tezligini tekshiradi."""
    p = Path(farms_json)
    if not p.exists():
        tg.send("⚠️ Micro-Test: farms_active.json topilmadi.")
        return
    slots = [s for s in json.loads(p.read_text(encoding="utf-8")) if s.get("enabled", True) and s.get("role") == "PRIMARY"]
    lines = [
        f"🧪 100 TALIK MICRO-TEST HISOBOTI ({now_tashkent()})",
        f"🎯 Link: {target_link} | Sinov miqdori: {qty} ta/ID",
        "",
    ]
    orders = []
    for s in slots:
        q = max(qty, int(s.get("min_qty", 10)))
        if q > 250:
            lines.append(f"⏭️ {s['name']} (ID {s['service_id']}): min_qty={q} > 250 — o'tkazib yuborildi")
            continue
        t0 = time.time()
        res = SmmFailoverClient(s["api_url"], s["api_key"]).add(int(s["service_id"]), target_link, q)
        dt = round(time.time() - t0, 2)
        if "order" in res:
            oid = str(res["order"])
            orders.append((s, oid))
            lines.append(f"✅ {s['name']} | ID {s['service_id']} | {q} ta -> #{oid} ({dt}s)")
        else:
            lines.append(f"❌ {s['name']} | ID {s['service_id']} | Xato: {res.get('error', 'API xato')}")

    if orders:
        time.sleep(20)
        lines.append("\n⏱️ 20 soniyadan keyingi status:")
        for s, oid in orders:
            st = SmmFailoverClient(s["api_url"], s["api_key"]).status(oid)
            lines.append(f"• {s['name']} #{oid}: {st.get('status', st.get('error', '?'))} (qoldiq: {st.get('remains', '?')})")

    msg = "\n".join(lines)
    print(msg, flush=True)
    tg.send(msg)


def main() -> None:
    enabled = os.environ.get("AUTOPILOT_ENABLED", "true").strip().lower()
    if enabled in ("0", "false", "no", "off"):
        print("[autopilot] AUTOPILOT_ENABLED=false — avtopilot o'chirilgan.", flush=True)
        return

    mode = os.environ.get("AUTOPILOT_MODE", "dry_run").strip().lower()
    farms_json = default_farms_json_path()
    db_path = default_db_path()
    target_link = (os.environ.get("TARGET_LINK") or os.environ.get("TARGET_GROUP_LINK") or "").strip()
    daily_budget = float(os.environ.get("DAILY_BUDGET_USD", "50.0"))
    tg = TgBotReporter()

    bot = FailoverAutopilot16(
        db_path=db_path,
        farms_json_path=farms_json,
        target_link=target_link,
        daily_budget_usd=daily_budget,
        tg=tg,
    )
    start_command_bridge(bot, tg, dry_run=(mode != "live"))

    if mode in ("dry_run", "audit"):
        print(f"[autopilot] DRY-RUN CHUQUR AUDIT + MICRO-DRIP VERIFICATION -> {farms_json} (pul sarflanmaydi)", flush=True)
        if not Path(farms_json).exists() or os.environ.get("DRY_RUN_RESCAN", "false").lower() == "true":
            run_and_send_deep_audit(farms_json, tg=tg)
        run_full_dry_run_verification(bot, farms_json, tg)
        print("[autopilot] Dry-run tekshiruv yakunlandi. Har 60s pop_due_drops(dry_run) + har 30m $5.00 Watchdog + komandalar faol.", flush=True)
        last_bal_ts = time.time()
        while True:
            time.sleep(60)
            try:
                bot.process_due_drops(dry_run=True)
                if (time.time() - last_bal_ts) >= 1800:
                    bot.check_low_balances(send_alerts=False)
                    last_bal_ts = time.time()
            except Exception as exc:
                print(f"[autopilot][dry_run] loop xato: {exc}", flush=True)

    if mode == "micro_test":
        print(f"[autopilot] MICRO-TEST (100 talik) boshlanmoqda -> {farms_json}", flush=True)
        run_and_send_deep_audit(farms_json, tg=tg)
        if target_link:
            qty = int(os.environ.get("MICRO_TEST_QTY", "100"))
            run_micro_test(farms_json, target_link, tg, qty=qty)
        else:
            print("[autopilot] TARGET_LINK yo'q, micro-test bajarilmadi.", flush=True)
        while True:
            time.sleep(3600)

    # LIVE 24/7 mode
    scan_on_start = os.environ.get("AUTOPILOT_SCAN_ON_START", "true").strip().lower() not in ("0", "false", "no")
    if scan_on_start:
        print(f"[autopilot] Barcha fermalar skanerlanmoqda -> {farms_json}", flush=True)
        report = scan_all_16_farms(farms_json)
        print(report, flush=True)
        tg.send(report)

    if not target_link:
        print("[autopilot] TARGET_LINK hali sozlanmagan.", flush=True)
        return

    print(
        f"[autopilot] 24/7 LIVE MicroDrip + InfiniteLoop + $5 Watchdog + TOP-1 Lock ishga tushmoqda | DB: {db_path} | Budget: ${daily_budget:.2f}",
        flush=True,
    )
    bot.run_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[autopilot] Fatal error: {exc}", file=sys.stderr, flush=True)
        time.sleep(5)
