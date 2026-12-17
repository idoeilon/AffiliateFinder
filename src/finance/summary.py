"""סיכום כספי לדוח היומי: הכנסה, עלות ורווח - להיום ומתחילת החודש (בשקלים).

העלות מפוצלת לשלושה סוגים:
- שימוש: Claude / ElevenLabs / fal לפי מה שנצרך בפועל (טבלת costs)
- קבוע: finance.fixed_costs (חודשי), יחסית לימים - היום = 1/ימי החודש, מתחילת החודש = עד היום
- ידני: /cost בטלגרם (service "manual" בטבלת costs)
"""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta
from pathlib import Path

from src.finance import marketing
from src.finance.ledger import MANUAL, costs_between, parse_currency, to_usd
from src.finance.orders import income_between

SERVICE_NAMES = {"claude": "Claude", "elevenlabs": "ElevenLabs", "fal": "fal"}


def fixed_costs(raw, usd_to_ils: float) -> list[dict]:
    """finance.fixed_costs: [{name, amount, currency}] -> עם monthly_usd. שורה לא תקינה נזרקת."""
    result = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        currency = parse_currency(str(item.get("currency") or "ILS"))
        try:
            amount = float(item.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if currency and amount > 0:
            result.append({"name": str(item.get("name") or "קבוע"), "amount": amount, "currency": currency,
                           "monthly_usd": to_usd(amount, currency, usd_to_ils)})
    return result


def finance_settings(config: dict) -> dict:
    content = config.get("content") or {}
    finance = config.get("finance") or {}
    rate = float(finance.get("usd_to_ils") or content.get("usd_to_ils") or 3.3)
    return {
        "enabled": finance.get("enabled", True),
        "usd_to_ils": rate,
        "marketing_budget_monthly_ils": float(finance.get("marketing_budget_monthly_ils") or 0),
        "prices": finance.get("prices") or {},
        "order_lookback_days": int(finance.get("order_lookback_days", 14)),
        "order_statuses": finance.get("order_statuses") or None,
        "fixed_costs": fixed_costs(finance.get("fixed_costs"), rate),
    }


def fixed_share(fixed: list[dict], start: datetime, end: datetime) -> float:
    """החלק של העלויות הקבועות בטווח, בדולרים: לכל יום - חודשי / ימי החודש של אותו יום."""
    monthly = sum(item["monthly_usd"] for item in fixed or [])
    if not monthly:
        return 0.0
    total, day = 0.0, start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        total += monthly / calendar.monthrange(day.year, day.month)[1]
        day += timedelta(days=1)
    return total


def period(db_path: Path, start: datetime, end: datetime, fixed: list[dict] | None = None) -> dict:
    income = income_between(db_path, start, end)
    costs = costs_between(db_path, start, end)
    manual = costs.pop(MANUAL, 0.0)
    usage = sum(costs.values())
    fixed_usd = fixed_share(fixed or [], start, end)
    cost = usage + manual + fixed_usd
    return {"income": income["commission"], "orders": income["orders"],
            "by_sub_id": income.get("by_sub_id", 0), "cost": cost,
            "usage": usage, "fixed": fixed_usd, "manual": manual,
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


def result_text(p: dict, rate: float) -> str:
    """רווח, או הפסד. בלי הכנסה בכלל: "📉 הפסד ₪X (אין עדיין הכנסות)"."""
    if p["profit"] < 0:
        note = " (אין עדיין הכנסות)" if not p["income"] else ""
        return f"📉 הפסד {_ils(-p['profit'], rate)}{note}"
    return f"רווח {_ils(p['profit'], rate)}"


def split_text(p: dict, rate: float) -> str:
    """פיצול העלות: שימוש (לפי שירות) / קבוע / ידני."""
    usage = _ils(p["usage"], rate)
    if p["by_service"]:
        usage += " (" + ", ".join(f"{SERVICE_NAMES.get(k, k)} {_ils(v, rate)}"
                                  for k, v in sorted(p["by_service"].items())) + ")"
    return f"שימוש {usage} · קבוע {_ils(p['fixed'], rate)} · ידני {_ils(p['manual'], rate)}"


def finance_lines(db_path: Path, now: datetime, cfg: dict) -> list[str]:
    rate = cfg["usd_to_ils"]
    fixed = cfg.get("fixed_costs") or []
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    end = day_start + timedelta(days=1)
    lines = ["\n💰 <b>כספים</b> (הערכה)"]
    for label, start in (("היום", day_start), ("מתחילת החודש", month_start)):
        p = period(db_path, start, end, fixed)
        lines.append(f"• {label}: הכנסה {_ils(p['income'], rate)} ({p['orders']} הזמנות) · "
                     f"עלות {_ils(p['cost'], rate)} · {result_text(p, rate)}")
        if label == "מתחילת החודש" and p["by_sub_id"]:
            lines.append(f"  🔗 {p['by_sub_id']} מתוך {p['orders']} הזמנות קושרו לפוסט לפי sub ID")
        if label == "מתחילת החודש" and p["cost"]:
            lines.append(f"  עלויות: {split_text(p, rate)}")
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
