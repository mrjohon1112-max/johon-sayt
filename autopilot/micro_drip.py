import math
import random
from typing import Any, Dict, List, Optional


def corridor_multiplier(members_now: int) -> tuple[float, str]:
    """
    200K+ Silliq O'tish Dvigateli:
    - < 180K: 1.00x (NORMAL)
    - 180K - 235K: yumshoq S-egri koridor (0.80x -> 1.00x)
    - > 235K: silliq tezlanish (1.00x -> 1.15x)
    """
    if members_now < 180_000:
        return 1.00, "NORMAL"
    if members_now <= 235_000:
        p = (members_now - 180_000) / 55_000.0
        s_curve = 0.5 - 0.5 * math.cos(p * math.pi)  # 0.0 -> 1.0 silliq S-egri
        return round(0.80 + 0.20 * s_curve, 3), "200K_S_CORRIDOR"
    # 235K dan o'tgach 1.00x -> 1.15x silliq tezlanish (350K gacha)
    p2 = min(1.0, (members_now - 235_000) / 115_000.0)
    s_accel = 0.5 - 0.5 * math.cos(p2 * math.pi)
    return round(1.00 + 0.15 * s_accel, 3), "POST_235K_ACCEL"


def split_into_micro_drips(
    hourly_qty: int,
    chunks: Optional[int] = None,
    min_interval_min: int = 12,
    max_interval_min: int = 18,
    jitter_pct: float = 0.18,
) -> List[Dict[str, Any]]:
    """
    Bir soatlik hajmni 4-5 ta kichik porsiyaga (+/-18% tabiiy tebranish bilan),
    har 12-18 daqiqada tomchilab uriladigan jadvalga bo'ladi.
    Yig'indi aynan hourly_qty ga teng (1 tagacha aniqlikda).
    """
    if hourly_qty <= 0:
        return []
    n = chunks if chunks in (4, 5) else random.choice((4, 5))
    if hourly_qty < n * 10:
        return [{"step": 1, "delay_min": 0, "quantity": hourly_qty}]

    raw_weights = [random.uniform(1.0 - jitter_pct, 1.0 + jitter_pct) for _ in range(n)]
    w_sum = sum(raw_weights)
    qtys = [max(1, int(round(hourly_qty * (w / w_sum)))) for w in raw_weights]
    diff = hourly_qty - sum(qtys)
    qtys[-1] = max(1, qtys[-1] + diff)

    schedule: List[Dict[str, Any]] = []
    elapsed = 0
    for idx, q in enumerate(qtys, 1):
        if idx > 1:
            elapsed += random.randint(min_interval_min, max_interval_min)
        schedule.append({"step": idx, "delay_min": elapsed, "quantity": q})
    return schedule
