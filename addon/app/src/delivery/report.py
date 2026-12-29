"""דוח יומי בטלגרם (ברירת מחדל 21:00): מה קרה היום ומה מתוזמן למחר.

- כמה מוצרים נמצאו (הטופ שנשמר בריצות של היום)
- כמה טיוטות נוצרו, ובאיזה מצב הן
- כמה פורסמו בכל פלטפורמה (פייסבוק / אינסטגרם)
- שגיאות: איתור/תוכן שנכשלו (טבלת events) ופרסומים שנכשלו
- מה מתוזמן למחר (סלוטים בתור, עם סימון 🤖 לפרסום אוטומטי)
- כספים: הכנסה, עלות ורווח להיום ומתחילת החודש (src/finance)
- ביצועים: 3 הפוסטים המובילים וממוצעים לפי נישה / סלוט / מוזיקה (src/analytics)

הנתונים נקראים מה-DB בלבד, כך שהדוח עובד גם אחרי הפעלה מחדש.
"""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from src.core import events as ev
from src.core.scheduler import parse_run_time

STATUS_NAMES = {"pending": "ממתינות לאישור", "queued": "בתור", "publishing": "בפרסום",
                "published": "פורסמו", "failed": "נכשלו", "skipped": "דולגו", "expired": "פגו"}
LAST_REPORT_KEY = "last_daily_report"
MAX_ERRORS = 8


def local_day(stamp: str | None, tz: ZoneInfo) -> date | None:
    """התאריך המקומי של חותמת זמן. בלי אזור זמן = שעון המערכת (כמו datetime.now())."""
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.astimezone(tz).date()


def _rows(db_path: Path, query: str) -> list[dict]:
    if not db_path.exists():
        return []
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(query)]
        except sqlite3.OperationalError:  # הטבלה עוד לא קיימת
            return []


def _name(row: dict) -> str:
    """שם קצר בעברית, לא מוברח (ה-escape נעשה בהרכבת הטקסט)."""
    from src.delivery.approval_bot import display_name
    return display_name(row)


def collect(db_path: Path, now: datetime) -> dict:
    """הנתונים לדוח של היום (now עם אזור זמן)."""
    tz = now.tzinfo
    today, tomorrow = now.date(), now.date() + timedelta(days=1)

    snapshots = _rows(db_path, "SELECT run_at, COUNT(*) AS n FROM snapshots GROUP BY run_at")
    runs_today = [r for r in snapshots if local_day(r["run_at"], tz) == today]
    products = max((r["n"] for r in runs_today), default=0)

    drafts = _rows(db_path, "SELECT * FROM drafts")
    created = [d for d in drafts if local_day(d["created_at"], tz) == today]
    by_status: dict[str, int] = {}
    for d in created:
        by_status[d["status"]] = by_status.get(d["status"], 0) + 1
    scores = [json.loads(d.get("data") or "{}").get("editor_score") for d in created]
    scores = [s for s in scores if isinstance(s, (int, float))]

    facebook = sum(1 for d in drafts if local_day(d.get("fb_published_at"), tz) == today)
    instagram = sum(1 for d in drafts if local_day(d.get("ig_published_at"), tz) == today)

    errors = [f"{e['kind']}: {e['message']}" for e in ev.events(db_path, "error")
              if local_day(e["at"], tz) == today]
    for d in drafts:
        if local_day(d.get("updated_at"), tz) != today:
            continue
        if d["status"] == "failed" and d.get("error"):
            errors.append(f"פרסום {_name(d)}: {d['error']}")
            if d.get("ig_error") and d["ig_error"] != d["error"]:
                errors.append(f"אינסטגרם {_name(d)}: {d['ig_error']}")
        elif d.get("ig_error") and not d.get("ig_media_id"):
            errors.append(f"אינסטגרם {_name(d)}: {d['ig_error']}")
        elif d["status"] == "published" and d.get("error") and not d.get("fb_comment_id"):
            errors.append(f"תגובה ראשונה {_name(d)}: {d['error']}")

    scheduled = sorted((d for d in drafts if d["status"] == "queued" and d.get("scheduled_for")
                        and local_day(d["scheduled_for"], tz) == tomorrow),
                       key=lambda d: d["scheduled_for"])
    waiting = sum(1 for d in drafts if d["status"] == "pending")
    return {"day": today, "runs": len(runs_today), "products": products, "drafts": len(created),
            "by_status": by_status, "avg_score": sum(scores) / len(scores) if scores else None,
            "facebook": facebook, "instagram": instagram, "errors": errors,
            "tomorrow": scheduled, "waiting": waiting}


