"""Faqat o'qiydigan bir martalik to'liq audit: natija logga "[fa] {json}" qatorlari bilan chiqadi."""
import json
import os
import time
from datetime import datetime
from typing import Any, Dict

from farm_scanner import api_post, load_configured_farms, to_usd

CLOSED = ("completed", "partial", "canceled", "cancelled", "refunded")


def _out(kind: str, data: Dict[str, Any]) -> None:
    print(f"[fa] {json.dumps({'k': kind, **data}, ensure_ascii=False)}", flush=True)


def run(eng: Any, tz: Any) -> None:
    day0 = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    with eng._lock, eng._connect() as conn:
        orders = [dict(r) for r in conn.execute(
            "SELECT * FROM panel_orders WHERE order_id NOT LIKE 'DRY_%' AND (created_at >= ? OR LOWER(status) NOT IN ('completed','partial','canceled','cancelled','refunded'))",
            (time.time() - 90 * 86400,))]
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        unk = dict(conn.execute("SELECT COUNT(*) n, COALESCE(SUM(is_premium),0) p, MIN(event_ts) since FROM unknown_link_events WHERE event_type='join'").fetchone())
        uj = dict(conn.execute("SELECT COUNT(*) n, COALESCE(SUM(is_premium),0) p, MIN(joined_ts) since FROM user_joins").fetchone()) if "user_joins" in tables else {}
        link_rows = []
        for tag in ("+4Zgk6WmDi", "+PjChBGlp", "+o8oL"):
            r = conn.execute(
                "SELECT COUNT(DISTINCT user_id) u, COUNT(DISTINCT CASE WHEN is_premium_on_join=1 THEN user_id END) p, "
                "COUNT(DISTINCT CASE WHEN is_premium_on_join=1 AND left_at>0 THEN user_id END) pl, MIN(joined_at) since "
                "FROM order_link_members WHERE instr(invite_link, ?) > 0", (tag,)).fetchone()
            link_rows.append({"tag": tag, **dict(r), "orders_in_db": sum(1 for o in orders if tag in o["invite_link"])})
    live: Dict[str, Dict[str, Any]] = {}
    for slot in eng.slots.values():
        ids = [str(o["order_id"]) for o in orders if o["panel"] == slot.panel_key and int(o["service_id"]) == slot.service_id
               and not str(o["order_id"]).startswith("MANUAL") and (o["created_at"] >= day0 or str(o["status"]).lower() not in CLOSED)]
        for i in range(0, len(ids), 50):
            try:
                for k, v in (slot.client.get_statuses(ids[i:i + 50]) or {}).items():
                    live[f"{slot.slot_id}#{k}"] = v
            except Exception as exc:
                _out("err", {"slot": slot.slot_id, "e": type(exc).__name__})
    ripen = eng.tg_stats() if hasattr(eng, "tg_stats") else {}
    try:
        from micro_drip_engine import MicroDripAntiSpamEngine
        ripen = MicroDripAntiSpamEngine(eng.db_path).get_exact_ripen_stats()
    except Exception as exc:
        _out("err", {"e": f"ripen {type(exc).__name__}"})
    me = eng.tg._call("getMe", {}) if hasattr(eng.tg, "_call") else {}
    me_id = int(((me.get("result") or {}).get("id") or 0)) if isinstance(me, dict) else 0
    bot_member = eng.tg._call("getChatMember", {"chat_id": eng.tg.group_id, "user_id": me_id}) if me_id and hasattr(eng.tg, "_call") else {}
    bot_status = str(((bot_member.get("result") or {}).get("status") or "unknown")) if isinstance(bot_member, dict) and bot_member.get("ok") else "unavailable"
    _out("sum", {"at": datetime.now(tz).strftime("%H:%M"), "members": eng.tg.get_members(), "ripen": ripen, "user_joins": uj, "unknown": unk, "bot_status": bot_status,
                   "manual_orders_claimed": {"motherpannel": 2000, "telekart_smm": 4100}})
    for r in link_rows:
        _out("link", r)
    # Bot API can report status/create/revoke known links, but has no method to enumerate all exported invite links.
    seen_links = set()
    with eng._lock, eng._connect() as conn:
        for o in conn.execute("SELECT panel, service_id, order_id, invite_link, link_name, qty, joins_total, joins_premium, joins_non_premium, overlap_joins FROM panel_orders WHERE created_at >= ? OR LOWER(status) NOT IN ('completed','partial','canceled','cancelled','refunded') ORDER BY created_at DESC", (time.time()-90*86400,)):
            link = str(o["invite_link"] or "")
            base = link.split("#",1)[0]
            if base in seen_links:
                continue
            seen_links.add(base)
            members = conn.execute("SELECT COUNT(DISTINCT user_id) n, COUNT(DISTINCT CASE WHEN is_premium_on_join=1 THEN user_id END) p, COUNT(DISTINCT CASE WHEN is_overlap=1 THEN user_id END) overlap FROM order_link_members WHERE invite_link = ? OR substr(invite_link,1,?)=?", (base, len(base), base)).fetchone()
            _out("invite", {"panel": o["panel"], "service_id": o["service_id"], "order": o["order_id"], "name": o["link_name"], "link": base,
                            "qty": o["qty"], "joins": dict(members), "catalog_scope": "DB-known only"})
    _out("invite_catalog", {"known_unique_links": len(seen_links), "telegram_bot_api_can_enumerate_all": False, "bot_status": bot_status})
    for slot in eng.slots.values():
        bal, err = slot.client.get_balance()
        mine = [o for o in orders if o["panel"] == slot.panel_key and int(o["service_id"]) == slot.service_id]
        rec: Dict[str, Any] = {"slot": slot.slot_id, "bal": bal, "err": err, "rate": slot.rate_per_1k}
        opened, gross, net, qty_t, prem_t, deliv_q, deliv_j = [], 0.0, 0.0, 0, 0, 0, 0
        open_charge = 0.0
        all_q = all_c = all_p = 0
        for o in mine:
            v = live.get(f"{slot.slot_id}#{o['order_id']}") or {}
            st = str(v.get("status") or o["status"])
            rem = int(float(v.get("remains") if v.get("remains") not in (None, "") else o["remains"]))
            qty = int(o["qty"])
            chg = float(v.get("charge") if v.get("charge") not in (None, "") else o["charge"])
            low = st.lower()
            frac = min(1.0, max(0.0, rem / float(max(1, qty))))
            refund = chg if low in ("canceled", "cancelled", "refunded") else (chg * frac if low == "partial" else 0.0)
            all_q += qty
            all_c += chg - refund
            all_p += int(o["joins_premium"])
            if o["created_at"] >= day0:
                gross += chg
                net += chg - refund
                qty_t += qty
                prem_t += int(o["joins_premium"])
            if low in CLOSED:
                if low in ("completed", "partial") and o["created_at"] >= time.time() - 3 * 86400 and not str(o["order_id"]).startswith("MANUAL"):
                    deliv_q += qty - (rem if low == "partial" else 0)
                    deliv_j += int(o["joins_premium"])
            else:
                open_charge += chg
                opened.append([str(o["order_id"]), st, qty, rem, round(chg, 2), round(chg * frac, 2), int(o["joins_premium"]), int((time.time() - o["created_at"]) / 3600)])
        rec.update({"open": opened, "open_charge": round(open_charge,2), "today": [round(gross, 2), round(net, 2), qty_t, prem_t], "d90": [all_q, round(all_c, 2), all_p], "closed3d": [deliv_q, deliv_j]})
        _out("slot", rec)
    for f in load_configured_farms():
        if not f["key"] or f["key"].startswith("API_KEY_"):
            continue
        res = api_post(f["url"], f["key"], {"action": "balance"}, timeout=12.0)
        if isinstance(res, dict) and "balance" in res:
            usd = round(to_usd(float(res["balance"]), str(res.get("currency", "USD"))), 2)
            _out("farm", {"name": f["name"], "usd": usd, "cur": res.get("currency")})
        else:
            _out("farmerr", {"name": f["name"], "e": str(res.get("error", ""))[:40] if isinstance(res, dict) else "?"})
    # Read-only probe service #657 and optional Telekart/1xPanel creds, no credentials printed.
    from smm_panel_clients import ManagedSmmPanelClient
    probes = []
    candidates = [
        ("SmmMain", "smmmain", "https://smmmain.com/api/v2", os.environ.get("SMMMAIN_API_KEY", ""), 657),
    ]
    for pfx in ("TELEKARTSMM", "TELEKART", "1XPANEL", "ONEXPANEL", "ONEPANEL"):
        key = os.environ.get(pfx + "_API_KEY", "")
        url = os.environ.get(pfx + "_API_URL", "")
        if key and url:
            for sid in (1099, 1772):
                candidates.append((pfx, pfx.lower(), url, key, sid))
    # Also match account credentials exposed through the standard FARM_* configuration.
    for f in load_configured_farms():
        blob = (str(f.get("name", "")) + " " + str(f.get("url", ""))).lower()
        if not any(x in blob for x in ("telekart", "1xpanel", "1x-panel")):
            continue
        if f.get("key", "").startswith("API_KEY_"):
            continue
        for sid in (1099, 1772):
            candidates.append((f["name"], f["name"].lower().replace(" ", ""), f["url"], f["key"], sid))
    for name, pkey, url, key, sid in candidates:
        if not key:
            probes.append({"name": name, "service": sid, "err": "no configured key"})
            continue
        cli = ManagedSmmPanelClient(panel_key=pkey, display_name=name, short_code="AU", api_url=url, api_key=key, service_id=sid, enabled=True, fallback_rate=4.0, fallback_min=10, fallback_max=300000, max_rate_per_1k=10.0)
        bal, err = cli.get_balance()
        ok, meta = cli.sync_service_meta()
        svc = dict(cli.meta) if ok else {"error": meta}
        ids = [str(o["order_id"]) for o in orders if int(o["service_id"]) == sid and pkey in str(o["panel"]).lower()]
        sts = {}
        for j in range(0,len(ids),50):
            sts.update(cli.get_statuses(ids[j:j+50]) or {})
        probes.append({"name":name,"panel":pkey,"service":sid,"balance":bal,"balance_error":err,"service_meta":svc,"statuses":sts})
    seen_probe = set()
    for pr in probes:
        key = (pr.get("name"), pr.get("service"))
        if key not in seen_probe:
            _out("probe", pr)
            seen_probe.add(key)
    # Surface any DB-tracked service outside the currently loaded slot list (e.g. SmmMain #657, 1xPanel IDs).
    known = {(x.panel_key, x.service_id) for x in eng.slots.values()}
    groups: Dict[tuple, list] = {}
    for o in orders:
        pair = (str(o["panel"]), int(o["service_id"]))
        if pair not in known:
            groups.setdefault(pair, []).append(o)
    for (panel, sid), rows in sorted(groups.items()):
        opened = [r for r in rows if str(r["status"]).lower() not in CLOSED]
        _out("other_service", {"panel": panel, "service": sid, "orders": len(rows), "open": [[str(r["order_id"]), r["status"], int(r["qty"]), int(r["remains"]), round(float(r["charge"]),2), int(r["joins_premium"])] for r in opened],
                                "today_spent": round(sum(float(r["charge"]) for r in rows if r["created_at"] >= day0),2),
                                "today_premium": sum(int(r["joins_premium"]) for r in rows if r["created_at"] >= day0)})
    # concise status check: Bot API exposes no list method for all active/revoked ChatInviteLinks.
    _out("envkeys", {"names": sorted(k for k in os.environ if any(x in k.upper() for x in ("TELEKART", "1XPANEL", "ONEXPANEL", "ONEPANEL", "SMMMAIN", "TELEGRAM")) and ("KEY" in k.upper() or "URL" in k.upper())),
                   "telegram_list_invites_supported": False})
    _out("end", {})
