"""FAQAT O'QISH: hisobga kirmagan / noto'g'ri toifadagi linklar, ID lar va zakazlar."""
import json
import re
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List

from farm_scanner import load_configured_farms
from member_cleanup import OTHER, UNKNOWN, label, source_of
from panel_audit import ID_COLS, _num, _post

FIELDS = ("joined", "premium", "star_lost", "left", "removed", "remaining", "plain", "lost_since")


def norm(name: Any) -> str:
    s = re.sub(r"\[.*?\]|\(.*?\)", "", str(name or "").lower())
    s = re.sub(r"[^a-z0-9]", "", re.sub(r"^\s*\d+\.\s*", "", s))
    return "sevenpanel" if s == "7panel" else s


def all_orders(conn: Any) -> Dict[tuple, Dict[str, Any]]:
    """(panel, order_id) -> yozuv; barcha zakaz jadvallaridan."""
    out: Dict[tuple, Dict[str, Any]] = {}
    for (table,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()]
        ids = [c for c in ID_COLS if c in cols]
        if "order_id" not in cols or not ids:
            continue
        for row in conn.execute(f'SELECT * FROM "{table}"'):
            r = dict(zip(cols, row))
            oid = str(r.get("order_id") or "").strip()
            panel = next((norm(r[c]) for c in ids if norm(r.get(c)) and not re.fullmatch(r"f\d+\w*", norm(r[c]))), "")
            if not oid or not panel or panel == "manual" or oid.startswith(("DRY", "MANUAL")):
                continue
            x = out.setdefault((panel, oid), {"sid": 0, "qty": 0, "private": False})
            x["sid"] = x["sid"] or int(_num(r.get("service_id")))
            x["qty"] = x["qty"] or int(_num(r.get("qty") or r.get("quantity")))
            x["private"] |= any("t.me/+" in str(r.get(c) or "") for c in ("invite_link", "order_link", "target_link"))
    return out


def link_stats(watch: Any) -> Dict[str, Any]:
    """Noto'g'ri toifadagi linklar va "noma'lum" a'zolar (Premium sonlari butun davr bo'yicha)."""
    removed = "u.user_id IN (SELECT user_id FROM member_exit_log WHERE reason = 'bot_removed')"
    prem = "(u.is_premium = 1 OR u.star_lost = 1)"
    t = float(watch.started)
    cols = {"joined": "1", "premium": prem, "star_lost": "u.star_lost = 1",
            "left": f"u.status = 'left' AND u.star_lost = 0 AND u.is_premium = 1 AND NOT {removed}", "removed": removed,
            "remaining": "u.status != 'left' AND u.is_premium = 1 AND u.star_lost = 0", "plain": f"NOT {prem}",
            "lost_since": f"(u.star_lost = 1 AND u.star_lost_ts >= {t}) OR (u.status = 'left' AND u.left_ts >= {t} AND u.star_lost = 0 AND u.is_premium = 1)"}
    with watch._connect() as c:
        olm = c.execute("SELECT 1 FROM sqlite_master WHERE name = 'order_link_members'").fetchone()
        sql = (f"SELECT m.link, {'o.order_id' if olm else 'NULL'}, CASE WHEN u.joined_ts >= {t} THEN 1 ELSE 0 END, "
               "date(u.joined_ts + 18000, 'unixepoch'), " + ", ".join(f"SUM({v})" for v in cols.values())
               + " FROM user_joins u LEFT JOIN member_link m ON m.user_id = u.user_id "
               + ("LEFT JOIN (SELECT user_id, order_id, MAX(joined_at) FROM order_link_members GROUP BY user_id) o ON o.user_id = u.user_id "
                  if olm else "") + "GROUP BY 1, 2, 3, 4")
        rows = c.execute(sql).fetchall()
        names = dict(c.execute("SELECT link, name FROM watch_links").fetchall())
    orders, links = watch.cleanup._order_maps()
    bad: Dict[tuple, Counter] = {}
    unknown: Dict[str, Counter] = {}
    for r in rows:
        link, oid, after, day = r[0], str(r[1] or ""), r[2], r[3]
        src, _ = source_of(link, oid, orders, links)
        v = Counter({k: r[4 + i] or 0 for i, k in enumerate(FIELDS)})
        if src == UNKNOWN:
            unknown.setdefault("keyin" if after else "oldin", Counter()).update(v)
            if v["lost_since"]:
                unknown.setdefault(f"kun {day}", Counter())["lost_since"] += v["lost_since"]
        elif src == OTHER or src[0] == "sayt?" or (not src[1] and src[0] not in ("username/linksiz",)):
            bad.setdefault((label(src), link or ""), Counter()).update(v)
    links_out = [{"source": s, "link": link, "name": names.get(link, ""), **{k: v[k] for k in FIELDS}}
                 for (s, link), v in bad.items() if v["joined"]]
    links_out.sort(key=lambda x: -x["premium"])
    return {"links": links_out, "unknown": [{"part": k, **{f: v[f] for f in FIELDS}} for k, v in sorted(unknown.items())]}


