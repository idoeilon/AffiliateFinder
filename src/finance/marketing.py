"""תקציב שיווק ממומן - מודל בלבד, בלי הוצאות בפועל.

- התקציב החודשי בשקלים (finance.marketing_budget_monthly_ils), ברירת מחדל 0 = אין הוצאות.
- כל הוצאה מתחילה כבקשה (pending) ונשלחת לטלגרם עם ✅ / ❌.
- רק ✅ שלך מאשר אותה, ורק אם היא עדיין נכנסת בתקציב של החודש (נבדק שוב באישור).
- אישור רק מסמן את הבקשה כ-approved. אין כאן שום קריאה לפלטפורמת פרסום.
"""

from __future__ import annotations

import html
import sqlite3
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS ad_spend_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    amount_ils REAL NOT NULL,
    purpose TEXT,
    draft_id INTEGER,          -- הפוסט לקידום, אם יש
    status TEXT NOT NULL,      -- pending / approved / rejected
    decided_at TEXT,
    telegram_message_id INTEGER,
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
"""


class SpendError(ValueError):
    pass


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _same_month(stamp: str, now: datetime) -> bool:
    moment = datetime.fromisoformat(stamp).astimezone(now.tzinfo)
    return (moment.year, moment.month) == (now.year, now.month)


def approved_this_month(db_path: Path, now: datetime) -> float:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT amount_ils, decided_at FROM ad_spend_requests "
                            "WHERE status = 'approved'").fetchall()
    return sum(r["amount_ils"] for r in rows if r["decided_at"] and _same_month(r["decided_at"], now))


def remaining(db_path: Path, budget_ils: float, now: datetime) -> float:
    return max(0.0, float(budget_ils) - approved_this_month(db_path, now))


def create_request(db_path: Path, amount_ils: float, purpose: str, budget_ils: float, now: datetime,
                   draft_id: int | None = None) -> int:
    """בקשת הוצאה חדשה (pending). SpendError אם הסכום לא תקין או חורג מהתקציב."""
    amount = float(amount_ils)
    if amount <= 0:
        raise SpendError("הסכום חייב להיות חיובי")
    left = remaining(db_path, budget_ils, now)
    if amount > left:
        raise SpendError(f"חורג מהתקציב: נשארו ₪{left:g} החודש (תקציב ₪{float(budget_ils):g})")
    with _connect(db_path) as conn:
        cur = conn.execute("INSERT INTO ad_spend_requests (created_at, amount_ils, purpose, draft_id, status) "
                           "VALUES (?, ?, ?, ?, 'pending')",
                           (now.isoformat(timespec="seconds"), amount, purpose, draft_id))
        return int(cur.lastrowid)


def get_request(db_path: Path, request_id: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM ad_spend_requests WHERE id = ?", (request_id,)).fetchone()
    return dict(row) if row else None


def set_message_id(db_path: Path, request_id: int, message_id: int) -> None:
    with _connect(db_path) as conn:
        conn.execute("UPDATE ad_spend_requests SET telegram_message_id = ? WHERE id = ?",
                     (message_id, request_id))


def decide(db_path: Path, request_id: int, approve: bool, budget_ils: float, now: datetime) -> str:
    """✅ / ❌ מטלגרם. מחזיר את הסטטוס החדש. אישור שחורג מהתקציב נדחה."""
    row = get_request(db_path, request_id)
    if not row:
        raise SpendError("הבקשה לא נמצאה")
    if row["status"] != "pending":
        raise SpendError(f"כבר טופלה ({row['status']})")
    status = "rejected"
    if approve:
        if row["amount_ils"] > remaining(db_path, budget_ils, now):
            raise SpendError("אין מספיק תקציב החודש - הבקשה נשארת ממתינה")
        status = "approved"
    with _connect(db_path) as conn:
        conn.execute("UPDATE ad_spend_requests SET status = ?, decided_at = ? WHERE id = ? AND status = 'pending'",
                     (status, now.isoformat(timespec="seconds"), request_id))
    return status


def request_message(row: dict, left_ils: float):
    """הודעת הבקשה בטלגרם, עם כפתורי ✅ / ❌."""
    text = (f"💸 <b>בקשת הוצאה לשיווק ממומן</b>\n"
            f"סכום: ₪{row['amount_ils']:g}\n"
            f"מטרה: {html.escape(row.get('purpose') or '-')}\n"
            f"נשאר בתקציב החודש: ₪{left_ils:g}\n"
            f"(מודל בלבד - אישור לא מוציא כסף בפועל)")
    buttons = [[("✅ לאשר", f"spendok:{row['id']}"), ("❌ לדחות", f"spendno:{row['id']}")]]
    return text, buttons
