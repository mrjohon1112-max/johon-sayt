import json
import math
import os
import random
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from farm_scanner import load_configured_farms, to_usd
from reconciliation_audit import (
    _api_post_ro,
    _classify_status,
    _fetch_statuses_batch,
    _panel_norm_key,
    _ro_connect,
    _safe_float,
    _safe_int,
)

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


def _tg_get_chat_member_ro(token: str, chat_id: str, user_id: int) -> Dict[str, Any]:
    """FAQAT READ-ONLY Telegram getChatMember (429/RetryAfter backoff bilan)."""
    url = f"https://api.telegram.org/bot{token}/getChatMember"
    data = urllib.parse.urlencode({"chat_id": chat_id, "user_id": user_id}).encode("utf-8")
    for attempt in range(4):
        req = urllib.request.Request(url, data=data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                return json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as he:
            body_txt = ""
            try:
                body_txt = he.read().decode("utf-8", errors="replace")
                parsed = json.loads(body_txt)
            except Exception:
                parsed = {}
            if int(getattr(he, "code", 0) or 0) == 429:
                ra = int((parsed.get("parameters") or {}).get("retry_after") or 3)
                time.sleep(min(ra + 0.5, 15.0))
                continue
            return {"ok": False, "error_code": int(getattr(he, "code", 0) or 0), "description": str(parsed.get("description") or body_txt[:80])}
        except Exception as exc:
            if attempt < 2:
                time.sleep(1.5)
                continue
            return {"ok": False, "description": f"{type(exc).__name__}"}
    return {"ok": False, "description": "retry_exhausted"}


def _sample_group(token: str, chat_id: str, user_ids: List[int]) -> Dict[str, Any]:
    in_prem = 0
    in_noprem = 0
    left_kicked = 0
    deleted_cnt = 0
    errors = 0
    status_breakdown: Dict[str, int] = {}

    for uid in user_ids:
        res = _tg_get_chat_member_ro(token, chat_id, uid)
        if not res.get("ok"):
            desc = str(res.get("description") or "").lower()
            if "user not found" in desc or "participant" in desc or "chat_id" in desc:
                left_kicked += 1
                status_breakdown["not_found_as_left"] = status_breakdown.get("not_found_as_left", 0) + 1
            else:
                errors += 1
                status_breakdown["api_err"] = status_breakdown.get("api_err", 0) + 1
            time.sleep(0.12)
            continue

        result = res.get("result") or {}
        st = str(result.get("status") or "").lower()
        user = result.get("user") or {}
        is_prem = bool(user.get("is_premium"))
        fname = str(user.get("first_name") or "").strip()
        is_del = bool(user.get("is_deleted")) or (fname == "" and not user.get("username"))
        status_breakdown[st] = status_breakdown.get(st, 0) + 1

        if st in ("member", "restricted", "administrator", "creator"):
            if is_del:
                deleted_cnt += 1
                left_kicked += 1
            elif is_prem:
                in_prem += 1
            else:
                in_noprem += 1
        else:
            left_kicked += 1
            if is_del:
                deleted_cnt += 1
        time.sleep(0.12)

    valid = in_prem + in_noprem + left_kicked
    return {
        "requested": len(user_ids),
        "valid": valid,
        "errors": errors,
        "in_group_premium": in_prem,
        "in_group_non_premium": in_noprem,
        "left_kicked_deleted": left_kicked,
        "deleted_accounts": deleted_cnt,
        "pct_in_prem": round(100.0 * in_prem / valid, 2) if valid else 0.0,
        "pct_in_noprem": round(100.0 * in_noprem / valid, 2) if valid else 0.0,
        "pct_left_kicked": round(100.0 * left_kicked / valid, 2) if valid else 0.0,
        "status_breakdown": status_breakdown,
    }


def _wilson_ci(k: int, n: int, z: float = 1.96) -> Tuple[float, float]:
    if n <= 0:
        return (0.0, 0.0)
    p = k / n
    denom = 1.0 + z * z / n
    center = (p + z * z / (2.0 * n)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * n)) / n)) / denom
    return (max(0.0, center - half), min(1.0, center + half))


