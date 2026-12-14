"""גיבוי יומי של ה-DB: עותק עקבי (sqlite backup API) לתיקיית הגיבויים, נשמרים N האחרונים.

שם הקובץ: affiliate_finder-YYYY-MM-DD.db. גיבוי של אותו יום לא נוצר פעמיים.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

PREFIX = "affiliate_finder-"


def backup_path(backup_dir: Path, day: str) -> Path:
    return backup_dir / f"{PREFIX}{day}.db"


def backups(backup_dir: Path) -> list[Path]:
    """הגיבויים הקיימים, מהישן לחדש (התאריך בשם ממיין נכון)."""
    if not backup_dir.exists():
        return []
    return sorted(backup_dir.glob(f"{PREFIX}*.db"))


def backup_db(db_path: Path, backup_dir: Path, now: datetime, keep: int = 14) -> Path | None:
    """מגבה פעם ביום. None = כבר גובה היום או שאין DB. מוחק גיבויים מעבר ל-keep."""
    if not db_path.exists():
        return None
    target = backup_path(backup_dir, now.date().isoformat())
    if target.exists():
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    # backup API ולא העתקת קובץ: עותק עקבי גם כשהבוט כותב באותו רגע
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    tmp.replace(target)
    for old in backups(backup_dir)[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
        log.info("גיבוי ישן נמחק: %s", old.name)
    log.info("ה-DB גובה: %s", target.name)
    return target
