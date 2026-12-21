import csv
import json
import os
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from farm_scanner import load_configured_farms, to_usd
from smm_panel_clients import build_new_panel_clients

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


def _ro_connect(db_path: str | Path) -> sqlite3.Connection:
    """SQLite bazani QAT'IY READ-ONLY (mode=ro) rejimda ochadi — hech qanday yozish mumkin emas."""
    p = Path(db_path).resolve()
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except Exception:
        return default


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(float(val))
    except Exception:
        return default


def _api_post_ro(url: str, key: str, params: Dict[str, Any], timeout: float = 25.0) -> Any:
    """
    FAQAT READ-ONLY API chaqiruvlar (action=balance va action=status).
    add / cancel / refill QAT'IY TAQIQLANGAN.
    """
    act = str(params.get("action") or "").lower().strip()
    if act not in ("balance", "status"):
        raise RuntimeError(f"READ_ONLY_VIOLATION: action={act!r} taqiqlangan!")
    payload = dict(params)
    payload["key"] = key
    data = urllib.parse.urlencode(payload).encode("utf-8")
    backoff = 1.5
    for attempt in range(3):
        req = urllib.request.Request(
            url,
            data=data,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as he:
            code = int(getattr(he, "code", 0) or 0)
            if code in (429, 500, 502, 503, 504) and attempt < 2:
                time.sleep(backoff)
                backoff *= 2.0
                continue
            return {"error": f"HTTP {code}"}
        except Exception as exc:
            if attempt < 2:
                time.sleep(backoff)
                backoff *= 2.0
                continue
            return {"error": f"{type(exc).__name__}: {str(exc)[:100]}"}
    return {"error": "timeout"}


def _fetch_statuses_batch(
    url: str,
    key: str,
    order_ids: List[str],
    post_fn: Callable[[str, str, Dict[str, Any], float], Any] = _api_post_ro,
) -> Tuple[Dict[str, Dict[str, Any]], Optional[str]]:
    """Max 100 ID dan batch orders= yuboradi; panel qo'llamasa bittadan order= ga tushadi."""
    out: Dict[str, Dict[str, Any]] = {}
    clean = [str(o).strip() for o in order_ids if str(o).strip() and not str(o).startswith("DRY_")]
    if not clean:
        return out, None
    err_note: Optional[str] = None
    for start in range(0, len(clean), 100):
        chunk = clean[start:start + 100]
        if len(chunk) > 1:
            res = post_fn(url, key, {"action": "status", "orders": ",".join(chunk)}, 30.0)
            if isinstance(res, dict) and "error" not in res:
                matched = 0
                for oid in chunk:
                    val = res.get(oid)
                    if isinstance(val, dict) and ("status" in val or "error" in val):
                        out[oid] = val
                        matched += 1
                if matched > 0:
                    continue
        # Fallback: yakka order= (faqat batch ishlamasa)
        for oid in chunk:
            res = post_fn(url, key, {"action": "status", "order": oid}, 20.0)
            if isinstance(res, dict):
                out[oid] = res
                if "error" in res and not err_note:
                    err_note = str(res["error"])
            time.sleep(0.08)
    return out, err_note


def _classify_status(status_str: str) -> str:
    low = str(status_str or "").strip().lower()
    if "completed" in low or low == "complete":
        return "Completed"
    if "partial" in low:
        return "Partial"
    if "cancel" in low or "refund" in low or "fail" in low:
        return "Canceled"
    if any(k in low for k in ("pending", "progress", "process", "queue")):
        return "Waiting"
    return "Other"


def _panel_norm_key(name: str, url: str = "") -> str:
    blob = f"{name} {url}".lower().replace(" ", "").replace("-", "").replace("_", "")
    for key, label in [
        ("1xpanel", "1xPanel"),
        ("smmserver", "SmmServer"),
        ("growfollows", "GrowFollows"),
        ("smmcloud", "SmmCloud"),
        ("caspersmm", "CasperSmm"),
        ("lordofpanels", "LordOfPanels"),
        ("thelordofthepanels", "LordOfPanels"),
        ("igprovider", "IgProvider"),
        ("snmspeedpanel", "SnmSpeedPanel"),
        ("mrsmm", "MrSmm"),
        ("nicesmmpanel", "NiceSmmPanel"),
        ("smmdevil", "SmmDevil"),
        ("prm4u", "PRM4U"),
        ("smmttop", "SmmTTop"),
        ("smmmain", "SmmMain"),
        ("smmprovider", "SMMProvider"),
        ("smmpanelking", "SMMPanelKing"),
    ]:
        if key in blob:
            return label
    clean = str(name or "Unknown").split(" [", 1)[0].split(". ", 1)[-1].strip()
    return clean or "Unknown"


def _get_live_group_members(tg: Any) -> Optional[int]:
    if tg is None:
        return None
    try:
        return tg.get_members()
    except Exception:
        return None


def run_readonly_reconciliation_audit(
    db_path: str | Path,
    tg: Any = None,
    output_dir: Optional[str | Path] = None,
    lookback_hours: int = 72,
    post_fn: Callable[[str, str, Dict[str, Any], float], Any] = _api_post_ro,
) -> Dict[str, Any]:
    """
    100% READ-ONLY moliyaviy va yetkazib berish auditi (oxirgi 72h + barcha ochiq zakazlar).
    """
    now_ts = time.time()
    cutoff_ts = now_ts - lookback_hours * 3600
    now_dt = datetime.now(TASHKENT_TZ)
    stamp = now_dt.strftime("%Y-%m-%d_%H%M")
    out_dir = Path(output_dir or (Path("/data") if Path("/data").exists() and os.access("/data", os.W_OK) else Path(".")))
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Barcha ulangan panellarni yig'ish (FARM_* + SmmTTop + SmmMain)
    panels: Dict[str, Dict[str, Any]] = {}
    for f in load_configured_farms():
        key = str(f.get("key") or "")
        url = str(f.get("url") or "")
        if not url or not key or key.startswith("API_KEY_"):
            continue
        p_label = _panel_norm_key(f["name"], url)
        panels[p_label] = {
            "panel": p_label,
            "farm_id": f["id"],
            "raw_name": f["name"],
            "url": url,
            "key": key,
            "currency": "USD",
            "balance_usd": None,
            "balance_err": None,
        }
    for np_key, client in build_new_panel_clients().items():
        if client.is_configured:
            panels[client.display_name] = {
                "panel": client.display_name,
                "farm_id": np_key,
                "raw_name": client.display_name,
                "url": client.api_url,
                "key": client.api_key,
                "currency": "USD",
                "balance_usd": None,
                "balance_err": None,
            }

    # 2. DB dan oxirgi 72h + hali yopilmagan barcha zakazlarni o'qish (STRICT mode=ro)
    orders: List[Dict[str, Any]] = []
    seen_oid_keys = set()
    db_balance_snapshots: Dict[str, float] = {}
    group_stats: Dict[str, Any] = {
        "live_members": _get_live_group_members(tg),
        "db_last_members": None,
        "joins_72h_total": None,
        "joins_72h_prem": None,
        "leaves_72h_total": None,
        "leaves_72h_prem": None,
        "active_real_prem_total": None,
        "active_regular_total": None,
    }
    env_target_link = (os.environ.get("TARGET_LINK") or os.environ.get("TARGET_GROUP_LINK") or "").strip()

    with _ro_connect(db_path) as conn:
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

        if "autopilot_state" in tables:
            st = conn.execute("SELECT last_members FROM autopilot_state WHERE id = 1").fetchone()
            if st:
                group_stats["db_last_members"] = _safe_int(st["last_members"])

        if "balance_alert_log" in tables:
            for r in conn.execute("SELECT farm_name, last_balance_usd FROM balance_alert_log").fetchall():
                db_balance_snapshots[_panel_norm_key(str(r["farm_name"]))] = _safe_float(r["last_balance_usd"])

        if "user_joins" in tables:
            uj_cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
            sl_cond = "AND COALESCE(star_lost, 0) = 0" if "star_lost" in uj_cols else ""
            group_stats["joins_72h_total"] = _safe_int(conn.execute(
                "SELECT COUNT(*) AS c FROM user_joins WHERE joined_ts >= ?", (cutoff_ts,)
            ).fetchone()["c"])
            group_stats["joins_72h_prem"] = _safe_int(conn.execute(
                "SELECT COUNT(*) AS c FROM user_joins WHERE joined_ts >= ? AND is_premium = 1", (cutoff_ts,)
            ).fetchone()["c"])
            group_stats["active_real_prem_total"] = _safe_int(conn.execute(
                f"SELECT COUNT(*) AS c FROM user_joins WHERE is_premium = 1 AND LOWER(COALESCE(status,'member')) != 'left' {sl_cond}"
            ).fetchone()["c"])
            group_stats["active_regular_total"] = _safe_int(conn.execute(
                "SELECT COUNT(*) AS c FROM user_joins WHERE is_premium = 0 AND LOWER(COALESCE(status,'member')) != 'left'"
            ).fetchone()["c"])

        if "member_leaves" in tables:
            group_stats["leaves_72h_total"] = _safe_int(conn.execute(
                "SELECT COUNT(*) AS c FROM member_leaves WHERE left_ts >= ?", (cutoff_ts,)
            ).fetchone()["c"])
            group_stats["leaves_72h_prem"] = _safe_int(conn.execute(
                "SELECT COUNT(*) AS c FROM member_leaves WHERE left_ts >= ? AND is_premium = 1", (cutoff_ts,)
            ).fetchone()["c"])

        # panel_orders (1:1 invite_link kuzatuvi bor zakazlar)
        panel_orders_map: Dict[str, Dict[str, Any]] = {}
        if "panel_orders" in tables:
            for r in conn.execute(
                "SELECT * FROM panel_orders WHERE created_at >= ? OR LOWER(status) NOT IN ('completed','canceled','refunded')",
                (cutoff_ts,),
            ).fetchall():
                d = dict(r)
                panel_orders_map[str(d["order_id"])] = d

        # failover_orders
        if "failover_orders" in tables:
            fo_cols = {c["name"] for c in conn.execute("PRAGMA table_info(failover_orders)").fetchall()}
            has_ol = "order_link" in fo_cols
            rows = conn.execute(
                """
                SELECT * FROM failover_orders
                WHERE sent_ts >= ? OR LOWER(status) NOT IN ('completed', 'canceled', 'refunded')
                ORDER BY sent_ts ASC
                """,
                (cutoff_ts,),
            ).fetchall()
            for r in rows:
                d = dict(r)
                p_label = _panel_norm_key(str(d.get("farm_name") or ""))
                oid = str(d.get("order_id") or "").strip()
                if not oid or (p_label, oid) in seen_oid_keys:
                    continue
                seen_oid_keys.add((p_label, oid))
                raw_link = str(d.get("order_link") or "").strip() if has_ol else ""
                if not raw_link:
                    raw_link = env_target_link or "MAVJUD EMAS"
                link_type = "private" if ("t.me/+" in raw_link or "joinchat/" in raw_link) else ("public" if raw_link != "MAVJUD EMAS" else "MAVJUD EMAS")
                po = panel_orders_map.get(oid)
                orders.append({
                    "source": "failover_orders",
                    "panel": p_label,
                    "service_id": _safe_int(d.get("service_id")),
                    "tier": str(d.get("tier") or ""),
                    "is_premium": _safe_int(d.get("is_premium")),
                    "order_id": oid,
                    "created_at": _safe_float(d.get("sent_ts")),
                    "created_str": str(d.get("sent_tashkent") or ""),
                    "link": raw_link,
                    "link_type": link_type,
                    "qty": _safe_int(d.get("quantity")),
                    "db_cost_usd": round(_safe_float(d.get("cost_usd")), 4),
                    "db_status": str(d.get("status") or ""),
                    "api_status": None,
                    "api_charge_usd": None,
                    "api_start_count": None,
                    "api_remains": None,
                    "api_error": None,
                    "real_joined": _safe_int(po["joins_total"]) if po else None,
                    "real_joined_prem": _safe_int(po["joins_premium"]) if po else None,
                    "real_left": _safe_int(po["left_total"]) if po else None,
                    "overlap_flag": False,
                    "overlap_reason": "",
                    "db_api_mismatch": False,
                    "canceled_charged_flag": False,
                })

        # panel_orders ichida failover_orders da yo'q zakazlar bo'lsa
        for oid, po in panel_orders_map.items():
            p_label = _panel_norm_key(str(po.get("panel") or ""))
            if (p_label, oid) in seen_oid_keys:
                continue
            seen_oid_keys.add((p_label, oid))
            raw_link = str(po.get("invite_link") or "")
            link_type = "private" if ("t.me/+" in raw_link or "joinchat/" in raw_link) else "public"
            orders.append({
                "source": "panel_orders",
                "panel": p_label,
                "service_id": _safe_int(po.get("service_id")),
                "tier": "30d",
                "is_premium": 1,
                "order_id": oid,
                "created_at": _safe_float(po.get("created_at")),
                "created_str": datetime.fromtimestamp(_safe_float(po.get("created_at")), tz=TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S") if po.get("created_at") else "",
                "link": raw_link,
                "link_type": link_type,
                "qty": _safe_int(po.get("qty")),
                "db_cost_usd": round(_safe_float(po.get("charge")), 4),
                "db_status": str(po.get("status") or ""),
                "api_status": None,
                "api_charge_usd": None,
                "api_start_count": None,
                "api_remains": None,
                "api_error": None,
                "real_joined": _safe_int(po.get("joins_total")),
                "real_joined_prem": _safe_int(po.get("joins_premium")),
                "real_left": _safe_int(po.get("left_total")),
                "overlap_flag": False,
                "overlap_reason": "",
                "db_api_mismatch": False,
                "canceled_charged_flag": False,
            })

    # 3. Har bir panelga jonli action=balance va buyurtmalari bor panellarga action=status (READ-ONLY!)
    orders_by_panel: Dict[str, List[Dict[str, Any]]] = {}
    for o in orders:
        orders_by_panel.setdefault(o["panel"], []).append(o)

    def _query_panel(p_info: Dict[str, Any]) -> Dict[str, Any]:
        p_label = p_info["panel"]
        bal_res = post_fn(p_info["url"], p_info["key"], {"action": "balance"}, 20.0)
        if isinstance(bal_res, dict) and "balance" in bal_res:
            curr = str(bal_res.get("currency") or "USD").upper()
            p_info["currency"] = curr
            p_info["balance_usd"] = round(to_usd(_safe_float(bal_res["balance"]), curr), 4)
        else:
            p_info["balance_err"] = str(bal_res.get("error", "balance error")) if isinstance(bal_res, dict) else "invalid response"

        p_orders = orders_by_panel.get(p_label, [])
        if p_orders:
            st_map, st_err = _fetch_statuses_batch(p_info["url"], p_info["key"], [x["order_id"] for x in p_orders], post_fn=post_fn)
            curr = p_info["currency"]
            for o in p_orders:
                sr = st_map.get(o["order_id"])
                if not sr:
                    o["api_error"] = st_err or "no status"
                    continue
                if "error" in sr and "status" not in sr:
                    o["api_error"] = str(sr["error"])
                    continue
                o["api_status"] = str(sr.get("status") or "")
                o["api_charge_usd"] = round(to_usd(_safe_float(sr.get("charge")), curr), 4) if sr.get("charge") is not None else None
                o["api_start_count"] = _safe_int(sr.get("start_count")) if sr.get("start_count") is not None else None
                o["api_remains"] = _safe_int(sr.get("remains")) if sr.get("remains") is not None else None
        return p_info

    with ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_query_panel, p) for p in panels.values()]
        for f in as_completed(futs):
            f.result()

    # 4. Overlap, DB-vs-API mismatch va Canceled (charge > 0) tahlili
    orders.sort(key=lambda x: (x["created_at"], x["order_id"]))
    last_by_link_member: Dict[str, Dict[str, Any]] = {}
    for o in orders:
        eff_status = o["api_status"] or o["db_status"]
        cat = _classify_status(eff_status)
        if o["api_status"] and _classify_status(o["api_status"]) != _classify_status(o["db_status"]):
            o["db_api_mismatch"] = True
        charge_val = o["api_charge_usd"] if o["api_charge_usd"] is not None else o["db_cost_usd"]
        if cat == "Canceled" and charge_val > 0.001:
            o["canceled_charged_flag"] = True

        # Faqat a'zo zakazlari uchun start_count / target overlap tekshiruvi
        if o["tier"] in ("30d", "45d", "20d", "15d", "base_365d") and o["link"] not in ("", "MAVJUD EMAS"):
            prev = last_by_link_member.get(o["link"])
            if prev is not None:
                p_sc = prev["api_start_count"]
                c_sc = o["api_start_count"]
                if p_sc is not None and c_sc is not None and p_sc > 0 and c_sc > 0:
                    prev_target = p_sc + prev["qty"]
                    if c_sc < prev_target:
                        o["overlap_flag"] = True
                        o["overlap_reason"] = f"start_count {c_sc} < prev_target {prev_target} (prev #{prev['order_id']})"
                elif (o["created_at"] - prev["created_at"]) < 1800 and _classify_status(prev["api_status"] or prev["db_status"]) != "Completed":
                    o["overlap_flag"] = True
                    o["overlap_reason"] = f"same link <30m while prev #{prev['order_id']} active"
            last_by_link_member[o["link"]] = o

    # 5. Panel va Service ID kesimida jadvallar
    panel_agg: Dict[str, Dict[str, Any]] = {}
    service_agg: Dict[Tuple[str, int, str], Dict[str, Any]] = {}
    support_ids: Dict[str, Dict[str, List[str]]] = {}
    public_refill_30d: List[Dict[str, Any]] = []
    mismatches: List[Dict[str, Any]] = []
    canceled_charged: List[Dict[str, Any]] = []

    def _empty_agg() -> Dict[str, Any]:
        return {
            "orders": 0, "ordered_qty": 0,
            "completed_cnt": 0, "completed_qty": 0, "completed_delivered": 0, "completed_usd": 0.0,
            "waiting_cnt": 0, "waiting_qty": 0, "waiting_remains": 0, "waiting_usd": 0.0,
            "partial_cnt": 0, "partial_qty": 0, "partial_remains": 0, "partial_delivered": 0, "partial_usd": 0.0,
            "canceled_cnt": 0, "canceled_qty": 0, "canceled_usd": 0.0, "canceled_charged_cnt": 0,
            "total_charge_usd": 0.0, "delivered_total": 0, "overlap_cnt": 0,
        }

    for p_label, p_info in panels.items():
        if p_label in orders_by_panel or (p_info["balance_usd"] is not None and p_info["balance_usd"] > 0.01) or p_info["balance_err"]:
            panel_agg[p_label] = {
                "panel": p_label,
                "balance_usd": p_info["balance_usd"],
                "balance_err": p_info["balance_err"],
                "db_prev_bal_usd": db_balance_snapshots.get(p_label),
                **_empty_agg(),
            }

    for o in orders:
        p_label = o["panel"]
        if p_label not in panel_agg:
            p_info = panels.get(p_label, {})
            panel_agg[p_label] = {
                "panel": p_label,
                "balance_usd": p_info.get("balance_usd"),
                "balance_err": p_info.get("balance_err"),
                "db_prev_bal_usd": db_balance_snapshots.get(p_label),
                **_empty_agg(),
            }
        s_key = (p_label, o["service_id"], o["tier"])
        if s_key not in service_agg:
            service_agg[s_key] = {"panel": p_label, "service_id": o["service_id"], "tier": o["tier"], **_empty_agg()}

        eff_status = o["api_status"] or o["db_status"]
        cat = _classify_status(eff_status)
        qty = o["qty"]
        rem = o["api_remains"] if o["api_remains"] is not None else (0 if cat == "Completed" else qty)
        charge = o["api_charge_usd"] if o["api_charge_usd"] is not None else o["db_cost_usd"]
        delivered = max(0, qty - rem) if cat in ("Completed", "Partial") else 0

        for agg in (panel_agg[p_label], service_agg[s_key]):
            agg["orders"] += 1
            agg["ordered_qty"] += qty
            agg["total_charge_usd"] = round(agg["total_charge_usd"] + charge, 4)
            agg["delivered_total"] += delivered
            if o["overlap_flag"]:
                agg["overlap_cnt"] += 1
            if cat == "Completed":
                agg["completed_cnt"] += 1
                agg["completed_qty"] += qty
                agg["completed_delivered"] += delivered
                agg["completed_usd"] = round(agg["completed_usd"] + charge, 4)
            elif cat == "Waiting":
                agg["waiting_cnt"] += 1
                agg["waiting_qty"] += qty
                agg["waiting_remains"] += rem
                agg["waiting_usd"] = round(agg["waiting_usd"] + charge, 4)
            elif cat == "Partial":
                agg["partial_cnt"] += 1
                agg["partial_qty"] += qty
                agg["partial_remains"] += rem
                agg["partial_delivered"] += delivered
                agg["partial_usd"] = round(agg["partial_usd"] + charge, 4)
            elif cat == "Canceled":
                agg["canceled_cnt"] += 1
                agg["canceled_qty"] += qty
                agg["canceled_usd"] = round(agg["canceled_usd"] + charge, 4)
                if o["canceled_charged_flag"]:
                    agg["canceled_charged_cnt"] += 1

        if cat == "Partial":
            support_ids.setdefault(p_label, {"partial": [], "canceled_charged": [], "overlap": []})["partial"].append(o["order_id"])
        if o["canceled_charged_flag"]:
            support_ids.setdefault(p_label, {"partial": [], "canceled_charged": [], "overlap": []})["canceled_charged"].append(o["order_id"])
            canceled_charged.append({"panel": p_label, "service_id": o["service_id"], "order_id": o["order_id"], "charge_usd": charge})
        if o["overlap_flag"]:
            support_ids.setdefault(p_label, {"partial": [], "canceled_charged": [], "overlap": []})["overlap"].append(o["order_id"])
        if o["db_api_mismatch"]:
            mismatches.append({"panel": p_label, "order_id": o["order_id"], "db": o["db_status"], "api": o["api_status"]})
        if o["tier"] in ("30d", "45d") and o["link_type"] == "public":
            public_refill_30d.append({"panel": p_label, "service_id": o["service_id"], "order_id": o["order_id"]})

    for agg in list(panel_agg.values()) + list(service_agg.values()):
        d_tot = agg["delivered_total"]
        agg["avg_1k_usd"] = round((agg["total_charge_usd"] / (d_tot / 1000.0)), 4) if d_tot > 0 else None

    # 6. CSV & JSON fayllarga saqlash (API kalitlarsiz!)
    csv_path = out_dir / f"audit_report_{stamp}.csv"
    json_path = out_dir / f"audit_report_{stamp}.json"
    csv_fields = [
        "panel", "service_id", "tier", "is_premium", "order_id", "created_str", "link_type",
        "qty", "db_cost_usd", "api_charge_usd", "api_start_count", "db_status", "api_status",
        "api_remains", "real_joined", "real_joined_prem", "real_left", "overlap_flag",
        "overlap_reason", "db_api_mismatch", "canceled_charged_flag", "api_error",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=csv_fields)
        w.writeheader()
        for o in orders:
            w.writerow({k: o.get(k) for k in csv_fields})

    # Member-only totals for group reconciliation
    member_completed_delivered = sum(
        (o["qty"] - (o["api_remains"] if o["api_remains"] is not None else 0))
        for o in orders
        if o["tier"] in ("30d", "45d", "20d", "15d", "base_365d") and _classify_status(o["api_status"] or o["db_status"]) in ("Completed", "Partial")
    )
    prem_completed_delivered = sum(
        (o["qty"] - (o["api_remains"] if o["api_remains"] is not None else 0))
        for o in orders
        if o["tier"] in ("30d", "45d", "20d", "15d") and _classify_status(o["api_status"] or o["db_status"]) in ("Completed", "Partial")
    )
    prem_total_charge = round(sum(
        (o["api_charge_usd"] if o["api_charge_usd"] is not None else o["db_cost_usd"])
        for o in orders if o["tier"] in ("30d", "45d", "20d", "15d")
    ), 4)

    summary = {
        "generated_at": now_dt.strftime("%Y-%m-%d %H:%M:%S (Toshkent)"),
        "lookback_hours": lookback_hours,
        "total_orders_audited": len(orders),
        "csv_file": str(csv_path),
        "json_file": str(json_path),
        "group_stats": group_stats,
        "member_completed_delivered": member_completed_delivered,
        "prem_completed_delivered": prem_completed_delivered,
        "prem_total_charge_usd": prem_total_charge,
        "panel_table": sorted(panel_agg.values(), key=lambda x: (-x["total_charge_usd"], -x["orders"])),
        "service_table": sorted(service_agg.values(), key=lambda x: (-x["total_charge_usd"], -x["waiting_remains"])),
        "low_balance_panels_under_2usd": [
            {"panel": p["panel"], "balance_usd": p["balance_usd"]}
            for p in panel_agg.values()
            if p["balance_usd"] is not None and p["balance_usd"] < 2.0 and p["orders"] > 0
        ],
        "api_error_panels": [
            {"panel": p["panel"], "error": p["balance_err"]}
            for p in panels.values() if p["balance_err"]
        ],
        "canceled_charged_orders": canceled_charged,
        "public_link_30d_refill_count": len(public_refill_30d),
        "db_api_mismatch_count": len(mismatches),
        "db_api_mismatch_sample": mismatches[:20],
        "support_ids": support_ids,
    }

    with json_path.open("w", encoding="utf-8") as fh:
        json.dump({"summary": summary, "orders": orders}, fh, ensure_ascii=False, indent=2)

    # Compact lossless chunked stdout dump (<=1500 chars per line, API kalitsiz)
    payload_str = json.dumps(summary, ensure_ascii=False)
    print("===RECON_AUDIT_START===", flush=True)
    for idx in range(0, len(payload_str), 1500):
        print(f"RECON_PART:{payload_str[idx:idx + 1500]}", flush=True)
    print("===RECON_AUDIT_END===", flush=True)
    return summary
