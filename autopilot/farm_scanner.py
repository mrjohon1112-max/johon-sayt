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
    for idx in range(17, 101):
        key = os.environ.get(f"FARM_API_KEY_{idx}", "").strip()
        url = os.environ.get(f"FARM_API_URL_{idx}", "").strip()
        if key and url:
            name = os.environ.get(f"FARM_NAME_{idx}", f"{idx}. Farm{idx}").strip() or f"{idx}. Farm{idx}"
            farms.append({"id": f"f{idx:02d}", "name": name, "url": url, "key": key})
    return farms


RAW_16_FARMS = load_configured_farms()

# ASOSIY 6 TA FERMA (<= $2.00/1K, jami 440K sig'im, YOQILGAN):
# 1. LordOfPanels (ID 3938, $1.055, Max 100K)
# 2. 1xPanel (ID 566 $1.40 Max 20K + ID 750 $1.79 Max 150K)
# 3. SnmSpeedPanel (ID 2096, $1.40, Max 30K)
# 4. MrSmm (ID 2654, $1.573, Max 20K)
# 5. NiceSmmPanel (ID 224 / 22161, $1.61, Max 20K)
# 6. N1Panel (ID 3662, $1.87, Max 100K)
PRIMARY_5_FARM_KEYS = ("lordofpanels", "1xpanel", "snmspeedpanel", "mrsmm", "nicesmmpanel", "n1panel", "smmcloud", "caspersmm", "igprovider", "growfollows", "smmpanelking")

# Aniq pin qilingan ASOSIY 30d+ haqiqiy Premium ID'lar (< $1.80/1K + GrowFollows #2941)
# DIQQAT:
# - LordOfPanels ID 3938, N1Panel ID 3662, SmmCloud ID 8809, IgProvider ID 5125 bloklandi
# - SmmDevil ID 744 ($0.427) KARANTIN / TEST_ONLY zaxirasida qoladi
# - >= $1.80 mayda (<50K) xizmatlar (1xPanel #787/#814/#239, SnmSpeedPanel #1845/#1824, SMMPanelKing #7751) olib tashlandi
PINNED_PRIMARY_30D: Dict[str, List[int]] = {
    "growfollows": [2941],
    "igprovider": [2950],
    "1xpanel": [566, 949, 767, 750],
    "snmspeedpanel": [2096],
    "smmcloud": [9225],
    "mrsmm": [2654],
    "nicesmmpanel": [224, 22161],
    "caspersmm": [24366, 24513],
}

# ZAXIRA / NITRO REJIM (HOZIRCHA QULFLANGAN — faqat /unlock_backup bilan 200K+/500K-900K uchun ochiladi)
# (domain substring -> [explicit service_ids] yoki [] bo'lsa <= $4.00 eng arzon 30d Refill olinadi)
PINNED_NITRO_30D: Dict[str, List[int]] = {
    "bayievi": [4003],
    "smmserver": [3470],
    "smmtgpro": [],
    "igprovider": [5126, 5128],
    "growfollows": [2942, 2943],
    "smmslate": [1560],
    "prosmm": [],
    "morethanpanel": [],
    "smmpanelone": [10755, 22055],
    "spiderpanel": [],
    "smmengineer": [24962],
    "headsmm": [6810],
    "smmdevil": [2228],
    "telesmmpanel": [758],
    "smmprovider": [12838, 12806, 12467, 12839, 12840],
    "smmstone": [11614, 13178],
    "telegramsmm": [1571],
    "telegramboost": [2387, 11846, 11978, 12035],
    "smmcloud": [10025],
    "motherpannel": [8535],
    "snmspeedpanel": [1590],
    "globalsmm": [1502],
    "smmpanelking": [12863, 7749, 12200, 12864, 1138, 12761, 855, 12859, 8887, 1376, 13078, 13079],
}

# Faqat 100-500 talik MICRO-TEST uchun ajratilgan anomal arzon ID'lar (ASOSIY OQIMGA KIRMAYDI!)
PINNED_TEST_ONLY_30D: Dict[str, List[int]] = {
    "headsmm": [6796, 6798, 6809],
    "smmdevil": [744],
}

# Butunlay bloklangan ID'lar (na asosiy, na nitro, na test)
BLOCKED_SERVICE_IDS: Dict[str, set] = {
    "thelordofthepanels": {3938},
    "lordofpanels": {3938},
    "igprovider": {5125},
    "n1panel": {3662},
    "smmcloud": {8809},
    "bayievi": {4003},
    "1xpanel": {14121},
    "motherpannel": {8417},
    "nicesmmpanel": {24149, 20700},
    "caspersmm": {24679, 24707, 24683, 24711, 24687, 24680},
    "smmpanelking": {11882, 8452, 12562, 12563, 12564, 12565, 7612},
}


