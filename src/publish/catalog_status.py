"""מצב המוצרים באתר הקטלוג: מי מוצג ומי יוצא.

הקטלוג מציג רק מוצר שהעמלה שלו אומתה. מוצר יוצא מהקטלוג (ודף המוצר שלו נמחק מה-repo מיד) כש:
- האימות היומי מצא שהוא לא בתוכנית השותפים (productdetail.get לא החזיר אותו / בלי עמלה),
- כל הפוסטים שלו (פייסבוק ואינסטגרם) נמחקו - Graph מחזיר "לא קיים" (קוד 100),
- הוסתר ידנית מטלגרם: /hide <product_id>  (/unhide מחזיר).

אימות: מצב מהבדיקה היומית גובר. בלעדיו - הסימון בטיוטה (commission_verified, מ-0.18.1),
או commission_verified בטבלת products (המוצרים שנבחרו בריצה היומית). בלי אף אחד מהם = לא מוצג.
קריאה שנכשלה (ApiCallLimit וכו') = לא ידוע: המצב הקודם נשאר.
"""

from __future__ import annotations

import html
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_status (
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    commission TEXT,               -- ok / failed / NULL (לא נבדק)
    post_deleted INTEGER NOT NULL DEFAULT 0,
    hidden INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    checked_at TEXT,
    updated_at TEXT,
    PRIMARY KEY (source, product_id)
);
"""

# migration: מוצרים שמוסתרים מראש (פעם אחת - /unhide עדיין מחזיר אותם)
HIDDEN_MIGRATIONS = [
    ("catalog_hide_1005013750540937", "aliexpress", "1005013750540937", "מטחנת קפה - לא בתוכנית השותפים"),
]
GRAPH_MISSING = (100,)   # Graph: "Object does not exist / cannot be loaded"


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def _now(now: datetime | None) -> str:
    return (now or datetime.now().astimezone()).isoformat(timespec="seconds")


def _set(db_path: Path, source: str, product_id: str, now: datetime | None = None, **values) -> None:
    values["updated_at"] = _now(now)
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    updates = ", ".join(f"{k} = excluded.{k}" for k in values)
    with _connect(db_path) as conn:
        conn.execute(f"INSERT INTO catalog_status (source, product_id, {cols}) VALUES (?, ?, {marks})"
                     f" ON CONFLICT(source, product_id) DO UPDATE SET {updates}",
                     (source, str(product_id), *values.values()))


def migrate(db_path: Path, now: datetime | None = None) -> None:
    """מסמן את המוצרים שב-HIDDEN_MIGRATIONS כמוסתרים, פעם אחת לכל מוצר."""
    from src.core.events import get_state, set_state
    for key, source, product_id, reason in HIDDEN_MIGRATIONS:
        if get_state(db_path, key):
            continue
        _set(db_path, source, product_id, now, hidden=1, reason=reason)
        set_state(db_path, key, _now(now))
        log.info("קטלוג: %s סומן כמוסתר (%s)", product_id, reason)


def statuses(db_path: Path) -> dict[tuple[str, str], dict]:
    if not db_path.exists():
        return {}
    migrate(db_path)
    with _connect(db_path) as conn:
        return {(r["source"], r["product_id"]): dict(r) for r in conn.execute("SELECT * FROM catalog_status")}


def verified_products(db_path: Path) -> set[tuple[str, str]]:
    """(source, id) שהעמלה שלהם אומתה בריצה היומית (טבלת products)."""
    if not db_path.exists():
        return set()
    with sqlite3.connect(db_path) as conn:
        try:
            rows = conn.execute("SELECT source, id FROM products WHERE commission_verified = 1").fetchall()
        except sqlite3.OperationalError:
            return set()
    return {(s, str(i)) for s, i in rows}


def removal_reason(status: dict | None) -> str:
    """למה מוצר לא בקטלוג (בגלל מצב שנקבע). "" = אין סיבה מהטבלה."""
    status = status or {}
    if status.get("hidden"):
        return "הוסתר ידנית"
    if status.get("commission") == "failed":
        return "לא בתוכנית השותפים"
    if status.get("post_deleted"):
        return "הפוסט נמחק"
    return ""


def visible(source: str, product_id: str, data: dict, status: dict | None, verified: set) -> bool:
    if removal_reason(status):
        return False
    if (status or {}).get("commission") == "ok":
        return True
    return bool(data.get("commission_verified")) or (source, str(product_id)) in verified


def blocked_slugs(db_path: Path) -> set[str]:
    """הסלאגים של מוצרים שהוצאו מהקטלוג בגלל מצב (הסתרה / עמלה / פוסט שנמחק) - דפים למחיקה מיידית."""
    from src.publish.bio_page import product_slug
    return {product_slug({"source": s, "product_id": p})
            for (s, p), st in statuses(db_path).items() if removal_reason(st)}


# ---------- /hide /unhide ----------

def _published_ids(db_path: Path) -> dict[str, str]:
    """product_id -> source של כל מה שפורסם."""
    if not db_path.exists():
        return {}
    with sqlite3.connect(db_path) as conn:
        try:
            rows = conn.execute("SELECT DISTINCT source, product_id FROM drafts").fetchall()
        except sqlite3.OperationalError:
            return {}
    return {str(p): s for s, p in rows}


def set_hidden(db_path: Path, product_id: str, hidden: bool, now: datetime | None = None,
               source: str = "", reason: str = "הוסתר מטלגרם") -> str:
    """מסתיר / מחזיר מוצר בקטלוג. מחזיר את ה-source (גם למוצר שעוד לא פורסם - aliexpress)."""
    product_id = str(product_id).strip()
    source = source or _published_ids(db_path).get(product_id, "aliexpress")
    migrate(db_path, now)
    _set(db_path, source, product_id, now, hidden=1 if hidden else 0,
         reason=reason if hidden else None)
    return source


# ---------- הבדיקה היומית ----------

def _post_missing(publisher, row: dict) -> bool | None:
    """True = כל הפוסטים של הטיוטה נמחקו; False = לפחות אחד קיים; None = לא ידוע / אין פוסטים."""
    from src.publish.meta import MetaError
    targets = []
    if row.get("fb_video_id") or row.get("fb_post_id"):
        targets.append((str(row.get("fb_video_id") or row.get("fb_post_id")), "page"))
    if row.get("ig_media_id"):
        targets.append((str(row["ig_media_id"]), "user"))
    if not targets or publisher is None:
        return None
    missing = 0
    for object_id, kind in targets:
        token = publisher.page_token() if kind == "page" else publisher.token
        try:
            publisher._request("GET", object_id, token, params={"fields": "id"})
        except MetaError as exc:
            try:
                code = int(exc.code)
            except (TypeError, ValueError):
                code = None
            if code in GRAPH_MISSING:
                missing += 1
                continue
            return None      # שגיאה אחרת (הרשאה, רשת) - לא מחליטים
        return False         # פוסט אחד קיים מספיק
    return missing == len(targets)


def check_catalog(db_path: Path, source, publisher, now: datetime | None = None,
                  limit: int = 200) -> dict:
    """אימות עמלה + בדיקת פוסטים לכל מה שפורסם. מחזיר {"removed": [...], "restored": [...], "unknown": n}."""
    from src.core.models import Product
    from src.publish.bio_page import published_items
    from src.sources.aliexpress import CommissionCheckFailed
    migrate(db_path, now)
    items = published_items(db_path, limit, raw=True)
    before = {k: removal_reason(v) for k, v in statuses(db_path).items()}
    stamp = _now(now)
    unknown = 0
    if source is not None:
        mine = [i for i in items if i["source"] == "aliexpress"]   # כרגע מקור יחיד עם אימות עמלה
        products = [Product(source=i["source"], id=str(i["product_id"]), title="", price=None) for i in mine]
        failed: set[str] = set()
        try:
            rates = source.get_commissions(products) if products else {}
        except CommissionCheckFailed as exc:
            rates, failed = exc.rates, set(exc.failed_ids)
        for p in products:
            if p.id in failed:
                unknown += 1
                continue
            ok = bool(rates.get(p.id))
            _set(db_path, p.source, p.id, now, commission="ok" if ok else "failed", checked_at=stamp)
    for item in items:
        missing = _post_missing(publisher, item.get("_row") or {})
        if missing is not None:
            _set(db_path, item["source"], str(item["product_id"]), now, post_deleted=int(missing), checked_at=stamp)
    after = {k: removal_reason(v) for k, v in statuses(db_path).items()}
    names = {(i["source"], str(i["product_id"])): i["name"] for i in items}
    removed = [(k, after[k]) for k in after if after[k] and not before.get(k) and k in names]
    restored = [k for k in after if before.get(k) and not after[k] and k in names]
    for (s, p), why in removed:
        log.warning("קטלוג: %s (%s) יצא מהקטלוג - %s", names[(s, p)], p, why)
    return {"removed": [(names[k], k[1], why) for k, why in removed],
            "restored": [(names[k], k[1]) for k in restored], "unknown": unknown}


def check_text(result: dict) -> str:
    """הודעה לטלגרם על שינויים. "" = אין מה לדווח."""
    lines = []
    for name, pid, why in result.get("removed") or []:
        lines.append(f"🚫 יצא מהקטלוג: {html.escape(str(name))} ({pid}) - {why}")
    for name, pid in result.get("restored") or []:
        lines.append(f"✅ חזר לקטלוג: {html.escape(str(name))} ({pid})")
    return "\n".join(lines)