def order_gaps(watch: Any, post: Any = _post) -> Dict[str, Any]:
    with watch._connect() as c:
        orders = all_orders(c)
    farms = [dict(f) for f in load_configured_farms() if not f["key"].startswith("API_KEY_")]
    import os
    if os.environ.get("SMMRZ_API_KEY"):
        farms.append({"name": "smmrz", "url": os.environ.get("SMMRZ_API_URL", "https://smmrz.com/api/v2"), "key": os.environ["SMMRZ_API_KEY"]})
    for f in farms:
        host = (urllib.parse.urlparse(f["url"]).hostname or "").removeprefix("www.")
        f["keys"] = {norm(f["name"]), norm(host.rsplit(".", 1)[0])}
    panels = sorted({p for p, _ in orders})

    def probe(f: Dict[str, Any]) -> Dict[str, Any]:
        services = post(f["url"], f["key"], {"action": "services"})
        listing = post(f["url"], f["key"], {"action": "orders"})
        ids = [o for (p, o) in orders if p in f["keys"] and o.isdigit()]
        status: Dict[str, Any] = {}
        for i in range(0, len(ids), 100):
            res = post(f["url"], f["key"], {"action": "status", "orders": ",".join(ids[i:i + 100])})
            if isinstance(res, dict):
                status.update({o: v for o, v in res.items() if isinstance(v, dict) and "status" in v})
        return {"name": f["name"], "keys": f["keys"], "ok": isinstance(services, list), "lists_orders": isinstance(listing, list),
                "services": {int(_num(s.get("service"))): str(s.get("name")) for s in services} if isinstance(services, list) else {},
                "status": status}

    with ThreadPoolExecutor(max_workers=8) as pool:
        probes = list(pool.map(probe, farms))
    groups: Dict[tuple, Dict[str, Any]] = {}
    for (panel, oid), o in orders.items():
        mine = [p for p in probes if panel in p["keys"]]
        name = next((p["services"][o["sid"]] for p in mine if o["sid"] in p["services"]), "")
        st = next((p["status"][oid] for p in mine if oid in p["status"]), None)
        low = name.lower()
        kind = ("views" if re.search(r"view|просмотр|reaction|click", low) and not re.search(r"premium member|members\s*\+", low)
                else "premium" if "premium" in low else "member" if re.search(r"member|subscri|подписч|участ", low) else "nomalum_tur")
        if o["private"]:
            continue
        g = groups.setdefault((panel, o["sid"], kind), {"orders": 0, "qty": 0, "canceled": 0, "no_api": 0, "ids": []})
        g["orders"] += 1
        g["qty"] += o["qty"]
        if st is None:
            g["no_api"] += 1
        elif str(st.get("status")).lower() in ("canceled", "cancelled", "refunded"):
            g["canceled"] += 1
        g["ids"].append(oid)
    return {"total_orders": len(orders), "private": sum(o["private"] for o in orders.values()), "panels": len(panels),
            "apis": [{"name": p["name"], "ok": p["ok"], "lists_orders": p["lists_orders"], "found": len(p["status"])} for p in probes],
            "groups": [{"panel": p, "sid": s, "kind": k, **g} for (p, s, k), g in sorted(groups.items())]}


def log_gaps(watch: Any) -> None:
    def emit(kind: str, rows: List[Any]) -> None:
        for i in range(0, len(rows), 25):
            print(f"[gap:{kind}] {json.dumps(rows[i:i + 25], ensure_ascii=False)}", flush=True)
    stats = link_stats(watch)
    emit("links", stats["links"])
    emit("unknown", stats["unknown"])
    r = order_gaps(watch)
    emit("apis", r.pop("apis"))
    flat = []
    for g in r.pop("groups"):
        ids = g.pop("ids")
        flat += [{**g, "ids": ids[i:i + 100]} if not i else {"panel": g["panel"], "sid": g["sid"], "kind": g["kind"], "ids": ids[i:i + 100]}
                 for i in range(0, len(ids), 100)]
    emit("orders", flat)
    print(f"[gap:done] {json.dumps(r)}", flush=True)
