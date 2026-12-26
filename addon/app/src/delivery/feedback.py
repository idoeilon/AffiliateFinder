"""למה נדחה / מה היה טוב: אחרי ❌ הבוט שואל "למה?", ואחרי ✅ (לא חובה) "מה היה טוב?".

- כפתורים: נועה / תמונות / קצב / טקסט / הוק / מוצר / אחר. אפשר כמה סיבות לאותה טיוטה; לחיצה שנייה מבטלת.
- נשמר לכל טיוטה (draft_feedback), וההחלטה עצמה (draft_decisions) - כדי לחשב אחוז אישור שבועי.
- ב-/report ובדוח היומי: 7 הימים האחרונים - אחוז אישור, וכמה פעמים כל סיבה.

callback_data: "fbr<קוד>:<draft_id>" (סיבת דחייה), "fbg<קוד>:<draft_id>" (מה היה טוב).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

REASONS = [("noa", "נועה"), ("img", "תמונות"), ("pace", "קצב"), ("text", "טקסט"), ("hook", "הוק"),
           ("prod", "מוצר"), ("other", "אחר")]
NAMES = dict(REASONS)
KINDS = {"r": "reject", "g": "good"}
QUESTIONS = {"reject": "❓ <b>למה?</b> {name} (אפשר לבחור כמה)", "good": "💚 <b>מה היה טוב?</b> {name} (לא חובה)"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS draft_feedback (
    draft_id INTEGER NOT NULL,
    kind TEXT NOT NULL,          -- reject / good
    reason TEXT NOT NULL,        -- noa / img / pace / text / hook / prod / other
    at TEXT NOT NULL,
    PRIMARY KEY (draft_id, kind, reason)
);
CREATE TABLE IF NOT EXISTS draft_decisions (
    draft_id INTEGER PRIMARY KEY,
    decision TEXT NOT NULL,      -- approved / rejected
    at TEXT NOT NULL
);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def buttons(kind: str, draft_id: int) -> list[list[tuple[str, str]]]:
    """שתי שורות כפתורים לשאלה. kind: reject / good. סיבה שנבחרה מסומנת ב-✓."""
    letter = "r" if kind == "reject" else "g"
    cells = [(name, f"fb{letter}{code}:{draft_id}") for code, name in REASONS]
    return [cells[:4], cells[4:]]


def marked_buttons(db_path: Path, kind: str, draft_id: int) -> list[list[tuple[str, str]]]:
    chosen = set(reasons(db_path, draft_id, kind))
    return [[(("✓ " if data[len("fb") + 1:].split(":")[0] in chosen else "") + text, data) for text, data in row]
            for row in buttons(kind, draft_id)]


def record_decision(db_path: Path, draft_id: int, decision: str, now: datetime) -> None:
    """approved / rejected. ביטול אישור (undo) = clear_decision."""
    with _connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO draft_decisions (draft_id, decision, at) VALUES (?, ?, ?)",
                     (draft_id, decision, now.isoformat(timespec="seconds")))


def clear_decision(db_path: Path, draft_id: int) -> None:
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM draft_decisions WHERE draft_id = ?", (draft_id,))
        conn.execute("DELETE FROM draft_feedback WHERE draft_id = ?", (draft_id,))


def toggle(db_path: Path, draft_id: int, kind: str, reason: str, now: datetime) -> bool:
    """מוסיף סיבה, או מוריד אם כבר נבחרה. מחזיר True אם עכשיו היא מסומנת."""
    if reason not in NAMES or kind not in QUESTIONS:
        raise ValueError(f"סיבה לא מוכרת: {kind}/{reason}")
    with _connect(db_path) as conn:
        gone = conn.execute("DELETE FROM draft_feedback WHERE draft_id = ? AND kind = ? AND reason = ?",
                            (draft_id, kind, reason)).rowcount
        if gone:
            return False
        conn.execute("INSERT INTO draft_feedback (draft_id, kind, reason, at) VALUES (?, ?, ?, ?)",
                     (draft_id, kind, reason, now.isoformat(timespec="seconds")))
        return True


def reasons(db_path: Path, draft_id: int, kind: str) -> list[str]:
    with _connect(db_path) as conn:
        return [r[0] for r in conn.execute("SELECT reason FROM draft_feedback WHERE draft_id = ? AND kind = ? "
                                           "ORDER BY at", (draft_id, kind))]


def parse(action: str) -> tuple[str, str] | None:
    """"fbrnoa" -> ("reject", "noa"). None = לא כפתור משוב."""
    if not action.startswith("fb") or len(action) < 4 or action[2] not in KINDS:
        return None
    kind, reason = KINDS[action[2]], action[3:]
    return (kind, reason) if reason in NAMES else None


def _since(stamp: str, cutoff: datetime) -> bool:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return False
    if moment.tzinfo is None and cutoff.tzinfo is not None:
        moment = moment.replace(tzinfo=cutoff.tzinfo)
    return moment >= cutoff


def weekly(db_path: Path, now: datetime, days: int = 7) -> dict:
    """{"approved", "rejected", "rate", "reject": {סיבה: כמה}, "good": {...}} ל-days הימים האחרונים."""
    out = {"approved": 0, "rejected": 0, "rate": None, "reject": {}, "good": {}}
    if not Path(db_path).exists():
        return out
    cutoff = now - timedelta(days=days)
    with _connect(db_path) as conn:
        for decision, at in conn.execute("SELECT decision, at FROM draft_decisions"):
            if _since(at, cutoff) and decision in ("approved", "rejected"):
                out[decision] += 1
        for kind, reason, at in conn.execute("SELECT kind, reason, at FROM draft_feedback"):
            if _since(at, cutoff):
                out[kind][reason] = out[kind].get(reason, 0) + 1
    total = out["approved"] + out["rejected"]
    out["rate"] = out["approved"] / total if total else None
    return out


def report_lines(db_path: Path, now: datetime) -> list[str]:
    """שורות לדוח: אחוז אישור ו-סיבות, 7 ימים. בלי החלטות בשבוע - בלי שורות."""
    data = weekly(db_path, now)
    if data["rate"] is None:
        return []
    lines = [f"\n🗳️ <b>אישורים ב-7 ימים</b>: {data['rate']:.0%} "
             f"({data['approved']} ✅ · {data['rejected']} ❌)"]
    for kind, title in (("reject", "למה ❌"), ("good", "מה היה טוב")):
        counts = sorted(data[kind].items(), key=lambda kv: (-kv[1], kv[0]))
        if counts:
            lines.append(f"• {title}: " + ", ".join(f"{NAMES[k]} {v}" for k, v in counts))
    return lines
