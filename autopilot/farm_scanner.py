import json
import os
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional

# 16 TA FERMA RO'YXATI (API kalitlaringni shu yerga yoki Railway Variables ga FARM_API_KEY_1..16 qilib qo'yasan)
RAW_16_FARMS = [
    {"id": "f01", "name": "1. TgSmmServer",       "url": "https://tgsmmserver.com/api/v2",       "key": os.environ.get("FARM_API_KEY_1", "API_KEY_1")},
    {"id": "f02", "name": "2. TeleSmmPanel",      "url": "https://telesmm-panel.com/api/v2",     "key": os.environ.get("FARM_API_KEY_2", "API_KEY_2")},
    {"id": "f03", "name": "3. TeleSubs",          "url": "https://telesubs.com/api/v2",          "key": os.environ.get("FARM_API_KEY_3", "API_KEY_3")},
    {"id": "f04", "name": "4. SubsStore",         "url": "https://subsstore.com/api/v2",         "key": os.environ.get("FARM_API_KEY_4", "API_KEY_4")},
    {"id": "f05", "name": "5. TelegramReseller",  "url": "https://telegramreseller.com/api/v2",  "key": os.environ.get("FARM_API_KEY_5", "API_KEY_5")},
    {"id": "f06", "name": "6. AdsMember",         "url": "https://adsmember.com/api/v2",         "key": os.environ.get("FARM_API_KEY_6", "API_KEY_6")},
    {"id": "f07", "name": "7. LordOfPanels",      "url": "https://thelordofthepanels.com/api/v2","key": os.environ.get("FARM_API_KEY_7", "API_KEY_7")},
    {"id": "f08", "name": "8. JustAnotherPanel",  "url": "https://justanotherpanel.com/api/v2",  "key": os.environ.get("FARM_API_KEY_8", "API_KEY_8")},
    {"id": "f09", "name": "9. N1Panel",           "url": "https://n1panel.com/api/v2",           "key": os.environ.get("FARM_API_KEY_9", "API_KEY_9")},
    {"id": "f10", "name": "10. SmmFollows",       "url": "https://smmfollows.com/api/v2",        "key": os.environ.get("FARM_API_KEY_10", "API_KEY_10")},
    {"id": "f11", "name": "11. PartnerSocProof",  "url": "https://partner.soc-proof.su/api/v2",  "key": os.environ.get("FARM_API_KEY_11", "API_KEY_11")},
    {"id": "f12", "name": "12. WiqRu",            "url": "https://wiq.ru/api/v2",                "key": os.environ.get("FARM_API_KEY_12", "API_KEY_12")},
    {"id": "f13", "name": "13. FixedMember",      "url": "https://fixedmember.com/api/v2",       "key": os.environ.get("FARM_API_KEY_13", "API_KEY_13")},
    {"id": "f14", "name": "14. SmmPrime",         "url": "https://smmprime.com/api/v2",          "key": os.environ.get("FARM_API_KEY_14", "API_KEY_14")},
    {"id": "f15", "name": "15. SmoService",       "url": "https://smoservice.media/api/v2",      "key": os.environ.get("FARM_API_KEY_15", "API_KEY_15")},
    {"id": "f16", "name": "16. SmmMain",          "url": "https://smmmain.com/api/v2",           "key": os.environ.get("FARM_API_KEY_16", "API_KEY_16")},
]

# Qimmat ($4.00 lik) resellerlarni avtomatik kesadigan narx chegaralari (1K uchun USD)
MAX_RATES_1K = {
    "45d": 1.85,
    "30d": 1.75,
    "20d": 1.45,
    "15d": 1.30,
    "base_365d": 0.65,
    "search_click": 0.95,
    "views": 0.15,
}


def default_farms_json_path() -> str:
    env_path = os.environ.get("AUTOPILOT_FARMS_JSON", "").strip()
    if env_path:
        return env_path
    if Path("/data").exists() and os.access("/data", os.W_OK):
        return "/data/farms_active.json"
    return "data/farms_active.json"


