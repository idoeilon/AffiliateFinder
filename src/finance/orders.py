"""הכנסות: הזמנות מ-AliExpress Affiliate API (aliexpress.affiliate.order.list).

פעם ביום (לפני הדוח) מושכים את ההזמנות של lookback_days הימים האחרונים ושומרים
בטבלה orders, לפי sub_order_id (הזמנה אחת יכולה לכלול כמה מוצרים).
כל הזמנה משויכת למוצר (product_id), וכשאפשר גם לפוסט: הטיוטה האחרונה של אותו
מוצר שפורסמה לפני זמן התשלום.

הערה: שמות השדות לקוחים מ-SDKs קיימים ולא אומתו מול התיעוד הרשמי, לכן
הפענוח סלחני (שדה חסר = None) - כמו ב-adapter של המוצרים.
"""

from __future__ import annotations

import json
import re
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

import requests

from src.sources.aliexpress import AliExpressError, _as_list, _to_float
from src.core.migrations import add_column

log = logging.getLogger(__name__)

METHOD = "aliexpress.affiliate.order.list"
PAGE_SIZE = 50
MAX_PAGES = 20
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"
# ההזמנות מוחזרות לפי סטטוס; כל סטטוס הוא שאילתה נפרדת
DEFAULT_STATUSES = ["Payment Completed", "Buyer Confirmed Receipt"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    sub_order_id TEXT PRIMARY KEY,
    order_id TEXT,
    product_id TEXT,
    draft_id INTEGER,           -- הפוסט שהוביל להזמנה, אם זוהה
    paid_time TEXT,             -- ISO עם אזור זמן
    status TEXT,
    paid_amount REAL,
    commission REAL,            -- עמלה משוערת (או סופית כשיש)
    currency TEXT,
    synced_at TEXT,
    sub_id TEXT,                -- המזהה מ-custom_parameters (אם הלינק נוצר עם sub ID)
    matched_by TEXT,            -- sub_id / time: איך ההזמנה קושרה לטיוטה
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
"""


_ADDED_COLUMNS = ("sub_id", "matched_by")   # נוספו ב-0.12.1 (DB קיים)


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(orders)")}
    for column in _ADDED_COLUMNS:
        if column not in columns:
            add_column(conn, "orders", f"{column} TEXT")
    return conn


_SUB_ID_TEXT = re.compile(r"sub_id\W+([A-Za-z0-9_-]+)")


def sub_id_of(raw: dict) -> str:
    """ה-sub ID מתוך custom_parameters (JSON או טקסט). גם customer_parameters (כתיב חלופי ב-SDK)."""
    value = raw.get("custom_parameters") or raw.get("customer_parameters") or ""
    if isinstance(value, dict):
        return str(value.get("sub_id") or "")
    text = str(value).strip()
    if not text:
        return ""
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return str(data.get("sub_id") or "")
    except ValueError:
        pass
    match = _SUB_ID_TEXT.search(text)
    return match.group(1) if match else ""


def _paid_at(raw: str | None, tz) -> datetime | None:
    """זמן התשלום מה-API (מחרוזת בלי אזור זמן, לפי אזור הזמן של החשבון)."""
    if not raw:
        return None
    try:
        moment = datetime.strptime(str(raw)[:19], TIME_FORMAT)
    except ValueError:
        return None
    return moment.replace(tzinfo=tz)


def parse_order(raw: dict, tz) -> dict | None:
    """הזמנה גולמית -> שורה. בלי מזהה - None (מדלגים)."""
    sub_id = raw.get("sub_order_id") or raw.get("order_id")
    if not sub_id:
        return None
    commission = _to_float(raw.get("estimated_finished_commission"))
    if commission is None:
        commission = _to_float(raw.get("estimated_paid_commission"))
    paid = _paid_at(raw.get("paid_time") or raw.get("created_time"), tz)
    return {
        "sub_order_id": str(sub_id),
        "order_id": str(raw.get("order_id") or ""),
        "product_id": str(raw.get("product_id") or ""),
        "paid_time": paid.isoformat(timespec="seconds") if paid else None,
        "status": raw.get("order_status") or "",
        "paid_amount": _to_float(raw.get("paid_amount")),
        "commission": commission or 0.0,
        "currency": raw.get("settled_currency") or "USD",
        "sub_id": sub_id_of(raw),
    }


def match_by_sub_id(conn: sqlite3.Connection, sub_id: str) -> int | None:
    if not sub_id:
        return None
    try:
        row = conn.execute("SELECT id FROM drafts WHERE sub_id = ? ORDER BY id DESC LIMIT 1",
                           (sub_id,)).fetchone()
    except sqlite3.OperationalError:  # עוד אין טבלת טיוטות / עמודה
        return None
    return int(row[0]) if row else None


def match_draft(conn: sqlite3.Connection, product_id: str, paid_time: str | None) -> int | None:
    """בלי sub ID: הטיוטה האחרונה של המוצר שפורסמה לפני התשלום (הערכה)."""
    if not product_id:
        return None
    try:
        rows = conn.execute("SELECT id, published_at FROM drafts WHERE product_id = ? "
                            "AND status = 'published' AND published_at IS NOT NULL",
                            (product_id,)).fetchall()
    except sqlite3.OperationalError:  # עוד אין טבלת טיוטות
        return None
    paid = datetime.fromisoformat(paid_time) if paid_time else None
    candidates = []
    for draft_id, published_at in rows:
        moment = datetime.fromisoformat(published_at)
        if moment.tzinfo is None:
            moment = moment.astimezone()
        if paid is None or moment <= paid:
            candidates.append((moment, draft_id))
    return max(candidates)[1] if candidates else None


def save_orders(db_path: Path, orders: list[dict], now: datetime) -> int:
    with _connect(db_path) as conn:
        for o in orders:
            # קודם לפי ה-sub ID שבלינק (מדויק), ורק בלעדיו לפי מוצר + זמן (הערכה)
            draft_id = match_by_sub_id(conn, o.get("sub_id", ""))
            matched_by = "sub_id" if draft_id else None
            if draft_id is None:
                draft_id = match_draft(conn, o["product_id"], o["paid_time"])
                matched_by = "time" if draft_id else None
            conn.execute(
                "INSERT INTO orders (sub_order_id, order_id, product_id, draft_id, paid_time, status, "
                "paid_amount, commission, currency, synced_at, sub_id, matched_by) VALUES (:sub_order_id, "
                ":order_id, :product_id, :draft_id, :paid_time, :status, :paid_amount, :commission, "
                ":currency, :synced_at, :sub_id, :matched_by) "
                "ON CONFLICT(sub_order_id) DO UPDATE SET status = excluded.status, "
                "commission = excluded.commission, paid_amount = excluded.paid_amount, "
                "sub_id = COALESCE(excluded.sub_id, orders.sub_id), "
                # התאמה לפי sub ID גוברת על הערכה לפי זמן; אחרת נשארת ההתאמה הקודמת
                "draft_id = CASE WHEN excluded.matched_by = 'sub_id' THEN excluded.draft_id "
                "ELSE COALESCE(orders.draft_id, excluded.draft_id) END, "
                "matched_by = CASE WHEN excluded.matched_by = 'sub_id' THEN 'sub_id' "
                "ELSE COALESCE(orders.matched_by, excluded.matched_by) END, "
                "synced_at = excluded.synced_at",
                {**o, "sub_id": o.get("sub_id") or None, "draft_id": draft_id, "matched_by": matched_by,
                 "synced_at": now.isoformat(timespec="seconds")})
    return len(orders)


def fetch_orders(source, start: datetime, end: datetime, statuses: list[str]) -> list[dict]:
    """כל העמודים של order.list, לכל סטטוס. source = AliExpressSource (או מזויף בבדיקות)."""
    found: dict[str, dict] = {}
    for status in statuses:
        for page in range(1, MAX_PAGES + 1):
            result = source.call(METHOD, {
                "start_time": start.strftime(TIME_FORMAT),
                "end_time": end.strftime(TIME_FORMAT),
                "status": status,
                "page_no": page,
                "page_size": PAGE_SIZE,
            })
            raw = (result.get("orders") or {}).get("order") if isinstance(result.get("orders"), dict) \
                else result.get("orders")
            for item in _as_list(raw):
                order = parse_order(item, start.tzinfo)
                if order:
                    found[order["sub_order_id"]] = order
            total_pages = int(_to_float(result.get("total_page_no")) or 1)
            if page >= total_pages or not raw:
                break
    return list(found.values())


def sync_orders(source, db_path: Path, now: datetime, days: int = 14,
                statuses: list[str] | None = None) -> dict:
    """מושך ושומר. שגיאת API בסטטוס אחד נרשמת ללוג ולא עוצרת את השאר."""
    start = now - timedelta(days=days)
    saved, failed = 0, []
    for status in statuses or DEFAULT_STATUSES:
        try:
            saved += save_orders(db_path, fetch_orders(source, start, now, [status]), now)
        except AliExpressError as exc:
            log.error("משיכת הזמנות (%s) נכשלה: %s", status, exc)
            failed.append(status)
        except requests.RequestException as exc:   # רק שם הסוג: הטקסט של requests כולל URL
            log.error("משיכת הזמנות (%s) נכשלה: שגיאת רשת %s", status, type(exc).__name__)
            failed.append(status)
    log.info("הזמנות: נשמרו/עודכנו %d", saved)
    if failed and not saved:
        raise AliExpressError(f"משיכת ההזמנות נכשלה ({', '.join(failed)})")
    return {"orders": saved, "failed": failed}


def income_between(db_path: Path, start: datetime, end: datetime) -> dict:
    """סכום העמלות ומספר ההזמנות בטווח [start, end) לפי זמן התשלום (בדולרים)."""
    if not db_path.exists():
        return {"commission": 0.0, "orders": 0, "by_sub_id": 0, "by_time": 0}
    total, count, exact, estimated = 0.0, 0, 0, 0
    with _connect(db_path) as conn:
        for paid_time, commission, matched_by in conn.execute(
                "SELECT paid_time, commission, matched_by FROM orders"):
            if not paid_time:
                continue
            if start <= datetime.fromisoformat(paid_time) < end:
                total += commission or 0.0
                count += 1
                exact += matched_by == "sub_id"
                estimated += matched_by == "time"
    return {"commission": total, "orders": count, "by_sub_id": exact, "by_time": estimated}


def has_sub_id_matches(conn: sqlite3.Connection) -> bool:
    return bool(conn.execute("SELECT 1 FROM orders WHERE matched_by = 'sub_id' LIMIT 1").fetchone())


def orders_by_draft(db_path: Path) -> dict[int, int]:
    """מספר הזמנות לכל פוסט. כשיש הזמנות שקושרו לפי sub ID - רק הן (מדויק), אחרת גם ההערכה לפי זמן."""
    if not db_path.exists():
        return {}
    with _connect(db_path) as conn:
        where = "matched_by = 'sub_id'" if has_sub_id_matches(conn) else "draft_id IS NOT NULL"
        return {int(d): int(n) for d, n in conn.execute(
            f"SELECT draft_id, COUNT(*) FROM orders WHERE {where} GROUP BY draft_id")}


def income_by_draft(db_path: Path) -> dict[int, float]:
    """עמלה מצטברת לכל פוסט (לאנליסט / דוחות עתידיים)."""
    if not db_path.exists():
        return {}
    with _connect(db_path) as conn:
        return {d: c for d, c in conn.execute(
            "SELECT draft_id, SUM(commission) FROM orders WHERE draft_id IS NOT NULL GROUP BY draft_id")}
