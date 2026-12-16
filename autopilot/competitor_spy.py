import sqlite3
import time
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

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=30000")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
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

        with self._connect() as conn:
            old = conn.execute("SELECT * FROM competitors WHERE tag = ?", (tag_clean,)).fetchone()
            prev_user = old["username"] if old else ""
            prev_growth = int(old["daily_growth"]) if old else 0
            username_changed = bool(prev_user and prev_user.lower() != user_clean.lower())
            surge = (daily_growth >= self.SURGE_DAILY_THRESHOLD) or (prev_growth > 0 and daily_growth >= prev_growth * 1.2)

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
            "boost_mult": self.ADVANTAGE_MULT if surge else 1.0,
            "updated_at": now_s,
        }

    def list_all(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM competitors ORDER BY members DESC").fetchall()
            return [dict(r) for r in rows]

    def get_competitor_boost(self) -> tuple[float, str]:
        """Oxirgi 48 soat ichida raqib tezligi oshgan bo'lsa 1.35x qaytaradi."""
        cutoff = time.time() - 48 * 3600
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM competitors WHERE updated_ts >= ? ORDER BY daily_growth DESC",
                (cutoff,),
            ).fetchall()
        for r in rows:
            if int(r["daily_growth"]) >= self.SURGE_DAILY_THRESHOLD or (
                int(r["prev_daily_growth"]) > 0 and int(r["daily_growth"]) >= int(r["prev_daily_growth"]) * 1.2
            ):
                return self.ADVANTAGE_MULT, f"{r['tag']} ({r['username']}, +{int(r['daily_growth']):,}/kun)"
        return 1.0, "NORMAL"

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
