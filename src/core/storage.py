"""שמירת תוצאות ל-SQLite (היסטוריה) ול-CSV (לצפייה מהירה / Excel)."""

from __future__ import annotations

import csv
import sqlite3
from datetime import datetime
from pathlib import Path

from src.core.models import Product

PRODUCT_COLUMNS = [
    "source", "id", "title", "price", "currency", "orders", "rating",
    "positive_rate", "commission_rate", "image_url", "product_url",
    "affiliate_url", "category", "commission_verified", "est_commission_per_sale", "score",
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
    score REAL
);
"""


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    """מיגרציה פשוטה: מוסיף לטבלת products עמודות חדשות ש-DB ישן עוד לא מכיר."""
    existing = {row[1] for row in conn.execute("PRAGMA table_info(products)")}
    for col in PRODUCT_COLUMNS:
        if col not in existing:
            conn.execute(f"ALTER TABLE products ADD COLUMN {col}")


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
                "INSERT INTO snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (run_at, rank, p.source, p.id, p.price, p.orders, p.commission_rate, p.score),
            )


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
