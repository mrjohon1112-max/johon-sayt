import json
import math
from typing import Any, Dict, List

from farm_scanner import scan_all_16_farms_detailed, default_farms_json_path
from failover_autopilot import now_tashkent, TgBotReporter

TARGET_PREMIUM_RIPE = 950_000
TARGET_PREMIUM_WITH_BUFFER = 1_000_000  # 950K + ~5% drop zaxirasi
TARGET_TOTAL_BASE = 1_350_000
TARGET_BASE_NON_PREM = TARGET_TOTAL_BASE - TARGET_PREMIUM_RIPE  # 400,000


def _avg_rate(slots: List[Dict[str, Any]], top_n: int = 4) -> float:
    if not slots:
        return 0.0
    sample = sorted(slots, key=lambda x: float(x["rate_per_1k"]))[:top_n]
    return sum(float(s["rate_per_1k"]) for s in sample) / len(sample)


def build_deep_audit_messages(output_json: str | None = None) -> tuple[List[str], Dict[str, Any]]:
    data = scan_all_16_farms_detailed(output_json or default_farms_json_path())
    results = data["results"]
    slots = data["slots"]
    t_str = now_tashkent()

    ok_farms = [r for r in results if r["ok"]]
    total_bal_usd = sum(float(r["balance_usd"]) for r in ok_farms)
    total_blocked = sum(int(r.get("blocked_expensive", 0)) for r in ok_farms)

    by_tier: Dict[str, List[Dict[str, Any]]] = {}
    for s in slots:
        by_tier.setdefault(s["tier"], []).append(s)

    # 1-XABAR: 16 ta ferma balansi va API holati
    m1 = [
        "🧪 CHUQUR DRY-RUN AUDIT (1/3) — 16 FERMA HOLATI",
        f"🕒 Vaqt: {t_str}",
        f"🔌 Ulangan: {len(ok_farms)}/16 | Jami balans: ${total_bal_usd:.2f} USD | Bloklangan qimmat tariflar: {total_blocked} ta",
        "",
    ]
    for r in results:
        fn = r["farm"]["name"]
        if not r["ok"]:
            m1.append(f"❌ {fn}: {r['error']}")
        else:
            tiers_str = ", ".join(m["tier"] for m in r["matched"]) or "mos ID yo'q"
            m1.append(
                f"✅ {fn} | {r['balance']:.2f} {r['currency']} (${r['balance_usd']:.2f}) | {len(r['matched'])} ID ({tiers_str})"
            )

    # 2-XABAR: 950K Premium + 1.35M Baza Sig'im Auditi + Byudjet
    prem_tiers = ("45d", "30d", "20d", "15d")
    cap_by_tier = {
        t: sum(int(s["max_cap_per_link"]) for s in by_tier.get(t, []))
        for t in ("45d", "30d", "20d", "15d", "base_365d", "search_click", "views")
    }
    prem_cap_total = sum(cap_by_tier[t] for t in prem_tiers)
    base_cap_total = cap_by_tier["base_365d"]
    total_member_cap = prem_cap_total + base_cap_total

    prem_ok = prem_cap_total >= TARGET_PREMIUM_WITH_BUFFER
    base_ok = base_cap_total >= TARGET_BASE_NON_PREM
    prem_deficit = max(0, TARGET_PREMIUM_WITH_BUFFER - prem_cap_total)
    base_deficit = max(0, TARGET_BASE_NON_PREM - base_cap_total)
    extra_prem_farms_needed = math.ceil(prem_deficit / 120_000) if prem_deficit > 0 else 0

    # O'rtacha 1K narxlar
    avg_by_tier = {t: _avg_rate(by_tier.get(t, []), top_n=4) for t in ("45d", "30d", "20d", "15d", "base_365d", "search_click", "views")}
    all_prem_slots = [s for t in prem_tiers for s in by_tier.get(t, [])]
    avg_prem_rate = _avg_rate(all_prem_slots, top_n=max(4, len(all_prem_slots)))

    # 20 kunlik 950K (1,000,000 buyurtma) + 400K baza + click/views byudjeti
    ramp_20d_prem_cost = (TARGET_PREMIUM_WITH_BUFFER / 1000.0) * (avg_prem_rate or 1.45)
    ramp_20d_base_cost = (TARGET_BASE_NON_PREM / 1000.0) * (avg_by_tier["base_365d"] or 0.15)
    ramp_20d_click_cost = (85_000 / 1000.0) * (avg_by_tier["search_click"] or 0.10)
    ramp_20d_views_cost = (600_000 / 1000.0) * (avg_by_tier["views"] or 0.005)
    ramp_20d_total = ramp_20d_prem_cost + ramp_20d_base_cost + ramp_20d_click_cost + ramp_20d_views_cost

    # 20-kundan keyingi kunlik ushlab turish (950K/30d = ~31,700 prem/kun + 3,500 baza + 5,500 click + 38,000 views)
    maint_daily_prem_qty = 32_000
    maint_daily_prem = (maint_daily_prem_qty / 1000.0) * (avg_prem_rate or 1.45)
    maint_daily_base = (3_500 / 1000.0) * (avg_by_tier["base_365d"] or 0.15)
    maint_daily_click = (5_500 / 1000.0) * (avg_by_tier["search_click"] or 0.10)
    maint_daily_views = (38_000 / 1000.0) * (avg_by_tier["views"] or 0.005)
    maint_daily_total = maint_daily_prem + maint_daily_base + maint_daily_click + maint_daily_views

    m2 = [
        "📊 CHUQUR DRY-RUN AUDIT (2/3) — 950K SIG'IM VA BYUDJET",
        "",
        "🎯 950K Pishgan Premium (~1,000,000 buyurtma, 5% zaxira) SIG'IMI:",
        f"• 45d Premium: {cap_by_tier['45d']:,} ({len(by_tier.get('45d', []))} ferma) | O'rtacha: ${avg_by_tier['45d']:.3f}/1K",
        f"• 30d Premium: {cap_by_tier['30d']:,} ({len(by_tier.get('30d', []))} ferma) | O'rtacha: ${avg_by_tier['30d']:.3f}/1K",
        f"• 20d Premium: {cap_by_tier['20d']:,} ({len(by_tier.get('20d', []))} ferma) | O'rtacha: ${avg_by_tier['20d']:.3f}/1K",
        f"• 15d Premium: {cap_by_tier['15d']:,} ({len(by_tier.get('15d', []))} ferma) | O'rtacha: ${avg_by_tier['15d']:.3f}/1K",
        f"➡️ JAMI PREMIUM SIG'IM: {prem_cap_total:,} / 1,000,000 -> {'✅ YETADI' if prem_ok else f'⚠️ YETMAYDI (-{prem_deficit:,}, yana ~{extra_prem_farms_needed} ta arzon Premium ferma kerak)'}",
        "",
        "🧱 1.35M UMUMIY BAZA (950K Prem + 400K Non-drop):",
        f"• 365d Non-drop baza: {base_cap_total:,} / 400,000 ({len(by_tier.get('base_365d', []))} ferma) | O'rtacha: ${avg_by_tier['base_365d']:.3f}/1K -> {'✅ YETADI' if base_ok else f'⚠️ -{base_deficit:,}'}",
        f"• Global Search Click: {cap_by_tier['search_click']:,} ({len(by_tier.get('search_click', []))} ferma) | O'rtacha: ${avg_by_tier['search_click']:.3f}/1K",
        f"• Post Views: {cap_by_tier['views']:,} ({len(by_tier.get('views', []))} ferma) | O'rtacha: ${avg_by_tier['views']:.3f}/1K",
        f"➡️ JAMI A'ZO SIG'IMI: {total_member_cap:,} / 1,350,000",
        "",
        "💵 BYUDJET HISOB-KITOBI:",
        f"• 20 kunlik 950K Prem + 400K Baza chiqish: ~${ramp_20d_total:,.2f} (Prem: ${ramp_20d_prem_cost:,.2f} + Baza: ${ramp_20d_base_cost:,.2f} + Click/Views: ${(ramp_20d_click_cost + ramp_20d_views_cost):,.2f})",
        f"• 20-kundan keyin kunlik ushlab turish (~32K Prem/kun): ~${maint_daily_total:,.2f}/kun (~${maint_daily_total * 30:,.0f}/oy)",
    ]

    # 3-XABAR: ASOSIY (Primary) va ZAXIRA (Failover) Zanjiri + Micro-Test holati
    m3 = [
        "🔗 CHUQUR DRY-RUN AUDIT (3/3) — PRIMARY & FAILOVER ZANJIRI",
        f"💾 Saqlandi: {data['output_json']} ({len(slots)} ta saralangan kanal)",
        "",
    ]
    for tier, label in (
        ("45d", "45d Premium"),
        ("30d", "30d Premium"),
        ("20d", "20d Premium"),
        ("15d", "15d Premium"),
        ("base_365d", "365d Non-drop Baza"),
        ("search_click", "Global Search Click"),
        ("views", "Post Views"),
    ):
        grp = by_tier.get(tier, [])
        if not grp:
            m3.append(f"• {label}: ❌ Mos arzon ID topilmadi")
            continue
        m3.append(f"📌 {label} ({len(grp)} ta):")
        for s in grp[:6]:
            tag = "🟢 ASOSIY" if s["role"] == "PRIMARY" else f"🟡 {s['role']}"
            m3.append(f"  {tag} | {s['name']} | ID {s['service_id']} | ${s['rate_per_1k']:.3f}/1K | Max {s['max_cap_per_link']:,}")
        if len(grp) > 6:
            m3.append(f"  ... va yana {len(grp) - 6} ta ZAXIRA ferma")

    m3.extend([
        "",
        "🛑 HOLAT: DRY-RUN (0 USD sarflandi). Avtopilot 100 talik MICRO-TEST rejimiga tayyor!",
        "▶️ 100 talik sinov buyurtmalarni boshlash uchun tasdiq bering (AUTOPILOT_MODE=micro_test).",
    ])

    summary = {
        "ok_farms": len(ok_farms),
        "total_bal_usd": round(total_bal_usd, 2),
        "total_blocked": total_blocked,
        "slots_count": len(slots),
        "cap_by_tier": cap_by_tier,
        "prem_cap_total": prem_cap_total,
        "base_cap_total": base_cap_total,
        "total_member_cap": total_member_cap,
        "prem_ok": prem_ok,
        "prem_deficit": prem_deficit,
        "extra_prem_farms_needed": extra_prem_farms_needed,
        "avg_by_tier": {k: round(v, 4) for k, v in avg_by_tier.items()},
        "avg_prem_rate": round(avg_prem_rate, 4),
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
        # Telegram limit 4096 chars
        for start in range(0, len(msg), 3800):
            tg.send(msg[start:start + 3800])
    print("AUDIT_SUMMARY_JSON=" + json.dumps(summary, ensure_ascii=False), flush=True)
    return summary


if __name__ == "__main__":
    run_and_send_deep_audit()
