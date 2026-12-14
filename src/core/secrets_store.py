"""סודות שנוצרים בזמן ריצה (למשל ה-refresh token המתחלף של TikTok).

לא ב-DB: ה-DB יושב ב-/share, שגלויה ב-Samba ומגובה לתיקיית backups. במקום זה
קובץ JSON אחד בתיקייה הפרטית של ה-add-on (/data), עם הרשאות 600 (רק הבעלים קורא).

מיקום הקובץ:
  - AF_SECRETS_DIR אם מוגדר
  - /data כשרצים כ-add-on (יש /data/options.json)
  - אחרת .secrets/ בתיקיית הפרויקט (מקומית, ב-.gitignore)

migrate_db_secrets מעביר טוקנים שנשמרו ב-DB בגרסאות קודמות (0.12.1) לקובץ,
ומוחק אותם מטבלת state - גם ב-DB עצמו וגם בעותקי הגיבוי שבתיקיית backups.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from pathlib import Path

log = logging.getLogger(__name__)

FILE_NAME = "runtime_secrets.json"
ADDON_DATA = Path("/data")

# מפתחות שהיו נשמרים בטבלת state ב-0.12.1 ועוברים לקובץ
DB_SECRET_KEYS = ("tiktok_refresh_token", "tiktok_refresh_origin")


def default_dir() -> Path:
    if os.environ.get("AF_SECRETS_DIR"):
        return Path(os.environ["AF_SECRETS_DIR"])
    if (ADDON_DATA / "options.json").exists():
        return ADDON_DATA
    return Path(".secrets")


class SecretStore:
    """מפתח -> ערך בקובץ JSON עם הרשאות 600. כתיבה אטומית (קובץ זמני + replace)."""

    def __init__(self, directory: Path | None = None):
        self.path = Path(directory or default_dir()) / FILE_NAME

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            log.error("קובץ הסודות לא קריא (%s) - מתעלמים ממנו", self.path.name)
            return {}

    def get(self, key: str, default: str = "") -> str:
        return str(self._read().get(key) or default)

    def set(self, key: str, value: str) -> None:
        self.update({key: value})

    def update(self, values: dict) -> None:
        data = {**self._read(), **values}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        # נוצר מראש עם 600, כך שאין רגע שבו הקובץ פתוח לקריאה לאחרים
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)
        os.chmod(self.path, 0o600)


def _pop_state(db: Path, keys: tuple[str, ...]) -> dict:
    """מוחק את המפתחות מטבלת state ומחזיר את מה שהיה שם."""
    found = {}
    try:
        with sqlite3.connect(db) as conn:
            conn.execute("PRAGMA secure_delete = ON")   # דורס את התוכן הנמחק בקובץ, לא רק מסמן
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "state" not in tables:
                return {}
            marks = ",".join("?" * len(keys))
            for key, value in conn.execute(f"SELECT key, value FROM state WHERE key IN ({marks})", keys):
                if value:
                    found[key] = value
            conn.execute(f"DELETE FROM state WHERE key IN ({marks})", keys)
    except sqlite3.Error as exc:
        log.error("ניקוי סודות מ-%s נכשל: %s", db.name, type(exc).__name__)
    return found


def migrate_db_secrets(db_path: Path, store: SecretStore | None = None) -> list[str]:
    """מעביר סודות מה-DB לקובץ ומוחק אותם מה-DB ומהגיבויים. מחזיר את המפתחות שהועברו."""
    store = store or SecretStore()
    moved = []
    if db_path.exists():
        found = _pop_state(db_path, DB_SECRET_KEYS)
        # ערך שכבר קיים בקובץ חדש יותר - לא דורסים אותו
        fresh = {k: v for k, v in found.items() if not store.get(k)}
        if fresh:
            store.update(fresh)
        moved = sorted(found)
        if moved:
            log.info("סודות הועברו מה-DB לקובץ הפרטי: %s", ", ".join(moved))
    backups = db_path.parent / "backups"
    if backups.is_dir():
        for copy in sorted(backups.glob("*.db")):
            if _pop_state(copy, DB_SECRET_KEYS):
                log.info("סודות נמחקו מהגיבוי %s", copy.name)
    return moved
