"""מיגרציות של ה-DB (גרסה ב-PRAGMA user_version).

גרסה 1 - ריבוי חשבונות: עמודה account_id בכל הטבלאות, ברירת מחדל 'default'.
מיגרציה בטוחה:
  - רק הוספה (ADD COLUMN עם ברירת מחדל): שום שורה לא נמחקת ולא משתנה, כל השורות הקיימות = 'default'
  - לפני השינוי נוצר עותק מלא של ה-DB בתיקיית הגיבויים (pre-migration-v1-...)
  - הכול בטרנזקציה אחת: כשל באמצע = שום שינוי
  - אידמפוטנטית: הרצה חוזרת לא עושה כלום
טבלה שתיווצר מאוחר יותר כבר מקבלת את העמודה מה-SCHEMA של המודול שלה.
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
DEFAULT_ACCOUNT = "default"
ACCOUNT_TABLES = ("products", "snapshots", "posts", "drafts", "events", "state", "post_metrics",
                  "costs", "orders", "ad_spend_requests", "comment_replies")
ACCOUNT_COLUMN = f"account_id TEXT NOT NULL DEFAULT '{DEFAULT_ACCOUNT}'"


def _tables_missing_account(conn: sqlite3.Connection) -> list[str]:
    existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    missing = []
    for table in ACCOUNT_TABLES:
        if table in existing:
            columns = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if "account_id" not in columns:
                missing.append(table)
    return missing


def _backup_before(db_path: Path, backup_dir: Path, version: int) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"pre-migration-v{version}-{db_path.name}"
    src = sqlite3.connect(db_path)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    return target


def migrate(db_path: Path, backup_dir: Path | None = None) -> list[str]:
    """מעדכן DB קיים לגרסה האחרונה. מחזיר את הטבלאות שקיבלו account_id."""
    if not db_path.exists():
        return []
    conn = sqlite3.connect(db_path, isolation_level=None)  # טרנזקציה ידנית
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= SCHEMA_VERSION:
            return []
        missing = _tables_missing_account(conn)
        if missing:
            backup = _backup_before(db_path, backup_dir or db_path.parent / "backups", SCHEMA_VERSION)
            log.info("מיגרציה v%d: גיבוי לפני השינוי - %s", SCHEMA_VERSION, backup.name)
        conn.execute("BEGIN IMMEDIATE")
        try:
            for table in missing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {ACCOUNT_COLUMN}")
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        if missing:
            log.info("מיגרציה v%d: account_id נוסף ל-%s", SCHEMA_VERSION, ", ".join(missing))
        return missing
    finally:
        conn.close()
