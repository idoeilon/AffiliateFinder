"""טבלת הטיוטות ותור הפרסום (SQLite, באותו DB של האיתור).

מחזור החיים של טיוטה:
  pending   - נשלחה לטלגרם, מחכה ל-✅ / ❌
  queued    - אושרה ושובצה לסלוט פרסום (scheduled_for)
  skipped   - דולגה
  expired   - לא אושרה תוך approval_hours
  published / failed - בשלבים הבאים (פרסום ב-Meta)

כל מעבר סטטוס הוא UPDATE עם תנאי על הסטטוס הנוכחי, כך שלחיצה כפולה
או עדכון שמגיע פעמיים מטלגרם לא משנים כלום בפעם השנייה.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DRAFTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    title TEXT,
    price_ils INTEGER,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    data TEXT,
    video_path TEXT,
    music_track TEXT,
    telegram_message_id INTEGER,
    scheduled_for TEXT,
    published_at TEXT,
    error TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS drafts_status ON drafts(status);
"""

PUBLISH_DEFAULTS = {
    "timezone": "Asia/Jerusalem",
    "slots": ["12:30", "17:30", "20:30"],
    "approval_hours": 48,
    "poll_seconds": 50,
}

# סטטוסים שתופסים סלוט
_SLOT_TAKEN = ("queued", "publishing", "published")


def publish_settings(config: dict) -> dict:
    return {**PUBLISH_DEFAULTS, **(config.get("publish") or {})}


def local_now(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(DRAFTS_SCHEMA)
    # DB מגרסה קודמת: מוסיפים עמודות שנוספו מאז
    columns = {row[1] for row in conn.execute("PRAGMA table_info(drafts)")}
    if "music_track" not in columns:
        conn.execute("ALTER TABLE drafts ADD COLUMN music_track TEXT")
    return conn


def add_draft(db_path: Path, draft, created_at: datetime) -> int:
    """רושם טיוטה שנשלחה לטלגרם (סטטוס pending) ומחזיר את המזהה שלה."""
    p = draft.product
    stamp = created_at.isoformat(timespec="seconds")
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO drafts (source, product_id, title, price_ils, created_at, status, data,"
            " video_path, music_track, updated_at) VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
            (p.source, p.id, p.title, draft.price_ils, stamp,
             json.dumps(draft.to_dict(), ensure_ascii=False), draft.video_path,
             draft.music_track, stamp))
        return int(cur.lastrowid)


def set_message_id(db_path: Path, draft_id: int, message_id: int) -> None:
    with _connect(db_path) as conn:
        conn.execute("UPDATE drafts SET telegram_message_id = ? WHERE id = ?", (message_id, draft_id))


def get_draft(db_path: Path, draft_id: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return dict(row) if row else None


def transition(db_path: Path, draft_id: int, from_statuses: tuple[str, ...], to_status: str,
               now: datetime, **fields) -> bool:
    """מעבר סטטוס אטומי. False = הטיוטה לא הייתה באחד מ-from_statuses (כבר טופלה)."""
    sets = ", ".join(["status = ?", "updated_at = ?"] + [f"{k} = ?" for k in fields])
    marks = ", ".join("?" for _ in from_statuses)
    with _connect(db_path) as conn:
        cur = conn.execute(
            f"UPDATE drafts SET {sets} WHERE id = ? AND status IN ({marks})",
            (to_status, now.isoformat(timespec="seconds"), *fields.values(), draft_id, *from_statuses))
        return cur.rowcount == 1


def taken_slots(db_path: Path) -> set[str]:
    marks = ", ".join("?" for _ in _SLOT_TAKEN)
    with _connect(db_path) as conn:
        rows = conn.execute(f"SELECT scheduled_for FROM drafts WHERE status IN ({marks})"
                            " AND scheduled_for IS NOT NULL", _SLOT_TAKEN)
        return {r[0] for r in rows}


def next_free_slot(now: datetime, slots: list[str], taken: set[str], days: int = 30) -> datetime:
    """הסלוט הפנוי הבא אחרי now (now עם אזור זמן). שעה שכבר עברה היום -> מחר."""
    for day in range(days):
        date = (now + timedelta(days=day)).date()
        for slot in sorted(slots):
            hour, minute = (int(x) for x in slot.split(":"))
            candidate = datetime(date.year, date.month, date.day, hour, minute, tzinfo=now.tzinfo)
            if candidate > now and candidate.isoformat(timespec="seconds") not in taken:
                return candidate
    raise RuntimeError(f"אין סלוט פנוי ב-{days} הימים הקרובים")


def approve(db_path: Path, draft_id: int, now: datetime, slots: list[str]) -> datetime | None:
    """pending -> queued בסלוט הפנוי הבא. None = הטיוטה כבר לא ממתינה."""
    slot = next_free_slot(now, slots, taken_slots(db_path))
    ok = transition(db_path, draft_id, ("pending",), "queued", now,
                    scheduled_for=slot.isoformat(timespec="seconds"))
    return slot if ok else None


def unqueue(db_path: Path, draft_id: int, now: datetime) -> bool:
    """ביטול אישור: queued -> pending, והסלוט מתפנה."""
    return transition(db_path, draft_id, ("queued",), "pending", now, scheduled_for=None)


def skip(db_path: Path, draft_id: int, now: datetime) -> bool:
    return transition(db_path, draft_id, ("pending",), "skipped", now)


def expire_pending(db_path: Path, now: datetime, hours: float) -> list[dict]:
    """טיוטות שמחכות יותר מ-hours שעות -> expired. מחזיר את מה שפג, לעדכון ההודעות."""
    cutoff = now - timedelta(hours=hours)
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM drafts WHERE status = 'pending'")]
    expired = []
    for row in rows:
        if datetime.fromisoformat(row["created_at"]) <= cutoff and \
                transition(db_path, row["id"], ("pending",), "expired", now):
            expired.append(row)
    return expired
