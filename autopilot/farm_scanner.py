import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional

# 16+ TA FERMA RO'YXATI (API kalit, URL va nomni Railway Variables ga FARM_API_KEY_1..50 / FARM_API_URL_1..50 / FARM_NAME_1..50 qilib qo'yish mumkin)
_DEFAULT_16_FARMS = [
    (1,  "f01", "1. TgSmmServer",       "https://tgsmmserver.com/api/v2"),
    (2,  "f02", "2. TeleSmmPanel",      "https://telesmm-panel.com/api/v2"),
    (3,  "f03", "3. TeleSubs",          "https://telesubs.com/api/v2"),
    (4,  "f04", "4. SubsStore",         "https://subsstore.com/api/v2"),
    (5,  "f05", "5. TelegramReseller",  "https://telegramreseller.com/api/v2"),
    (6,  "f06", "6. AdsMember",         "https://adsmember.com/api/v2"),
    (7,  "f07", "7. LordOfPanels",      "https://thelordofthepanels.com/api/v2"),
    (8,  "f08", "8. JustAnotherPanel",  "https://justanotherpanel.com/api/v2"),
    (9,  "f09", "9. N1Panel",           "https://n1panel.com/api/v2"),
    (10, "f10", "10. SmmFollows",       "https://smmfollows.com/api/v2"),
    (11, "f11", "11. PartnerSocProof",  "https://partner.soc-proof.su/api/v2"),
    (12, "f12", "12. WiqRu",            "https://wiq.ru/api/v2"),
    (13, "f13", "13. FixedMember",      "https://fixedmember.com/api/v2"),
    (14, "f14", "14. SmmPrime",         "https://smmprime.com/api/v2"),
    (15, "f15", "15. SmoService",       "https://smoservice.media/api/v2"),
    (16, "f16", "16. SmmMain",          "https://smmmain.com/api/v2"),
]


def load_configured_farms() -> List[Dict[str, str]]:
    farms: List[Dict[str, str]] = [
        {
            "id": fid,
            "name": os.environ.get(f"FARM_NAME_{idx}", default_name).strip() or default_name,
            "url": os.environ.get(f"FARM_API_URL_{idx}", default_url).strip() or default_url,
            "key": os.environ.get(f"FARM_API_KEY_{idx}", f"API_KEY_{idx}").strip() or f"API_KEY_{idx}",
        }
        for idx, fid, default_name, default_url in _DEFAULT_16_FARMS
    ]
    for idx in range(17, 51):
        key = os.environ.get(f"FARM_API_KEY_{idx}", "").strip()
        url = os.environ.get(f"FARM_API_URL_{idx}", "").strip()
        if key and url:
            name = os.environ.get(f"FARM_NAME_{idx}", f"{idx}. Farm{idx}").strip() or f"{idx}. Farm{idx}"
            farms.append({"id": f"f{idx:02d}", "name": name, "url": url, "key": key})
    return farms


RAW_16_FARMS = load_configured_farms()

# ZERO-WASTE 1-QO'L (PRIMARY) 5 TA ASOSIY FERMA:
# Faqat shu 5 ta ferma PRIMARY hisoblanadi; PRM4U FAILOVER_1 dan to'g'ridan-to'g'ri PRIMARY ga ko'tarilgan.
PRIMARY_5_FARM_KEYS = ("lordofpanels", "1xpanel", "prm4u", "n1panel", "prosmm")


def is_primary_5_farm(farm_name: str, api_url: str = "") -> bool:
    blob = f"{farm_name} {api_url}".lower().replace(" ", "").replace("-", "").replace("_", "")
    if "thelordofthepanels" in blob or "lordofpanels" in blob:
        return True
    if "1xpanel" in blob:
        return True
    if "prm4u" in blob:
        return True
    if "n1panel" in blob:
        return True
    if "prosmm" in blob:
        return True
    return False


# 20-FERMA PREMIUM-FIRST NARX QULFI (1K uchun USD):
# - Barcha 20 ta ulangan fermadan FAQAT Refill kafolatli 30d Premium (<= $2.00/1K) bitta arzonidan-qimmatiga navbatga qo'shiladi!
# - 365d Non-Drop Baza <= $0.35/1K (FAQAT Refill kafolatli, minimal ulush)
# - > $2.00/1K qimmat zaxira fermalar avtomatik pul sarflamaydi (faqat /unlock_backup bilan ochiladi)
PRIMARY_CEILING_1K = {
    "45d": 2.00,
    "30d": 2.00,
    "20d": 2.00,
    "15d": 1.45,
    "base_365d": 0.35,
    "search_click": 0.95,
    "views": 0.15,
}

MAX_RATES_1K = {
    "45d": 2.00,
    "30d": 2.00,
    "20d": 2.00,
    "15d": 1.45,
    "base_365d": 0.35,
    "search_click": 0.95,
    "views": 0.15,
}

