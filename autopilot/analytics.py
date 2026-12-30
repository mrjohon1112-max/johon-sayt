"""/tahlil: har bir manba bo'yicha Premium kirdi / chiqdi / qoldi, 48s-72s pishish va minus, yashash muddati, prognoz."""
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Tuple

from member_cleanup import label, source_of

TZ = timezone(timedelta(hours=5))
H48, H72, D30 = 48 * 3600, 72 * 3600, 30 * 86400
TOP = 15


def collect(watch: Any, now: float) -> Dict[Tuple[str, int], Counter]:
    # yo'qotish vaqti: yulduzi o'chgan vaqt, aks holda chiqqan vaqt
    lost_ts = "CASE WHEN u.star_lost = 1 THEN u.star_lost_ts WHEN u.status = 'left' THEN u.left_ts END"
    removed = "u.user_id IN (SELECT user_id FROM member_exit_log WHERE reason = 'bot_removed')"
    lost = f"(u.star_lost = 1 OR (u.status = 'left' AND NOT {removed}))"
    live = "(u.star_lost = 0 AND u.status != 'left')"
    timed = f"({lost} AND u.joined_ts > 0 AND ({lost_ts}) >= u.joined_ts)"
    cols = {"joined": "1", "lost": lost, "gone": f"u.status = 'left' AND u.star_lost = 0 AND NOT {removed}", "star": "u.star_lost = 1",
            "live": live, "ripe48": f"{live} AND u.joined_ts <= {now - H48}", "ripe72": f"{live} AND u.joined_ts <= {now - H72}",
            "minus48": f"{timed} AND ({lost_ts}) - u.joined_ts <= {H48}", "minus72": f"{timed} AND ({lost_ts}) - u.joined_ts <= {H72}",
            "timed": timed, "life": f"CASE WHEN {timed} THEN ({lost_ts}) - u.joined_ts ELSE 0 END",
            "lost24": f"{lost} AND ({lost_ts}) >= {now - 86400}"}
    with watch._connect() as c:
        olm = c.execute("SELECT 1 FROM sqlite_master WHERE name = 'order_link_members'").fetchone()
        sql = (f"SELECT m.link link, {'o.order_id' if olm else 'NULL'} oid, MIN(NULLIF(u.joined_ts, 0)) first, "
               + ", ".join(f"SUM({v}) {k}" for k, v in cols.items())
               + " FROM user_joins u LEFT JOIN member_link m ON m.user_id = u.user_id "
               + ("LEFT JOIN (SELECT user_id, order_id, MAX(joined_at) FROM order_link_members GROUP BY user_id) o ON o.user_id = u.user_id "
                  if olm else "")
               + "WHERE u.is_premium = 1 OR u.star_lost = 1 GROUP BY 1, 2")
        rows = [dict(r) for r in c.execute(sql)]
    orders, links = watch.cleanup._order_maps()
    out: Dict[Tuple[str, int], Counter] = {}
    for r in rows:
        src, _ = source_of(r["link"], str(r["oid"] or ""), orders, links)
        v = out.setdefault(src, Counter())
        first = min(filter(None, (v.pop("first", 0), r["first"])), default=0)
        v.update({k: r[k] or 0 for k in cols})
        v["first"] = first
    return out


def report(watch: Any) -> str:
    now = time.time()
    data = sorted(collect(watch, now).items(), key=lambda kv: -kv[1]["joined"])
    rest = Counter()
    for _, v in data[TOP:]:
        rest.update({k: x for k, x in v.items() if k != "first"})
    total = Counter()
    for _, v in data:
        total.update({k: x for k, x in v.items() if k != "first"})

    def block(name: str, v: Counter) -> List[str]:
        life = f"{v['life'] / v['timed'] / 86400:.1f} kun" if v["timed"] else "—"
        end = f" | 30 kun: {datetime.fromtimestamp(v['first'] + D30, TZ):%d.%m} dan" if v["first"] else ""
        return [f"▪️ {name}: kirdi {v['joined']:,} | chiqdi {v['gone']:,} | 💫{v['star']:,} | qoldi {v['live']:,}",
                f"   48s: pishgan {v['ripe48']:,}, minus {v['minus48']:,} | 72s: pishgan {v['ripe72']:,}, minus {v['minus72']:,}",
                f"   yo'qolganlar yashagan: {life} | 72s prognoz: ~{v['lost24'] * 3:,}{end}"]

    out = [f"📈 PREMIUM TAHLIL | {datetime.now(TZ):%d.%m %H:%M}", *block("JAMI", total), ""]
    for src, v in data[:TOP]:
        out += block(label(src), v)
    if data[TOP:]:
        out += block(f"boshqa {len(data) - TOP} manba", rest)
    out += ["", "💫 = yulduzi o'chgan. Prognoz = oxirgi 24 soat × 3. «30 kun» sanasi faqat 30 kunlik xizmat uchun."]
    return "\n".join(out)
