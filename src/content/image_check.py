"""איכות המוצר לפי התמונות, לפני הבחירה לתוכן (למוצרים בלי וידאו שמיש).

תבנית התמונות צריכה כמה תמונות שמישות (בלי טקסט גדול, או עם crop נקי - src/content/image_prep.py):
- פחות מ-min_images (3) תמונות שמישות -> ציון ×penalty (0.6)
- תמונה שמישה אחת בלבד (או אף אחת) -> המוצר לא נכנס לטיוטות

נבדקים רק check_top המועמדים הטובים (הורדה + OCR לוקחים זמן על ה-Pi), והתוצאה נשמרת
ב-DB (image_checks), כך שכל מוצר נבדק פעם אחת לכל רשימת תמונות.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

CHECK_DEFAULTS = {
    "enabled": True,
    "check_top": 12,      # כמה מועמדים (בלי וידאו שמיש) לבדוק בכל בחירה
    "min_images": 3,      # פחות מזה = ציון ×penalty
    "penalty": 0.6,
    "min_usable": 2,      # פחות מזה (תמונה אחת / אף אחת) = לא נכנס לטיוטות
    "max_images": 6,      # כמה תמונות של כל מוצר לבדוק
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS image_checks (
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    urls_hash TEXT NOT NULL,     -- רשימת התמונות השתנתה = בודקים שוב
    usable INTEGER NOT NULL,
    total INTEGER NOT NULL,
    checked_at TEXT,
    PRIMARY KEY (source, product_id)
);
"""


def check_settings(cfg: dict) -> dict:
    """content.image_check מ-settings.yaml מעל ברירות המחדל."""
    return {**CHECK_DEFAULTS, **(cfg.get("image_check") or {})}


# גרסת הניתוח: שינוי בכללי התמונה השמישה (למשל פסילת קולאז'ים) = בודקים מחדש גם מוצרים שנבדקו
PREP_VERSION = "2"


def _urls_hash(urls: list[str]) -> str:
    return hashlib.sha256(("\n".join(urls) + f"\nprep={PREP_VERSION}").encode("utf-8")).hexdigest()[:16]


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.executescript(SCHEMA)
    return conn


def load(db_path: Path | None, product, urls: list[str]) -> tuple[int, int] | None:
    if not db_path or not Path(db_path).exists():
        return None
    with _connect(db_path) as conn:
        row = conn.execute("SELECT usable, total, urls_hash FROM image_checks WHERE source=? AND product_id=?",
                           (product.source, product.id)).fetchone()
    if not row or row[2] != _urls_hash(urls):
        return None
    return int(row[0]), int(row[1])


def save(db_path: Path | None, product, urls: list[str], usable: int, total: int,
         now: datetime | None = None) -> None:
    if not db_path:
        return
    with _connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO image_checks (source, product_id, urls_hash, usable, total, checked_at)"
                     " VALUES (?, ?, ?, ?, ?, ?)",
                     (product.source, product.id, _urls_hash(urls), usable, total,
                      (now or datetime.now()).isoformat(timespec="seconds")))


def count_usable(product, ocr=None, session=None, max_images: int = 6) -> tuple[int, int]:
    """(תמונות שמישות, תמונות שירדו). תמונה שלא ירדה לא נספרת בכלל."""
    from src.content.image_prep import analyze
    from src.content.video import MAX_IMAGE_BYTES, _download, _normalize_image
    usable = total = 0
    with tempfile.TemporaryDirectory(prefix="imgcheck_") as tmp:
        folder = Path(tmp)
        for i, url in enumerate(product.media_images()[:max_images], start=1):
            raw = _download(url, folder / f"image_{i}.img", MAX_IMAGE_BYTES, session)
            image = _normalize_image(raw) if raw else None
            if not image:
                continue
            total += 1
            try:
                if analyze(f"image_{i}", image, folder, ocr).usable:
                    usable += 1
            except Exception as exc:   # תמונה שלא נותחה - לא שמישה, לא מפילה את הבחירה
                log.warning("ניתוח תמונה %d של %s נכשל: %s", i, product.id, exc)
    return usable, total


def image_quality(products: list, cfg: dict, db_path: Path | None, exclude: set,
                  has_video: set, ocr=None, counter: Callable | None = None,
                  now: datetime | None = None) -> tuple[dict, set]:
    """(מכפילי ציון, מוצרים שלא נכנסים לטיוטות) לפי מספר התמונות השמישות.

    רק מוצרים בלי וידאו שמיש (has_video = (source, id) עם וידאו שמיש). counter(product) -> (usable, total)
    במקום ההורדה (בבדיקות)."""
    icfg = check_settings(cfg)
    if not icfg["enabled"]:
        return {}, set()
    counter = counter or (lambda p: count_usable(p, ocr, max_images=int(icfg["max_images"])))
    candidates = sorted((p for p in products if (p.source, p.id) not in exclude
                         and (p.source, p.id) not in has_video),
                        key=lambda p: p.score, reverse=True)[:int(icfg["check_top"])]
    bonus: dict[tuple[str, str], float] = {}
    dropped: set[tuple[str, str]] = set()
    for product in candidates:
        urls = product.media_images()[:int(icfg["max_images"])]
        found = load(db_path, product, urls)
        if found is None:
            found = counter(product)
            if found[1]:          # שום תמונה לא ירדה = תקלה זמנית, לא שומרים
                save(db_path, product, urls, *found, now=now)
        usable, total = found
        if not total:
            continue
        key = (product.source, product.id)
        if usable < int(icfg["min_usable"]):
            dropped.add(key)
            log.info("מוצר %s: %d תמונות שמישות מתוך %d - לא נכנס לטיוטות", product.id, usable, total)
        elif usable < int(icfg["min_images"]):
            bonus[key] = float(icfg["penalty"])
            log.info("מוצר %s: %d תמונות שמישות מתוך %d, בלי וידאו - ציון ×%g", product.id, usable, total,
                     float(icfg["penalty"]))
    return bonus, dropped