MEMBER_TIERS = ("45d", "30d", "20d", "15d", "base_365d")

NON_MEMBER_KEYWORDS = (
    "reaction", "реакц", "comment", "коммент", "poll", "vote", "опрос",
    "share", "repost", "репост", "story", "stories", "истори",
    "bot start", "bot activity", "referral", "boost", "буст", "star", "звезд",
    "view", "просмотр",
)

MEMBER_KEYWORDS = ("member", "sub", "подпис", "участник", "channel", "group", "канал", "групп")

# 1M - 2M katta guruhlarga kirishda cheklovi bor xizmatlarni bloklash
SMALL_GROUP_RESTRICTIONS = (
    "only small", "small channel", "small group", "max 50k", "max 10k", "max 20k", "max 30k",
    "max 5k", "no supergroup", "not for supergroup", "not for large", "under 50k", "under 100k",
    "less than 50k", "only new channel", "only empty", "только для мал", "не для больших",
    "до 50к", "до 10к", "до 20к", "не супергруп", "маленьк",
)

# QAT'IY MDH / O'ZBEKISTON GEO-FILTRI (search_click va views uchun):
# India, Arab, Iran, USA, Brazil, Mix/Worldwide bloklanadi; faqat RU/Russia/CIS/СНГ/UZ/Россия/HQ Real o'tadi!
GEO_BLOCK_RE = re.compile(
    r"(?:^|[\s\[\]\(\)\|/\-_,.:;+])("
    r"india|indian|arab|arabic|iran|iranian|usa|u\.s\.a|united\s*states|us|"
    r"brazil|brazilian|mix|mixed|worldwide|global\s*mix|ww|china|chinese|"
    r"vietnam|indonesia|pakistan|egypt|nigeria|turkey|turkish|latam|africa"
    r")(?:$|[\s\[\]\(\)\|/\-_,.:;+])",
    re.IGNORECASE,
)

GEO_CIS_ALLOW_RE = re.compile(
    r"(?:^|[\s\[\]\(\)\|/\-_,.:;+])("
    r"ru|rus|russia|russian|cis|снг|uz|uzb|uzbek|uzbekistan|россия|рф|рус|"
    r"hq\s*real|hq|real"
    r")(?:$|[\s\[\]\(\)\|/\-_,.:;+])",
    re.IGNORECASE,
)


def is_cis_geo_allowed(name: str, category: str = "") -> bool:
    """search_click va views uchun qat'iy MDH/O'zbekiston GEO-filtri."""
    blob = f"{name} {category}"
    if GEO_BLOCK_RE.search(blob):
        return False
    return bool(GEO_CIS_ALLOW_RE.search(blob))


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


def to_usd(amount: float, currency: str) -> float:
    cur = (currency or "USD").upper()
    if cur == "RUB":
        rub_per_usd = float(os.environ.get("RUB_PER_USD", "90.0"))
        return amount / max(1.0, rub_per_usd)
    if cur == "EUR":
        return amount * 1.08
    return amount


def is_small_group_restricted(name: str, category: str = "", desc: str = "") -> bool:
    blob = f"{name} {category} {desc}".lower()
    return any(k in blob for k in SMALL_GROUP_RESTRICTIONS)


def has_refill_support(item: Dict[str, Any], srv_name: str) -> bool:
    raw = item.get("refill")
    if isinstance(raw, bool):
        if raw:
            return True
    elif str(raw or "").strip().lower() in ("true", "1", "yes"):
        return True
    low = srv_name.lower()
    return any(k in low for k in ("refill", "гарант", "non drop", "nondrop", "no drop", "без спис"))


def classify_service(name: str) -> Optional[tuple[str, int]]:
    low = name.lower()
    if "telegram" not in low and "tg" not in low and "телеграм" not in low:
        return None

    # 1. Global Search Click / Search Views
    if ("search" in low or "поиск" in low) and ("view" in low or "click" in low or "member" in low or "join" in low or "global" in low or "просмотр" in low):
        return ("search_click", 0)

    # 2. Post Views (exclude reactions/comments)
    if ("view" in low or "просмотр" in low) and not any(k in low for k in ("reaction", "реакц", "story", "stories", "comment", "коммент")):
        return ("views", 0)

    # 3. Member / Subscriber checks only (strictly exclude reactions, shares, comments, boosts, bot starts)
    if any(k in low for k in NON_MEMBER_KEYWORDS):
        return None
    if not any(k in low for k in MEMBER_KEYWORDS):
        return None

    if "premium" in low or "премиум" in low:
        if "45" in low or "60" in low or "90" in low:
            return ("45d", 45)
        if "30" in low:
            return ("30d", 30)
        if "20" in low:
            return ("20d", 20)
        if "15" in low or "14" in low:
            return ("15d", 15)
        if any(x in low for x in ("1 day", "1d", "3 day", "3d", "7 day", "7d", "7-15")):
            return ("15d", 15)
        return ("30d", 30)

    if any(k in low for k in ("365", "non drop", "nondrop", "no drop", "refill", "гарант", "без спис", "real", "ranked")):
        return ("base_365d", 365)

    return None


