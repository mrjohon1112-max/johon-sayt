import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Optional

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))

TELEGRAM_LINK_NAME_MAX = 32


def format_invite_link_name(
    panel_code: str,
    service_id: int,
    qty: int,
    order_id: Optional[str] = None,
    hhmm: Optional[str] = None,
) -> str:
    """
    Telegram'ning 32 belgili link name limitiga qat'iy mos nom yaratadi:
    - Zakazdan oldin: ST4443_500_2115 (panel_code + sid + qty + HHMM)
    - Zakazdan keyin: ST4443_334102_500 (panel_code + sid + order_id + qty)
    """
    code = re.sub(r"[^A-Za-z0-9]", "", str(panel_code or "PM")).upper()[:4] or "PM"
    sid_str = str(int(service_id))
    qty_str = str(int(qty))
    if order_id:
        oid_clean = re.sub(r"[^A-Za-z0-9]", "", str(order_id))
        candidate = f"{code}{sid_str}_{oid_clean}_{qty_str}"
        if len(candidate) <= TELEGRAM_LINK_NAME_MAX:
            return candidate
        # Agar juda uzun bo'lsa, avval qty qisqartirilmasdan oid oxirgi raqamlari saqlanadi
        avail = TELEGRAM_LINK_NAME_MAX - len(code) - len(sid_str) - len(qty_str) - 2
        if avail >= 4:
            return f"{code}{sid_str}_{oid_clean[-avail:]}_{qty_str}"[:TELEGRAM_LINK_NAME_MAX]
        return candidate[:TELEGRAM_LINK_NAME_MAX]
    stamp = hhmm or datetime.now(TASHKENT_TZ).strftime("%H%M")
    candidate = f"{code}{sid_str}_{qty_str}_{stamp}"
    return candidate[:TELEGRAM_LINK_NAME_MAX]