def api_post(url: str, key: str, params: Dict[str, Any], timeout: float = 20.0) -> Any:
    if not url or not key or key.startswith("API_KEY_"):
        return {"error": "API_KEY_KIRITILMAGAN"}
    data = urllib.parse.urlencode({"key": key, **params}).encode("utf-8")
    req = urllib.request.Request(
        url.strip(),
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "Mozilla/5.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {"error": str(exc)}


def classify_service(name: str) -> Optional[tuple[str, int]]:
    low = name.lower()
    if "telegram" not in low and "tg" not in low:
        return None
    if "search" in low or "global" in low:
        return ("search_click", 0)
    if "view" in low or "просмотр" in low:
        return ("views", 0)
    if "premium" in low or "премиум" in low:
        if "45" in low:
            return ("45d", 45)
        if "30" in low:
            return ("30d", 30)
        if "20" in low:
            return ("20d", 20)
        if "15" in low:
            return ("15d", 15)
        return ("30d", 30)
    if ("365" in low or "non drop" in low or "nondrop" in low or "refill" in low) and ("member" in low or "sub" in low or "подпис" in low):
        return ("base_365d", 365)
    return None


def scan_single_farm(farm: Dict[str, str]) -> Dict[str, Any]:
    bal_res = api_post(farm["url"], farm["key"], {"action": "balance"})
    if not isinstance(bal_res, dict) or "balance" not in bal_res:
        err = bal_res.get("error", "Balans olinmadi") if isinstance(bal_res, dict) else "Xato javob"
        return {"farm": farm, "ok": False, "error": err, "balance": 0.0, "matched": []}

    balance = float(bal_res.get("balance", 0.0))
    currency = str(bal_res.get("currency", "USD"))
    srv_res = api_post(farm["url"], farm["key"], {"action": "services"})
    if not isinstance(srv_res, list):
        return {"farm": farm, "ok": False, "error": "Services ro'yxati kelmadi", "balance": balance, "matched": []}

    best_by_tier: Dict[str, Dict[str, Any]] = {}
    for item in srv_res:
        srv_name = str(item.get("name", ""))
        cat = classify_service(srv_name)
        if not cat:
            continue
        tier, dur_days = cat
        try:
            rate = float(item.get("rate", 999.0))
            max_cap = int(float(item.get("max", 100000)))
            min_qty = int(float(item.get("min", 10)))
            sid = int(item.get("service"))
        except Exception:
            continue

        if rate > MAX_RATES_1K[tier] or max_cap < 5000:
            continue

        if tier not in best_by_tier or rate < best_by_tier[tier]["rate_per_1k"]:
            best_by_tier[tier] = {
                "farm_id": f"{farm['id']}_{tier}",
                "parent_farm": farm["id"],
                "name": f"{farm['name']} [{tier}]",
                "api_url": farm["url"],
                "api_key": farm["key"],
                "service_id": sid,
                "service_name": srv_name,
                "tier": tier,
                "duration_days": dur_days,
                "min_qty": min_qty,
                "max_cap_per_link": min(max_cap, 150000),
                "rate_per_1k": rate,
                "enabled": True,
            }

    return {
        "farm": farm,
        "ok": True,
        "balance": balance,
        "currency": currency,
        "matched": list(best_by_tier.values()),
    }


def scan_all_16_farms(output_json: Optional[str] = None) -> str:
    output_json = output_json or default_farms_json_path()
    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(scan_single_farm, f) for f in RAW_16_FARMS]
        for fut in as_completed(futures):
            results.append(fut.result())

    results.sort(key=lambda r: r["farm"]["id"])
    all_slots: List[Dict[str, Any]] = []
    report_lines = ["🔎 16 TA FERMA AVTO-SKANER NATIJASI:"]

    for r in results:
        fname = r["farm"]["name"]
        if not r["ok"]:
            report_lines.append(f"❌ {fname}: Ulanmadi ({r['error']})")
            continue
        matched = r["matched"]
        report_lines.append(f"✅ {fname} | Balans: {r['balance']:.2f} {r.get('currency', 'USD')} | Arzon ID lar: {len(matched)} ta")
        for m in matched:
            report_lines.append(f"   • [{m['tier']}] ID {m['service_id']} — ${m['rate_per_1k']:.3f}/1K (Max: {m['max_cap_per_link']:,}) | {m['service_name'][:45]}")
            all_slots.append(m)

    # Eng arzonlari birinchi navbatda (Priority 1), qimmatroqlari zaxirada (Failover) turadi!
    all_slots.sort(key=lambda x: (x["tier"], x["rate_per_1k"]))

    out_path = Path(output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(all_slots, indent=2, ensure_ascii=False), encoding="utf-8")

    report_lines.append(f"\n💾 Jami {len(all_slots)} ta arzon va sifatli kanal '{output_json}' ga saqlandi (eng arzonlari 1-navbatda, qolganlari ZAXIRA).")
    return "\n".join(report_lines)


if __name__ == "__main__":
    print(scan_all_16_farms())
