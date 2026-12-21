import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from invite_link_manager import assert_private_invite_link


def mask_secret(val: str) -> str:
    """Hech qachon API kalitni log/xabarda ko'rsatmaydi."""
    if not val:
        return "(yo'q)"
    return "***"


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


class ManagedSmmPanelClient:
    """
    smmttop.com (#4443) va smmmain.com (#1091) uchun xavfsiz SMM v2 API klienti.
    - API kalit faqat .env dan o'qiladi va loglarda maskalanadi (***).
    - action=services orqali min/max/rate/refill/cancel parametrlarini dinamik o'qiydi.
    - Batch action=status (orders=id1,id2,...) qo'llaydi, xato bo'lsa yakka statusga tushadi.
    - 429 / 5xx / timeout uchun xavfsiz qayta urinish.
    """

    def __init__(
        self,
        panel_key: str,
        display_name: str,
        short_code: str,
        api_url: str,
        api_key: str,
        service_id: int,
        enabled: bool = False,
        fallback_rate: float = 0.0,
        fallback_min: int = 100,
        fallback_max: int = 100_000,
        max_rate_per_1k: float = 4.00,
        immutable_link_on_processing: bool = False,
        timeout: float = 25.0,
        post_fn: Optional[Callable[[str, Dict[str, Any], float], Dict[str, Any]]] = None,
    ) -> None:
        self.panel_key = panel_key
        self.display_name = display_name
        self.short_code = short_code
        self.api_url = (api_url or "").strip()
        self.api_key = (api_key or "").strip()
        self.service_id = int(service_id)
        self.enabled = bool(enabled)
        self.max_rate_per_1k = float(max_rate_per_1k)
        self.immutable_link_on_processing = bool(immutable_link_on_processing)
        self.timeout = float(timeout)
        self._post_fn = post_fn

        self.meta: Dict[str, Any] = {
            "service_id": self.service_id,
            "name": "",
            "rate": float(fallback_rate),
            "min": int(fallback_min),
            "max": int(fallback_max),
            "refill": True,
            "cancel": False,
            "synced_at": 0.0,
            "synced_ok": False,
        }
        self.last_balance_usd: Optional[float] = None
        self.last_error: str = ""

    @property
    def is_configured(self) -> bool:
        return bool(self.api_url and self.api_key)

    @property
    def is_active(self) -> bool:
        return self.enabled and self.is_configured

    def _raw_post(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not self.is_configured:
            return {"error": f"{self.display_name} API URL/KEY sozlanmagan"}
        full_payload = dict(payload)
        full_payload["key"] = self.api_key
        if self._post_fn is not None:
            return self._post_fn(self.api_url, full_payload, self.timeout)

        data = urllib.parse.urlencode(full_payload).encode("utf-8")
        backoff = 1.5
        for attempt in range(3):
            req = urllib.request.Request(
                self.api_url,
                data=data,
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                    return json.loads(raw)
            except urllib.error.HTTPError as he:
                code = int(getattr(he, "code", 0) or 0)
                if code in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
                return {"error": f"HTTP {code} ({self.display_name}, key={mask_secret(self.api_key)})"}
            except Exception as exc:
                if attempt < 2:
                    time.sleep(backoff)
                    backoff *= 2.0
                    continue
                return {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
        return {"error": "API timeout"}

    def get_balance(self) -> Tuple[Optional[float], Optional[str]]:
        res = self._raw_post({"action": "balance"})
        if isinstance(res, dict) and "balance" in res:
            try:
                bal = round(float(res["balance"]), 4)
                self.last_balance_usd = bal
                self.last_error = ""
                return bal, None
            except Exception as exc:
                self.last_error = str(exc)
                return None, str(exc)
        err = str(res.get("error", "balance xatosi")) if isinstance(res, dict) else "noma'lum javob"
        self.last_error = err
        return None, err

    def sync_service_meta(self) -> Tuple[bool, str]:
        """action=services orqali aniq min, max, rate, refill va cancel ni API dan o'qiydi."""
        res = self._raw_post({"action": "services"})
        if not isinstance(res, list):
            err = str(res.get("error", "services xatosi")) if isinstance(res, dict) else "services ro'yxat emas"
            self.last_error = err
            return False, err
        for item in res:
            try:
                sid = int(item.get("service"))
            except Exception:
                continue
            if sid == self.service_id:
                self.meta = {
                    "service_id": sid,
                    "name": str(item.get("name") or ""),
                    "rate": round(float(item.get("rate") or 0.0), 4),
                    "min": max(1, int(float(item.get("min") or 10))),
                    "max": max(1, int(float(item.get("max") or 100_000))),
                    "refill": bool(item.get("refill")) or str(item.get("refill", "")).lower() in ("true", "1", "yes"),
                    "cancel": bool(item.get("cancel")) or str(item.get("cancel", "")).lower() in ("true", "1", "yes"),
                    "synced_at": time.time(),
                    "synced_ok": True,
                }
                self.last_error = ""
                return True, f"{self.display_name} #{sid}: ${self.meta['rate']:.3f}/1K | min={self.meta['min']} | max={self.meta['max']:,} | refill={self.meta['refill']}"
        self.last_error = f"Service ID {self.service_id} topilmadi"
        return False, self.last_error

    def check_rate_guard(self) -> Tuple[bool, str]:
        """Tarif nazorati: $4.00/1K (nitro zaxira limiti) dan oshib ketsa avtomatik bloklaydi."""
        rate = float(self.meta.get("rate") or 0.0)
        if rate > self.max_rate_per_1k:
            return False, f"RATE_GUARD_BLOCKED: {self.display_name} #{self.service_id} rate=${rate:.3f}/1K > limit ${self.max_rate_per_1k:.2f}/1K"
        return True, ""

    def add_order(self, invite_link: str, qty: int, dry_run: bool = False) -> Dict[str, Any]:
        """
        MIN QUANTITY, $4.00/1K TARIF NAZORATI va global https://t.me/+ PRIVATE LINK himoyasi bilan zakaz yuboradi.
        """
        ok_link, err_link = assert_private_invite_link(invite_link, f"{self.display_name} #{self.service_id}")
        if not ok_link:
            return {"error": err_link}
        ok_rate, err_rate = self.check_rate_guard()
        if not ok_rate:
            return {"error": err_rate}
        min_q = int(self.meta.get("min", 10))
        max_q = int(self.meta.get("max", 100_000))
        if int(qty) < min_q:
            return {"error": f"BELOW_MIN_QTY: qty={qty} < min={min_q} ({self.display_name} #{self.service_id})"}
        if int(qty) > max_q:
            return {"error": f"ABOVE_MAX_QTY: qty={qty} > max={max_q}"}
        if dry_run:
            return {"order": f"DRY_{self.short_code}_{int(time.time())}", "dry_run": True}
        return self._raw_post({
            "action": "add",
            "service": self.service_id,
            "link": invite_link,
            "quantity": int(qty),
        })

    def get_statuses(self, order_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        """Batch orders=id1,id2,... qo'llaydi, kerak bo'lsa yakka statusga fallback qiladi."""
        clean_ids = [str(o).strip() for o in order_ids if str(o).strip() and not str(o).startswith("DRY_")]
        if not clean_ids:
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        if len(clean_ids) > 1:
            batch_res = self._raw_post({"action": "status", "orders": ",".join(clean_ids[:50])})
            if isinstance(batch_res, dict) and "error" not in batch_res:
                for oid in clean_ids:
                    if oid in batch_res and isinstance(batch_res[oid], dict):
                        out[oid] = batch_res[oid]
                if out:
                    return out
        for oid in clean_ids:
            res = self._raw_post({"action": "status", "order": oid})
            if isinstance(res, dict) and "status" in res:
                out[oid] = res
        return out


def build_new_panel_clients() -> Dict[str, ManagedSmmPanelClient]:
    """
    .env dan SpiderPanel (#167), WhaleSmm (#2339), SmmTTop (#4443) va SmmMain (#1091) klientlarini yaratadi.
    Standart holatda barchasida ENABLE_*=false.
    """
    max_rate = float(os.environ.get("MAX_PANEL_RATE_PER_1K", "4.00"))
    return {
        "spiderpanel": ManagedSmmPanelClient(
            panel_key="spiderpanel",
            display_name="SpiderPanel",
            short_code="SP",
            api_url=os.environ.get("SPIDERPANEL_API_URL", "https://spiderpanel.com/api/v2"),
            api_key=os.environ.get("SPIDERPANEL_API_KEY", ""),
            service_id=int(os.environ.get("SPIDERPANEL_SERVICE_ID", "167")),
            enabled=_env_bool("ENABLE_SPIDERPANEL", False),
            fallback_rate=2.70,
            fallback_min=500,
            fallback_max=200_000,
            max_rate_per_1k=max_rate,
        ),
        "whalesmm": ManagedSmmPanelClient(
            panel_key="whalesmm",
            display_name="WhaleSmm",
            short_code="WS",
            api_url=os.environ.get("WHALESMM_API_URL", "https://whalesmm.com/api/v2"),
            api_key=os.environ.get("WHALESMM_API_KEY", ""),
            service_id=int(os.environ.get("WHALESMM_SERVICE_ID", "2339")),
            enabled=_env_bool("ENABLE_WHALESMM", False),
            fallback_rate=2.50,
            fallback_min=500,
            fallback_max=200_000,
            max_rate_per_1k=max_rate,
            immutable_link_on_processing=True,
        ),
        "smmttop": ManagedSmmPanelClient(
            panel_key="smmttop",
            display_name="SmmTTop",
            short_code="ST",
            api_url=os.environ.get("SMMTTOP_API_URL", "https://smmttop.com/api/v2"),
            api_key=os.environ.get("SMMTTOP_API_KEY", ""),
            service_id=int(os.environ.get("SMMTTOP_SERVICE_ID", "4443")),
            enabled=_env_bool("ENABLE_SMMTTOP", False),
            fallback_rate=2.52,
            fallback_min=500,
            fallback_max=200_000,
            max_rate_per_1k=max_rate,
        ),
        "smmmain": ManagedSmmPanelClient(
            panel_key="smmmain",
            display_name="SmmMain",
            short_code="SM",
            api_url=os.environ.get("SMMMAIN_API_URL", "https://smmmain.com/api/v2"),
            api_key=os.environ.get("SMMMAIN_API_KEY", ""),
            service_id=int(os.environ.get("SMMMAIN_SERVICE_ID", "1091")),
            enabled=_env_bool("ENABLE_SMMMAIN", False),
            fallback_rate=2.99,
            fallback_min=100,
            fallback_max=100_000,
            max_rate_per_1k=max_rate,
        ),
    }


def resolve_min_qty_dispatch(
    requested_qty: int,
    clients: Dict[str, ManagedSmmPanelClient],
    preferred_panel: str,
    pending_batch_buffer: Dict[str, int],
    batch_to_min: bool = True,
) -> Dict[str, Any]:
    """
    MIN QUANTITY himoyasi:
    - Agar requested_qty >= preferred.min -> darhol preferred panelga yuborish.
    - Agar kichik bo'lsa:
      (a) batch_to_min=True: buffer ga to'playdi; buffer >= min bo'lganda bitta zakaz qilib chiqaradi.
      (b) batch_to_min=False: min qiymati <= requested_qty bo'lgan boshqa faol panelga yo'naltiradi.
    """
    pref = clients.get(preferred_panel)
    if pref and pref.is_active:
        p_min = int(pref.meta.get("min", 100))
        if requested_qty >= p_min:
            return {"action": "dispatch", "panel": preferred_panel, "qty": int(requested_qty), "note": "ok"}
        if batch_to_min:
            acc = int(pending_batch_buffer.get(preferred_panel, 0)) + int(requested_qty)
            if acc >= p_min:
                pending_batch_buffer[preferred_panel] = 0
                return {"action": "dispatch", "panel": preferred_panel, "qty": acc, "note": f"batched_to_min({p_min})"}
            pending_batch_buffer[preferred_panel] = acc
            return {
                "action": "queued",
                "panel": preferred_panel,
                "qty": acc,
                "need_min": p_min,
                "note": f"BUFFER {preferred_panel}: {acc}/{p_min}",
            }

    # Fallback: min qiymati mos boshqa faol panelni topish
    alt_candidates = [
        (int(c.meta.get("min", 999999)), float(c.meta.get("rate", 99.0)), key)
        for key, c in clients.items()
        if c.is_active and int(c.meta.get("min", 999999)) <= int(requested_qty)
    ]
    if alt_candidates:
        alt_candidates.sort()
        chosen = alt_candidates[0][2]
        return {
            "action": "dispatch",
            "panel": chosen,
            "qty": int(requested_qty),
            "note": f"rerouted_by_min->{chosen}",
        }
    return {"action": "skip", "panel": preferred_panel, "qty": int(requested_qty), "note": "no_panel_fits_min"}