class PrivateInviteLinkManager:
    """
    Modular '1 zakaz = 1 alohida yangi PRIVATE invite link' menejeri.
    - creates_join_request=False
    - member_limit=None (MAJBURIY: 30D Refill uchun)
    - expire_date=None (30 kun tirik qolishi uchun)
    - RetryAfter / FloodWait kelganda exponential backoff bilan xavfsiz kutadi.
    - Link yaratib bo'lmasa None qaytaradi (zakaz yuborilmaydi).
    """

    def __init__(
        self,
        tg: Any,
        sleep_fn: Callable[[float], None] = time.sleep,
        max_retries: int = 4,
    ) -> None:
        self.tg = tg
        self.sleep_fn = sleep_fn
        self.max_retries = max(1, int(max_retries))

    def _call_with_retry(self, method: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        backoff = 1.5
        last_res: Dict[str, Any] = {"ok": False, "description": "unknown error"}
        for attempt in range(self.max_retries):
            res = self.tg._call(method, payload)
            last_res = res if isinstance(res, dict) else {"ok": False, "description": str(res)}
            if last_res.get("ok"):
                return last_res
            err_code = int(last_res.get("error_code") or 0)
            params = last_res.get("parameters") or {}
            retry_after = params.get("retry_after")
            desc = str(last_res.get("description") or "").lower()
            if retry_after is not None or err_code == 429 or "flood" in desc or "too many requests" in desc:
                wait_sec = float(retry_after) + 1.0 if retry_after is not None else backoff
                wait_sec = min(wait_sec, 60.0)
                print(
                    f"[invite_link] FloodWait/RetryAfter ({method}, attempt {attempt + 1}/{self.max_retries}): {wait_sec:.1f}s kutilmoqda",
                    flush=True,
                )
                self.sleep_fn(wait_sec)
                backoff = min(backoff * 2.0, 30.0)
                continue
            # Boshqa tarmoq/vaqtinchalik xatolar uchun qisqa retry
            if attempt < self.max_retries - 1 and (err_code >= 500 or err_code == 0):
                self.sleep_fn(backoff)
                backoff = min(backoff * 2.0, 15.0)
                continue
            break
        return last_res

    def create_order_link(
        self,
        panel_code: str,
        service_id: int,
        qty: int,
        chat_id: Optional[str] = None,
    ) -> Optional[Dict[str, str]]:
        """
        Har bir yangi zakaz uchun mutlaqo yangi PRIVATE invite link yaratadi.
        Hech qachon member_limit yoki expire_date qo'ymaydi!
        """
        target_chat = str(chat_id or getattr(self.tg, "group_id", "") or "").strip()
        if not target_chat:
            return None
        link_name = format_invite_link_name(panel_code, service_id, qty)
        payload: Dict[str, Any] = {
            "chat_id": target_chat,
            "name": link_name,
            "creates_join_request": "false",
        }
        # member_limit=None va expire_date=None -> Telegram API ga umuman yuborilmaydi (cheklovsiz, 30D Refill uchun)
        res = self._call_with_retry("createChatInviteLink", payload)
        if not res.get("ok"):
            print(
                f"[invite_link] Yangi private link yaratib bo'lmadi ({link_name}): {res.get('description', 'error')}",
                flush=True,
            )
            return None
        invite_url = str((res.get("result") or {}).get("invite_link") or "").strip()
        if not invite_url:
            return None
        return {"invite_link": invite_url, "link_name": link_name}

    def rename_order_link(
        self,
        invite_link: str,
        panel_code: str,
        service_id: int,
        order_id: str,
        qty: int,
        chat_id: Optional[str] = None,
    ) -> str:
        """
        Panel order_id qaytargach link nomini ST4443_334102_500 ko'rinishida (<=32 belgi) yangilaydi.
        """
        target_chat = str(chat_id or getattr(self.tg, "group_id", "") or "").strip()
        new_name = format_invite_link_name(panel_code, service_id, qty, order_id=order_id)
        if not target_chat or not invite_link:
            return new_name
        payload: Dict[str, Any] = {
            "chat_id": target_chat,
            "invite_link": invite_link,
            "name": new_name,
            "creates_join_request": "false",
        }
        res = self._call_with_retry("editChatInviteLink", payload)
        if not res.get("ok"):
            print(
                f"[invite_link] editChatInviteLink ogohlantirish ({new_name}): {res.get('description', 'error')}",
                flush=True,
            )
        return new_name

    def cleanup_expired_links(
        self,
        conn: sqlite3.Connection,
        min_age_days: int = 30,
        chat_id: Optional[str] = None,
        dry_run: bool = True,
    ) -> Dict[str, Any]:
        """
        30 kundan oshgan va muammosiz yopilgan (alert_state='OK', support da'vosi yo'q)
        eski invite linklarni alohida cleanup buyrug'i orqali revoke qiladi.
        30 kun ichidagi yoki FAKE_COMPLETE / LESS_DELIVERY / HIGH_DROP linklarga HECH QACHON tegmaydi!
        """
        cutoff = time.time() - max(30, int(min_age_days)) * 86400
        rows = conn.execute(
            """
            SELECT id, order_id, invite_link, link_name, alert_state, created_at
            FROM panel_orders
            WHERE created_at <= ?
              AND alert_state = 'OK'
              AND COALESCE(support_note, '') = ''
              AND invite_link != ''
              AND COALESCE(link_revoked, 0) = 0
            ORDER BY id ASC LIMIT 50
            """,
            (cutoff,),
        ).fetchall()
        target_chat = str(chat_id or getattr(self.tg, "group_id", "") or "").strip()
        revoked = 0
        skipped = 0
        for r in rows:
            if dry_run or not target_chat:
                skipped += 1
                continue
            res = self._call_with_retry(
                "revokeChatInviteLink",
                {"chat_id": target_chat, "invite_link": str(r["invite_link"])},
            )
            if res.get("ok"):
                conn.execute("UPDATE panel_orders SET link_revoked = 1 WHERE id = ?", (int(r["id"]),))
                revoked += 1
            else:
                skipped += 1
        return {"candidates": len(rows), "revoked": revoked, "skipped": skipped, "dry_run": dry_run}
