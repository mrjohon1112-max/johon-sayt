#!/usr/bin/env python3
"""
WhaleSmm #2339 (primary) + #2399 (booster) Parallel Per-Slot Orchestrator.

- Har bir service_id (#2339 va #2399) o'zining mustaqil lock'iga ega: #2399 hech qachon #2339 ni kutmaydi.
- Umumiy hamyonda booster uchun $4.00 zaxira (reserve_usd) saqlanadi.
- Narx himoyasi: #2339 <= $3.60/1K, #2399 <= $4.00/1K.
- Stuck bo'lsa faqat o'sha service_id 15 daqiqa (900s) cooldown oladi, ikkinchisi ishlashda davom etadi.
- Tezlik < 3,000/soat yoki Auto-Qoplash navbati >= 200 bo'lsa #2399 booster parallel ulanadi.
"""
from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class ServiceSlot:
    provider: str
    service_id: int
    role: str  # "primary" | "booster"
    max_price_1k: float
    daily_cap: int
    sent_24h: int = 0
    paused_stuck: bool = False
    cooldown_until: float = 0.0
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    thread_lock: threading.Lock = field(default_factory=threading.Lock)


class WhaleSmmOrchestrator:
    STUCK_COOLDOWN_SEC = 900.0  # 15 daqiqa

    def __init__(self, shared_wallet_provider: str = "whalesmm", reserve_usd: float = 4.0) -> None:
        self.shared_wallet_provider = shared_wallet_provider
        # Umumiy hamyonni #2339 butunlay yeb qo'ymasligi uchun booster'ga zaxira
        self.reserve_usd = float(reserve_usd)
        self.slots: Dict[int, ServiceSlot] = {
            2339: ServiceSlot("whalesmm", 2339, "primary", max_price_1k=3.60, daily_cap=20_000),
            2399: ServiceSlot("whalesmm", 2399, "booster", max_price_1k=4.00, daily_cap=20_000),
        }

    def sync_slot_state(
        self,
        service_id: int,
        sent_24h: int,
        paused_stuck: bool = False,
    ) -> None:
        s = self.slots.get(int(service_id))
        if not s:
            return
        s.sent_24h = max(0, int(sent_24h))
        s.paused_stuck = bool(paused_stuck)

    def mark_stuck(self, service_id: int, cooldown_sec: float = STUCK_COOLDOWN_SEC) -> None:
        s = self.slots.get(int(service_id))
        if not s:
            return
        s.paused_stuck = True
        s.cooldown_until = time.time() + float(cooldown_sec)

    def mark_healthy(self, service_id: int, added_qty: int = 0) -> None:
        s = self.slots.get(int(service_id))
        if not s:
            return
        s.paused_stuck = False
        s.cooldown_until = 0.0
        if added_qty > 0:
            s.sent_24h += int(added_qty)

    def is_in_cooldown(self, service_id: int) -> bool:
        s = self.slots.get(int(service_id))
        return bool(s and time.time() < s.cooldown_until)

    def can_use_primary(self, wallet_balance: float, est_cost: float = 0.0) -> bool:
        s2339 = self.slots[2339]
        now = time.time()
        if s2339.paused_stuck or now < s2339.cooldown_until:
            return False
        if s2339.sent_24h >= s2339.daily_cap:
            return False
        # #2339 umumiy hamyonni $1.00 dan pastga tushirmaydi
        return (wallet_balance - est_cost) > 1.0

    def can_use_booster(
        self,
        wallet_balance: float,
        current_speed_per_hour: int,
        auto_refill_queue: int,
        real_1k_2399: float,
    ) -> bool:
        s2399 = self.slots[2399]
        now = time.time()
        if s2399.paused_stuck or now < s2399.cooldown_until:
            return False
        if s2399.sent_24h >= s2399.daily_cap:
            return False
        if wallet_balance <= self.reserve_usd:
            return False
        if real_1k_2399 > 0.0 and real_1k_2399 > s2399.max_price_1k:
            return False
        # Tezlik tushsa (<3,000/soat) yoki drop/qoplash navbati ko'paysa (>=200) darhol ulanadi
        return current_speed_per_hour < 3000 or auto_refill_queue >= 200

    def run_slot_sync(
        self,
        service_id: int,
        send_order_fn: Callable[[], Optional[Dict[str, Any]]],
    ) -> Optional[Dict[str, Any]]:
        """Har bir service_id uchun mustaqil thread_lock bilan darhol (blocking=False) zakaz uradi."""
        slot = self.slots.get(int(service_id))
        if not slot:
            return None
        if not slot.thread_lock.acquire(blocking=False):
            return {"ok": False, "skipped": True, "error": f"slot #{service_id} lock band"}
        try:
            res = send_order_fn()
            if isinstance(res, dict):
                if str(res.get("status", "")).lower() == "stuck":
                    self.mark_stuck(service_id)
                elif res.get("ok"):
                    self.mark_healthy(service_id, added_qty=int(res.get("qty") or 0))
            return res
        finally:
            slot.thread_lock.release()

    async def dispatch_batch(
        self,
        send_order_fn,
        link: str,
        wallet_balance: float,
        current_speed_per_hour: int,
        auto_refill_queue: int,
        real_1k_2399: float,
    ) -> List[Any]:
        tasks = []

        # #2339 - asosiy oqim (o'z service_id lock'ida)
        s2339 = self.slots[2339]
        if not s2339.paused_stuck and time.time() >= s2339.cooldown_until and s2339.sent_24h < s2339.daily_cap and wallet_balance > 1.0:
            tasks.append(self._run_slot(s2339, send_order_fn, link, qty=1000))

        # #2399 - booster oqimi (ALOHIDA service_id lock'da, #2339 ni kutmaydi)
        if self.can_use_booster(wallet_balance, current_speed_per_hour, auto_refill_queue, real_1k_2399):
            tasks.append(self._run_slot(self.slots[2399], send_order_fn, link, qty=1500))

        if tasks:
            return list(await asyncio.gather(*tasks, return_exceptions=True))
        return []

    async def _run_slot(self, slot: ServiceSlot, send_order_fn, link: str, qty: int) -> Any:
        async with slot.lock:
            res = await send_order_fn(provider=slot.provider, service_id=slot.service_id, link=link, quantity=qty)
            if isinstance(res, dict) and str(res.get("status", "")).lower() == "stuck":
                slot.paused_stuck = True
                slot.cooldown_until = time.time() + self.STUCK_COOLDOWN_SEC
            else:
                slot.paused_stuck = False
                slot.sent_24h += qty
            return res
