"""יומן אירועים ומצב קבוע, באותו DB של האיתור.

events - שגיאות ואירועים לאורך היום (איתור שנכשל, תוכן שנכשל...), לדוח היומי.
state  - ערכים קבועים בין הפעלות: מתי נשלח הדוח האחרון, האם הפרסום מושהה (/pause).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    at TEXT NOT NULL,          -- ISO (עם אזור זמן אם ידוע)
    kind TEXT NOT NULL,        -- pipeline / content / publish ...
    level TEXT NOT NULL,       -- error / info
    message TEXT,
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT PRIMARY KEY,
    value TEXT,
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def record_event(db_path: Path, kind: str, message: str, at: datetime | None = None,
                 level: str = "error") -> None:
    """רושם אירוע. כשל ברישום לא מפיל את מה שקרא לו."""
    at = at or datetime.now().astimezone()
    try:
        with _connect(db_path) as conn:
            conn.execute("INSERT INTO events (at, kind, level, message) VALUES (?, ?, ?, ?)",
                         (at.isoformat(timespec="seconds"), kind, level, message[:2000]))
    except sqlite3.Error:
        log.exception("רישום אירוע נכשל")


def events(db_path: Path, level: str | None = None) -> list[dict]:
    if not db_path.exists():
        return []
    with _connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        query = "SELECT * FROM events" + (" WHERE level = ?" if level else "") + " ORDER BY at"
        return [dict(r) for r in conn.execute(query, (level,) if level else ())]


def get_state(db_path: Path, key: str, default: str = "") -> str:
    if not db_path.exists():
        return default
    with _connect(db_path) as conn:
        row = conn.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return row[0] if row and row[0] is not None else default


def set_state(db_path: Path, key: str, value: str) -> None:
    with _connect(db_path) as conn:
        conn.execute("INSERT INTO state (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (key, value))