def build_report(db_path: Path, now: datetime, paused: bool = False, mode: str = "",
                 context: dict | None = None) -> str:
    """טקסט הדוח (HTML של טלגרם). context: niches (קטגוריה -> נישה), finance (הגדרות כספים)."""
    context = context or {}
    data = collect(db_path, now)
    lines = [f"📊 <b>דוח יומי</b> · {data['day'].strftime('%d.%m.%Y')}"]
    if paused:
        lines.append("⏸️ הפרסום מושהה (/resume כדי לחדש)")
    products = f"{data['products']}" if data["runs"] else "0 (לא הייתה ריצת איתור מוצלחת היום)"
    lines.append(f"🔎 מוצרים שנמצאו: {products}")
    status = ", ".join(f"{STATUS_NAMES.get(k, k)} {v}" for k, v in sorted(data["by_status"].items()))
    lines.append(f"📝 טיוטות: {data['drafts']}" + (f" ({status})" if status else ""))
    if data["avg_score"] is not None:
        lines.append(f"⭐ ציון עורך ממוצע: {data['avg_score']:.1f}/10")
    lines.append(f"📘 פורסמו בפייסבוק: {data['facebook']}")
    lines.append(f"📸 פורסמו באינסטגרם: {data['instagram']}")
    if data["waiting"]:
        lines.append(f"🗳️ ממתינות לאישור: {data['waiting']}")

    if data["errors"]:
        lines.append(f"\n❌ <b>שגיאות ({len(data['errors'])})</b>")
        for error in data["errors"][:MAX_ERRORS]:
            lines.append(f"• {html.escape(error[:200])}")
        if len(data["errors"]) > MAX_ERRORS:
            lines.append(f"• ועוד {len(data['errors']) - MAX_ERRORS}")
    else:
        lines.append("\n✅ בלי שגיאות היום")

    lines.append("\n📅 <b>מתוזמן למחר</b>")
    if data["tomorrow"]:
        for d in data["tomorrow"]:
            when = datetime.fromisoformat(d["scheduled_for"]).astimezone(now.tzinfo).strftime("%H:%M")
            auto = " 🤖" if d.get("auto") else ""
            lines.append(f"• {when} · {html.escape(_name(d))} · ₪{d.get('price_ils')}{auto}")
    else:
        lines.append("• אין עדיין" + (" (ריצת התוכן של מחר תמלא את הסלוטים)" if mode == "auto" else ""))

    if context.get("comment_links"):
        from src.engage.comment_links import report_lines
        lines += report_lines(db_path, now, context["comment_links"])

    if context.get("engagement"):
        from src.engage.engagement import report_lines as engagement_lines
        lines += engagement_lines(db_path, now, context["engagement"])

    if context.get("finance"):
        from src.finance.summary import finance_lines
        lines += finance_lines(db_path, now, context["finance"])

    from src.delivery.feedback import report_lines as feedback_lines
    lines += feedback_lines(db_path, now)

    from src.analytics.summary import performance_lines
    lines += performance_lines(db_path, context.get("niches"), now.tzinfo, now)
    from src.analytics.summary import reel_lines
    lines += reel_lines(db_path, now)
    from src.analytics.ab import report_lines as ab_lines
    lines += ab_lines(db_path, now)
    return "\n".join(lines)


def report_due(now: datetime, report_time: str, last_sent: str) -> bool:
    """הגיעה שעת הדוח והוא עוד לא נשלח היום."""
    if not report_time:
        return False
    hour, minute = parse_run_time(report_time)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return now >= target and last_sent != now.date().isoformat()


def mark_sent(db_path: Path, now: datetime) -> None:
    ev.set_state(db_path, LAST_REPORT_KEY, now.date().isoformat())


def last_sent(db_path: Path) -> str:
    return ev.get_state(db_path, LAST_REPORT_KEY)
