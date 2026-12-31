"""Bir martalik faqat-o'qish tahlili: oxirgi 1/3/24 soatdagi minus. Ism/username chiqmaydi, logga faqat sonlar."""
import json
import time
from collections import Counter
from typing import Any

from member_cleanup import label, source_of

KEY = "minus_report_v1"


def build(watch: Any, now: float, pause: float = 0.08) -> None:
    with watch._connect() as c:
        have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        rows = [dict(r) for r in c.execute(
            "SELECT e.user_id uid, e.ts, e.reason, e.is_premium ep, e.invite_link elink, e.site, e.service_id sid, "
            "u.is_premium up, u.star_lost, u.status, m.link mlink FROM member_exit_log e "
            "LEFT JOIN user_joins u ON u.user_id = e.user_id LEFT JOIN member_link m ON m.user_id = e.user_id "
            "WHERE e.ts >= ? AND e.ts < ? ORDER BY e.ts", (now - 86400, now))]
        joined_prem = {r[0] for r in c.execute("SELECT user_id FROM order_link_members WHERE is_premium_on_join = 1")} \
            if "order_link_members" in have else set()
        joins = [dict(r) for r in c.execute(
            "SELECT u.joined_ts ts, (u.is_premium = 1 OR u.star_lost = 1) p, m.link link FROM user_joins u "
            "LEFT JOIN member_link m ON m.user_id = u.user_id WHERE u.joined_ts >= ? AND u.joined_ts < ?", (now - 86400, now))]
        star_in = c.execute("SELECT COUNT(*) FROM user_joins WHERE star_lost = 1 AND is_premium = 0 AND status != 'left'").fetchone()[0]
        star_new = {h: c.execute("SELECT COUNT(*) FROM user_joins WHERE star_lost = 1 AND star_lost_ts >= ? AND status != 'left'",
                                 (now - h * 3600,)).fetchone()[0] for h in (1, 3, 24)}
    print(f"[minus_report] start {json.dumps({'now': now, 'exits24h': len(rows)})}", flush=True)
    exits = {r["uid"]: r for r in rows}  # bir odam bir marta: oxirgi chiqishi
    live = {}
    group = str(getattr(watch.tg, "group_id", ""))
    for n, uid in enumerate(exits, 1):
        for _ in range(4):
            res = watch.tg._call("getChatMember", {"chat_id": group, "user_id": uid})
            wait = (res.get("parameters") or {}).get("retry_after")
            if not wait:
                break
            time.sleep(float(wait) + 1)
        cm = res.get("result") or {}
        live[uid] = bool((cm.get("user") or {}).get("is_premium")) if res.get("ok") and cm.get("user") else None
        time.sleep(pause)
        if n % 500 == 0:
            print(f"[minus_report] progress {n}/{len(exits)}", flush=True)
    orders, links = watch.cleanup._order_maps()

    def kind(link: Any, site: str = "", sid: int = 0) -> tuple:
        src = (site, sid) if site and sid else source_of(link, "", orders, links)[0]
        if link == "":
            return "linksiz", src
        if link is None:
            return "malumot_yoq", src
        return ("sayt_id_link" if src[1] else "boshqa_link"), src

    for h in (1, 3, 24):
        cnt = {k: Counter() for k in ("reason", "prem", "src", "prem_reason", "src_reason", "joins")}
        top_own, top_all = Counter(), Counter()
        for uid, r in exits.items():
            if r["ts"] < now - h * 3600:
                continue
            reason = {"bot_removed": "tozalash", "raid_removed": "radar", "left": "ozi", "admin": "admin"}.get(r["reason"], "skaner")
            was = bool(r["ep"] or r["up"] or r["star_lost"] or uid in joined_prem)
            prem = ("aniqlanmadi" if live[uid] is None else "hozir_premium" if live[uid]
                    else "yulduzi_ochgan" if was else "oddiy")
            k, src = kind(r["mlink"] if r["mlink"] is not None else r["elink"], r["site"] or "", r["sid"] or 0)
            cnt["reason"][reason] += 1
            cnt["prem"][prem] += 1
            cnt["src"][k] += 1
            cnt["prem_reason"][f"{prem}|{reason}"] += 1
            cnt["src_reason"][f"{k}|{reason}"] += 1
            if src[1]:
                top_all[label(src)] += 1
                if reason not in ("tozalash", "radar"):
                    top_own[label(src)] += 1
        plus_src = Counter()
        for j in joins:
            if j["ts"] < now - h * 3600:
                continue
            k, src = kind(j["link"])
            cnt["joins"]["premium" if j["p"] else "oddiy"] += 1
            cnt["joins"][k] += 1
            if src[1]:
                plus_src[label(src)] += 1
        out = {"hours": h, **cnt, "total": sum(cnt["reason"].values()), "star_off_still_in_new": star_new[h],
               "star_off_still_in_all": star_in,
               "top_own": [(s, n, plus_src[s]) for s, n in top_own.most_common(5)],
               "top_all": [(s, n, plus_src[s]) for s, n in top_all.most_common(5)]}
        print(f"[minus_report] result {json.dumps(out, ensure_ascii=False)}", flush=True)


def run_once(watch: Any) -> None:
    from db_utils import DB_WRITE_LOCK
    with watch._connect() as c:
        if c.execute("SELECT 1 FROM watch_meta WHERE k = ?", (KEY,)).fetchone():
            return
    build(watch, time.time())
    with DB_WRITE_LOCK, watch._connect() as c:
        c.execute("INSERT OR REPLACE INTO watch_meta VALUES (?, ?)", (KEY, str(time.time())))
