"""Bir panel bo'yicha FAQAT O'QISH hisobi: bazadagi barcha zakazlar + panel API status + link orqali kirganlar."""
import json
import re
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any, Dict, List

from farm_scanner import load_configured_farms

PAT = re.compile(r"1x[\s_\-]*panel|onexpanel", re.I)
ID_COLS = ("panel", "panel_key", "farm_name", "display_name", "farm_id")


def _post(url: str, key: str, payload: Dict[str, Any]) -> Any:
    data = urllib.parse.urlencode({**payload, "key": key}).encode()
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as exc:
        return {"error": type(exc).__name__}


def _num(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def collect_orders(conn: Any) -> Dict[str, Dict[str, Any]]:
    """order_id -> birlashtirilgan yozuv (bir zakaz bir necha jadvalda bo'lsa bir marta sanaladi)."""
    out: Dict[str, Dict[str, Any]] = {}
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
        ids = [c for c in ID_COLS if c in cols]
        if "order_id" not in cols or not ids:
            continue
        for row in conn.execute(f'SELECT * FROM "{table}"'):
            r = dict(zip(cols, row))
            oid = str(r.get("order_id") or "").strip()
            if not oid or oid.startswith(("DRY", "MANUAL")) or not any(PAT.search(str(r.get(c) or "")) for c in ids):
                continue
            x = out.setdefault(oid, {"sid": 0, "qty": 0, "cost": 0.0, "link": "", "ts": 0.0, "status": "", "tables": set()})
            x["tables"].add(table)
            x["sid"] = x["sid"] or int(_num(r.get("service_id")))
            x["qty"] = x["qty"] or int(_num(r.get("qty") or r.get("quantity")))
            x["cost"] = x["cost"] or _num(r.get("charge") or r.get("charge_usd") or r.get("cost_usd"))
            link = str(r.get("invite_link") or r.get("order_link") or r.get("target_link") or "").split("#", 1)[0]
            x["link"] = x["link"] or link
            x["ts"] = x["ts"] or _num(r.get("created_at") or r.get("sent_ts"))
            x["status"] = x["status"] or str(r.get("status") or "")
    return out


def audit(watch: Any, post: Any = _post) -> Dict[str, Any]:
    with watch._connect() as c:
        orders = collect_orders(c)
    farms = [f for f in load_configured_farms()
             if PAT.search(f"{f['name']} {f['url']}") and not f["key"].startswith("API_KEY_")]
    api: Dict[str, Dict[str, Any]] = {}
    services: Dict[int, str] = {}
    accounts = []
    ids = [o for o in orders if o.isdigit()]
    for f in farms:
        bal = post(f["url"], f["key"], {"action": "balance"})
        lst = post(f["url"], f["key"], {"action": "services"})
        if isinstance(lst, list):
            services.update({int(_num(s.get("service"))): str(s.get("name"))[:70] for s in lst})
        errors = 0
        for i in range(0, len(ids), 100):
            res = post(f["url"], f["key"], {"action": "status", "orders": ",".join(ids[i:i + 100])})
            if not isinstance(res, dict) or "error" in res:
                errors += 1
                continue
            api.update({o: v for o, v in res.items() if isinstance(v, dict) and "status" in v})
        accounts.append({"name": f["name"], "host": urllib.parse.urlparse(f["url"]).hostname,
                         "balance": bal.get("balance") if isinstance(bal, dict) else None,
                         "currency": bal.get("currency") if isinstance(bal, dict) else None, "failed_batches": errors})

    rows: Dict[int, Counter] = {}
    status = Counter()
    currencies = Counter()
    for oid, o in orders.items():
        v = rows.setdefault(o["sid"], Counter())
        a = api.get(oid)
        v["orders"] += 1
        v["qty"] += o["qty"]
        v["db_cost"] += o["cost"]
        v["private"] += int("t.me/+" in o["link"])
        if a:
            st = str(a.get("status"))
            v["api_orders"] += 1
            v["api_charge"] += _num(a.get("charge"))
            v["api_qty"] += o["qty"]
            done = 0 if st.lower() in ("canceled", "cancelled", "refunded") else max(0, o["qty"] - int(_num(a.get("remains"))))
            v["delivered"] += done
            currencies[str(a.get("currency"))] += 1
        else:
            st = "API javobi yo'q"
            v["noapi_cost"] += o["cost"]
        status[st] += 1

    # link orqali kirganlar: zakaz linki bitta zakazniki bo'lgani uchun servis ID aniq
    with watch._connect() as c:
        link_sid = {o["link"]: o["sid"] for o in orders.values() if "t.me/+" in o["link"]}
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "private_invite_links" in have:
            for key, link in c.execute("SELECT link_key, invite_link FROM private_invite_links"):
                panel, _, sid = str(key).rpartition("_")
                if PAT.search(panel) and sid.isdigit():
                    link_sid.setdefault(str(link), int(sid))
        users: Dict[int, int] = {}
        for link, uid in c.execute("SELECT link, user_id FROM member_link WHERE link != ''"):
            if link in link_sid:
                users[uid] = link_sid[link]
        if "order_link_members" in have:
            for oid, uid in c.execute("SELECT order_id, user_id FROM order_link_members"):
                if str(oid) in orders:
                    users[uid] = orders[str(oid)]["sid"]
        removed = {r[0] for r in c.execute("SELECT user_id FROM member_exit_log WHERE reason = 'bot_removed'")}
        uids = list(users)
        for i in range(0, len(uids), 900):
            part = uids[i:i + 900]
            for uid, prem, star, st in c.execute(
                    f"SELECT user_id, is_premium, star_lost, status FROM user_joins WHERE user_id IN ({','.join('?' * len(part))})", part):
                v = rows.setdefault(users[uid], Counter())
                v["joined"] += 1
                if not (prem or star):
                    v["plain"] += 1
                    continue
                v["premium"] += 1
                if star:
                    v["star_lost"] += 1       # yulduzi o'chgan (chiqqan bo'lsa ham)
                elif st == "left" and uid not in removed:
                    v["left"] += 1            # yulduzi bilan o'zi chiqqan
                else:
                    v["alive"] += 1

    total = Counter()
    for v in rows.values():
        total.update(v)
    first = min((o["ts"] for o in orders.values() if o["ts"]), default=0)
    last = max((o["ts"] for o in orders.values() if o["ts"]), default=0)
    return {"accounts": accounts, "first_ts": first, "last_ts": last, "status": dict(status), "currency": dict(currencies),
            "tables": dict(Counter(t for o in orders.values() for t in o["tables"])), "total": _round(total),
            "services": {sid: {**_round(v), "name": services.get(sid, "")} for sid, v in sorted(rows.items())}}


def _round(v: Counter) -> Dict[str, Any]:
    return {k: round(x, 2) if isinstance(x, float) else x for k, x in v.items()}


def log_audit(watch: Any) -> None:
    r = audit(watch)
    services = r.pop("services")
    print(f"[panel_audit] {json.dumps(r, ensure_ascii=False)}", flush=True)
    for sid, v in services.items():
        print(f"[panel_audit_sid] {json.dumps({'sid': sid, **v}, ensure_ascii=False)}", flush=True)
