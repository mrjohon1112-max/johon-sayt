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

    ramp_20d_prem_cost, eff_prem_rate = _chained_cost(all_prem_slots, TARGET_PREMIUM_WITH_BUFFER, fallback_rate=1.30)
    ramp_20d_base_cost, eff_base_rate = _chained_cost(by_tier.get("base_365d", []), TARGET_BASE_NON_PREM, fallback_rate=0.15)
    ramp_20d_click_cost, _ = _chained_cost(by_tier.get("search_click", []), 85_000, fallback_rate=0.10)
    ramp_20d_views_cost, _ = _chained_cost(by_tier.get("views", []), 600_000, fallback_rate=0.005)
    ramp_20d_total = ramp_20d_prem_cost + ramp_20d_base_cost + ramp_20d_click_cost + ramp_20d_views_cost

    maint_daily_total = (
        (32_000 / 1000.0) * eff_prem_rate
        + (3_500 / 1000.0) * (eff_base_rate or 0.15)
        + (5_500 / 1000.0) * (avg_by_tier["search_click"] or 0.10)
        + (38_000 / 1000.0) * (avg_by_tier["views"] or 0.005)
    )

    m2 = [
        "📊 QAT'IY $1.45/1K FILTR — 950K PREMIUM & 1.35M–2.0M ZAXIRA JADVALI (2/3)",
        "",
        "🎯 PREMIUM SIG'IM (45d/30d/20d <= $1.45/1K | 15d <= $1.10/1K):",
        f"• 45d Premium: {cap_by_tier['45d']:,} ({len(by_tier.get('45d', []))} ID) | O'rtacha: ${avg_by_tier['45d']:.3f}/1K",
        f"• 30d Premium: {cap_by_tier['30d']:,} ({len(by_tier.get('30d', []))} ID) | O'rtacha: ${avg_by_tier['30d']:.3f}/1K",
        f"• 20d Premium: {cap_by_tier['20d']:,} ({len(by_tier.get('20d', []))} ID) | O'rtacha: ${avg_by_tier['20d']:.3f}/1K",
        f"• 15d Premium: {cap_by_tier['15d']:,} ({len(by_tier.get('15d', []))} ID) | O'rtacha: ${avg_by_tier['15d']:.3f}/1K",
        f"➡️ JAMI ARZON PREMIUM: {prem_cap_total:,} / 950,000 -> {prem_pct_950k:.1f}% ({'✅ YETADI' if prem_ok else f'⚠️ -{prem_deficit:,}'})",
        "",
        "🧱 1.35M – 2.0M KATTA GURUH BAZA ZAXIRASI:",
        f"• 365d Non-drop baza: {base_cap_total:,} / 400,000 ({len(by_tier.get('base_365d', []))} ID) | ${eff_base_rate:.3f}/1K -> {'✅ YETADI' if base_ok else '⚠️ KAM'}",
        f"• Global Search Click: {cap_by_tier['search_click']:,} | Post Views: {cap_by_tier['views']:,}",
        f"➡️ JAMI A'ZO SIG'IMI: {total_member_cap:,} -> 1.35M ga {total_pct_135m:.1f}% | 2.0M ga {total_pct_2m:.1f}%",
        "",
        "💵 QAT'IY NARX QULFI BYUDJETI (Hech qachon $1.45/1K dan oshmaydi):",
        f"• 1M Premium effektiv narxi: ${eff_prem_rate:.3f}/1K (1M xarajat: ~${ramp_20d_prem_cost:,.2f})",
        f"• 20 kunlik 950K Prem + 400K Baza jami: ~${ramp_20d_total:,.2f}",
        f"• 20-kundan keyin kunlik ushlab turish: ~${maint_daily_total:,.2f}/kun (~${maint_daily_total * 30:,.0f}/oy)",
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
        "prem_cap_total": prem_cap_total,
        "base_cap_total": base_cap_total,
        "total_member_cap": total_member_cap,
        "prem_pct_950k": prem_pct_950k,
        "total_pct_135m": total_pct_135m,
        "total_pct_2m": total_pct_2m,
        "prem_ok": prem_ok,
        "eff_prem_rate": round(eff_prem_rate, 4),
        "eff_base_rate": round(eff_base_rate, 4),
        "ramp_20d_prem_cost": round(ramp_20d_prem_cost, 2),
        "ramp_20d_total": round(ramp_20d_total, 2),
        "maint_daily_total": round(maint_daily_total, 2),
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
