import json
import os
import sys
import time
from pathlib import Path

from deep_audit import run_and_send_deep_audit
from farm_scanner import default_farms_json_path, scan_all_16_farms
from failover_autopilot import FailoverAutopilot16, SmmFailoverClient, TgBotReporter, now_tashkent


def default_db_path() -> str:
    env_path = os.environ.get("AUTOPILOT_DB_PATH", "").strip()
    if env_path:
        return env_path
    if Path("/data").exists() and os.access("/data", os.W_OK):
        return "/data/autopilot.db"
    return "data/autopilot.db"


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

    if mode in ("dry_run", "audit"):
        print(f"[autopilot] DRY-RUN CHUQUR AUDIT boshlanmoqda -> {farms_json} (pul sarflanmaydi)", flush=True)
        run_and_send_deep_audit(farms_json, tg=tg)
        print("[autopilot] Dry-run audit yakunlandi. Real buyurtmalar to'xtatilgan (Micro-Test kutilyapti).", flush=True)
        return

    if mode == "micro_test":
        print(f"[autopilot] MICRO-TEST (100 talik) boshlanmoqda -> {farms_json}", flush=True)
        run_and_send_deep_audit(farms_json, tg=tg)
        if target_link:
            qty = int(os.environ.get("MICRO_TEST_QTY", "100"))
            run_micro_test(farms_json, target_link, tg, qty=qty)
        else:
            print("[autopilot] TARGET_LINK yo'q, micro-test bajarilmadi.", flush=True)
        return

    # LIVE 24/7 mode
    scan_on_start = os.environ.get("AUTOPILOT_SCAN_ON_START", "true").strip().lower() not in ("0", "false", "no")
    if scan_on_start:
        print(f"[autopilot] 16 ta ferma skanerlanmoqda -> {farms_json}", flush=True)
        report = scan_all_16_farms(farms_json)
        print(report, flush=True)
        tg.send(report)

    if not target_link:
        print("[autopilot] TARGET_LINK hali sozlanmagan.", flush=True)
        return

    print(
        f"[autopilot] 24/7 FailoverAutopilot16 (LIVE) ishga tushmoqda | DB: {db_path} | Farms: {farms_json} | Budget: ${daily_budget:.2f}",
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