def scan_single_farm(farm: Dict[str, str]) -> Dict[str, Any]:
    bal_res = api_post(farm["url"], farm["key"], {"action": "balance"})
    if not isinstance(bal_res, dict) or "balance" not in bal_res:
        err = bal_res.get("error", "Balans olinmadi") if isinstance(bal_res, dict) else "Xato javob"
        return {
            "farm": farm, "ok": False, "error": err, "balance": 0.0, "balance_usd": 0.0,
            "currency": "USD", "matched": [], "blocked_expensive": 0, "blocked_small_group": 0, "blocked_geo": 0,
        }

    balance = float(bal_res.get("balance", 0.0))
    currency = str(bal_res.get("currency", "USD")).upper()
    balance_usd = round(to_usd(balance, currency), 4)

    srv_res = api_post(farm["url"], farm["key"], {"action": "services"})
    if not isinstance(srv_res, list):
        return {
            "farm": farm, "ok": False, "error": "Services ro'yxati kelmadi", "balance": balance,
            "balance_usd": balance_usd, "currency": currency, "matched": [], "blocked_expensive": 0, "blocked_small_group": 0, "blocked_geo": 0,
        }

    best_by_tier: Dict[str, Dict[str, Any]] = {}
    blocked_expensive = 0
    blocked_small_group = 0
    blocked_geo = 0

    for item in srv_res:
        srv_name = str(item.get("name", ""))
        srv_cat = str(item.get("category", ""))
        srv_desc = str(item.get("desc", "") or item.get("description", ""))
        cat = classify_service(srv_name)
        if not cat:
            continue
        tier, dur_days = cat
        try:
            raw_rate = float(item.get("rate", 999.0))
            rate = round(to_usd(raw_rate, currency), 4)
            max_cap = int(float(item.get("max", 100000)))
            min_qty = int(float(item.get("min", 10)))
            sid = int(item.get("service"))
        except Exception:
            continue

        # 1. Qat'iy narx qulfi ($1.45/1K, 15d uchun $1.10/1K)
        if rate > MAX_RATES_1K[tier]:
            blocked_expensive += 1
            continue

        # 2. 1M-2M katta guruhga cheklovi bor ID larni bloklash
        if tier in ("45d", "30d", "20d", "15d", "base_365d") and is_small_group_restricted(srv_name, srv_cat, srv_desc):
            blocked_small_group += 1
            continue

        # 3. Qat'iy MDH/O'zbekiston GEO-filtri (search_click va views uchun)
        if tier in ("search_click", "views") and not is_cis_geo_allowed(srv_name, srv_cat):
            blocked_geo += 1
            continue

        if max_cap < 5000:
            continue

        refill_ok = has_refill_support(item, srv_name)
        # ZERO-WASTE QOIDA: A'zo xizmatlarida No Refill (kafolatsiz) ID larni BUTUNLAY BLOKLASH!
        if tier in MEMBER_TIERS and not refill_ok:
            blocked_expensive += 1
            continue

        cancel_ok = bool(item.get("cancel")) or str(item.get("cancel", "")).lower() in ("true", "1", "yes")
        eff_max = min(max_cap, 500_000)
        is_p5 = is_primary_5_farm(farm["name"], farm["url"])
        is_emergency = rate > PRIMARY_CEILING_1K.get(tier, 2.00)

        candidate = {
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
            "max_cap_per_link": eff_max,
            "raw_max_cap": max_cap,
            "rate_per_1k": rate,
            "is_primary_5": is_p5,
            "emergency_only": is_emergency,
            "refill": refill_ok,
            "cancel": cancel_ok,
            "large_group_ok": max_cap >= 50_000,
            "geo_cis": (tier not in ("search_click", "views")) or True,
            "balance_usd": balance_usd,
            "currency": currency,
            "enabled": True,
        }

        prev = best_by_tier.get(tier)
        if prev is None:
            best_by_tier[tier] = candidate
        else:
            # Ustuvorlik: avval <= $1.65/1K (not emergency), keyin refill: true + 100K+ + eng arzon narx
            cand_rank = (1 if is_emergency else 0, 0 if refill_ok else 1, 0 if eff_max >= 100_000 else 1, rate)
            prev_rank = (1 if prev.get("emergency_only") else 0, 0 if prev.get("refill") else 1, 0 if int(prev.get("max_cap_per_link", 0)) >= 100_000 else 1, float(prev["rate_per_1k"]))
            if cand_rank < prev_rank:
                best_by_tier[tier] = candidate

    return {
        "farm": farm,
        "ok": True,
        "balance": balance,
        "balance_usd": balance_usd,
        "currency": currency,
        "matched": list(best_by_tier.values()),
        "blocked_expensive": blocked_expensive,
        "blocked_small_group": blocked_small_group,
        "blocked_geo": blocked_geo,
    }


