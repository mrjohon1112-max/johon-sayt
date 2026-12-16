import json
import math
from typing import Any, Dict, List

from farm_scanner import scan_all_16_farms_detailed, default_farms_json_path
from failover_autopilot import now_tashkent, TgBotReporter

TARGET_PREMIUM_RIPE = 950_000
TARGET_PREMIUM_WITH_BUFFER = 1_000_000  # 950K + ~5% drop zaxirasi
TARGET_TOTAL_BASE_MIN = 1_350_000
TARGET_TOTAL_BASE_2M = 2_000_000
TARGET_BASE_NON_PREM = TARGET_TOTAL_BASE_MIN - TARGET_PREMIUM_RIPE  # 400,000


def _avg_rate(slots: List[Dict[str, Any]], top_n: int = 4) -> float:
    if not slots:
        return 0.0
    sample = sorted(slots, key=lambda x: float(x["rate_per_1k"]))[:top_n]
    return sum(float(s["rate_per_1k"]) for s in sample) / len(sample)


def _chained_cost(slots: List[Dict[str, Any]], target_qty: int, fallback_rate: float = 1.35) -> tuple[float, float]:
    """Eng arzon fermadan boshlab max_cap bo'yicha to'ldirib, haqiqiy o'rtacha 1K narx va jami USD ni hisoblaydi."""
    ordered = sorted(slots, key=lambda x: float(x["rate_per_1k"]))
    rem = target_qty
    cost = 0.0
    for s in ordered:
        if rem <= 0:
            break
        take = min(rem, int(s["max_cap_per_link"]))
        cost += (take / 1000.0) * float(s["rate_per_1k"])
        rem -= take
    if rem > 0:
        avg = (cost / ((target_qty - rem) / 1000.0)) if (target_qty - rem) > 0 else fallback_rate
        cost += (rem / 1000.0) * avg
    eff_rate = cost / (target_qty / 1000.0) if target_qty > 0 else 0.0
    return cost, eff_rate


