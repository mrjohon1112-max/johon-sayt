import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

from competitor_spy import CompetitorSpy
from deep_audit import run_and_send_deep_audit
from farm_scanner import default_farms_json_path, scan_all_16_farms
from failover_autopilot import FailoverAutopilot16, SmmFailoverClient, TgBotReporter, now_tashkent
from micro_drip import corridor_multiplier, split_into_micro_drips
from shield_radar import ShieldRadar


def default_db_path() -> str:
    env_path = os.environ.get("AUTOPILOT_DB_PATH", "").strip()
    if env_path:
        return env_path
    if Path("/data").exists() and os.access("/data", os.W_OK):
        return "/data/autopilot.db"
    return "data/autopilot.db"


def start_comp_listener_if_no_webhook(db_path: str, tg: TgBotReporter) -> None:
    """Agar Telegram botda webhook ulanmagan bo'lsa, /comp komandasini tinglaydigan fon oqimini ishga tushiradi."""
    if not tg.token:
        return
    wh = tg._call("getWebhookInfo", {})
    if wh.get("ok") and wh.get("result", {}).get("url"):
        print("[comp_spy] Webhook faol — polling o'tkazib yuborildi (409 konfliktining oldi olindi).", flush=True)
        return

    spy = CompetitorSpy(db_path)

    def _poll() -> None:
        offset = 0
        print("[comp_spy] /comp Telegram komanda tinglovchisi ishga tushdi.", flush=True)
        while True:
            try:
                res = tg._call("getUpdates", {"offset": offset, "timeout": 20})
                if res.get("ok"):
                    for upd in res.get("result", []):
                        offset = max(offset, int(upd.get("update_id", 0)) + 1)
                        msg = upd.get("message") or upd.get("channel_post") or {}
                        text = str(msg.get("text", "")).strip()
                        chat_id = str(msg.get("chat", {}).get("id", ""))
                        if text.lower().startswith("/comp") and chat_id:
                            if not tg.chat_id or chat_id == tg.chat_id:
                                reply = spy.handle_command(text)
                                if reply:
                                    tg._call("sendMessage", {"chat_id": chat_id, "text": reply, "disable_web_page_preview": True})
            except Exception as exc:
                print(f"[comp_spy] poll xato: {exc}", flush=True)
                time.sleep(5)
            time.sleep(2)

    threading.Thread(target=_poll, daemon=True).start()