def run_deep_readonly_audit(db_path: str | Path, tg: Any = None, lookback_hours: int = 72) -> Dict[str, Any]:
    now_ts = time.time()
    cutoff_ts = now_ts - lookback_hours * 3600
    now_dt = datetime.now(TASHKENT_TZ)

    token = str(getattr(tg, "token", "") or os.environ.get("BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = str(getattr(tg, "chat_id", "") or os.environ.get("GROUP_CHAT_ID") or os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    live_members = None
    try:
        if tg is not None:
            live_members = tg.get_members()
    except Exception:
        live_members = None

    # === 1. DB ICHKI TEKSHIRUVI (STRICT mode=ro) ===
    db_diag: Dict[str, Any] = {}
    prem_sample_ids: List[int] = []
    reg_sample_ids: List[int] = []
    all_orders_72h: List[Dict[str, Any]] = []

    with _ro_connect(db_path) as conn:
        tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}

        if "user_joins" in tables:
            uj_cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
            sl_cond = "AND COALESCE(star_lost, 0) = 0" if "star_lost" in uj_cols else ""

            tot_rows = _safe_int(conn.execute("SELECT COUNT(*) AS c FROM user_joins").fetchone()["c"])
            uniq_uids = _safe_int(conn.execute("SELECT COUNT(DISTINCT user_id) AS c FROM user_joins").fetchone()["c"])
            db_diag["user_joins_total_rows"] = tot_rows
            db_diag["user_joins_unique_uids"] = uniq_uids
            db_diag["duplicate_user_ids"] = tot_rows - uniq_uids

            active_prem = _safe_int(conn.execute(
                f"SELECT COUNT(*) AS c FROM user_joins WHERE is_premium = 1 AND LOWER(COALESCE(status,'member')) != 'left' {sl_cond}"
            ).fetchone()["c"])
            active_reg = _safe_int(conn.execute(
                "SELECT COUNT(*) AS c FROM user_joins WHERE is_premium = 0 AND LOWER(COALESCE(status,'member')) != 'left'"
            ).fetchone()["c"])
            left_in_uj = _safe_int(conn.execute(
                "SELECT COUNT(*) AS c FROM user_joins WHERE LOWER(COALESCE(status,'member')) = 'left'"
            ).fetchone()["c"])
            db_diag["active_prem_db"] = active_prem
            db_diag["active_reg_db"] = active_reg
            db_diag["active_total_db"] = active_prem + active_reg
            db_diag["left_status_in_user_joins"] = left_in_uj

            # member_leaves da bor, lekin user_joins da hali "faol" turganlar
            if "member_leaves" in tables:
                ml_tot = _safe_int(conn.execute("SELECT COUNT(*) AS c FROM member_leaves").fetchone()["c"])
                ml_uniq = _safe_int(conn.execute("SELECT COUNT(DISTINCT user_id) AS c FROM member_leaves").fetchone()["c"])
                still_active_after_leave = _safe_int(conn.execute(
                    """
                    SELECT COUNT(DISTINCT ml.user_id) AS c
                    FROM member_leaves ml
                    JOIN user_joins uj ON uj.user_id = ml.user_id
                    WHERE LOWER(COALESCE(uj.status, 'member')) != 'left'
                      AND ml.left_ts >= uj.joined_ts
                    """
                ).fetchone()["c"])
                # member_leaves dagi status/reason lar bo'lsa
                ml_cols = {c["name"] for c in conn.execute("PRAGMA table_info(member_leaves)").fetchall()}
                db_diag["member_leaves_total"] = ml_tot
                db_diag["member_leaves_unique_uids"] = ml_uniq
                db_diag["in_member_leaves_but_active_in_uj"] = still_active_after_leave
                db_diag["member_leaves_columns"] = sorted(ml_cols)

                # Bo'sh vaqt oralig'i (gap > 60 daqiqa) oxirgi 72 soatda
                ml_ts = [float(r["left_ts"]) for r in conn.execute(
                    "SELECT left_ts FROM member_leaves WHERE left_ts >= ? ORDER BY left_ts ASC", (cutoff_ts,)
                ).fetchall()]
                ml_gaps = []
                for i in range(1, len(ml_ts)):
                    diff_m = (ml_ts[i] - ml_ts[i - 1]) / 60.0
                    if diff_m >= 60.0:
                        ml_gaps.append({
                            "from": datetime.fromtimestamp(ml_ts[i - 1], tz=TASHKENT_TZ).strftime("%m-%d %H:%M"),
                            "to": datetime.fromtimestamp(ml_ts[i], tz=TASHKENT_TZ).strftime("%m-%d %H:%M"),
                            "minutes": round(diff_m, 1),
                        })
                db_diag["member_leaves_gaps_gt_60m_72h"] = ml_gaps[:10]

            # user_joins dagi > 60 daqiqalik bo'sh vaqt oraliqlari (72h)
            uj_ts = [float(r["joined_ts"]) for r in conn.execute(
                "SELECT joined_ts FROM user_joins WHERE joined_ts >= ? ORDER BY joined_ts ASC", (cutoff_ts,)
            ).fetchall()]
            uj_gaps = []
            for i in range(1, len(uj_ts)):
                diff_m = (uj_ts[i] - uj_ts[i - 1]) / 60.0
                if diff_m >= 60.0:
                    uj_gaps.append({
                        "from": datetime.fromtimestamp(uj_ts[i - 1], tz=TASHKENT_TZ).strftime("%m-%d %H:%M"),
                        "to": datetime.fromtimestamp(uj_ts[i], tz=TASHKENT_TZ).strftime("%m-%d %H:%M"),
                        "minutes": round(diff_m, 1),
                    })
            db_diag["user_joins_gaps_gt_60m_72h"] = uj_gaps[:10]

            # raid_events da kick/ban/JoinRemoveBot izlari bormi
            if "raid_events" in tables:
                re_rows = conn.execute(
                    "SELECT event_type, COUNT(*) AS c FROM raid_events GROUP BY event_type"
                ).fetchall()
                db_diag["raid_events_summary"] = {str(r["event_type"]): _safe_int(r["c"]) for r in re_rows}
                jrb_cnt = _safe_int(conn.execute(
                    "SELECT COUNT(*) AS c FROM raid_events WHERE LOWER(detail) LIKE '%joinremove%' OR LOWER(detail) LIKE '%kick%' OR LOWER(detail) LIKE '%ban%'"
                ).fetchone()["c"])
                db_diag["raid_events_kick_ban_mentions"] = jrb_cnt

            # Tasodifiy 400 ta faol Premium va 200 ta faol oddiy user_id tanlash
            prem_rows = conn.execute(
                f"SELECT user_id FROM user_joins WHERE is_premium = 1 AND LOWER(COALESCE(status,'member')) != 'left' {sl_cond} ORDER BY RANDOM() LIMIT 400"
            ).fetchall()
            reg_rows = conn.execute(
                "SELECT user_id FROM user_joins WHERE is_premium = 0 AND LOWER(COALESCE(status,'member')) != 'left' ORDER BY RANDOM() LIMIT 200"
            ).fetchall()
            prem_sample_ids = [int(r["user_id"]) for r in prem_rows]
            reg_sample_ids = [int(r["user_id"]) for r in reg_rows]

        # 2 & 3-vazifalar uchun: oxirgi 72h + barcha ochiq failover_orders
        if "failover_orders" in tables:
            for r in conn.execute(
                """
                SELECT farm_name, service_id, tier, order_id, quantity, cost_usd, status, sent_ts, sent_tashkent
                FROM failover_orders
                WHERE sent_ts >= ? OR LOWER(status) NOT IN ('completed', 'canceled', 'refunded')
                ORDER BY sent_ts ASC
                """,
                (cutoff_ts,),
            ).fetchall():
                all_orders_72h.append({
                    "panel": _panel_norm_key(str(r["farm_name"])),
                    "service_id": _safe_int(r["service_id"]),
                    "tier": str(r["tier"] or ""),
                    "order_id": str(r["order_id"] or "").strip(),
                    "qty": _safe_int(r["quantity"]),
                    "db_cost_usd": round(_safe_float(r["cost_usd"]), 4),
                    "db_status": str(r["status"] or ""),
                    "created_str": str(r["sent_tashkent"] or ""),
                })

    # === 2. XAVFSIZ getChatMember NAMUNA TEKSHIRUVI (400 Premium + 200 Oddiy) ===
    prem_sample = _sample_group(token, chat_id, prem_sample_ids) if (token and chat_id and prem_sample_ids) else {"error": "MAVJUD EMAS"}
    reg_sample = _sample_group(token, chat_id, reg_sample_ids) if (token and chat_id and reg_sample_ids) else {"error": "MAVJUD EMAS"}

    # 95% Wilson CI orqali 105,501 ichidagi taxminiy REAL jonli yulduzli Premium soni
    est_real_prem: Dict[str, Any] = {}
    if prem_sample.get("valid", 0) > 0 and reg_sample.get("valid", 0) > 0:
        n_p = db_diag.get("active_prem_db", 0)
        n_r = db_diag.get("active_reg_db", 0)
        p_lo, p_hi = _wilson_ci(prem_sample["in_group_premium"], prem_sample["valid"])
        r_lo, r_hi = _wilson_ci(reg_sample["in_group_premium"], reg_sample["valid"])
        p_mid = prem_sample["in_group_premium"] / prem_sample["valid"]
        r_mid = reg_sample["in_group_premium"] / reg_sample["valid"]
        est_mid = int(round(n_p * p_mid + n_r * r_mid))
        est_min = int(round(n_p * p_lo + n_r * r_lo))
        est_max = int(round(n_p * p_hi + n_r * r_hi))
        # Guruhdagi jami tirik a'zolar (sampling bo'yicha)
        alive_p = (prem_sample["in_group_premium"] + prem_sample["in_group_non_premium"]) / prem_sample["valid"]
        alive_r = (reg_sample["in_group_premium"] + reg_sample["in_group_non_premium"]) / reg_sample["valid"]
        est_alive_from_db = int(round(n_p * alive_p + n_r * alive_r))
        est_real_prem = {
            "point_estimate": est_mid,
            "min_95ci": est_min,
            "max_95ci": est_max,
            "est_alive_members_from_db": est_alive_from_db,
            "live_members_telegram": live_members,
        }

    # === 3. 1xPanel & IgProvider WAITING + 31 TA DB vs API MISMATCH (READ-ONLY action=status) ===
    panel_creds: Dict[str, Dict[str, str]] = {}
    for f in load_configured_farms():
        key = str(f.get("key") or "")
        url = str(f.get("url") or "")
        if url and key and not key.startswith("API_KEY_"):
            panel_creds[_panel_norm_key(f["name"], url)] = {"url": url, "key": key}

    by_panel: Dict[str, List[Dict[str, Any]]] = {}
    for o in all_orders_72h:
        by_panel.setdefault(o["panel"], []).append(o)

    waiting_1x: List[Dict[str, Any]] = []
    waiting_ig: List[Dict[str, Any]] = []
    mismatches_31: List[Dict[str, Any]] = []

    for p_label, p_orders in by_panel.items():
        cred = panel_creds.get(p_label)
        if not cred:
            continue
        bal_res = _api_post_ro(cred["url"], cred["key"], {"action": "balance"}, 15.0)
        curr = str(bal_res.get("currency") or "USD").upper() if isinstance(bal_res, dict) else "USD"
        st_map, _ = _fetch_statuses_batch(cred["url"], cred["key"], [x["order_id"] for x in p_orders])
        for o in p_orders:
            sr = st_map.get(o["order_id"])
            if not isinstance(sr, dict) or "status" not in sr:
                continue
            api_st = str(sr.get("status") or "")
            rem = _safe_int(sr.get("remains"))
            chg = round(to_usd(_safe_float(sr.get("charge")), curr), 4) if sr.get("charge") is not None else o["db_cost_usd"]
            cat = _classify_status(api_st)
            if p_label == "1xPanel" and cat == "Waiting":
                waiting_1x.append({
                    "order_id": o["order_id"],
                    "service_id": o["service_id"],
                    "tier": o["tier"],
                    "qty": o["qty"],
                    "remains": rem,
                    "status": api_st,
                    "created": o["created_str"],
                    "charge_usd": chg,
                })
            if p_label == "IgProvider" and cat == "Waiting":
                waiting_ig.append({
                    "order_id": o["order_id"],
                    "service_id": o["service_id"],
                    "tier": o["tier"],
                    "qty": o["qty"],
                    "remains": rem,
                    "status": api_st,
                    "created": o["created_str"],
                    "charge_usd": chg,
                })
            if _classify_status(api_st) != _classify_status(o["db_status"]):
                mismatches_31.append({
                    "panel": p_label,
                    "service_id": o["service_id"],
                    "order_id": o["order_id"],
                    "db_status": o["db_status"],
                    "api_status": api_st,
                    "qty": o["qty"],
                    "remains": rem,
                    "charge_usd": chg,
                })

    result = {
        "generated_at": now_dt.strftime("%Y-%m-%d %H:%M:%S (Toshkent)"),
        "live_members": live_members,
        "db_diag": db_diag,
        "prem_sample_400": prem_sample,
        "reg_sample_200": reg_sample,
        "est_real_prem": est_real_prem,
        "waiting_1x": waiting_1x,
        "waiting_ig": waiting_ig,
        "mismatches": mismatches_31,
    }

    payload = json.dumps(result, ensure_ascii=False)
    print("===DEEP_RO_AUDIT_START===", flush=True)
    for i in range(0, len(payload), 1500):
        print(f"DEEP_PART:{payload[i:i + 1500]}", flush=True)
    print("===DEEP_RO_AUDIT_END===", flush=True)
    return result
