"""
Shared SQLite connection & concurrency helpers for all autopilot threads.
Ensures WAL mode, 30s busy_timeout, NORMAL sync, and a single process-wide
re-entrant write lock so concurrent threads never hit `database is locked`.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

DB_WRITE_LOCK = threading.RLock()


def connect_sqlite(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn
