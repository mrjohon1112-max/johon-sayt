import math
import random
import sqlite3
import threading
import time
from db_utils import DB_WRITE_LOCK, connect_sqlite
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from zoneinfo import ZoneInfo
    TASHKENT_TZ = ZoneInfo("Asia/Tashkent")
except Exception:
    TASHKENT_TZ = timezone(timedelta(hours=5))


def now_tashkent() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S (Toshkent)")


class MicroDripAntiSpamEngine:
    """
    Soatlik rejadagi hajmni birdaniga urmasdan, 1 soat ichida 4-5 ta kichik tomchi
    (har 11-17 daqiqada ±18% tabiiy tebranish bilan) qilib tashlaydigan dvigatel.
    - Telegram spam filtriga urilmaydi
    - 180K-235K oralig'ida S-egri yumshoq koridor, 235K+ dan keyin 1.15x silliq tezlanish
    - Har bir partiyaning 48 soatlik pishishini soatiga qarab aniq hisoblaydi
    - max_cap_per_link limitida faqat hali muddati tugamagan tirik buyurtmalarni (expires_ts > now)
      hisoblaydi — 30d/45d muddati tugaganlar o'rniga arzon Primary fermalardan cheksiz aylana (infinite loop) ishlaydi.
    """

    # PREMIUM-FIRST 825K TURBO (90%+ byudjet 30d+ Premium Refill ga, 365d baza minimal ulushda)
    # (Kunlar oralig'i: soatlik_prem, soatlik_365d_baza, soatlik_click, soatlik_views)
    HOURLY_CURVE = [
        (1,  3,  2200, 60,  80,  400),   # 1-3 kun: 50K–65K/kun xavfsiz oqimga mos start
        (4,  7,  3000, 70,  100, 500),   # 4-7 kun: 75K–95K/kun o'sish
        (8,  11, 3800, 70,  120, 600),   # 8-11 kun: 95K–115K/kun asosiy zarba
        (12, 30, 4200, 60,  120, 600),   # 12+ kun: 825K sof Premiumga yetkazish
    ]
    # 500K ga yetgach avtomatik ushlab turish (30d o'rnini 72h oldin yopib borish)
    HOLD_500K_HOURLY = (700, 25, 80, 400)
    MONOPOLY_HOURLY = (750, 25, 100, 500)

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = DB_WRITE_LOCK
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return connect_sqlite(self.db_path)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS drip_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tier_group TEXT NOT NULL,      -- 'prem' | 'base_365d' | 'search_click' | 'views'
                    qty INTEGER NOT NULL,
                    execute_after_ts REAL NOT NULL,
                    executed INTEGER NOT NULL DEFAULT 0,
                    created_tashkent TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS premium_ripen_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_id TEXT NOT NULL,
                    farm_id TEXT NOT NULL DEFAULT '',
                    farm_name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    qty INTEGER NOT NULL,
                    sent_ts REAL NOT NULL,
                    ripen_ts REAL NOT NULL,        -- sent_ts + 48 soat (pishish vaqti)
                    expires_ts REAL NOT NULL       -- muddati tugash vaqti (15d/20d/30d/45d)
                );
                """
            )
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(premium_ripen_ledger)").fetchall()}
            if "farm_id" not in cols:
                conn.execute("ALTER TABLE premium_ripen_ledger ADD COLUMN farm_id TEXT NOT NULL DEFAULT ''")
            if "dropped_qty" not in cols:
                conn.execute("ALTER TABLE premium_ripen_ledger ADD COLUMN dropped_qty INTEGER NOT NULL DEFAULT 0")
            if "pool" not in cols:
                conn.execute("ALTER TABLE premium_ripen_ledger ADD COLUMN pool TEXT NOT NULL DEFAULT 'MAIN'")

    def backfill_micro_test_premiums(self) -> int:
        """
        2026-12-16 11:05 (Toshkent) micro_test da yuborilgan 400 ta Premium buyurtmani
        takrorlanmasdan (idempotent) premium_ripen_ledger ga qo'shadi.
        """
        # 2026-12-16 06:05:10 UTC = 11:05:10 Toshkent
        mt_sent_ts = datetime(2026, 12, 16, 6, 5, 10, tzinfo=timezone.utc).timestamp()
        batches = [
            ("271973340", "f07_30d", "7. LordOfPanels [30d]", "30d", 100, 30),
            ("112637195", "f02_30d", "2. 1xPanel [30d]", "30d", 100, 30),
            ("112637201", "f02_15d", "2. 1xPanel [15d]", "15d", 100, 15),
            ("271973346", "f07_15d", "7. LordOfPanels [15d]", "15d", 100, 15),
        ]
        added = 0
        with self._lock, self._connect() as conn:
            for oid, fid, fname, tier, qty, dur in batches:
                exists = conn.execute(
                    "SELECT 1 FROM premium_ripen_ledger WHERE order_id = ? LIMIT 1",
                    (oid,),
                ).fetchone()
                if exists:
                    continue
                conn.execute(
                    """
                    INSERT INTO premium_ripen_ledger (order_id, farm_id, farm_name, tier, qty, sent_ts, ripen_ts, expires_ts)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (oid, fid, fname, tier, qty, mt_sent_ts, mt_sent_ts + 48 * 3600, mt_sent_ts + dur * 86400),
                )
                added += qty
        return added

    @staticmethod
    def get_200k_corridor_multiplier(current_members: int) -> tuple[float, str]:
        """
        180K - 235K hamda 900K - 1.2M chegara nuqtalarida spam filtridan yumshoq S-egri koridor
        (0.82x -> 1.00x) bilan o'tkazadi, undan o'tgach esa bemalol 1.15x silliq tezlanish beradi.
        """
        if 180_000 <= current_members <= 235_000:
            progress = (current_members - 180_000) / 55_000.0
            s_curve = 0.5 - 0.5 * math.cos(progress * math.pi)
            mult = round(0.82 + 0.18 * s_curve, 3)
            return mult, f"200K+ S-Koridor ({mult:.2f}x)"
        if 900_000 <= current_members <= 1_200_000:
            progress = (current_members - 900_000) / 300_000.0
            s_curve = 0.5 - 0.5 * math.cos(progress * math.pi)
            mult = round(0.82 + 0.18 * s_curve, 3)
            return mult, f"1M+ S-Koridor ({mult:.2f}x)"
        if current_members > 235_000:
            return 1.15, "235K+/1.2M+ Ochiq Tezlanish (1.15x)"
        return 1.0, "Standart Kirish (1.00x)"

    def get_hourly_targets(
        self,
        day_num: int,
        current_members: int,
        monopoly_rank1_locked: bool = False,
        shield_mult: float = 1.0,
        comp_qty: int = 0,
        target_prem_total: int = 500_000,
        target_base_total: int = 200_000,
        boost_hourly_extra: int = 0,
    ) -> Dict[str, Any]:
        """
        2-bosqichli aqlli rejalashtiruvchi:
        - 1-bosqich (1-14 kun): 500,000 Prem + 200,000 365d Baza.
        - Maqsadga yetgach: avtomatik HOLD rejimi (72h oldindan o'rin yopish orqali ~500K/800K/900K ni ushlaydi).
        - 2-bosqich (/plus300k -> 800K, /plus400k -> 900K): 7-9 kun davomida qo'shimcha tomchilab qo'shadi.
        """
        ripen = self.get_exact_ripen_stats()
        live_prem = ripen["ripe_48h_plus"] + ripen["ripening_in_progress"]
        # Qat'iy sof Premium maqsadi: HOLD faqat live_prem >= 900,000 bo'lgandagina yopiladi (base_365d alohida!)
        prem_goal = max(900_000, int(target_prem_total))
        prem_remaining = max(0, prem_goal - live_prem)
        in_hold_mode = (live_prem >= prem_goal) and (boost_hourly_extra <= 0)

        if monopoly_rank1_locked and in_hold_mode:
            h_prem, h_base, h_click, h_views = self.MONOPOLY_HOURLY
            stage_label = f"HOLD_{prem_goal // 1000}K_RANK1"
        elif in_hold_mode:
            # Maqsadga yetildi -> prem_goal (665K+ sof Premium) ni 30 kunlik siklda ushlab turish
            hold_prem = max(700, round(prem_goal / (30.0 * 24.0)))
            h_prem, h_base, h_click, h_views = hold_prem, 100, 190, 1350
            stage_label = f"HOLD_{prem_goal // 1000}K"
        elif boost_hourly_extra > 0:
            # 2-bosqich (/plus300k yoki /plus400k) 7-9 kunlik kuchaytirish
            hold_prem = max(700, round(500_000 / (30.0 * 24.0)))
            h_prem = min(prem_remaining, hold_prem + int(boost_hourly_extra))
            h_base, h_click, h_views = 120, 220, 1550
            stage_label = f"STAGE2_BOOST_TO_{target_prem_total // 1000}K"
        else:
            h_prem, h_base, h_click, h_views = self.HOLD_500K_HOURLY
            for d1, d2, p, b, c, v in self.HOURLY_CURVE:
                if d1 <= day_num <= d2:
                    h_prem, h_base, h_click, h_views = p, b, c, v
                    break
            stage_label = f"STAGE1_RAMP_{target_prem_total // 1000}K"

        corridor_mult, zone_label = self.get_200k_corridor_multiplier(current_members)
        rank1_mult = 1.15 if monopoly_rank1_locked else 1.0

        exp_72h = ripen["expiring_72h"]
        # 72 soat (3 kun) oldindan almashtirish (27-kuni) alohida ustuvor navbatda ketadi
        pre_renew_hourly = round((exp_72h / 72.0) * 1.05) if exp_72h >= 20 else 0
        total_mult = corridor_mult * shield_mult * rank1_mult

        final_prem = round(h_prem * total_mult) + max(0, int(comp_qty))
        final_base = round(h_base * corridor_mult * shield_mult)
        final_click = round(h_click * max(1.0, shield_mult) * rank1_mult)
        final_views = round(h_views * max(1.0, shield_mult) * rank1_mult)

        return {
            "pre_renew_hourly": pre_renew_hourly,
            "prem_hourly": final_prem,
            "base_hourly": final_base,
            "click_hourly": final_click,
            "views_hourly": final_views,
            "exp_72h": exp_72h,
            "zone_label": zone_label,
            "stage_label": stage_label,
            "target_prem_total": int(target_prem_total),
            "target_base_total": int(target_base_total),
            "live_prem": live_prem,
            "corridor_mult": corridor_mult,
            "rank1_mult": rank1_mult,
            "total_mult": round(total_mult, 3),
        }

    def schedule_hourly_drops(self, hourly_targets: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Soatlik hajmni 4-5 ta tasodifiy tomchiga bo'lib, har 11-17 daqiqada (±18% tebranish bilan)
        navbatga (drip_queue) joylashtiradi.
        Natijada Telegram spam filtri bitta katta sakrash emas, tabiiy odamlar oqimini ko'radi.
        """
        now_ts = time.time()
        t_str = now_tashkent()
        drop_count = random.choice([4, 5])  # Soatiga 4 yoki 5 marta tomchilaydi
        scheduled: List[Dict[str, Any]] = []

        mapping = [
            ("pre_renew_prem", int(hourly_targets.get("pre_renew_hourly", 0))),
            ("prem", int(hourly_targets.get("prem_hourly", 0))),
            ("base_365d", int(hourly_targets.get("base_hourly", 0))),
            ("search_click", int(hourly_targets.get("click_hourly", 0))),
            ("views", int(hourly_targets.get("views_hourly", 0))),
        ]

        with self._lock, self._connect() as conn:
            for tier_group, total_qty in mapping:
                if total_qty < 20:
                    continue
                # QAT'IY TOMCHI CHEGARASI: Premium (prem / pre_renew_prem) har bir tomchisi <= 1,000 (500–1,000 oraliqda)!
                if tier_group in ("prem", "pre_renew_prem"):
                    min_drops = max(1, (total_qty + 999) // 1000)
                    # Ideal tomchi 500–1,000 oraliqda bo'lishi uchun sonini moslaymiz
                    eff_drops = max(drop_count, min_drops)
                    if total_qty >= 1000 and (total_qty / float(eff_drops)) < 500:
                        eff_drops = max(min_drops, total_qty // 700)
                    eff_drops = max(min_drops, min(eff_drops, 12))
                else:
                    eff_drops = drop_count

                # Tasodifiy vaznlar (bir xil robotdek bo'lmasligi uchun ±18% tebranish)
                weights = [random.uniform(0.82, 1.18) for _ in range(eff_drops)]
                w_sum = sum(weights)
                chunks: List[int] = []
                rem = total_qty
                for i in range(eff_drops):
                    if i == eff_drops - 1:
                        q = rem
                    else:
                        q = max(10, round(total_qty * (weights[i] / w_sum)))
                        rem = max(0, rem - q)
                    if q < 10:
                        continue
                    if tier_group in ("prem", "pre_renew_prem") and q > 1000:
                        # Hech bir Premium tomchi 1,000 dan oshmasin!
                        while q > 1000:
                            part = random.randint(650, 950)
                            chunks.append(part)
                            q -= part
                        if q >= 10:
                            chunks.append(q)
                    else:
                        chunks.append(q)

                if not chunks:
                    continue
                step_sec = max(240, int(3300 / max(1, len(chunks))))
                elapsed_sec = random.randint(15, 75)

                for i, q in enumerate(chunks):
                    if i > 0:
                        jitter = random.randint(-45, 45)
                        elapsed_sec += max(180, step_sec + jitter)
                    exec_ts = now_ts + elapsed_sec
                    conn.execute(
                        """
                        INSERT INTO drip_queue (tier_group, qty, execute_after_ts, executed, created_tashkent)
                        VALUES (?, ?, ?, 0, ?)
                        """,
                        (tier_group, q, exec_ts, t_str),
                    )
                    scheduled.append({
                        "tier_group": tier_group,
                        "qty": q,
                        "in_minutes": round(elapsed_sec / 60.0, 1),
                        "execute_after_ts": exec_ts,
                    })

        return scheduled

    def pop_due_drops(self) -> List[Dict[str, Any]]:
        """Vaqti yetgan tomchilarni navbatdan olib buyurtma urish uchun qaytaradi."""
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM drip_queue WHERE executed = 0 AND execute_after_ts <= ? ORDER BY execute_after_ts ASC",
                (now_ts,),
            ).fetchall()
            ids = [r["id"] for r in rows]
            if ids:
                ph = ",".join("?" for _ in ids)
                conn.execute(f"UPDATE drip_queue SET executed = 1 WHERE id IN ({ph})", ids)
            return [dict(r) for r in rows]

    def enqueue_counter_push(self, qty: int) -> None:
        """Raid hujumida ban qilingan/chiqib ketgan botlar o'rniga 1.65x MDH Search Click va 30d/45d Prem navbatga qo'shadi."""
        q = max(10, int(qty))
        now_ts = time.time()
        t_str = now_tashkent()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO drip_queue (tier_group, qty, execute_after_ts, executed, created_tashkent) VALUES ('prem', ?, ?, 0, ?)",
                (q, now_ts + 30, t_str),
            )
            conn.execute(
                "INSERT INTO drip_queue (tier_group, qty, execute_after_ts, executed, created_tashkent) VALUES ('search_click', ?, ?, 0, ?)",
                (q, now_ts + 45, t_str),
            )

    def get_upcoming_drops(self, limit: int = 12) -> List[Dict[str, Any]]:
        """Navbatda kutayotgan keyingi tomchilar jadvalini qaytaradi (Telegram hisobot uchun)."""
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, tier_group, qty, execute_after_ts FROM drip_queue WHERE executed = 0 ORDER BY execute_after_ts ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        out: List[Dict[str, Any]] = []
        for r in rows:
            mins = max(0.0, round((float(r["execute_after_ts"]) - now_ts) / 60.0, 1))
            out.append({
                "id": int(r["id"]),
                "tier_group": str(r["tier_group"]),
                "qty": int(r["qty"]),
                "in_minutes": mins,
            })
        return out

    def record_ripen_batch(
        self,
        order_id: str,
        farm_name: str,
        tier: str,
        qty: int,
        duration_days: int,
        farm_id: str = "",
        sent_ts: Optional[float] = None,
        pool: str = "MAIN",
    ) -> None:
        """Har bir yuborilgan Premium partiyani 48 soatlik pishish jadvaliga yozadi."""
        now_ts = float(sent_ts) if sent_ts is not None else time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO premium_ripen_ledger (order_id, farm_id, farm_name, tier, qty, sent_ts, ripen_ts, expires_ts, pool)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(order_id),
                    str(farm_id),
                    str(farm_name),
                    str(tier),
                    int(qty),
                    now_ts,
                    now_ts + 48 * 3600,
                    now_ts + max(1, int(duration_days)) * 86400,
                    str(pool or "MAIN"),
                ),
            )

    def enqueue_drop_replacement(self, tier_group: str, qty: int) -> None:
        """Chiqib ketgan (left) a'zolar o'rnini qoplash uchun avtomatik almashtirish tomchisini navbatga qo'shadi."""
        q = max(10, int(qty))
        now_ts = time.time()
        t_str = now_tashkent()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO drip_queue (tier_group, qty, execute_after_ts, executed, created_tashkent) VALUES (?, ?, ?, 0, ?)",
                (str(tier_group), q, now_ts + 45, t_str),
            )

    def deduct_premium_drop(self, is_ripe: bool, farm_id: str = "", order_id: str = "", count: int = 1) -> bool:
        """
        Guruhdan chiqib ketgan Premium a'zoni Pishgan (48h+) yoki Pishayotgan (<48h)
        hisoblagichidan darhol ayiradi (dropped_qty += count).
        """
        now_ts = time.time()
        n = max(1, int(count))
        cond = "ripen_ts <= ?" if is_ripe else "ripen_ts > ?"
        with self._lock, self._connect() as conn:
            row = None
            if order_id:
                row = conn.execute(
                    f"""
                    SELECT id, qty, dropped_qty FROM premium_ripen_ledger
                    WHERE order_id = ? AND expires_ts > ? AND qty > dropped_qty
                    ORDER BY sent_ts DESC LIMIT 1
                    """,
                    (str(order_id), now_ts),
                ).fetchone()
            if row is None and farm_id:
                row = conn.execute(
                    f"""
                    SELECT id, qty, dropped_qty FROM premium_ripen_ledger
                    WHERE farm_id = ? AND {cond} AND expires_ts > ? AND qty > dropped_qty
                    ORDER BY sent_ts DESC LIMIT 1
                    """,
                    (str(farm_id), now_ts, now_ts),
                ).fetchone()
            if row is None:
                row = conn.execute(
                    f"""
                    SELECT id, qty, dropped_qty FROM premium_ripen_ledger
                    WHERE {cond} AND expires_ts > ? AND qty > dropped_qty
                    ORDER BY sent_ts DESC LIMIT 1
                    """,
                    (now_ts, now_ts),
                ).fetchone()
            if row is None:
                # Agar aniq bucket bo'sh bo'lsa, istalgan tirik Premium partiyadan ayiramiz
                row = conn.execute(
                    """
                    SELECT id, qty, dropped_qty FROM premium_ripen_ledger
                    WHERE expires_ts > ? AND qty > dropped_qty
                    ORDER BY sent_ts DESC LIMIT 1
                    """,
                    (now_ts,),
                ).fetchone()
            if row is None:
                return False
            new_dropped = min(int(row["qty"]), int(row["dropped_qty"]) + n)
            conn.execute(
                "UPDATE premium_ripen_ledger SET dropped_qty = ? WHERE id = ?",
                (new_dropped, int(row["id"])),
            )
            return True

    def get_real_verified_premium_stats(self) -> Dict[str, Any]:
        """
        Telegram API chat_member orqali user_joins jadvaliga yozilgan HAQIQIY yulduzchali
        (is_premium = 1, status = 'joined') a'zolarni 48h+ (Pishgan), <48h (Pishmoqda),
        oddiy (yulduzchasiz) va kunma-kun (Toshkent sanasi) bo'yicha aniq hisoblaydi.
        """
        now_ts = time.time()
        ripe_cutoff = now_ts - 48 * 3600
        daily_map: Dict[str, Dict[str, int]] = {}
        ripe_real = 0
        ripening_real = 0
        regular_active = 0
        left_prem = 0
        star_lost_total = 0

        with self._lock, self._connect() as conn:
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            if has_uj:
                cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
                has_sl = "star_lost" in cols
                sel = "SELECT joined_ts, is_premium, status, star_lost FROM user_joins" if has_sl else "SELECT joined_ts, is_premium, status, 0 AS star_lost FROM user_joins"
                rows = conn.execute(sel).fetchall()
                for r in rows:
                    st = str(r["status"] or "active").strip().lower()
                    is_p = int(r["is_premium"] or 0)
                    sl = int(r["star_lost"] or 0)
                    jts = float(r["joined_ts"] or 0.0)
                    if sl:
                        star_lost_total += 1
                    if st == "left":
                        if is_p or sl:
                            left_prem += 1
                        continue
                    d_str = datetime.fromtimestamp(jts, tz=TASHKENT_TZ).strftime("%Y-%m-%d") if jts > 0 else "noma'lum"
                    if d_str not in daily_map:
                        daily_map[d_str] = {"prem_ripe": 0, "prem_ripening": 0, "regular": 0}
                    if is_p and not sl:
                        if jts <= ripe_cutoff:
                            ripe_real += 1
                            daily_map[d_str]["prem_ripe"] += 1
                        else:
                            ripening_real += 1
                            daily_map[d_str]["prem_ripening"] += 1
                    else:
                        regular_active += 1
                        daily_map[d_str]["regular"] += 1

        daily_list = [
            {"date": d, **daily_map[d]}
            for d in sorted(daily_map.keys())
        ]
        return {
            "ripe_48h_plus": ripe_real,
            "ripening_in_progress": ripening_real,
            "total_real_premium": ripe_real + ripening_real,
            "regular_active": regular_active,
            "left_premium": left_prem,
            "star_lost_total": star_lost_total,
            "daily_breakdown": daily_list,
        }

    def get_exact_ripen_stats(self) -> Dict[str, int]:
        """
        live_prem (Pishgan 48h+ / Pishmoqda <48h) FAQAT Telegram API orqali tasdiqlangan
        haqiqiy yulduzchali (is_premium=1, status!='left', star_lost=0) a'zolardan hisoblanadi.
        expiring_72h har bir a'zoning aniq kirgan timestamp (joined_ts) soatiga bog'lanadi:
        27-kunga yetishi bilan (30 kun tugashiga <=72 soat qolganda) pre_renew_prem navbatiga tushadi!
        """
        now_ts = time.time()
        real = self.get_real_verified_premium_stats()
        day27_cutoff = now_ts - 27 * 86400
        day30_cutoff = now_ts - 30 * 86400
        exp_72h_ts = 0
        with self._lock, self._connect() as conn:
            has_uj = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='user_joins'"
            ).fetchone()
            if has_uj:
                cols = {c["name"] for c in conn.execute("PRAGMA table_info(user_joins)").fetchall()}
                sl_cond = "AND COALESCE(star_lost, 0) = 0" if "star_lost" in cols else ""
                pr_cond = "AND COALESCE(pre_renewed, 0) = 0" if "pre_renewed" in cols else ""
                exp_72h_ts = int(conn.execute(
                    f"""
                    SELECT COUNT(*) AS c FROM user_joins
                    WHERE is_premium = 1 AND LOWER(COALESCE(status, 'member')) != 'left' {sl_cond} {pr_cond}
                      AND joined_ts <= ? AND joined_ts > ?
                    """,
                    (day27_cutoff, day30_cutoff),
                ).fetchone()["c"])
            exp_72h_ledger = int(conn.execute(
                "SELECT COALESCE(SUM(MAX(0, qty - dropped_qty)), 0) AS s FROM premium_ripen_ledger WHERE expires_ts > ? AND expires_ts <= ?",
                (now_ts, now_ts + 72 * 3600),
            ).fetchone()["s"])
        exp_72h = exp_72h_ts if exp_72h_ts > 0 else exp_72h_ledger
        return {
            "ripe_48h_plus": int(real["ripe_48h_plus"]),
            "ripening_in_progress": int(real["ripening_in_progress"]),
            "expiring_72h": exp_72h,
            "regular_active": int(real["regular_active"]),
            "star_lost_total": int(real.get("star_lost_total", 0)),
        }

    def get_pool_ripen_stats(self, pool: str) -> Dict[str, int]:
        """Berilgan pool (masalan MINI_POOL_165K) bo'yicha 48h+ pishgan, 72h+ tasdiqlangan va 72h tugaydigan sonini qaytaradi."""
        now_ts = time.time()
        cutoff_72h = now_ts - 72 * 3600
        with self._lock, self._connect() as conn:
            ripe = int(conn.execute(
                "SELECT COALESCE(SUM(MAX(0, qty - dropped_qty)), 0) AS s FROM premium_ripen_ledger WHERE pool = ? AND ripen_ts <= ? AND expires_ts > ?",
                (pool, now_ts, now_ts),
            ).fetchone()["s"])
            confirmed_72h = int(conn.execute(
                "SELECT COALESCE(SUM(MAX(0, qty - dropped_qty)), 0) AS s FROM premium_ripen_ledger WHERE pool = ? AND sent_ts <= ? AND expires_ts > ?",
                (pool, cutoff_72h, now_ts),
            ).fetchone()["s"])
            ripening = int(conn.execute(
                "SELECT COALESCE(SUM(MAX(0, qty - dropped_qty)), 0) AS s FROM premium_ripen_ledger WHERE pool = ? AND ripen_ts > ? AND expires_ts > ?",
                (pool, now_ts, now_ts),
            ).fetchone()["s"])
            exp_72h = int(conn.execute(
                "SELECT COALESCE(SUM(MAX(0, qty - dropped_qty)), 0) AS s FROM premium_ripen_ledger WHERE pool = ? AND expires_ts > ? AND expires_ts <= ?",
                (pool, now_ts, now_ts + 72 * 3600),
            ).fetchone()["s"])
        return {
            "ripe_48h_plus": ripe,
            "confirmed_72h_plus": confirmed_72h,
            "ripening_in_progress": ripening,
            "expiring_72h": exp_72h,
        }

    def get_active_farm_usage(self, farm_id: str, now_ts: Optional[float] = None) -> int:
        """
        Cheksiz aylana (infinite loop) uchun: max_cap_per_link limitini tekshirganda
        jami tarixiy buyurtmalarni emas, FAQAT hali muddati tugamagan tirik buyurtmalarni (expires_ts > now) hisoblaydi!
        """
        ts = float(now_ts) if now_ts is not None else time.time()
        with self._lock, self._connect() as conn:
            has_fo = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='failover_orders'"
            ).fetchone()
            if has_fo:
                return int(conn.execute(
                    """
                    SELECT COALESCE(SUM(quantity), 0) AS c
                    FROM failover_orders
                    WHERE farm_id = ? AND expires_ts > ? AND status NOT IN ('Canceled', 'Refunded')
                    """,
                    (farm_id, ts),
                ).fetchone()["c"])
            return int(conn.execute(
                """
                SELECT COALESCE(SUM(qty), 0) AS c
                FROM premium_ripen_ledger
                WHERE (farm_id = ? OR farm_name = ?) AND expires_ts > ?
                """,
                (farm_id, farm_id, ts),
            ).fetchone()["c"])

    def get_available_cap(self, farm_id: str, max_cap_per_link: int, now_ts: Optional[float] = None) -> int:
        """Berilgan ferma uchun hali band qilinmagan tirik (expires_ts > now) sig'imni qaytaradi."""
        active_used = self.get_active_farm_usage(farm_id, now_ts=now_ts)
        return max(0, int(max_cap_per_link) - active_used)
