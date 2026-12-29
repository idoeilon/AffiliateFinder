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

NICHE_NAMES = {"kitchen": "מטבח", "home": "בית", "gift": "מתנות"}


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


# ---------- רילס השבוע ----------

def _watch(fb: dict, ig: dict, length: float) -> tuple[float | None, float | None]:
    """(שניות צפייה ממוצעות, אחוז מהריל). ממוצע משוקלל לפי צפיות בפלטפורמות שיש להן נתון."""
    parts = [(p["avg_watch_ms"] / 1000, p.get("views", 0) or 1) for p in (fb, ig) if p.get("avg_watch_ms")]
    if not parts:
        return None, None
    seconds = sum(s * w for s, w in parts) / sum(w for _, w in parts)
    return seconds, (min(100.0, seconds / length * 100) if length else None)


def reel_week(db_path: Path, now: datetime, days: int = 7) -> list[dict]:
    """לכל ריל שפורסם ב-days הימים האחרונים ויש לו נתונים: צפיות, % צפייה, לייקים, שמירות,
    תגובות ובקשות לינק / הזמנות (קליקים אמיתיים על הלינק לא זמינים מ-Meta / AliExpress)."""
    from src.analytics.insights import recent_posts
    from src.analytics.learning import clicks_by_draft
    from src.delivery.approval_bot import display_name

    metrics = latest_metrics(db_path)
    clicks = clicks_by_draft(db_path)
    reels = []
    for row in recent_posts(db_path, now, days):
        platforms = metrics.get(row["id"])
        if not platforms:
            continue
        fb, ig = platforms.get("facebook", {}), platforms.get("instagram", {})
        length = fb.get("length_s") or 0.0
        seconds, percent = _watch(fb, ig, length)
        reels.append({
            "id": row["id"], "name": display_name(row),
            "views": fb.get("views", 0) + ig.get("views", 0),
            "watch_s": seconds, "watch_pct": percent,
            "likes": fb.get("likes", 0) + ig.get("likes", 0),
            "saves": ig.get("saves", 0),
            "comments": fb.get("comments", 0) + ig.get("comments", 0),
            "clicks": clicks.get(row["id"], 0),
        })
    return sorted(reels, key=lambda r: (r["views"], r["likes"] + r["saves"] + r["comments"]), reverse=True)


def reel_lines(db_path: Path, now: datetime, days: int = 7, limit: int = 10) -> list[str]:
    """שורות לדוח היומי: כל ריל של השבוע + הכי טוב והכי חלש. ריק אם אין נתונים."""
    reels = reel_week(db_path, now, days)
    if not reels:
        return []
    lines = [f"\n🎬 <b>רילס ב-{days} ימים</b> (צפיות · ⏱️ צפייה ממוצעת · ❤️ · 🔖 · 💬 · 🔗 בקשות לינק/הזמנות)"]
    for r in reels[:limit]:
        if r["watch_pct"] is not None:
            watch = f"⏱️ {r['watch_pct']:.0f}% ({r['watch_s']:.1f}ש')"
        elif r["watch_s"] is not None:
            watch = f"⏱️ {r['watch_s']:.1f}ש'"
        else:
            watch = "⏱️ —"
        lines.append(f"• {html.escape(r['name'])} · {_n(r['views'])} · {watch} · ❤️ {_n(r['likes'])}"
                     f" · 🔖 {_n(r['saves'])} · 💬 {_n(r['comments'])} · 🔗 {r['clicks']}")
    if len(reels) > limit:
        lines.append(f"…ועוד {len(reels) - limit}")
    if len(reels) >= 2:
        best, worst = reels[0], reels[-1]
        lines.append(f"🏆 הכי טוב: {html.escape(best['name'])} ({_n(best['views'])} צפיות)"
                     f" · 🐢 הכי חלש: {html.escape(worst['name'])} ({_n(worst['views'])})")
    return lines
