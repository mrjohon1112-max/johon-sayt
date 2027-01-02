import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from anti_raid_cleaner import AntiRaidCleaner
from deep_audit import run_and_send_deep_audit
from farm_scanner import default_farms_json_path, scan_all_16_farms, scan_all_real_premium_under_2usd
from invite_link_manager import PrivateInviteLinkManager, panel_short_code
from smmdevil_744_drip import start_smmdevil_744_drip
from member_cleanup import split_message
import analytics
from premium_watch import PremiumWatch, install_order_block, monitor_only, order_allow
from failover_autopilot import (
    FailoverAutopilot16,
    SmmFailoverClient,
    TgBotReporter,
    current_hour_key_tashkent,
    now_tashkent,
)


def default_db_path() -> str:
    env_path = os.environ.get("AUTOPILOT_DB_PATH", "").strip()
    if env_path:
        return env_path
    if Path("/data").exists() and os.access("/data", os.W_OK):
        return "/data/autopilot.db"
    return "data/autopilot.db"


from collections import Counter
from datetime import datetime
from premium_watch import TZ
from db_utils import DB_WRITE_LOCK
from member_cleanup import label


def interval_report(watch, end=None):
    end = end or time.time()
    start = end - 43200
    with watch._connect() as c:
        c.execute('BEGIN')
        def counts(sql, args=()):
            return tuple(int(x or 0) for x in c.execute(sql, args).fetchone())
        total, prem = counts('''SELECT COUNT(*), SUM(premium) FROM (
            SELECT premium FROM interval_joins WHERE ts>=? AND ts<? UNION ALL
            SELECT is_premium=1 OR star_lost=1 FROM user_joins u WHERE joined_ts>=? AND joined_ts<?
            AND NOT EXISTS (SELECT 1 FROM interval_joins j WHERE j.user_id=u.user_id AND j.ts=u.joined_ts))''',(start,end,start,end))
        active, mature, members, ever, ever_p = counts("""SELECT SUM(status!='left' AND is_premium=1 AND star_lost=0),
            SUM(status!='left' AND is_premium=1 AND star_lost=0 AND joined_ts<=?), SUM(status!='left'), COUNT(*),
            SUM(is_premium=1 OR star_lost=1) FROM user_joins""", (time.time()-172800,))
        gone = c.execute("""SELECT e.user_id,e.reason,e.site,e.service_id,e.is_premium,e.ts,u.star_lost_ts,u.joined_ts
            FROM member_exit_log e LEFT JOIN user_joins u ON u.user_id=e.user_id
            WHERE e.ts>=? AND e.ts<? ORDER BY e.ts""",(start,end)).fetchall()
        queued = counts("SELECT SUM(qty_needed-qty_filled) FROM compensation_queue WHERE tier_group='prem' AND qty_needed>qty_filled")[0]
        all_exits, all_p = counts('SELECT COUNT(*),SUM(is_premium) FROM member_exit_log')
        cleaned, voluntary = counts("SELECT SUM(reason='bot_removed'),SUM(reason='left') FROM member_exit_log")
    stars = {r['user_id']:r['src'] for r in watch.cleanup._rows('u.star_lost=1 AND u.star_lost_ts>=? AND u.star_lost_ts<?',(start,end))}
    exits = {}
    removed = set()
    for uid,reason,site,sid,p,ts,lost,joined in gone:
        if reason=='bot_removed':
            removed.add(uid)
        if lost and (joined or 0)<=lost<=ts and lost<start:
            continue  # previous period already counted this star loss
        if reason=='bot_removed':
            stars.setdefault(uid,(site,sid))
        elif uid not in exits or reason!='scan':
            exits[uid]=(bool(p),(site,sid),reason)
    for uid in stars:
        exits.pop(uid,None)
    sources=Counter(label(src) if src[0] and src[0] not in ('username/linksiz','boshqa link') else "noma’lum" for src in list(stars.values())+[x[1] for x in exits.values()])
    lost_p=len(stars)+sum(x[0] for x in exits.values())
    delta=prem-lost_p
    led=watch.ledger()
    fmt=lambda t: datetime.fromtimestamp(t,TZ).strftime('%d.%m %H:%M')
    result=(f'YOPILDI (12 soatlik minus to‘liq qoplandi, +{delta:,} ta foyda)' if delta>=0 else f'QOLDI (qoplashga yana {-delta:,} ta Premium yetishmayapti)')
    top=' · '.join(f'{s} −{n:,}' for s,n in sources.most_common(3)) or 'yo‘q'
    print('[interval12] '+json.dumps(dict(end=end,joins=total,premium=prem,exits=len(exits),stars=len(stars),cleaned=len(removed),minus_p=lost_p,active=active,mature=mature,members=members,ever=ever,ever_p=ever_p,all_exits=all_exits,all_p=all_p,cleaned_all=cleaned,voluntary=voluntary,queue=queued,ledger=led,top=top),ensure_ascii=False),flush=True)
    return '\n'.join(['📊 12 SOATLIK ORALIQ HISOB-KITOB',f'{fmt(start)} – {fmt(end)} (Toshkent)',
        f'Kirganlar {total:,} | ⭐ {prem:,} · Oddiy {total-prem:,}',
        f'Minus {len(exits)+len(stars):,} | Tark etganlar {len(exits):,} · Yulduzi o‘chgan {len(stars):,}',
        f'Tozalangan {len(removed):,} (alohida minus qilinmaydi)',f'Top 3 manba · {top}',
        f'Balans ⭐ {prem:,} − {lost_p:,} = {delta:+,}',result,'',
        f'Bazadagi faol Premium {active:,} · 48h+ {mature:,} · <48h {active-mature:,}',
        f"Kuzatuv bo‘yicha qoplash {led['covered']:,} / {led['need']:,} · Navbat {queued:,}",
        'Qoplash barcha Premium kirishlarini hisoblaydi.'])


