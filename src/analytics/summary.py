"""סיכום ביצועים לדוח היומי: 3 הפוסטים המובילים, וממוצעים לפי נישה, סלוט שעה ומוזיקה.

המדד: צפיות (פייסבוק + אינסטגרם) לפי הערך האחרון שהאנליסט אסף לכל פוסט.
"""

from __future__ import annotations

import html
import json
import sqlite3
from datetime import datetime
from pathlib import Path

from src.analytics.insights import latest_metrics

NICHE_NAMES = {"kitchen": "מטבח", "home": "בית"}


def _published(db_path: Path) -> dict[int, dict]:
    if not db_path.exists():
        return {}
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        try:
            return {r["id"]: dict(r) for r in conn.execute(
                "SELECT * FROM drafts WHERE fb_video_id IS NOT NULL OR ig_media_id IS NOT NULL")}
        except sqlite3.OperationalError:
            return {}


def post_stats(db_path: Path, niches: dict[str, str] | None = None, tz=None) -> list[dict]:
    """לכל פוסט שיש לו נתונים: צפיות, מעורבות, נישה, סלוט ומוזיקה."""
    from src.delivery.approval_bot import display_name, track_title

    metrics = latest_metrics(db_path)
    rows = _published(db_path)
    stats = []
    for draft_id, platforms in metrics.items():
        row = rows.get(draft_id)
        if not row:
            continue
        fb, ig = platforms.get("facebook", {}), platforms.get("instagram", {})
        data = json.loads(row.get("data") or "{}")
        category = data.get("category", "")
        slot = ""
        if row.get("scheduled_for"):
            moment = datetime.fromisoformat(row["scheduled_for"])
            slot = (moment.astimezone(tz) if tz else moment).strftime("%H:%M")
        stats.append({
            "id": draft_id, "name": display_name(row),
            "views": fb.get("views", 0) + ig.get("views", 0),
            "fb_views": fb.get("views", 0), "ig_views": ig.get("views", 0),
            # None = הנתון לא נאסף (שגיאה / עוד אין), שונה מ-0 צפיות
            "fb_known": "views" in fb or not row.get("fb_video_id"),
            "ig_known": "views" in ig or not row.get("ig_media_id"),
            "engagement": sum(p.get(m, 0) for p in (fb, ig) for m in ("likes", "comments", "shares", "saves")),
            "niche": (niches or {}).get(category, "kitchen"),
            "slot": slot,
            "music": track_title(row["music_track"]) if row.get("music_track") else "בלי מוזיקה",
            "category": category,
            "hook_type": data.get("hook_type", ""),
            "slot_type": data.get("slot_type", ""),   # core / wildcard ("" = לפני הסינון לפי קהל)
            # תבנית הריל: תבנית המשנה של התמונות, או video_first / images ("" = לפני השמירה)
            "template": data.get("template_variant") or data.get("template", ""),
        })
    return stats


def without_data(db_path: Path, have: set[int], now: datetime | None = None, days: int = 14) -> list[str]:
    """פוסטים שפורסמו ב-days הימים האחרונים ועוד אין להם אף נתון (כדי שלא ייעלמו מהדוח)."""
    from src.analytics.insights import recent_posts
    from src.delivery.approval_bot import display_name
    rows = recent_posts(db_path, now or datetime.now().astimezone(), days)
    return [display_name(r) for r in rows if r["id"] not in have]


def averages(stats: list[dict], key: str) -> list[tuple[str, float, int]]:
    """(ערך, צפיות ממוצעות, כמה פוסטים), מהגבוה לנמוך."""
    groups: dict[str, list[float]] = {}
    for s in stats:
        if s[key]:
            groups.setdefault(s[key], []).append(s["views"])
    result = [(k, sum(v) / len(v), len(v)) for k, v in groups.items()]
    return sorted(result, key=lambda x: x[1], reverse=True)


def _n(value: float) -> str:
    return f"{value:,.0f}"


def performance_lines(db_path: Path, niches: dict[str, str] | None = None, tz=None,
                      now: datetime | None = None) -> list[str]:
    """שורות לדוח (HTML של טלגרם). ריק אם עוד אין נתונים."""
    stats = post_stats(db_path, niches, tz)
    waiting = without_data(db_path, {s["id"] for s in stats}, now)
    if not stats and not waiting:
        return []
    lines = ["\n📈 <b>ביצועים (14 יום, צפיות פייסבוק + אינסטגרם)</b>"]
    top = sorted(stats, key=lambda s: (s["views"], s["engagement"]), reverse=True)[:3]
    for i, s in enumerate(top, start=1):
        fb = _n(s["fb_views"]) if s.get("fb_known", True) else "—"
        ig = _n(s["ig_views"]) if s.get("ig_known", True) else "—"
        lines.append(f"{i}. {html.escape(s['name'])} · {_n(s['views'])} צפיות "
                     f"(📘 {fb} · 📸 {ig}) · {_n(s['engagement'])} מעורבות")
    if any(not (s.get("fb_known", True) and s.get("ig_known", True)) for s in top):
        lines.append("— = הנתון לא נאסף (ראו בלוג: \"אנליסט: ... דולג\")")
    if waiting:
        lines.append("⏳ עוד בלי נתונים: " + ", ".join(html.escape(n) for n in waiting))
    for title, key, names in (("לפי נישה", "niche", NICHE_NAMES), ("לפי סלוט", "slot", {}),
                              ("לפי מוזיקה", "music", {})):
        parts = [f"{html.escape(names.get(k, k))} {_n(avg)} ({count})" for k, avg, count in averages(stats, key)]
        if parts:
            lines.append(f"• ממוצע {title}: " + " · ".join(parts))
    return lines