def _farm_domain_key(farm_name: str, api_url: str = "") -> str:
    return f"{farm_name} {api_url}".lower().replace(" ", "").replace("-", "").replace("_", "")


def is_primary_5_farm(farm_name: str, api_url: str = "") -> bool:
    blob = _farm_domain_key(farm_name, api_url)
    for k in ("thelordofthepanels", "lordofpanels", "1xpanel", "snmspeedpanel", "mrsmm", "nicesmmpanel", "n1panel", "smmcloud", "caspersmm", "igprovider"):
        if k in blob:
            return True
    return False


# 28-FERMA PREMIUM-FIRST NARX QULFI (1K uchun USD):
# - ASOSIY (PRIMARY): faqat <= $2.00/1K Refill 30d Premium
# - O'RTA NITRO (MID_NITRO): $2.01 - $2.80/1K (SMMProvider 12806/12838/12467, TelegramBoost 2387 va b.)
# - TO'LIQ NITRO (FULL_NITRO): $2.81 - $4.00/1K (SMMProvider 12839/12840, TelegramSMM, TelegramBoost, SmmStone va b.)
MID_NITRO_MAX_1K = 2.80
FULL_NITRO_MAX_1K = 4.00


def classify_nitro_tier(rate_per_1k: float, emergency_only: bool = False) -> str:
    rate = float(rate_per_1k or 0.0)
    if not emergency_only and rate <= 2.00:
        return "PRIMARY"
    if rate <= MID_NITRO_MAX_1K:
        return "MID_NITRO"
    return "FULL_NITRO"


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
    "45d": 4.00,
    "30d": 4.00,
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
    if cur == "INR":
        inr_per_usd = float(os.environ.get("INR_PER_USD", "85.0"))
        return amount / max(1.0, inr_per_usd)
    if cur == "TRY":
        return amount / 35.0
    if cur == "BRL":
        return amount / 5.8
    if cur == "UAH":
        return amount / 41.5
    if cur == "KZT":
        return amount / 500.0
    if cur == "EUR":
        return amount * 1.08
    if cur == "GBP":
        return amount * 1.27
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


# QAT'IY HAQIQIY TELEGRAM PREMIUM FILTRI:
# "[Premium Quality]" / "Premium Quality" / "High Quality" kabi oddiy a'zo marketing so'zlarini
# haqiqiy Telegram Premium (yulduzchali) dan qat'iy ajratadi!
FAKE_PREMIUM_QUALITY_RE = re.compile(
    r"(\[\s*premium\s+quality\s*\]|premium\s+quality|high\s+quality|real\s+quality|best\s+quality|super\s+quality|ultra\s+quality|hq\s+quality)",
    re.IGNORECASE,
)

EXPLICIT_REAL_PREMIUM_RE = re.compile(
    r"("
    r"telegram\s+premium|tg\s+premium|"
    r"premium\s+(members?|subscribers?|subs|users?|accounts?|followers?|joins?|channel\s+members?|group\s+members?)|"
    r"(members?|subscribers?|subs|users?|accounts?)\s*[\[\(\|\-:/\s]*premium(?!\s+quality)|"
    r"(30|45|60|90|15|14|20|7)\s*(d|day|days)\s+premium(?!\s+quality)|"
    r"premium\s+(30|45|60|90|15|14|20|7)\s*(d|day|days)|"
    r"телеграм\s+премиум|премиум\s+(подпис|участник|аккаунт|пользовател)|"
    r"реальн\w*\s+премиум|tg\s+prem\b"
    r")",
    re.IGNORECASE,
)


MIXED_REGULAR_RE = re.compile(
    r"(\+\s*\d+%\s*regular|\d+%\s*regular|\d+%\s*premium\s*\+|mix\w*\s+regular|regular\s+members?)",
    re.IGNORECASE,
)


def is_real_telegram_premium_service(name: str, category: str = "") -> bool:
    """
    Haqiqiy Telegram Premium (yulduzchali) xizmat ekanini qat'iy xizmat NOMI bo'yicha tekshiradi.
    'Premium Quality' / '[Premium Quality]' / 'High Quality' va aralash ('20% PREMIUM + 80% REGULAR')
    xizmatlarni avtomatik rad etadi!
    """
    raw_name = str(name or "")
    if MIXED_REGULAR_RE.search(raw_name):
        return False

    cleaned_name = FAKE_PREMIUM_QUALITY_RE.sub(" ", raw_name)
    if FAKE_PREMIUM_QUALITY_RE.search(raw_name):
        return bool(EXPLICIT_REAL_PREMIUM_RE.search(cleaned_name))

    if EXPLICIT_REAL_PREMIUM_RE.search(cleaned_name):
        return True

    low = cleaned_name.lower()
    if ("premium" in low or "премиум" in low) and "quality" not in low:
        return True
    return False


