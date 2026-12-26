"""שמירת תוצאות ל-SQLite (היסטוריה) ול-CSV (לצפייה מהירה / Excel)."""

from __future__ import annotations

import csv
import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from src.core.models import Product
from src.core.migrations import add_column

PRODUCT_COLUMNS = [
    "source", "id", "title", "price", "currency", "orders", "rating",
    "positive_rate", "commission_rate", "image_url", "product_url",
    "affiliate_url", "category", "commission_verified", "est_commission_per_sale", "score",
    "video_url", "image_urls",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    source TEXT NOT NULL,
    id TEXT NOT NULL,
    title TEXT,
    price REAL,
    currency TEXT,
    orders INTEGER,
    rating REAL,
    positive_rate REAL,
    commission_rate REAL,
    image_url TEXT,
    product_url TEXT,
    affiliate_url TEXT,
    category TEXT,
    commission_verified INTEGER,
    est_commission_per_sale REAL,
    score REAL,
    first_seen TEXT,
    last_seen TEXT,
    account_id TEXT NOT NULL DEFAULT 'default',  -- חשבון (ריבוי חשבונות)
    PRIMARY KEY (source, id)
);
CREATE TABLE IF NOT EXISTS snapshots (
    run_at TEXT NOT NULL,
    rank INTEGER,
    source TEXT,
    id TEXT,
    price REAL,
    orders INTEGER,
    commission_rate REAL,
    score REAL,
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
"""


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """מיגרציה פשוטה: מוסיף לטבלת products עמודות חדשות ש-DB ישן עוד לא מכיר."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    for col in PRODUCT_COLUMNS:
        if col not in existing:
            add_column(conn, "products", col)


def save_sqlite(products: list[Product], db_path: Path, run_at: str) -> None:
    """upsert לטבלת products (first_seen נשמר) + שורת snapshot לכל מוצר בריצה."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    cols = PRODUCT_COLUMNS
    placeholders = ", ".join("?" for _ in cols)
    updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in ("source", "id"))

    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA)
        _add_missing_columns(conn)
        for rank, p in enumerate(products, start=1):
            row = p.to_dict()
            conn.execute(
                f"INSERT INTO products ({', '.join(cols)}, first_seen, last_seen) "
                f"VALUES ({placeholders}, ?, ?) "
                f"ON CONFLICT(source, id) DO UPDATE SET {updates}, last_seen=excluded.last_seen",
                [row[c] for c in cols] + [run_at, run_at],
            )
            conn.execute(
                "INSERT INTO snapshots (run_at, rank, source, id, price, orders, commission_rate, score)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_at, rank, p.source, p.id, p.price, p.orders, p.commission_rate, p.score),
            )


CANDIDATES_SCHEMA = """
CREATE TABLE IF NOT EXISTS candidates_seen (
    source TEXT NOT NULL,
    id TEXT NOT NULL,
    first_seen TEXT,
    last_seen TEXT,
    times INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (source, id)
);
"""


def record_candidates(products: list[Product], db_path: Path, run_at: str) -> tuple[int, int]:
    """כל מועמד שעבר סינון נרשם (רעננות האיתור). מחזיר (חדשים, נראו כבר).

    "נראה כבר" = היה מועמד בריצה קודמת, או נשמר אי פעם בטבלת products (היסטוריה מלפני הטבלה הזו)."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    keys = list(dict.fromkeys((p.source, p.id) for p in products))
    with sqlite3.connect(db_path, timeout=30) as conn:
        conn.executescript(SCHEMA + CANDIDATES_SCHEMA)
        known = {tuple(r) for r in conn.execute("SELECT source, id FROM candidates_seen")}
        known |= {tuple(r) for r in conn.execute("SELECT source, id FROM products")}
        new = [k for k in keys if k not in known]
        conn.executemany(
            "INSERT INTO candidates_seen (source, id, first_seen, last_seen, times) VALUES (?, ?, ?, ?, 1) "
            "ON CONFLICT(source, id) DO UPDATE SET last_seen = excluded.last_seen, times = times + 1",
            [(s, i, run_at, run_at) for s, i in keys])
    return len(new), len(keys) - len(new)


def save_csv(products: list[Product], output_dir: Path, run_at: str) -> Path:
    """כותב קובץ CSV עם חותמת זמן + עותק latest.csv. מחזיר את נתיב הקובץ המתוארך."""
    output_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.fromisoformat(run_at).strftime("%Y%m%d_%H%M%S")
    dated = output_dir / f"products_{stamp}.csv"
    for path in (dated, output_dir / "latest.csv"):
        # utf-8-sig כדי ש-Excel יציג עברית ותווים מיוחדים נכון
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=["rank"] + PRODUCT_COLUMNS)
            writer.writeheader()
            for rank, p in enumerate(products, start=1):
                writer.writerow({"rank": rank, **p.to_dict()})
    return dated


# ---------- מחולל התוכן: הטופ האחרון וטבלת posts ----------

POSTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    posted_at TEXT NOT NULL,     -- ISO, זמן מקומי
    channel TEXT,  -- לאן נשלח (כרגע: telegram)
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
"""

PRODUCT_FIELDS = [
    "source", "id", "title", "price", "currency", "orders", "rating", "commission_rate",
    "image_url", "product_url", "affiliate_url", "category", "positive_rate", "commission_verified",
    "video_url", "image_urls",
]


def load_latest_top(db_path: Path) -> list[Product]:
    """המוצרים של הריצה האחרונה שנשמרה, לפי הדירוג שלה. DB חסר = רשימה ריקה."""
    if not db_path.exists():
        return []
    with sqlite3.connect(db_path) as conn:
        run_at = conn.execute("SELECT MAX(run_at) FROM snapshots").fetchone()[0]
        if run_at is None:
            return []
        cols = ", ".join(f"p.{c}" for c in PRODUCT_FIELDS)
        rows = conn.execute(
            f"SELECT {cols} FROM snapshots s JOIN products p ON p.source = s.source AND p.id = s.id "
            "WHERE s.run_at = ? ORDER BY s.rank", (run_at,)).fetchall()
    products = []
    for row in rows:
        data = dict(zip(PRODUCT_FIELDS, row))
        data["commission_verified"] = bool(data["commission_verified"])
        data["video_url"] = data["video_url"] or ""
        try:
            data["image_urls"] = json.loads(data["image_urls"] or "[]")
        except (TypeError, ValueError):
            data["image_urls"] = []
        products.append(Product(**data))
    return products


def recently_posted(db_path: Path, days: int, now: datetime) -> set[tuple[str, str]]:
    """(source, product_id) של מוצרים שפורסמו ב-days הימים האחרונים."""
    if not db_path.exists():
        return set()
    since = (now - timedelta(days=days)).isoformat()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(POSTS_SCHEMA)
        rows = conn.execute("SELECT source, product_id FROM posts WHERE posted_at >= ?", (since,))
        return {(source, pid) for source, pid in rows}


def record_posts(db_path: Path, products: list[Product], posted_at: datetime,
                 channel: str = "telegram") -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(POSTS_SCHEMA)
        conn.executemany(
            "INSERT INTO posts (source, product_id, posted_at, channel) VALUES (?, ?, ?, ?)",
            [(p.source, p.id, posted_at.isoformat(timespec="seconds"), channel) for p in products])
