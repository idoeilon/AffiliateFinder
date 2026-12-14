"""הכנסות: הזמנות מ-AliExpress Affiliate API (aliexpress.affiliate.order.list).

פעם ביום (לפני הדוח) מושכים את ההזמנות של lookback_days הימים האחרונים ושומרים
בטבלה orders, לפי sub_order_id (הזמנה אחת יכולה לכלול כמה מוצרים).
כל הזמנה משויכת למוצר (product_id), וכשאפשר גם לפוסט: הטיוטה האחרונה של אותו
מוצר שפורסמה לפני זמן התשלום.

הערה: שמות השדות לקוחים מ-SDKs קיימים ולא אומתו מול התיעוד הרשמי, לכן
הפענוח סלחני (שדה חסר = None) - כמו ב-adapter של המוצרים.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from src.sources.aliexpress import AliExpressError, _as_list, _to_float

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
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
"""


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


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
    }


def match_draft(conn: sqlite3.Connection, product_id: str, paid_time: str | None) -> int | None:
    """הטיוטה האחרונה של המוצר שפורסמה לפני התשלום."""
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
            draft_id = match_draft(conn, o["product_id"], o["paid_time"])
            conn.execute(
                "INSERT INTO orders (sub_order_id, order_id, product_id, draft_id, paid_time, status, "
                "paid_amount, commission, currency, synced_at) VALUES (:sub_order_id, :order_id, :product_id, :draft_id, :paid_time, "
                ":status, :paid_amount, :commission, :currency, :synced_at) "
                "ON CONFLICT(sub_order_id) DO UPDATE SET status = excluded.status, "
                "commission = excluded.commission, paid_amount = excluded.paid_amount, "
                "draft_id = COALESCE(orders.draft_id, excluded.draft_id), synced_at = excluded.synced_at",
                {**o, "draft_id": draft_id, "synced_at": now.isoformat(timespec="seconds")})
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
    log.info("הזמנות: נשמרו/עודכנו %d", saved)
    if failed and not saved:
        raise AliExpressError(f"משיכת ההזמנות נכשלה ({', '.join(failed)})")
    return {"orders": saved, "failed": failed}


def income_between(db_path: Path, start: datetime, end: datetime) -> dict:
    """סכום העמלות ומספר ההזמנות בטווח [start, end) לפי זמן התשלום (בדולרים)."""
    if not db_path.exists():
        return {"commission": 0.0, "orders": 0}
    total, count = 0.0, 0
    with _connect(db_path) as conn:
        for paid_time, commission in conn.execute("SELECT paid_time, commission FROM orders"):
            if not paid_time:
                continue
            if start <= datetime.fromisoformat(paid_time) < end:
                total += commission or 0.0
                count += 1
    return {"commission": total, "orders": count}


def income_by_draft(db_path: Path) -> dict[int, float]:
    """עמלה מצטברת לכל פוסט (לאנליסט / דוחות עתידיים)."""
    if not db_path.exists():
        return {}
    with _connect(db_path) as conn:
        return {d: c for d, c in conn.execute(
            "SELECT draft_id, SUM(commission) FROM orders WHERE draft_id IS NOT NULL GROUP BY draft_id")}