def run_shield_drip_simulation(farms_json: str, tg: TgBotReporter) -> str:
    """
    Real pul sarflamasdan (0 USD, dry_run) to'liq simulyatsiya:
    - Soxta prosmotr hujumi (3.2x) + Begona bot hujumi (+2,400) + O'rin siljishi (#1->#2)
    - Raqib razvedkasi (/comp TOP1 @raqib_new 202000 7500 -> 1.35x ustunlik)
    - 200K+ S-egri koridor (198K -> 0.85x) va 235K+ silliq tezlanish (242K -> 1.01x)
    - 4-5 porsiyali Tomchilab Urish (12-18 daqiqa, +/-18% tebranish) + Narx himoyasi (Primary $0.98-$1.20)
    """
    shield = ShieldRadar()
    with tempfile.TemporaryDirectory() as tmpdir:
        sim_spy = CompetitorSpy(Path(tmpdir) / "sim_comp.db")
        comp_reply = sim_spy.handle_command("/comp TOP1 @raqib_new 202000 7500") or ""
        comp_boost, comp_who = sim_spy.get_competitor_boost()

    # 1. Hujum simulyatsiyasi (Bot hujumi + Soxta prosmotr + O'rin siljishi + Raqib)
    ev = shield.evaluate(
        delta=2400,
        prev_members=195_600,
        last_expected_gain=700,
        prev_rank=1,
        rank_now=2,
        views_spike_ratio=3.2,
        competitor_boost=comp_boost,
    )
    lock_on = shield.apply_lockdown(tg, dry_run=True)
    lock_off = shield.release_lockdown(tg, dry_run=True)

    # 2. 200K+ S-egri koridor & 235K+ tezlanish
    c_198, st_198 = corridor_multiplier(198_000)
    c_215, st_215 = corridor_multiplier(215_000)
    c_242, st_242 = corridor_multiplier(242_000)
    c_300, st_300 = corridor_multiplier(300_000)

    # 3. Tomchilab urish (Micro-Drip) jadvali (soatlik bazaviy 1,000 Prem * Qalqon * Koridor)
    base_hourly = 1000
    eff_hourly = round(base_hourly * max(ev.multiplier, comp_boost) * c_198) + ev.comp_qty
    drips = split_into_micro_drips(eff_hourly, chunks=5)

    # 4. Narx himoyasi: /data/farms_active.json dan Primary vs Failover tekshiruvi
    primary_prem = []
    failover_prem = []
    p = Path(farms_json)
    if p.exists():
        all_slots = json.loads(p.read_text(encoding="utf-8"))
        prem_30d = [s for s in all_slots if s.get("tier") == "30d" and s.get("enabled", True)]
        primary_prem = [s for s in prem_30d if s.get("role") == "PRIMARY"][:3]
        failover_prem = [s for s in prem_30d if s.get("role") != "PRIMARY"][:3]

    lines = [
        f"🛡️ QALQON + TOMCHILAB URISH DRY-RUN SIMULYATSIYASI (0 USD)",
        f"🕒 Vaqt: {now_tashkent()}",
        "",
        "1️⃣ 2–3x KUCHAYTIRILGAN QALQON RADARI (Soxta prosmotr 3.2x + Bot hujumi +2,400 + O'rin #1->#2):",
        f"• Tashqi ta'sir indeksi (EPI): {ev.external_pressure_index:.2f} / 10.0",
        f"• Himoya koeffitsienti: {ev.multiplier:.2f}x (1.40x–1.85x diapazon) | Kompensatsiya: +{ev.comp_qty:,} Prem",
        f"• Sabablar: {' | '.join(ev.reasons)}",
        f"• Guruh Lockdown (setChatPermissions): {lock_on['action']} (xabar/silka bloklandi) -> hujum tugagach {lock_off['action']} [SIMULYATSIYA]",
        "",
        "2️⃣ 200K+ S-EGRI KORIDOR VA 235K+ TEZLANISH:",
        f"• 198,000 a'zo ({st_198}): {c_198:.3f}x",
        f"• 215,000 a'zo ({st_215}): {c_215:.3f}x",
        f"• 242,000 a'zo ({st_242}): {c_242:.3f}x",
        f"• 300,000 a'zo ({st_300}): {c_300:.3f}x",
        "",
        f"3️⃣ TOMCHILAB URISH (MICRO-DRIP — soatlik {eff_hourly:,} Prem -> 5 porsiya, 12–18 daqiqa, ±18%):",
        *[f"• {d['step']}-tomchi (+{d['delay_min']:02d} daq): {d['quantity']:,} ta" for d in drips],
        f"• Jami yig'indi tekshiruvi: {sum(d['quantity'] for d in drips):,} / {eff_hourly:,} (1 tagacha aniq)",
        "",
        "4️⃣ NARX HIMOYASI (30d Premium — Avval eng arzon PRIMARY, qimmatlari faqat ZAXIRA):",
        *[f"• 🟢 ASOSIY: {s['name']} (ID {s['service_id']}) — ${s['rate_per_1k']:.3f}/1K (Max {s['max_cap_per_link']:,})" for s in primary_prem],
        *[f"• 🟡 ZAXIRA: {s['name']} (ID {s['service_id']}) — ${s['rate_per_1k']:.3f}/1K (Max {s['max_cap_per_link']:,})" for s in failover_prem],
        "",
        "5️⃣ RAQIBLAR RAZVEDKASI (/comp komandasi testi):",
        f"• Buyruq: /comp TOP1 @raqib_new 202000 7500 -> Ustunlik: {comp_boost:.2f}x ({comp_who})",
        "",
        "✅ Barcha 5 ta himoya moduli faol va tekshirildi. Holat: AUTOPILOT_MODE=dry_run (0 USD sarflandi).",
    ]
    report = "\n".join(lines)
    print("=== SHIELD & MICRO-DRIP SIMULATION ===", flush=True)
    print(report, flush=True)
    for start in range(0, len(report), 3800):
        tg.send(report[start:start + 3800])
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
    for start in range(0, len(msg), 3800):
        tg.send(msg[start:start + 3800])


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

    start_comp_listener_if_no_webhook(db_path, tg)

    if mode in ("dry_run", "audit"):
        print(f"[autopilot] DRY-RUN CHUQUR AUDIT + SIMULYATSIYA boshlanmoqda -> {farms_json} (pul sarflanmaydi)", flush=True)
        if not Path(farms_json).exists() or os.environ.get("DRY_RUN_RESCAN", "false").lower() == "true":
            run_and_send_deep_audit(farms_json, tg=tg)
        run_shield_drip_simulation(farms_json, tg=tg)
        print("[autopilot] Dry-run simulyatsiya yakunlandi. Real buyurtmalar to'xtatilgan (/comp tinglovchisi faol).", flush=True)
        while True:
            time.sleep(3600)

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
        f"[autopilot] 24/7 FailoverAutopilot16 (LIVE + Micro-Drip + ShieldRadar) ishga tushmoqda | DB: {db_path} | Farms: {farms_json} | Budget: ${daily_budget:.2f}",
        flush=True,
    )
    bot = FailoverAutopilot16(
        db_path=db_path,
        farms_json_path=farms_json,
        target_link=target_link,
        daily_budget_usd=daily_budget,
        tg=tg,
    )
    bot.run_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[autopilot] Fatal error: {exc}", file=sys.stderr, flush=True)
        time.sleep(5)