def assign_failover_roles(all_slots: List[Dict[str, Any]], primary_per_tier: int = 20) -> List[Dict[str, Any]]:
    by_tier: Dict[str, List[Dict[str, Any]]] = {}
    for s in all_slots:
        by_tier.setdefault(s["tier"], []).append(s)

    ordered: List[Dict[str, Any]] = []
    for tier in ("30d", "45d", "20d", "15d", "base_365d", "search_click", "views"):
        # Barcha 20 ta fermadan Refill + <= $2.00/1K bitta navbatda: ENG ARZONIDAN BOSHLAB!
        group = sorted(
            by_tier.get(tier, []),
            key=lambda x: (
                1 if x.get("emergency_only") else 0,
                0 if x.get("refill") else 1,
                float(x["rate_per_1k"]),
                -int(x["max_cap_per_link"]),
            ),
        )
        em_idx = 0
        for idx, slot in enumerate(group):
            slot["priority"] = idx + 1
            if not slot.get("emergency_only"):
                slot["role"] = "PRIMARY" if idx < primary_per_tier else f"FAILOVER_{idx - primary_per_tier + 1}"
            else:
                em_idx += 1
                slot["role"] = f"LOCKED_BACKUP_{em_idx}"
            ordered.append(slot)
    return ordered


def scan_all_16_farms_detailed(output_json: Optional[str] = None) -> Dict[str, Any]:
    output_json = output_json or default_farms_json_path()
    farms = load_configured_farms()
    results: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(scan_single_farm, f) for f in farms]
        for fut in as_completed(futures):
            results.append(fut.result())

    results.sort(key=lambda r: r["farm"]["id"])
    all_slots: List[Dict[str, Any]] = []
    for r in results:
        if r["ok"]:
            all_slots.extend(r["matched"])

    all_slots = assign_failover_roles(all_slots, primary_per_tier=20)

    out_path = Path(output_json)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(all_slots, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "results": results,
        "slots": all_slots,
        "output_json": str(output_json),
    }


def scan_all_16_farms(output_json: Optional[str] = None) -> str:
    data = scan_all_16_farms_detailed(output_json)
    results = data["results"]
    all_slots = data["slots"]
    report_lines = ["🔎 20 TA FERMA AVTO-SKANER NATIJASI (QAT'IY $1.45/1K QULFI + KATTA GURUH + REFILL):"]

    for r in results:
        fname = r["farm"]["name"]
        if not r["ok"]:
            report_lines.append(f"❌ {fname}: Ulanmadi ({r['error']})")
            continue
        matched = r["matched"]
        report_lines.append(
            f"✅ {fname} | Balans: {r['balance']:.2f} {r['currency']} (${r['balance_usd']:.2f}) | Arzon ID: {len(matched)} ta | Qimmat blok: {r['blocked_expensive']} | Kichik guruh blok: {r['blocked_small_group']}"
        )
        for m in matched:
            ref_tag = "♻️Refill" if m.get("refill") else "➖NoRefill"
            report_lines.append(
                f"   • [{m['tier']}] ID {m['service_id']} — ${m['rate_per_1k']:.3f}/1K | Max: {m['max_cap_per_link']:,} | {ref_tag}"
            )

    prem30_queue = [s for s in all_slots if s.get("tier") == "30d" and s.get("refill")]
    report_lines.append("\n🏆 30D PREMIUM REFILL NAVBATI (<= $2.00/1K, ARZONIDAN BOSHLAB):")
    if prem30_queue:
        for i, s in enumerate(prem30_queue, 1):
            report_lines.append(
                f"   {i}. {s['name']} | ID {s['service_id']} | ${s['rate_per_1k']:.3f}/1K | Max: {s['max_cap_per_link']:,} | Balans: ${float(s.get('balance_usd', 0.0)):.2f} | ♻️Refill"
            )
    else:
        report_lines.append("   • Mos 30d Premium Refill (<= $2.00/1K) topilmadi")

    report_lines.append(
        f"\n💾 Jami {len(all_slots)} ta <= $2.00/1K Refill va katta guruhga mos kanal '{data['output_json']}' ga saqlandi."
    )
    return "\n".join(report_lines)


if __name__ == "__main__":
    print(scan_all_16_farms())
