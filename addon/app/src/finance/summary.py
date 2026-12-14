"""סיכום כספי לדוח היומי: הכנסה, עלות ורווח - להיום ומתחילת החודש (בשקלים)."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from src.finance import marketing
from src.finance.ledger import costs_between
from src.finance.orders import income_between

SERVICE_NAMES = {"claude": "Claude", "elevenlabs": "ElevenLabs", "fal": "fal"}


def finance_settings(config: dict) -> dict:
    content = config.get("content") or {}
    finance = config.get("finance") or {}
    return {
        "enabled": finance.get("enabled", True),
        "usd_to_ils": float(finance.get("usd_to_ils") or content.get("usd_to_ils") or 3.3),
        "marketing_budget_monthly_ils": float(finance.get("marketing_budget_monthly_ils") or 0),
        "prices": finance.get("prices") or {},
        "order_lookback_days": int(finance.get("order_lookback_days", 14)),
        "order_statuses": finance.get("order_statuses") or None,
    }


def period(db_path: Path, start: datetime, end: datetime) -> dict:
    income = income_between(db_path, start, end)
    costs = costs_between(db_path, start, end)
    cost = sum(costs.values())
    return {"income": income["commission"], "orders": income["orders"],
            "by_sub_id": income.get("by_sub_id", 0), "cost": cost,
            "by_service": costs, "profit": income["commission"] - cost}


def drafts_between(db_path: Path, start: datetime, end: datetime) -> int:
    """כמה טיוטות נכתבו בטווח (לזיהוי עלות שלא נרשמה)."""
    import sqlite3
    if not db_path.exists():
        return 0
    try:
        with sqlite3.connect(db_path) as conn:
            rows = conn.execute("SELECT created_at FROM drafts").fetchall()
    except sqlite3.Error:
        return 0
    count = 0
    for (created,) in rows:
        try:
            moment = datetime.fromisoformat(created)
        except (TypeError, ValueError):
            continue
        if (moment.tzinfo is None) != (start.tzinfo is None):   # שעה בלי אזור = שעון מקומי
            moment = moment.replace(tzinfo=start.tzinfo) if start.tzinfo else moment.replace(tzinfo=None)
        if start <= moment < end:
            count += 1
    return count


def _ils(usd: float, rate: float) -> str:
    value = usd * rate
    sign = "-" if value < 0 else ""
    return f"{sign}₪{abs(value):,.2f}"


def finance_lines(db_path: Path, now: datetime, cfg: dict) -> list[str]:
    rate = cfg["usd_to_ils"]
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    end = day_start + timedelta(days=1)
    lines = ["\n💰 <b>כספים</b> (הערכה)"]
    for label, start in (("היום", day_start), ("מתחילת החודש", month_start)):
        p = period(db_path, start, end)
        lines.append(f"• {label}: הכנסה {_ils(p['income'], rate)} ({p['orders']} הזמנות) · "
                     f"עלות {_ils(p['cost'], rate)} · רווח {_ils(p['profit'], rate)}")
        if label == "מתחילת החודש" and p["by_sub_id"]:
            lines.append(f"  🔗 {p['by_sub_id']} מתוך {p['orders']} הזמנות קושרו לפוסט לפי sub ID")
        if label == "מתחילת החודש" and p["by_service"]:
            parts = ", ".join(f"{SERVICE_NAMES.get(k, k)} {_ils(v, rate)}"
                              for k, v in sorted(p["by_service"].items()))
            lines.append(f"  עלויות: {parts}")
    today = period(db_path, day_start, end)
    drafts = drafts_between(db_path, day_start, end)
    if drafts and not today["by_service"]:
        lines.append(f"  ⚠️ נכתבו היום {drafts} טיוטות אבל לא נרשמה עלות - לבדוק בלוג \"עלויות הריצה\"")
    budget = cfg["marketing_budget_monthly_ils"]
    if budget > 0:
        spent = marketing.approved_this_month(db_path, now)
        lines.append(f"• שיווק ממומן: אושרו ₪{spent:g} מתוך ₪{budget:g} החודש")
    else:
        lines.append("• שיווק ממומן: תקציב 0 (כבוי)")
    return lines
