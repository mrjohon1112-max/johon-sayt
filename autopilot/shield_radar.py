import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional


@dataclass
class ShieldEvaluation:
    active: bool
    multiplier: float
    external_pressure_index: float  # 0.0 - 10.0
    comp_qty: int
    lockdown_needed: bool
    reasons: List[str]


class ShieldRadar:
    """
    2-3 baravar kuchaytirilgan Qalqon Radari:
    - Tashqi ta'sirlar (begona botlar, soxta prosmotr hujumi, drop zarbasi, o'rin siljishi, raqib o'sishi)
      aniqlanganda himoya koeffitsientini 1.40x - 1.85x gacha avtomatik oshiradi.
    - Kuchli hujumda (EPI >= 3.5) Telegram setChatPermissions orqali guruhda xabar/silkani bloklaydi (lockdown),
      hujum tugagach qayta ochadi.
    """

    MIN_ATTACK_MULT = 1.40
    MAX_ATTACK_MULT = 1.85
    LOCKDOWN_EPI_THRESHOLD = 3.5

    def evaluate(
        self,
        *,
        delta: int,
        prev_members: int,
        last_expected_gain: int,
        prev_rank: int,
        rank_now: int,
        views_spike_ratio: float = 1.0,
        competitor_boost: float = 1.0,
    ) -> ShieldEvaluation:
        reasons: List[str] = []
        pressure = 0.0
        mult = 1.0
        comp_qty = 0

        if prev_members > 0:
            bot_threshold = max(800, int(last_expected_gain * 2.2))
            if delta > bot_threshold:
                reasons.append(f"Begona bot oqimi (+{delta:,})")
                pressure += min(3.5, 2.0 + (delta / max(1000, bot_threshold)))
                mult = max(mult, 1.55)
                comp_qty += round(delta * 0.40)

            if delta < -250:
                drop_v = abs(delta)
                reasons.append(f"Drop zarbasi (-{drop_v:,})")
                pressure += min(4.0, 2.2 + (drop_v / 400.0))
                mult = max(mult, 1.65)
                comp_qty += round(drop_v * 1.25)

        if views_spike_ratio >= 2.2:
            reasons.append(f"Soxta prosmotr hujumi ({views_spike_ratio:.1f}x)")
            pressure += min(3.0, 1.5 + (views_spike_ratio - 2.0) * 0.8)
            mult = max(mult, 1.45)

        if prev_rank > 0 and rank_now > prev_rank:
            reasons.append(f"O'rin siljishi (#{prev_rank}->#{rank_now})")
            pressure += 3.0
            mult = max(mult, 1.75)

        if competitor_boost > 1.0:
            reasons.append(f"Raqib tezlanishi ({competitor_boost:.2f}x)")
            pressure += 2.0
            mult = max(mult, 1.40)

        epi = round(min(10.0, pressure), 2)
        if reasons:
            # 2-3x kuchaytirilgan diapazon: 1.40x .. 1.85x
            scaled = self.MIN_ATTACK_MULT + (epi / 10.0) * (self.MAX_ATTACK_MULT - self.MIN_ATTACK_MULT)
            mult = round(min(self.MAX_ATTACK_MULT, max(mult, scaled)), 2)

        return ShieldEvaluation(
            active=bool(reasons),
            multiplier=mult,
            external_pressure_index=epi,
            comp_qty=comp_qty,
            lockdown_needed=(epi >= self.LOCKDOWN_EPI_THRESHOLD),
            reasons=reasons,
        )

    def apply_lockdown(self, tg: Any, dry_run: bool = False) -> Dict[str, Any]:
        perms = {
            "can_send_messages": False,
            "can_send_audios": False,
            "can_send_documents": False,
            "can_send_photos": False,
            "can_send_videos": False,
            "can_send_video_notes": False,
            "can_send_voice_notes": False,
            "can_send_polls": False,
            "can_send_other_messages": False,
            "can_add_web_page_previews": False,
        }
        if dry_run or not getattr(tg, "group_id", ""):
            return {"ok": True, "simulated": True, "action": "LOCKDOWN_ON", "permissions": perms}
        return tg._call(
            "setChatPermissions",
            {"chat_id": tg.group_id, "permissions": json.dumps(perms)},
        )

    def release_lockdown(self, tg: Any, dry_run: bool = False) -> Dict[str, Any]:
        perms = {
            "can_send_messages": True,
            "can_send_audios": False,
            "can_send_documents": False,
            "can_send_photos": True,
            "can_send_videos": False,
            "can_send_polls": False,
            "can_send_other_messages": True,
            "can_add_web_page_previews": False,
        }
        if dry_run or not getattr(tg, "group_id", ""):
            return {"ok": True, "simulated": True, "action": "LOCKDOWN_OFF", "permissions": perms}
        return tg._call(
            "setChatPermissions",
            {"chat_id": tg.group_id, "permissions": json.dumps(perms)},
        )
