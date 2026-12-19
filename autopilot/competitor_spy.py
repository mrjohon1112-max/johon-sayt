import sqlite3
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


def _now_str() -> str:
    return datetime.now(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S (Toshkent)")


class CompetitorSpy:
    """
    Raqiblar Razvedkasi (/comp komandasi):
    - /comp TOP1 @yangi_silka 202000 7500
    - Raqib @username/silka o'zgarishi va kunlik o'sishini saqlaydi.
    - Raqib tezligi oshsa (daily_growth >= 5000 yoki oldingisidan >= 20% tezlashsa)
      avtopilot tezligini avtomatik 1.35x ustun qilib moslashtiradi.
    """

    SURGE_DAILY_THRESHOLD = 5000
    ADVANTAGE_MULT = 1.35

    @classmethod
    def compute_boost_multiplier(cls, daily_growth: int, prev_growth: int = 0) -> float:
        """Raqib o'sish tezligiga qarab 1.25x–1.50x dinamik koeffitsient qaytaradi."""
        g = int(daily_growth)
        pg = int(prev_growth)
        rel_surge = pg > 0 and g >= int(pg * 1.2)
        if g >= 20_000 or (pg > 0 and g >= int(pg * 1.6) and g >= 6000):
            return 1.50
        if g >= 10_000 or (pg > 0 and g >= int(pg * 1.35) and g >= 5000):
            return 1.35
        if g >= cls.SURGE_DAILY_THRESHOLD or (rel_surge and g >= 2500):
            return 1.25
        return 1.0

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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS competitors (
                    tag TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    prev_username TEXT NOT NULL DEFAULT '',
                    members INTEGER NOT NULL DEFAULT 0,
                    daily_growth INTEGER NOT NULL DEFAULT 0,
                    prev_daily_growth INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL,
                    updated_ts REAL NOT NULL
                )
                """
            )

    def record(self, tag: str, username: str, members: int, daily_growth: int) -> Dict[str, Any]:
        tag_clean = tag.strip().upper()
        user_clean = username.strip()
        now_ts = time.time()
        now_s = _now_str()

        with self._lock, self._connect() as conn:
            old = conn.execute("SELECT * FROM competitors WHERE tag = ?", (tag_clean,)).fetchone()
            prev_user = old["username"] if old else ""
            prev_growth = int(old["daily_growth"]) if old else 0
            username_changed = bool(prev_user and prev_user.lower() != user_clean.lower())
            boost_mult = self.compute_boost_multiplier(daily_growth, prev_growth)
            surge = boost_mult > 1.0

            conn.execute(
                """
                INSERT INTO competitors (tag, username, prev_username, members, daily_growth, prev_daily_growth, updated_at, updated_ts)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(tag) DO UPDATE SET
                    prev_username = competitors.username,
                    username = excluded.username,
                    members = excluded.members,
                    prev_daily_growth = competitors.daily_growth,
                    daily_growth = excluded.daily_growth,
                    updated_at = excluded.updated_at,
                    updated_ts = excluded.updated_ts
                """,
                (tag_clean, user_clean, prev_user, int(members), int(daily_growth), prev_growth, now_s, now_ts),
            )

        return {
            "tag": tag_clean,
            "username": user_clean,
            "prev_username": prev_user,
            "username_changed": username_changed,
            "members": int(members),
            "daily_growth": int(daily_growth),
            "surge": surge,
            "boost_mult": boost_mult,
            "updated_at": now_s,
        }

    def update_from_telegram_scan(self, tag: str, username: str, live_members: int) -> Optional[Dict[str, Any]]:
        """Telegram API orqali olingan jonli a'zo sonidan real kunlik o'sishni hisoblab yangilaydi."""
        tag_clean = tag.strip().upper()
        now_ts = time.time()
        with self._lock, self._connect() as conn:
            old = conn.execute("SELECT * FROM competitors WHERE tag = ?", (tag_clean,)).fetchone()
        if not old:
            return self.record(tag_clean, username, live_members, 0)
        elapsed_sec = max(60.0, now_ts - float(old["updated_ts"] or 0.0))
        if elapsed_sec < 900.0:
            return None
        prev_members = int(old["members"] or 0)
        delta = max(0, int(live_members) - prev_members)
        if prev_members <= 0:
            est_daily = int(old["daily_growth"] or 0)
        else:
            est_daily = int(round((delta / elapsed_sec) * 86400.0))
        return self.record(tag_clean, username, int(live_members), est_daily)

    def list_all(self) -> List[Dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM competitors ORDER BY members DESC").fetchall()
            return [dict(r) for r in rows]

    def get_competitor_boost(self) -> tuple[float, str]:
        """Oxirgi 48 soat ichida raqib tezligi oshgan bo'lsa 1.25x–1.50x qaytaradi."""
        cutoff = time.time() - 48 * 3600
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM competitors WHERE updated_ts >= ? ORDER BY daily_growth DESC",
                (cutoff,),
            ).fetchall()
        best_mult = 1.0
        best_who = "NORMAL"
        for r in rows:
            m = self.compute_boost_multiplier(int(r["daily_growth"]), int(r["prev_daily_growth"]))
            if m > best_mult:
                best_mult = m
                best_who = f"{r['tag']} ({r['username']}, +{int(r['daily_growth']):,}/kun)"
        return best_mult, best_who

    def handle_command(self, text: str) -> Optional[str]:
        parts = text.strip().split()
        if not parts or not parts[0].lower().startswith("/comp"):
            return None
        if len(parts) == 1:
            items = self.list_all()
            if not items:
                return "🕵️ Raqiblar ro'yxati bo'sh.\nNamuna: /comp TOP1 @yangi_silka 202000 7500"
            lines = ["🕵️ RAQIBLAR RAZVEDKASI:"]
            for it in items:
                lines.append(f"• {it['tag']} | {it['username']} | {it['members']:,} a'zo | +{it['daily_growth']:,}/kun ({it['updated_at']})")
            boost, who = self.get_competitor_boost()
            lines.append(f"\n⚡ Avtopilot ustunlik koeffitsienti: {boost:.2f}x ({who})")
            return "\n".join(lines)

        if len(parts) < 5:
            return "⚠️ Format: /comp TAG @username azolar kunlik_osish\nMasalan: /comp TOP1 @yangi_silka 202000 7500"

        tag, username = parts[1], parts[2]
        try:
            members = int(parts[3].replace(",", "").replace("_", ""))
            daily_growth = int(parts[4].replace(",", "").replace("_", ""))
        except ValueError:
            return "⚠️ A'zolar va kunlik o'sish butun son bo'lishi kerak. Masalan: /comp TOP1 @yangi_silka 202000 7500"

        rec = self.record(tag, username, members, daily_growth)
        lines = [
            f"🕵️ RAQIB YANGILANDI: {rec['tag']}",
            f"• Link: {rec['username']}" + (f" (🔄 oldingi: {rec['prev_username']})" if rec["username_changed"] else ""),
            f"• A'zolar: {rec['members']:,} | Kunlik o'sish: +{rec['daily_growth']:,}/kun",
        ]
        if rec["surge"]:
            lines.append(f"🚀 Raqib tezligi oshdi! Tomchilab urish tezligi avtomatik {rec['boost_mult']:.2f}x ustun rejimga o'tkazildi.")
        else:
            lines.append("🛡️ Raqib tezligi me'yorda (1.00x).")
        return "\n".join(lines)