def classify_service(name: str, category: str = "") -> Optional[tuple[str, int]]:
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

    if is_real_telegram_premium_service(name, category):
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
    pinned_slots: List[Dict[str, Any]] = []
    blocked_expensive = 0
    blocked_small_group = 0
    blocked_geo = 0

    domain_blob = _farm_domain_key(farm["name"], farm["url"])
    blocked_ids: set = set()
    for dk, ids in BLOCKED_SERVICE_IDS.items():
        if dk in domain_blob:
            blocked_ids.update(ids)

    pinned_primary_ids: List[int] = []
    for dk, ids in PINNED_PRIMARY_30D.items():
        if dk in domain_blob:
            pinned_primary_ids.extend(ids)

    pinned_nitro_ids: List[int] = []
    is_nitro_farm = False
    for dk, ids in PINNED_NITRO_30D.items():
        if dk in domain_blob:
            is_nitro_farm = True
            pinned_nitro_ids.extend(ids)

    pinned_test_ids: List[int] = []
    for dk, ids in PINNED_TEST_ONLY_30D.items():
        if dk in domain_blob:
            pinned_test_ids.extend(ids)

    is_p5 = is_primary_5_farm(farm["name"], farm["url"])

    for item in srv_res:
        srv_name = str(item.get("name", ""))
        srv_cat = str(item.get("category", ""))
        srv_desc = str(item.get("desc", "") or item.get("description", ""))
        try:
            raw_rate = float(item.get("rate", 999.0))
            rate = round(to_usd(raw_rate, currency), 4)
            max_cap = int(float(item.get("max", 100000)))
            min_qty = int(float(item.get("min", 10)))
            sid = int(item.get("service"))
        except Exception:
            continue

        # 0. Butunlay bloklangan ID'lar
        if sid in blocked_ids:
            blocked_expensive += 1
            continue

        # 0a. Faqat 100-500 talik MICRO-TEST rejimiga ajratilgan anomal arzon ID'lar (enabled=False, asosiy oqimga kirmaydi!)
        if sid in pinned_test_ids:
            cancel_ok = bool(item.get("cancel")) or str(item.get("cancel", "")).lower() in ("true", "1", "yes")
            t_min = max(100, min(500, min_qty))
            pinned_slots.append({
                "farm_id": f"{farm['id']}_test_{sid}",
                "parent_farm": farm["id"],
                "name": f"{farm['name']} [TEST #{sid}]",
                "api_url": farm["url"],
                "api_key": farm["key"],
                "service_id": sid,
                "service_name": srv_name,
                "tier": "test_only",
                "duration_days": 30,
                "min_qty": t_min,
                "max_cap_per_link": 500,
                "raw_max_cap": max_cap,
                "rate_per_1k": rate,
                "is_primary_5": False,
                "emergency_only": True,
                "test_only": True,
                "role": "TEST_ONLY",
                "refill": True,
                "cancel": cancel_ok,
                "large_group_ok": True,
                "geo_cis": True,
                "balance_usd": balance_usd,
                "currency": currency,
                "enabled": False,
            })
            continue

        # 0b. Aniq pin qilingan ASOSIY 30d Premium ID'lar (<= $2.00/1K, YOQILGAN) — QAT'IY REAL PREMIUM TEKSHIRUVI!
        if sid in pinned_primary_ids and rate <= PRIMARY_CEILING_1K["30d"]:
            if not is_real_telegram_premium_service(srv_name, srv_cat):
                print(
                    f"[FAKE_PREMIUM_BLOCKED] {farm['name']} | ID {sid} | ${rate:.3f}/1K | Nomi: {srv_name} | Cat: {srv_cat}",
                    flush=True,
                )
                blocked_expensive += 1
                continue
            print(
                f"[REAL_PREMIUM_VERIFIED] {farm['name']} | ID {sid} | ${rate:.3f}/1K | Nomi: {srv_name}",
                flush=True,
            )
            cancel_ok = bool(item.get("cancel")) or str(item.get("cancel", "")).lower() in ("true", "1", "yes")
            eff_max = min(max_cap, 500_000)
            fid_suffix = f"_{sid}" if len(pinned_primary_ids) > 1 else ""
            pinned_slots.append({
                "farm_id": f"{farm['id']}_30d{fid_suffix}",
                "parent_farm": farm["id"],
                "name": f"{farm['name']} [30d #{sid}]",
                "api_url": farm["url"],
                "api_key": farm["key"],
                "service_id": sid,
                "service_name": srv_name,
                "tier": "30d",
                "duration_days": 30,
                "min_qty": min_qty,
                "max_cap_per_link": eff_max,
                "raw_max_cap": max_cap,
                "rate_per_1k": rate,
                "is_primary_5": True,
                "emergency_only": False,
                "refill": True,
                "cancel": cancel_ok,
                "large_group_ok": max_cap >= 20_000,
                "geo_cis": True,
                "balance_usd": balance_usd,
                "currency": currency,
                "enabled": True,
            })
            continue

        # 0c. Aniq pin qilingan ZAXIRA / NITRO 30d Premium ID'lar ($2.01-$4.00/1K) — QAT'IY REAL PREMIUM TEKSHIRUVI!
        if sid in pinned_nitro_ids and rate <= MAX_RATES_1K["30d"]:
            if not is_real_telegram_premium_service(srv_name, srv_cat):
                print(
                    f"[FAKE_PREMIUM_BLOCKED_NITRO] {farm['name']} | ID {sid} | ${rate:.3f}/1K | Nomi: {srv_name} | Cat: {srv_cat}",
                    flush=True,
                )
                blocked_expensive += 1
                continue
            cancel_ok = bool(item.get("cancel")) or str(item.get("cancel", "")).lower() in ("true", "1", "yes")
            eff_max = min(max_cap, 500_000)
            n_tier = classify_nitro_tier(rate, emergency_only=True)
            n_label = "O'RTA NITRO" if n_tier == "MID_NITRO" else "TO'LIQ NITRO"
            pinned_slots.append({
                "farm_id": f"{farm['id']}_30d_nitro_{sid}",
                "parent_farm": farm["id"],
                "name": f"{farm['name']} [{n_label} 30d #{sid}]",
                "api_url": farm["url"],
                "api_key": farm["key"],
                "service_id": sid,
                "service_name": srv_name,
                "tier": "30d",
                "duration_days": 30,
                "min_qty": min_qty,
                "max_cap_per_link": eff_max,
                "raw_max_cap": max_cap,
                "rate_per_1k": rate,
                "is_primary_5": False,
                "emergency_only": True,
                "nitro_tier": n_tier,
                "refill": True,
                "cancel": cancel_ok,
                "large_group_ok": max_cap >= 20_000,
                "geo_cis": True,
                "balance_usd": balance_usd,
                "currency": currency,
                "enabled": True,
            })
            continue

        cat = classify_service(srv_name, srv_cat)
        if not cat:
            continue
        tier, dur_days = cat

        # Agar ushbu ferma uchun aniq 30d pin berilgan bo'lsa, boshqa 30d larni qo'shmaymiz
        if tier == "30d" and (pinned_primary_ids or pinned_nitro_ids):
            continue

        # LordOfPanels FAQAT base_365d va views uchun ishlasin — Premiumga umuman kirmasin!
        if ("lordofpanels" in domain_blob or "thelordofthepanels" in domain_blob) and tier in ("45d", "30d", "20d", "15d"):
            blocked_expensive += 1
            continue

        # smmdevil.com balansi FAQAT ID 744 (Premium) ga sarflansin — views/base_365d/boshqa tierlarni bloklaymiz!
        if "smmdevil" in domain_blob:
            blocked_expensive += 1
            continue

        # Anomal arzon (< $0.50/1K) 30d/45d Premium xizmatlarni avtomatik bloklash
        if tier in ("30d", "45d") and rate < 0.50:
            blocked_expensive += 1
            continue

        # 1. Qat'iy narx qulfi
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
        is_emergency = (rate > PRIMARY_CEILING_1K.get(tier, 2.00)) or (tier == "30d" and not is_p5)
        if tier == "30d" and is_emergency and not is_nitro_farm:
            blocked_expensive += 1
            continue

        n_tier = classify_nitro_tier(rate, emergency_only=is_emergency)
        candidate = {
            "farm_id": f"{farm['id']}_{tier}",
            "parent_farm": farm["id"],
            "name": f"{farm['name']} [{'NITRO ' if is_emergency else ''}{tier}]",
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
            "is_primary_5": is_p5 and not is_emergency,
            "emergency_only": is_emergency,
            "nitro_tier": n_tier,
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
            cand_rank = (1 if is_emergency else 0, 0 if refill_ok else 1, 0 if eff_max >= 100_000 else 1, rate)
            prev_rank = (1 if prev.get("emergency_only") else 0, 0 if prev.get("refill") else 1, 0 if int(prev.get("max_cap_per_link", 0)) >= 100_000 else 1, float(prev["rate_per_1k"]))
            if cand_rank < prev_rank:
                best_by_tier[tier] = candidate

    matched_list = pinned_slots + list(best_by_tier.values())
    return {
        "farm": farm,
        "ok": True,
        "balance": balance,
        "balance_usd": balance_usd,
        "currency": currency,
        "matched": matched_list,
        "blocked_expensive": blocked_expensive,
        "blocked_small_group": blocked_small_group,
        "blocked_geo": blocked_geo,
    }


def assign_failover_roles(all_slots: List[Dict[str, Any]], primary_per_tier: int = 20) -> List[Dict[str, Any]]:
    by_tier: Dict[str, List[Dict[str, Any]]] = {}
    for s in all_slots:
        by_tier.setdefault(s["tier"], []).append(s)

    ordered: List[Dict[str, Any]] = []
    for tier in ("30d", "45d", "20d", "15d", "base_365d", "search_click", "views", "test_only"):
        # Barcha fermadan Refill + <= $2.00/1K bitta navbatda: ENG ARZONIDAN BOSHLAB!
        group = sorted(
            by_tier.get(tier, []),
            key=lambda x: (
                1 if x.get("test_only") else 0,
                1 if x.get("emergency_only") else 0,
                0 if x.get("refill") else 1,
                float(x["rate_per_1k"]),
                -int(x["max_cap_per_link"]),
            ),
        )
        em_idx = 0
        for idx, slot in enumerate(group):
            slot["priority"] = idx + 1
            if slot.get("test_only"):
                slot["role"] = "TEST_ONLY"
            elif not slot.get("emergency_only"):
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

    prem30_primary = [s for s in all_slots if s.get("tier") == "30d" and s.get("refill") and not s.get("emergency_only")]
    prem30_nitro = [s for s in all_slots if s.get("tier") == "30d" and s.get("refill") and s.get("emergency_only")]
    primary_cap = sum(int(s.get("max_cap_per_link", 0)) for s in prem30_primary)
    nitro_cap = sum(int(s.get("max_cap_per_link", 0)) for s in prem30_nitro)

    report_lines.append(f"\n🏆 ASOSIY 30D PREMIUM REFILL NAVBATI (YOQILGAN, <= $2.00/1K | Jami sig'im: {primary_cap:,}):")
    if prem30_primary:
        for i, s in enumerate(prem30_primary, 1):
            report_lines.append(
                f"   {i}. {s['name']} | ID {s['service_id']} | ${s['rate_per_1k']:.3f}/1K | Max: {s['max_cap_per_link']:,} | Balans: ${float(s.get('balance_usd', 0.0)):.2f} | ♻️Refill"
            )
    else:
        report_lines.append("   • Mos 30d Premium Refill (<= $2.00/1K) topilmadi")

    prem30_mid_nitro = [s for s in prem30_nitro if classify_nitro_tier(float(s.get("rate_per_1k", 0)), True) == "MID_NITRO"]
    prem30_full_nitro = [s for s in prem30_nitro if classify_nitro_tier(float(s.get("rate_per_1k", 0)), True) == "FULL_NITRO"]
    mid_cap = sum(int(s.get("max_cap_per_link", 0)) for s in prem30_mid_nitro)
    full_cap = sum(int(s.get("max_cap_per_link", 0)) for s in prem30_full_nitro)

    report_lines.append(f"\n🟡 O'RTA NITRO ($2.01–$2.80/1K | Sig'im: {mid_cap:,} | Avto-yoqilish 1-bosqich):")
    if prem30_mid_nitro:
        for i, s in enumerate(prem30_mid_nitro, 1):
            report_lines.append(
                f"   {i}. {s['name']} | ID {s['service_id']} | ${s['rate_per_1k']:.3f}/1K | Max: {s['max_cap_per_link']:,} | Balans: ${float(s.get('balance_usd', 0.0)):.2f} | 🟡O'RTA NITRO"
            )
    else:
        report_lines.append("   • O'rta NITRO xizmatlar topilmadi")

    report_lines.append(f"\n🔴 TO'LIQ NITRO ($2.81–$4.00/1K | Sig'im: {full_cap:,} | Avto-yoqilish 2-bosqich):")
    if prem30_full_nitro:
        for i, s in enumerate(prem30_full_nitro, 1):
            report_lines.append(
                f"   {i}. {s['name']} | ID {s['service_id']} | ${s['rate_per_1k']:.3f}/1K | Max: {s['max_cap_per_link']:,} | Balans: ${float(s.get('balance_usd', 0.0)):.2f} | 🔴TO'LIQ NITRO"
            )
    else:
        report_lines.append("   • To'liq NITRO xizmatlar topilmadi")

    prem30_test = [s for s in all_slots if s.get("test_only")]
    report_lines.append("\n🧪 TEST REJIMI (FAQAT 100–500 TA MICRO-TEST, ASOSIY OQIMDA O'CHIRILGAN | /test_cheap):")
    if prem30_test:
        for i, s in enumerate(prem30_test, 1):
            report_lines.append(
                f"   {i}. {s['name']} | ID {s['service_id']} | ${s['rate_per_1k']:.3f}/1K | Limit: {s['min_qty']}–{s['max_cap_per_link']} ta | Balans: ${float(s.get('balance_usd', 0.0)):.2f} | 🧪TEST_ONLY"
            )
    else:
        report_lines.append("   • Test ID'lar topilmadi")

    report_lines.append(
        f"\n💾 Jami {len(all_slots)} ta kanal (ASOSIY: {len(prem30_primary)} ta, NITRO QULFLANGAN: {len(prem30_nitro)} ta, TEST_ONLY: {len(prem30_test)} ta) '{data['output_json']}' ga saqlandi."
    )
    return "\n".join(report_lines)


def _parse_premium_duration_days(name: str) -> Optional[int]:
    low = str(name or "").lower()
    m = re.search(r"(\d{1,3})\s*(?:-\s*\d{1,3}\s*)?(?:d|day|days|д|дн|день|дней|kun)\b", low)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 365:
            return val
    if "lifetime" in low or "365" in low:
        return 365
    if "1 month" in low or "monthly" in low or "1 месяц" in low:
        return 30
    if "2 week" in low or "14" in low:
        return 14
    if "1 week" in low or "weekly" in low:
        return 7
    return None


def scan_all_real_premium_under_2usd(max_rate_usd: float = 2.00) -> str:
    """
    Barcha ulangan FARM_* panellarni jonli API orqali skanerlab,
    narxi <= $2.00/1K (barcha valyutalar USD ga o'girilgan) bo'lgan
    100% HAQIQIY Telegram Premium (yulduzchali) a'zo xizmatlarini
    BARCHA sig'imlarda (1K, 5K, 10K, 20K, 50K, 100K+) chiqaradi.
    """
    farms = [f for f in load_configured_farms() if f["key"] and not f["key"].startswith("API_KEY_")]

    def _scan_one(farm: Dict[str, str]) -> List[Dict[str, Any]]:
        bal_res = api_post(farm["url"], farm["key"], {"action": "balance"}, timeout=15.0)
        if not isinstance(bal_res, dict) or "balance" not in bal_res:
            return []
        raw_bal = float(bal_res.get("balance", 0.0) or 0.0)
        cur = str(bal_res.get("currency", "USD") or "USD").upper()
        bal_usd = round(to_usd(raw_bal, cur), 2)

        srv_res = api_post(farm["url"], farm["key"], {"action": "services"}, timeout=20.0)
        if not isinstance(srv_res, list):
            return []

        domain_blob = _farm_domain_key(farm["name"], farm["url"])
        blocked_ids: set = set()
        for dk, ids in BLOCKED_SERVICE_IDS.items():
            if dk in domain_blob:
                blocked_ids.update(ids)

        found: List[Dict[str, Any]] = []
        for item in srv_res:
            srv_name = str(item.get("name", ""))
            srv_cat = str(item.get("category", ""))
            low = srv_name.lower()
            if "telegram" not in low and "tg" not in low and "телеграм" not in low:
                continue
            if any(k in low for k in NON_MEMBER_KEYWORDS):
                continue
            if "search" in low and ("click" in low or "view" in low):
                continue
            if not any(k in low for k in MEMBER_KEYWORDS):
                continue
            if not is_real_telegram_premium_service(srv_name, srv_cat):
                continue
            try:
                sid = int(item.get("service"))
                if sid in blocked_ids:
                    continue
                raw_rate = float(item.get("rate", 999.0))
                rate_usd = round(to_usd(raw_rate, cur), 4)
                max_cap = int(float(item.get("max", 0)))
            except Exception:
                continue
            if rate_usd <= 0.0 or rate_usd > max_rate_usd:
                continue
            dur = _parse_premium_duration_days(srv_name)
            refill_ok = has_refill_support(item, srv_name)
            found.append({
                "panel": farm["name"],
                "sid": sid,
                "name": srv_name.replace("\n", " ").strip(),
                "rate": rate_usd,
                "max_cap": max_cap,
                "dur": dur,
                "refill": refill_ok,
                "bal_usd": bal_usd,
                "cur": cur,
            })
        return found

    all_rows: List[Dict[str, Any]] = []
    if farms:
        with ThreadPoolExecutor(max_workers=min(12, len(farms))) as ex:
            futs = [ex.submit(_scan_one, f) for f in farms]
            for fut in as_completed(futs):
                try:
                    all_rows.extend(fut.result())
                except Exception:
                    pass

    all_rows.sort(key=lambda x: (x["rate"], -x["max_cap"], x["panel"], x["sid"]))
    rows_30plus = [r for r in all_rows if (r["dur"] is not None and r["dur"] >= 30)]
    rows_other = [r for r in all_rows if not (r["dur"] is not None and r["dur"] >= 30)]

    cap_30plus = sum(int(r["max_cap"]) for r in rows_30plus)
    cap_other = sum(int(r["max_cap"]) for r in rows_other)
    cap_total = cap_30plus + cap_other

    print(f"[PREM2_SCAN_START] panels={len(farms)} | 30d+={len(rows_30plus)} (cap={cap_30plus:,}) | other={len(rows_other)} (cap={cap_other:,}) | total={len(all_rows)} (cap={cap_total:,})", flush=True)
    for r in rows_30plus:
        d_txt = f"{r['dur']}d" if r["dur"] else "?"
        rf_txt = "Refill" if r["refill"] else "NoRefill"
        print(
            f"[PREM2_30PLUS] {r['panel']} | ID={r['sid']} | ${r['rate']:.3f} | Max={r['max_cap']:,} | {d_txt}/{rf_txt} | Bal=${r['bal_usd']:.2f} ({r['cur']}) | {r['name']}",
            flush=True,
        )
    for r in rows_other:
        d_txt = f"{r['dur']}d" if r["dur"] else "N/A"
        rf_txt = "Refill" if r["refill"] else "NoRefill"
        print(
            f"[PREM2_OTHER] {r['panel']} | ID={r['sid']} | ${r['rate']:.3f} | Max={r['max_cap']:,} | {d_txt}/{rf_txt} | Bal=${r['bal_usd']:.2f} ({r['cur']}) | {r['name']}",
            flush=True,
        )
    print(f"[PREM2_SCAN_END] total={len(all_rows)} | cap_30plus={cap_30plus:,} | cap_other={cap_other:,} | cap_total={cap_total:,}", flush=True)

    lines = [
        f"🔍 TO'LIQ REAL PREMIUM SKANER (<= ${max_rate_usd:.2f}/1K | {len(farms)} ta panel):",
        f"• 30d+ haqiqiy Premium: {len(rows_30plus)} ta xizmat | Jami sig'im: {cap_30plus:,}",
        f"• Qisqa / boshqa muddatli: {len(rows_other)} ta xizmat | Jami sig'im: {cap_other:,}",
        f"• JAMI <= ${max_rate_usd:.2f}/1K baza sig'imi: {cap_total:,} ({len(all_rows)} ta xizmat)",
    ]
    return "\n".join(lines)


def audit_all_panels_live_30d_4usd() -> None:
    """
    Barcha ulangan panellarga (1..100) to'g'ridan-to'g'ri jonli action=balance va action=services
    so'rovi yuborib:
    1) SmmTgPro #568 va SMMProvider #12467/#12806 jonli holatini tekshiradi ([AUDIT_CHECK])
    2) API kaliti yo'q / Invalid / ulanmayotgan panellarni chiqaradi ([AUDIT_BROKEN])
    3) IgProvider siz barcha ishlayotgan panellardan nomi aniq 30d+ va Refill bor,
       <= $4.00/1K haqiqiy Telegram Premium xizmatlarni chiqaradi ([AUDIT_CLEAN30])
    """
    farms = load_configured_farms()
    check_targets = {"smmtg": {568}, "smmprovider": {12467, 12806, 12838}}
    broken_list: List[str] = []
    check_list: List[str] = []
    clean30: List[Dict[str, Any]] = []

    def _site_url(api_url: str) -> str:
        m = re.match(r"(https?://[^/]+)", str(api_url or "").strip())
        return m.group(1) if m else str(api_url or "")

    def _has_strict_30d_plus(name: str) -> bool:
        low = name.lower()
        # Reject short ranges like 5-10d, 7-14d, 7-30d, 14-30d where min < 30
        for m in re.finditer(r"(\d{1,3})\s*[-–]\s*(\d{1,3})\s*(?:d|day|days|д|дн)\b", low):
            lo = int(m.group(1))
            if lo < 30:
                return False
        if re.search(r"(?:30|35|40|45|60|90|120|180|365)\s*[-]?\s*(?:d|day|days|д|дн)\b", low):
            return True
        if re.search(r"\br(?:30|35|40|45|60|90|120)\b", low):
            return True
        return False

    def _has_refill(s: Dict[str, Any], name: str) -> bool:
        low = name.lower()
        if "no refill" in low or "norefill" in low or "non refill" in low or "no guarantee" in low:
            return False
        if bool(s.get("refill")):
            return True
        return bool(re.search(r"(\brefill\b|\br(?:30|35|40|45|60|90|120)\b|\bguarantee\b|non[- ]?drop|no[- ]?drop)", low))

    def _audit_one(farm: Dict[str, str]) -> tuple[List[str], List[str], List[Dict[str, Any]]]:
        b_out: List[str] = []
        c_out: List[str] = []
        rows: List[Dict[str, Any]] = []
        name = farm["name"]
        url = farm["url"]
        key = farm["key"]
        site = _site_url(url)
        blob = f"{name} {url}".lower()

        if not key or key.startswith("API_KEY_"):
            b_out.append(f"[AUDIT_BROKEN] {name} | {site} | Sabab: API key kiritilmagan")
            return b_out, c_out, rows

        try:
            bal_res = post_form(url, {"key": key, "action": "balance"}, timeout=20)
            if isinstance(bal_res, dict) and "error" in bal_res:
                b_out.append(f"[AUDIT_BROKEN] {name} | {site} | Sabab: {bal_res.get('error')}")
                return b_out, c_out, rows
            cur = str(bal_res.get("currency") or "USD").upper()
            bal_usd = to_usd(float(bal_res.get("balance") or 0), cur)
        except Exception as exc:
            b_out.append(f"[AUDIT_BROKEN] {name} | {site} | Sabab: {type(exc).__name__}: {str(exc)[:80]}")
            return b_out, c_out, rows

        try:
            svcs = post_form(url, {"key": key, "action": "services"}, timeout=25)
            if not isinstance(svcs, list):
                b_out.append(f"[AUDIT_BROKEN] {name} | {site} | Sabab: services javobi noto'g'ri ({str(svcs)[:60]})")
                return b_out, c_out, rows
        except Exception as exc:
            b_out.append(f"[AUDIT_BROKEN] {name} | {site} | Sabab: services {type(exc).__name__}: {str(exc)[:80]}")
            return b_out, c_out, rows

        for tk, sids in check_targets.items():
            if tk in blob:
                found_ids = set()
                for s in svcs:
                    try:
                        sid = int(s.get("service"))
                    except Exception:
                        continue
                    if sid in sids:
                        found_ids.add(sid)
                        r_usd = to_usd(float(s.get("rate") or 0), cur)
                        c_out.append(
                            f"[AUDIT_CHECK] {name} | {site} | Bal=${bal_usd:.2f} | ID={sid} | ${r_usd:.3f} | "
                            f"Max={int(float(s.get('max') or 0)):,} | Refill={bool(s.get('refill'))} | {str(s.get('name') or '').strip()}"
                        )
                for miss in sorted(sids - found_ids):
                    c_out.append(f"[AUDIT_CHECK] {name} | {site} | Bal=${bal_usd:.2f} | ID={miss} | TOPILMADI (API da yo'q)")

        if "igprovider" in blob:
            return b_out, c_out, rows

        for s in svcs:
            sname = str(s.get("name") or "").strip()
            scat = str(s.get("category") or "").strip()
            if not is_real_telegram_premium_service(sname, scat):
                continue
            if re.search(r"(\d+%\s*premium|premium\s*\d+%|non[- ]?premium|fake\s*members|bot\s*start|free\s*telegram)", sname, re.I):
                continue
            if not _has_strict_30d_plus(sname):
                continue
            if not _has_refill(s, sname):
                continue
            try:
                rate_usd = to_usd(float(s.get("rate") or 0), cur)
                sid = int(s.get("service"))
                max_cap = int(float(s.get("max") or 0))
            except Exception:
                continue
            if rate_usd <= 0.05 or rate_usd > 4.00 or max_cap < 1000:
                continue
            rows.append({
                "panel": name,
                "site": site,
                "sid": sid,
                "name": sname,
                "rate": rate_usd,
                "max_cap": max_cap,
                "bal_usd": bal_usd,
            })
        return b_out, c_out, rows

    with ThreadPoolExecutor(max_workers=12) as ex:
        for b_out, c_out, rows in ex.map(_audit_one, farms):
            broken_list.extend(b_out)
            check_list.extend(c_out)
            clean30.extend(rows)

    clean30.sort(key=lambda x: (-x["max_cap"], x["rate"], x["panel"]))
    print(f"[AUDIT_LIVE_START] total_farms={len(farms)} | broken={len(broken_list)} | clean30_refill={len(clean30)}", flush=True)
    for ln in check_list:
        print(ln, flush=True)
    for ln in broken_list:
        print(ln, flush=True)
    for r in clean30[:60]:
        print(
            f"[AUDIT_CLEAN30] {r['panel']} | {r['site']} | ID={r['sid']} | ${r['rate']:.3f} | Max={r['max_cap']:,} | Bal=${r['bal_usd']:.2f} | {r['name']}",
            flush=True,
        )
    print(f"[AUDIT_LIVE_END] clean30_shown={min(60, len(clean30))}/{len(clean30)}", flush=True)


if __name__ == "__main__":
    print(scan_all_16_farms())