def interval_worker(watch):
    logged=False
    while True:
        try:
            now=time.time()
            # 08:00 and 20:00 UTC+5 correspond to 03:00 and 15:00 UTC.
            slot=int((now-10800)//43200)*43200+10800
            with watch._connect() as c:
                last=c.execute("SELECT v FROM watch_meta WHERE k='interval12_sent'").fetchone()
            if not logged:
                interval_report(watch,now)
                logged=True
            if not last and now-slot<600:
                with DB_WRITE_LOCK, watch._connect() as c:
                    c.execute("INSERT OR IGNORE INTO watch_meta VALUES ('interval12_sent',?)",(str(slot-43200),))
            if (not last and now-slot<600) or (last and int(last[0])<slot):
                chat=str(watch._alert_chat() or '')
                if chat.isdigit() and int(chat)>0 and watch.tg._call('sendMessage',{'chat_id':chat,'text':interval_report(watch,slot)}).get('ok'):
                    with DB_WRITE_LOCK, watch._connect() as c:
                        c.execute("INSERT OR REPLACE INTO watch_meta VALUES ('interval12_sent',?)",(str(slot),))
            elif not last:
                with DB_WRITE_LOCK, watch._connect() as c:
                    c.execute("INSERT OR IGNORE INTO watch_meta VALUES ('interval12_sent',?)",(str(slot),))
        except Exception as exc:
            print('[interval12] error',repr(exc),flush=True)
        time.sleep(30)


def start_command_listener(bot: FailoverAutopilot16, cleaner: AntiRaidCleaner, tg: TgBotReporter, watch: PremiumWatch, dry_run: bool) -> None:
    """
    Telegram bot komandalari (/holat, /48h, /rank1, /hujum, /comp, /start_auto, /pause):
    1) Lokal HTTP ko'prik (127.0.0.1:8788/command)
    2) Eski/begona webhook band qilib turgan bo'lsa avtomatik deleteWebhook qilib,
       to'g'ridan-to'g'ri Python getUpdates polling orqali barcha komandalarni 100% ushlaydi!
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
                elif text.split("@")[0] == "/12soat":
                    reply = interval_report(watch) if chat_id.isdigit() and chat_id == str(watch._alert_chat()) else None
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
            print(f"[cmd_bridge] Lokal HTTP ko'prik 127.0.0.1:{port} da ishga tushdi.", flush=True)
            srv.serve_forever()
        except Exception as exc:
            print(f"[cmd_bridge] HTTP server xatosi: {exc}", flush=True)

    threading.Thread(target=_serve_http, daemon=True).start()

    if not tg.token:
        return

    # Eski webhook (masalan chat_member-only webhook) message komandalarini bloklayotgan bo'lsa deleteWebhook qilamiz
    keep_wh = os.environ.get("AUTOPILOT_KEEP_WEBHOOK", "false").strip().lower() in ("1", "true", "yes")
    wh = tg._call("getWebhookInfo", {})
    wh_url = wh.get("result", {}).get("url", "") if wh.get("ok") else ""
    if wh_url and not keep_wh:
        del_res = tg._call("deleteWebhook", {"drop_pending_updates": "false"})
        print(f"[cmd_bridge] Eski webhook o'chirildi ({wh_url}) -> ok={del_res.get('ok')} | Python polling yoqilmoqda!", flush=True)

    # Bot menyusiga komandalarni ro'yxatdan o'tkazish
    cmds = [
        {"command": "12soat", "description": "Oxirgi 12 soatlik Premium balans va minus manbalari"},
        {"command": "holat", "description": "900K real Premium, BIG_5 balanslar va Auto-Qoplash"},
        {"command": "eski", "description": "Eski panellar DROP >5%, 365D Tracker va views/click"},
        {"command": "365d", "description": "365D Tracker va eski panellar batafsil hisoboti"},
        {"command": "48h", "description": "48 soatlik pishish konveyeri va 72h zaxira"},
        {"command": "newpanels", "description": "SmmTTop #4443 va SmmMain #1091 jonli holati"},
        {"command": "proof", "description": "Bitta zakaz uchun support dalili (/proof <order_id>)"},
        {"command": "fake", "description": "Oxirgi 24h FAKE_COMPLETE / HIGH_DROP ro'yxati"},
        {"command": "test_order", "description": "Alohida private link bilan test zakaz (/test_order smmttop 500)"},
        {"command": "cleanup_old_links", "description": "30+ kunlik eski OK linklarni tekshirish/tozalash (dry-run)"},
        {"command": "nazorat", "description": "Premium nazorat: 48h/72h, chiqqanlar, linklar, ochilish jadvali"},
        {"command": "rank1", "description": "1-o'ringa chiqdik! 1.15x Monopoliya Qulfini yoqish"},
        {"command": "hujum", "description": "Qalqon radarini qo'lda 1.85x ga ko'tarish"},
        {"command": "comp", "description": "Raqiblar razvedkasi (/comp TOP1 @link azolar osish)"},
        {"command": "himoya_on", "description": "Global 1 himoyani YOQISH (begona yulduzsiz botlarni filtrlash)"},
        {"command": "himoya_off", "description": "Global 1 himoyani O'CHIRISH (kutish rejimi)"},
        {"command": "himoya_holat", "description": "Global 1 himoya holatini ko'rish"},
        {"command": "start_auto", "description": "Avtopilotni davom ettirish"},
        {"command": "pause", "description": "Avtopilotni vaqtincha pauzaga olish"},
    ]
    tg._call("setMyCommands", {"commands": json.dumps(cmds, ensure_ascii=False)})

    def _poll() -> None:
        offset = 0
        print("[cmd_bridge] Telegram getUpdates polling (/holat, /48h, /rank1, /hujum, /comp, /start_auto, /pause) 100% ishga tushdi!", flush=True)
        while True:
            try:
                res = tg._call("getUpdates", {
                    "offset": offset,
                    "timeout": 20,
                    "allowed_updates": json.dumps(["message", "channel_post", "chat_member", "chat_join_request"]),
                })
                if res.get("ok"):
                    for upd in res.get("result", []):
                        offset = max(offset, int(upd.get("update_id", 0)) + 1)
                        try:
                            watch.on_update(upd)
                        except Exception as we:
                            print(f"[nazorat] update xato: {we}", flush=True)
                        # 1. Anti-Raid & Auto-Cleaner (0.2s ichida guruhni tozalash)
                        try:
                            cleaner.handle_update(upd, dry_run=dry_run)
                        except Exception as ce:
                            print(f"[anti_raid] xato: {ce}", flush=True)
                        # 1a. Global 1 Himoya (default O'CHIQ; /himoya_on bilan yoqiladi)
                        try:
                            bot.global1_shield.handle_update(upd, dry_run=dry_run)
                        except Exception as se:
                            print(f"[global1_shield] xato: {se}", flush=True)
                        # 1b. 1:1 Private Invite Link Attribution (chat_member -> exact order_id, overlap, is_premium)
                        try:
                            if not watch.cleanup.is_own_removal(upd):
                                bot.panel_tracker.handle_chat_member_update(upd)
                        except Exception as pe:
                            print(f"[panel_tracker] xato: {pe}", flush=True)
                        # 2. Admin komandalari
                        msg = upd.get("message") or upd.get("channel_post") or {}
                        text = str(msg.get("text", "")).strip()
                        chat_id = str(msg.get("chat", {}).get("id", ""))
                        if text.startswith("/") and chat_id:
                            if not tg.chat_id or chat_id == tg.chat_id:
                                print(f"[cmd_bridge] Komanda qabul qilindi: {text} (chat_id={chat_id})", flush=True)
                                if text.split()[0].split("@")[0] == "/12soat":
                                    reply = interval_report(watch) if chat_id.isdigit() and chat_id == str(watch._alert_chat()) else None
                                elif text.split()[0].split("@")[0] == "/nazorat":
                                    for part in split_message(watch.summary()):
                                        tg.send(part, chat_id=chat_id)
                                        time.sleep(1)
                                    reply = None
                                elif text.split()[0].split("@")[0] == "/tg":
                                    reply = watch.set_tg_premium(text[len(text.split()[0]):])
                                elif text.split()[0].split("@")[0] == "/orin":
                                    reply = watch.set_rank(text[len(text.split()[0]):])
                                elif text.split()[0].split("@")[0] == "/radar":
                                    arg = text.split()[1:]
                                    reply = watch.radar.set(arg[0] == "on") if arg and arg[0] in ("on", "off") else watch.radar.status()
                                elif text.split()[0].split("@")[0] == "/tahlil":
                                    for part in split_message(analytics.report(watch)):
                                        tg.send(part, chat_id=chat_id)
                                        time.sleep(1)
                                    reply = None
                                else:
                                    reply = bot.handle_command(text, dry_run=dry_run)
                                if reply:
                                    tg.send(reply, chat_id=chat_id)
                else:
                    time.sleep(3)
            except Exception as exc:
                print(f"[cmd_bridge] poll xato: {exc}", flush=True)
                time.sleep(5)
            time.sleep(1)

    threading.Thread(target=_poll, daemon=True).start()


def run_micro_test(farms_json: str, target_link: str, tg: TgBotReporter, qty: int = 100) -> None:
    """Har bir PRIMARY (eng arzon <= $1.45/1K) ID dan faqat 100 tadan sinov buyurtma urib, start tezligini tekshiradi."""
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
    link_mgr = PrivateInviteLinkManager(tg)
    for s in slots:
        q = max(qty, int(s.get("min_qty", 10)))
        if q > 250:
            lines.append(f"⏭️ {s['name']} (ID {s['service_id']}): min_qty={q} > 250 — o'tkazib yuborildi")
            continue
        p_code = panel_short_code(str(s.get("name", "")), str(s.get("api_url", "")))
        linfo = link_mgr.create_order_link(p_code, int(s["service_id"]), q)
        if not linfo:
            lines.append(f"⚠️ {s['name']} | ID {s['service_id']} | Yangi private link yaratilmadi — yuborilmadi")
            continue
        t0 = time.time()
        res = SmmFailoverClient(s["api_url"], s["api_key"]).add(int(s["service_id"]), linfo["invite_link"], q)
        dt = round(time.time() - t0, 2)
        if "order" in res:
            oid = str(res["order"])
            link_mgr.rename_order_link(linfo["invite_link"], p_code, int(s["service_id"]), oid, q)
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


def cancel_open_orders(bot: FailoverAutopilot16, panel: str) -> None:
    """Egasining buyrug'i bilan: shu panelning ochiq zakazlariga action=cancel (natija logga)."""
    try:
        client = next(s.client for s in bot.big5.slots.values() if s.panel_key == panel)
        with bot.big5._connect() as c:
            ids = [str(r[0]) for r in c.execute(
                "SELECT order_id FROM panel_orders WHERE panel = ? AND LOWER(status) IN ('pending','processing','in progress')", (panel,))]
        for oid in ids:
            before = client._raw_post({"action": "status", "order": oid})
            res = client._raw_post({"action": "cancel", "orders": oid})
            time.sleep(20)
            after = client._raw_post({"action": "status", "order": oid})
            print(f"[cancel_open] {panel} #{oid} before={before} cancel={res} after={after}", flush=True)
        print(f"[cancel_open] {panel} ochiq zakazlar={len(ids)}", flush=True)
    except Exception as exc:
        print(f"[cancel_open] xato: {exc!r}", flush=True)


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
    if monitor_only() or order_allow():
        install_order_block()

    bot = FailoverAutopilot16(
        db_path=db_path,
        farms_json_path=farms_json,
        target_link=target_link,
        daily_budget_usd=daily_budget,
        tg=tg,
    )
    cleaner = AntiRaidCleaner(db_path=db_path, tg=tg, drip_engine=bot.drip_engine, shield=bot.shield)
    if monitor_only():
        bot.big5.autopilot_enabled = False
    watch = PremiumWatch(db_path, tg)
    start_command_listener(bot, cleaner, tg, watch, dry_run=(mode != "live"))
    watch.start()
    threading.Thread(target=interval_worker, args=(watch,), daemon=True).start()

    cancel_panel = os.environ.get("CANCEL_OPEN_PANEL", "").strip().lower()
    if cancel_panel:
        threading.Thread(target=cancel_open_orders, args=(bot, cancel_panel), daemon=True).start()



    if mode in ("dry_run", "audit"):
        print(f"[autopilot] MDH GEO-FILTR + $1.45/1K + ANTI-RAID CLEANER AUDITI -> {farms_json} (0 USD)", flush=True)
        run_and_send_deep_audit(farms_json, tg=tg)

        # Anti-Raid Cleaner & 1.65x Counter-Push tezkor dry-run tekshiruvi (0 USD)
        raid_sim = cleaner.register_unexpected_joins(45, tg.group_id or "-1002056866876", planned_per_min=2, dry_run=True)
        spam_sim = cleaner.handle_update({
            "message": {
                "message_id": 99999,
                "chat": {"id": int(tg.group_id) if tg.group_id.lstrip("-").isdigit() else -1002056866876},
                "new_chat_members": [{"id": 777001, "first_name": "赚钱CryptoBot", "username": "free_money_bot"}],
            }
        }, dry_run=True)
        cleaner.raid_until_ts = 0.0  # Dry-run testdan keyin tozalash
        cleaner._recent_joins.clear()
        raid_report = "\n".join([
            "🎯 2-BOSQICHLI STRATEGIYA + HIMOYA TEKSHIRUVI (DRY-RUN, 0 USD)",
            "• 1-Bosqich maqsad: 500,000 Premium (~465K–475K pishgan) + 200,000 365d Baza (12–14 kun Micro-Drip, 11–16 daq)",
            "• 500K ga yetgach avtomatik HOLD rejimi (30d/45d o'rnini 72h oldin yopib ~500K ni ushlab turadi)",
            "• 2-Bosqich komandalar faol: /plus300k (-> 800K, 8 kun) va /plus400k (-> 900K, 8 kun)",
            "• Narx qulfi: $1.45–$1.65/1K Primary ustuvor ($3–$4 faqat oxirgi favqulodda zaxira) | MDH GEO-filtr faol",
            f"• Anti-Raid (+45 bot testi): {'✅ RAID_MODE ON (30 daq Lockdown + 1.65x)' if raid_sim else '❌'} | Counter-Push: +{raid_sim['counter_push_qty'] if raid_sim else 0}",
            f"• Auto-Cleaner: {', '.join(spam_sim['actions'])}",
        ])
        print(raid_report, flush=True)
        tg.send(raid_report)

        print("[autopilot] Dry-run audit + Anti-Raid testi yakunlandi. Har soat 00-daqiqada Soatlik Hisobot + getUpdates polling faol.", flush=True)
        last_hour_key = current_hour_key_tashkent()
        last_bal_ts = time.time()
        while True:
            time.sleep(60)
            try:
                bot.process_due_drops(dry_run=True)
                cleaner.tick(dry_run=True)
                h_key = current_hour_key_tashkent()
                if h_key != last_hour_key:
                    hourly = bot.plan_and_schedule_hour(dry_run=True)
                    tg.send(hourly)
                    last_hour_key = h_key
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
        print(f"[autopilot] Barcha fermalar $1.45/1K qulfi + Refill bilan skanerlanmoqda -> {farms_json}", flush=True)
        report = scan_all_16_farms(farms_json)
        print(report, flush=True)
        tg.send(report)

    bot.purge_fake_premium_and_blacklist()
    bot.audit_real_telegram_premium_joins()
    bot.audit_and_block_fake_premium_waves(
        lookback_sec=1800, min_age_sec=600, min_joins=15, min_prem_pct=70.0, send_alerts=True, verbose=False
    )
    bot.panel_tracker.sync_panels_if_due(force=True)
    print(bot.format_holat_report(check_balances=False), flush=True)

    if not target_link:
        print("[autopilot] TARGET_LINK hali sozlanmagan.", flush=True)
        return

    print(
        f"[autopilot] 24/7 LIVE ($1.45/1K + MDH GEO + AntiRaidCleaner + MicroDrip + 5m Auto-Retry/Refill) ishga tushmoqda | Budget: ${daily_budget:.2f}",
        flush=True,
    )
    def _cleaner_ticker() -> None:
        while True:
            time.sleep(60)
            try:
                cleaner.tick(dry_run=False)
            except Exception as exc:
                print(f"[anti_raid] tick xato: {exc}", flush=True)
    threading.Thread(target=_cleaner_ticker, daemon=True).start()
    def _boot_big5_and_drain() -> None:
        try:
            import json as _json
            synced_31 = bot.big5.sync_legacy_db_api_mismatches_once()
            bot.panel_tracker.check_panel_orders_status()
            big5_sync = bot.big5.sync_all_big5_live()
            bot.big5.run_drain_once()
            bot.big5.run_circuit_breaker_scaling_and_refill()
            legacy_res = bot.big5.scan_and_drain_legacy_panels(execute_orders=True)
            canary_2399 = bot.big5.dispatch_elastic_booster_canary_if_needed("whalesmm:2399")
            comp_order = bot.big5.dispatch_2x_compensation_if_ready()
            first_big5_order = comp_order or bot.big5.dispatch_big5_drip_tick(is_compensation=False)
            bot.big5.log_live_heartbeat()
            star_scan_1 = bot.scan_premium_star_loss_batch(dry_run=False)

            payload = _json.dumps({
                "synced_31": synced_31,
                "autopilot_enabled": bot.big5.autopilot_enabled,
                "dry_run": bot.big5.dry_run,
                "big5_table": big5_sync["big5_table"],
                "initial_blended_1k": big5_sync["initial_blended_1k"],
                "conversion_services": big5_sync["conversion_services"],
                "lordofpanels_choice": bot.big5.lordofpanels_choice,
                "legacy_drain": legacy_res,
                "tracker_365d": bot.big5.compute_365d_tracker(),
                "unified_comp_pending": bot.big5.get_unified_comp_queue_pending(),
                "comp_mode": bot.get_comp_multiplier_mode(),
                "star_scan_first": star_scan_1,
                "legacy_views_drain_active": bot.big5.has_active_legacy_views_drain(),
                "whalesmm_2399_canary": canary_2399,
                "whalesmm_2399_mode": bot.big5.get_elastic_booster_mode("whalesmm:2399"),
                "first_big5_order": first_big5_order,
                "failover_status": bot.big5.get_failover_status(),
            }, ensure_ascii=False)
            print("===BIG5_BOOT_START===", flush=True)
            for idx in range(0, len(payload), 1500):
                print(f"BIG5_BOOT_PART:{payload[idx:idx + 1500]}", flush=True)
            print("===BIG5_BOOT_END===", flush=True)
        except Exception as be:
            print(f"[big5_boot] xato: {be}", flush=True)
    threading.Thread(target=_boot_big5_and_drain, daemon=True).start()

    def _adaptive_star_loss_scanner() -> None:
        time.sleep(90)
        while True:
            try:
                bot.scan_premium_star_loss_batch(dry_run=False)
            except Exception as se:
                print(f"[star_loss_scan] thread xato: {se}", flush=True)
            time.sleep(60)
    threading.Thread(target=_adaptive_star_loss_scanner, daemon=True).start()
    # SmmDevil #744 ($0.427) KARANTIN / PAUZA — faqat SMMDEVIL_744_DRIP_ENABLED=true bo'lganda yoqiladi
    if os.environ.get("SMMDEVIL_744_DRIP_ENABLED", "false").strip().lower() in ("1", "true", "yes"):
        start_smmdevil_744_drip(db_path=db_path, target_link=target_link, tg=tg, chunk_qty=750)
    else:
        print("[smmdevil_744] KARANTIN / PAUZA — avtomatik oqim to'xtatilgan (faqat qo'lda test uchun).", flush=True)
    bot.run_forever()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"[autopilot] Fatal error: {exc}", file=sys.stderr, flush=True)
        time.sleep(5)