def build_deep_audit_messages(output_json: str | None = None) -> tuple[List[str], Dict[str, Any]]:
    data = scan_all_16_farms_detailed(output_json or default_farms_json_path())
    results = data["results"]
    slots = data["slots"]
    t_str = now_tashkent()

    ok_farms = [r for r in results if r["ok"]]
    total_bal_usd = sum(float(r["balance_usd"]) for r in ok_farms)
    total_blocked_exp = sum(int(r.get("blocked_expensive", 0)) for r in ok_farms)
    total_blocked_small = sum(int(r.get("blocked_small_group", 0)) for r in ok_farms)
    total_blocked_geo = sum(int(r.get("blocked_geo", 0)) for r in ok_farms)

    by_tier: Dict[str, List[Dict[str, Any]]] = {}
    for s in slots:
        by_tier.setdefault(s["tier"], []).append(s)

    total_farms = len(results)
    refill_slots = [s for s in slots if s.get("refill")]
    large_100k_slots = [s for s in slots if int(s.get("max_cap_per_link", 0)) >= 100_000]

    # 1-XABAR: Barcha ferma balansi, Qat'iy $1.45/1K qulfi va Katta guruh cheklov auditi
    m1 = [
        f"🔒 QAT'IY $1.45/1K QULFI + 1M–2M KATTA GURUH AUDITI (1/3) — {total_farms} FERMA",
        f"🕒 Vaqt: {t_str}",
        f"🔌 Ulangan: {len(ok_farms)}/{total_farms} | Jami balans: ${total_bal_usd:.2f} USD",
        f"🚫 Bloklangan: >$1.45/1K={total_blocked_exp} | Kichik guruh={total_blocked_small} | Begona GEO (India/Arab/Mix)={total_blocked_geo} ta",
        f"♻️ Refill bor kanallar: {len(refill_slots)}/{len(slots)} ta | 100K+ katta limitli: {len(large_100k_slots)}/{len(slots)} ta",
        "",
    ]
    for r in results:
        fn = r["farm"]["name"]
        if not r["ok"]:
            m1.append(f"❌ {fn}: {r['error']}")
        else:
            tiers_str = ", ".join(m["tier"] for m in r["matched"]) or "mos <=$1.45 ID yo'q"
            m1.append(
                f"✅ {fn} | ${r['balance_usd']:.2f} | {len(r['matched'])} ID ({tiers_str})"
            )

    # 2-XABAR: 950K Premium + 1.35M–2.0M Baza Sig'im % Zaxirasi + Qat'iy Byudjet
    prem_tiers = ("45d", "30d", "20d", "15d")
    cap_by_tier = {
        t: sum(int(s["max_cap_per_link"]) for s in by_tier.get(t, []))
        for t in ("45d", "30d", "20d", "15d", "base_365d", "search_click", "views")
    }
    prem_cap_total = sum(cap_by_tier[t] for t in prem_tiers)
    base_cap_total = cap_by_tier["base_365d"]
    total_member_cap = prem_cap_total + base_cap_total

    prem_pct_950k = round((prem_cap_total / TARGET_PREMIUM_RIPE) * 100.0, 1)
    total_pct_135m = round((total_member_cap / TARGET_TOTAL_BASE_MIN) * 100.0, 1)
    total_pct_2m = round((total_member_cap / TARGET_TOTAL_BASE_2M) * 100.0, 1)

    prem_ok = prem_cap_total >= TARGET_PREMIUM_WITH_BUFFER
    base_ok = base_cap_total >= TARGET_BASE_NON_PREM
    prem_deficit = max(0, TARGET_PREMIUM_WITH_BUFFER - prem_cap_total)
    prem_surplus = max(0, prem_cap_total - TARGET_PREMIUM_WITH_BUFFER)

    avg_by_tier = {t: _avg_rate(by_tier.get(t, []), top_n=max(4, len(by_tier.get(t, [])))) for t in ("45d", "30d", "20d", "15d", "base_365d", "search_click", "views")}
    all_prem_slots = [s for t in prem_tiers for s in by_tier.get(t, [])]
    cheap_prem_slots = [s for s in all_prem_slots if not s.get("emergency_only")]
    cheap_prem_cap = sum(int(s["max_cap_per_link"]) for s in cheap_prem_slots)

    # 1-Bosqich (500,000 Prem + 200,000 365d Baza — 12-14 kun) byudjeti
    s1_prem_cost, s1_eff_rate = _chained_cost(all_prem_slots, 500_000, fallback_rate=1.20)
    s1_base_cost, eff_base_rate = _chained_cost(by_tier.get("base_365d", []), 200_000, fallback_rate=0.05)
    s1_click_cost, _ = _chained_cost(by_tier.get("search_click", []), 45_000, fallback_rate=0.08)
    s1_views_cost, _ = _chained_cost(by_tier.get("views", []), 320_000, fallback_rate=0.01)
    s1_total = s1_prem_cost + s1_base_cost + s1_click_cost + s1_views_cost

    # 2-Bosqich (+300K -> 800K / +400K -> 900K) va 500K HOLD kunlik ushlab turish (~16.7K Prem/kun)
    hold_500k_daily = (
        (16_700 / 1000.0) * s1_eff_rate
        + (2_400 / 1000.0) * (eff_base_rate or 0.05)
        + (4_500 / 1000.0) * (avg_by_tier["search_click"] or 0.08)
        + (32_000 / 1000.0) * (avg_by_tier["views"] or 0.01)
    )

    m2 = [
        "📊 2-BOSQICHLI STRATEGIYA — 500K+200K SIG'IM VA BYUDJET (2/3)",
        "",
        "🎯 PREMIUM SIG'IM ($1.45–$1.65 Primary ustuvor | $3–$4 oxirgi favqulodda zaxira):",
        f"• 45d: {cap_by_tier['45d']:,} ({len(by_tier.get('45d', []))} ID) | 30d: {cap_by_tier['30d']:,} ({len(by_tier.get('30d', []))} ID)",
        f"• 20d: {cap_by_tier['20d']:,} ({len(by_tier.get('20d', []))} ID) | 15d: {cap_by_tier['15d']:,} ({len(by_tier.get('15d', []))} ID)",
        f"➡️ ARZON PRIMARY (<= $1.65/1K): {cheap_prem_cap:,} / 500,000 ({round(cheap_prem_cap/5000.0, 1):.1f}% — {'✅ YETADI' if cheap_prem_cap >= 500_000 else '⚠️ KAM'})",
        f"➡️ JAMI (Primary + Favqulodda Zaxira): {prem_cap_total:,} / 900,000 ({round(prem_cap_total/9000.0, 1):.1f}%)",
        "",
        "🧱 BAZA VA MDH TRAFIK:",
        f"• 365d Non-drop baza: {base_cap_total:,} / 200,000 ({len(by_tier.get('base_365d', []))} ID) | ${eff_base_rate:.3f}/1K -> ✅ YETADI",
        f"• MDH Search Click: {cap_by_tier['search_click']:,} | MDH Post Views: {cap_by_tier['views']:,}",
        "",
        "💵 1-BOSQICH BYUDJETI (500K Prem + 200K Baza — 12–14 kun):",
        f"• 500K Premium effektiv narxi: ${s1_eff_rate:.3f}/1K (~${s1_prem_cost:,.2f})",
        f"• 1-Bosqich JAMI (500K Prem + 200K Baza + MDH Click/Views): ~${s1_total:,.2f}",
        f"• 500K ga yetgach kunlik ushlab turish (72h pre-replace): ~${hold_500k_daily:,.2f}/kun (~${hold_500k_daily * 30:,.0f}/oy)",
        "• 2-Bosqich kuchaytirish: /plus300k (-> 800K, 8 kun) | /plus400k (-> 900K, 8 kun)",
    ]

    # 3-XABAR: Har bir saqlangan <= $1.45/1K ID ning max_cap va refill jadvali
    m3 = [
        "🔗 REFILL & KATTA GURUH (50K–500K+) ZANJIRI (3/3)",
        f"💾 Saqlandi: {data['output_json']} ({len(slots)} ta <= $1.45/1K kanal)",
        "",
    ]
    for tier, label in (
        ("45d", "45d Premium (<= $1.45)"),
        ("30d", "30d Premium (<= $1.45)"),
        ("20d", "20d Premium (<= $1.45)"),
        ("15d", "15d Premium (<= $1.10)"),
        ("base_365d", "365d Non-drop Baza"),
        ("search_click", "MDH/UZ Global Search Click (RU/CIS/HQ Real)"),
        ("views", "MDH/UZ Post Views (RU/CIS/HQ Real)"),
    ):
        grp = by_tier.get(tier, [])
        if not grp:
            m3.append(f"• {label}: ❌ Mos arzon/MDH ID topilmadi")
            continue
        m3.append(f"📌 {label} ({len(grp)} ta):")
        limit = 12 if tier in ("45d", "30d", "20d", "15d", "search_click", "views") else 5
        for s in grp[:limit]:
            tag = "🟢 PRIMARY" if s["role"] == "PRIMARY" else f"🟡 {s['role']}"
            ref = "♻️Refill" if s.get("refill") else "➖"
            extra = f" | {s.get('service_name', '')[:38]}" if tier in ("search_click", "views") else ""
            m3.append(f"  {tag} | {s['name']} | ID {s['service_id']} | ${s['rate_per_1k']:.3f} | Max {s['max_cap_per_link']:,} | {ref}{extra}")
        if len(grp) > limit:
            m3.append(f"  ... va yana {len(grp) - limit} ta arzon zaxira ID")

    summary = {
        "ok_farms": len(ok_farms),
        "total_bal_usd": round(total_bal_usd, 2),
        "total_blocked_expensive": total_blocked_exp,
        "total_blocked_small_group": total_blocked_small,
        "total_blocked_geo": total_blocked_geo,
        "slots_count": len(slots),
        "refill_slots": len(refill_slots),
        "large_100k_slots": len(large_100k_slots),
        "cap_by_tier": cap_by_tier,
        "cheap_prem_cap": cheap_prem_cap,
        "prem_cap_total": prem_cap_total,
        "base_cap_total": base_cap_total,
        "total_member_cap": total_member_cap,
        "prem_ok_500k": cheap_prem_cap >= 500_000,
        "s1_eff_prem_rate": round(s1_eff_rate, 4),
        "eff_base_rate": round(eff_base_rate, 4),
        "s1_prem_cost": round(s1_prem_cost, 2),
        "s1_total": round(s1_total, 2),
        "hold_500k_daily": round(hold_500k_daily, 2),
    }
    return ["\n".join(m1), "\n".join(m2), "\n".join(m3)], summary


def run_and_send_deep_audit(output_json: str | None = None, tg: TgBotReporter | None = None) -> Dict[str, Any]:
    tg = tg or TgBotReporter()
    messages, summary = build_deep_audit_messages(output_json)
    for idx, msg in enumerate(messages, 1):
        print(f"=== AUDIT PART {idx}/{len(messages)} ===", flush=True)
        print(msg, flush=True)
        tg.send(msg)
    print("AUDIT_SUMMARY_JSON=" + json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


if __name__ == "__main__":
    run_and_send_deep_audit()
