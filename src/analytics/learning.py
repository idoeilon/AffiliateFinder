"""לולאת למידה: נתוני האנליסט קובעים משקל לבחירת המוצרים ולתוכן.

לכל קטגוריה (מינימום min_posts פוסטים עם נתונים):
  צפיות ממוצעות לפוסט / הממוצע הכללי, וגם "הקלקות" ממוצעות / הממוצע הכללי.
  המשקל הוא הממוצע של שני היחסים, חתוך לטווח [0.7, 1.5]. פחות פוסטים = 1.0 (לא נוגעים).
"הקלקות": Meta לא מחזירה הקלקות על לינק בביו / בתגובה, ו-AliExpress לא נותן הקלקות לפי לינק.
  לכן הסימן הוא בקשות לינק (תגובה->לינק שנשלחו) + הזמנות שזוהו לפוסט (לפי sub ID בלינק
  כשיש, אחרת הערכה לפי מוצר + זמן). אם אין כאלה - רק צפיות.
exploration: 20% מהבחירות נשארות אקראיות (ב-selector), כדי לא להינעל על מה שכבר ידוע.
hooks: כל טיוטה שומרת את סוג ה-hook שנבחר; הסוג הכי חזק נשלח לקופירייטר כרמז (לא חובה).
תבניות ריל: כל טיוטה שומרת את התבנית (video_first, או אחת מ-3 תבניות המשנה של התמונות שמתחלפות
  בסבב); הסיכום השבועי משווה ביניהן (צפיות, הקלקות והזמנות לפוסט) ומסמן מובילה.
סיכום שבועי בטלגרם ביום ראשון: מה עובד ומה לא, כולל core מול wildcard (צפיות, הזמנות, עמלה).
"""

from __future__ import annotations

import html
import logging
import random
import sqlite3
from datetime import datetime
from pathlib import Path

from src.analytics.summary import post_stats

log = logging.getLogger(__name__)

DEFAULTS = {
    "enabled": True,
    "min_posts": 5,          # מינימום פוסטים לקטגוריה (או לסוג hook) לפני שמשנים משקל
    "max_weight": 1.5,
    "min_weight": 0.7,
    "explore": 0.2,          # חלק הבחירות שנשארות אקראיות
    "weekly_day": 6,         # יום הסיכום השבועי (0=שני ... 6=ראשון)
}


def learning_settings(config: dict) -> dict:
    return {**DEFAULTS, **((config or {}).get("learning") or {})}


def _count_by_draft(db_path: Path, query: str) -> dict[int, int]:
    if not db_path.exists():
        return {}
    with sqlite3.connect(db_path) as conn:
        try:
            return {int(d): int(n) for d, n in conn.execute(query) if d is not None}
        except sqlite3.OperationalError:   # הטבלה עוד לא קיימת
            return {}


def clicks_by_draft(db_path: Path) -> dict[int, int]:
    """בקשות לינק שנענו + הזמנות שזוהו, לכל טיוטה."""
    clicks = _count_by_draft(db_path, "SELECT draft_id, COUNT(*) FROM comment_replies"
                                      " WHERE status = 'sent' GROUP BY draft_id")
    # הזמנות: לפי sub ID כשיש (מדויק), אחרת ההערכה לפי מוצר + זמן
    from src.finance.orders import orders_by_draft
    for draft_id, n in orders_by_draft(db_path).items():
        clicks[draft_id] = clicks.get(draft_id, 0) + n
    return clicks


def stats_with_clicks(db_path: Path, niches: dict | None = None) -> list[dict]:
    from src.finance.orders import income_by_draft, orders_by_draft
    clicks = clicks_by_draft(db_path)
    orders, income = orders_by_draft(db_path), income_by_draft(db_path)
    stats = post_stats(db_path, niches)
    for s in stats:
        s["clicks"] = clicks.get(s["id"], 0)
        s["orders"] = orders.get(s["id"], 0)
        s["commission"] = float(income.get(s["id"], 0.0) or 0.0)
    return stats


SLOT_NAMES = {"core": "core (בית ומטבח)", "wildcard": "wildcard (מציאה חמה)"}


def slot_comparison(stats: list[dict]) -> dict[str, dict]:
    """core מול wildcard: לכל סוג - פוסטים, וממוצע לפוסט של צפיות, הזמנות ועמלה ($)."""
    groups: dict[str, list[dict]] = {}
    for s in stats:
        if s.get("slot_type") in SLOT_NAMES:
            groups.setdefault(s["slot_type"], []).append(s)
    return {k: {"posts": len(v),
                "views": sum(x["views"] for x in v) / len(v),
                "orders": sum(x.get("orders", 0) for x in v) / len(v),
                "commission": sum(x.get("commission", 0.0) for x in v) / len(v)}
            for k, v in groups.items()}


TEMPLATE_NAMES = {"video_first": "וידאו קודם", "images": "תמונות (סצנות רגילות)"}


def template_comparison(stats: list[dict]) -> dict[str, dict]:
    """לכל תבנית ריל: פוסטים, וממוצע לפוסט של צפיות, הקלקות והזמנות."""
    groups: dict[str, list[dict]] = {}
    for s in stats:
        if s.get("template"):
            groups.setdefault(s["template"], []).append(s)
    return {k: {"posts": len(v),
                "views": sum(x["views"] for x in v) / len(v),
                "clicks": sum(x.get("clicks", 0) for x in v) / len(v),
                "orders": sum(x.get("orders", 0) for x in v) / len(v)}
            for k, v in groups.items()}


def template_name(key: str) -> str:
    from src.content.image_template import VARIANTS
    return VARIANTS.get(key) or TEMPLATE_NAMES.get(key, key)


def group_stats(stats: list[dict], key: str) -> dict[str, dict]:
    """{ערך: {posts, views, clicks}} - ממוצעים לפוסט."""
    groups: dict[str, list[dict]] = {}
    for s in stats:
        if s.get(key):
            groups.setdefault(s[key], []).append(s)
    return {k: {"posts": len(v),
                "views": sum(x["views"] for x in v) / len(v),
                "clicks": sum(x["clicks"] for x in v) / len(v)} for k, v in groups.items()}


def _weights(groups: dict[str, dict], stats: list[dict], cfg: dict) -> dict[str, float]:
    if not stats:
        return {}
    avg_views = sum(s["views"] for s in stats) / len(stats)
    avg_clicks = sum(s["clicks"] for s in stats) / len(stats)
    weights = {}
    for name, g in groups.items():
        if g["posts"] < int(cfg["min_posts"]):
            continue
        ratios = []
        if avg_views > 0:
            ratios.append(g["views"] / avg_views)
        if avg_clicks > 0:
            ratios.append(g["clicks"] / avg_clicks)
        if not ratios:
            continue
        ratio = sum(ratios) / len(ratios)
        weights[name] = round(min(float(cfg["max_weight"]), max(float(cfg["min_weight"]), ratio)), 2)
    return weights


def category_weights(db_path: Path, cfg: dict | None = None) -> dict[str, float]:
    """{קטגוריה: משקל}. רק קטגוריות עם מספיק נתונים; השאר = 1.0 (לא מופיעות)."""
    cfg = {**DEFAULTS, **(cfg or {})}
    stats = stats_with_clicks(db_path)
    return _weights(group_stats(stats, "category"), stats, cfg)


def hook_weights(db_path: Path, cfg: dict | None = None) -> dict[str, float]:
    cfg = {**DEFAULTS, **(cfg or {})}
    stats = stats_with_clicks(db_path)
    return _weights(group_stats(stats, "hook_type"), stats, cfg)


def hook_hint(db_path: Path, cfg: dict | None = None, rng: random.Random | None = None) -> str:
    """רמז לקופירייטר: סוג ה-hook החזק ביותר. ב-explore מהפעמים - בלי רמז (גיוון)."""
    from src.content.writer import HOOK_TYPES
    cfg = {**DEFAULTS, **(cfg or {})}
    weights = hook_weights(db_path, cfg)
    if not weights or (rng or random).random() < float(cfg["explore"]):
        return ""
    best, weight = max(weights.items(), key=lambda kv: kv[1])
    if weight <= 1.0 or best not in HOOK_TYPES:
        return ""
    return best


def weekly_due(now: datetime, cfg: dict) -> bool:
    return now.weekday() == int(cfg["weekly_day"])


def _fmt(n: float) -> str:
    return f"{n:,.0f}"


def weekly_summary(db_path: Path, cfg: dict | None = None, niches: dict | None = None) -> str:
    """סיכום שבועי (HTML לטלגרם): קטגוריות, סוגי hook, סלוטים - מה עובד ומה לא."""
    from src.content.writer import HOOK_TYPES
    cfg = {**DEFAULTS, **(cfg or {})}
    stats = stats_with_clicks(db_path, niches)
    lines = ["🧠 <b>סיכום שבועי: מה עובד ומה לא</b>"]
    if not stats:
        return "\n".join(lines + ["עוד אין נתוני ביצועים. האנליסט אוסף פעם ביום."])
    lines.append(f"{len(stats)} פוסטים עם נתונים · ממוצע {_fmt(sum(s['views'] for s in stats) / len(stats))}"
                 f" צפיות · {sum(s['clicks'] for s in stats)} בקשות לינק / הזמנות")

    weights = _weights(groups := group_stats(stats, "category"), stats, cfg)
    ranked = sorted(groups.items(), key=lambda kv: kv[1]["views"], reverse=True)
    if ranked:
        lines.append("\n<b>קטגוריות</b> (צפיות לפוסט · הקלקות לפוסט · משקל)")
        for name, g in ranked:
            weight = weights.get(name)
            mark = ("📈" if weight > 1 else "📉" if weight < 1 else "➖") if weight else "⏳"
            note = f"×{weight}" if weight else f"עוד {int(cfg['min_posts']) - g['posts']} פוסטים למשקל"
            lines.append(f"{mark} {html.escape(name)}: {_fmt(g['views'])} · {g['clicks']:.1f} · {note}"
                         f" ({g['posts']})")

    hooks = sorted(group_stats(stats, "hook_type").items(), key=lambda kv: kv[1]["views"], reverse=True)
    if hooks:
        lines.append("\n<b>סוגי hook</b> (צפיות לפוסט)")
        lines += [f"• {html.escape(HOOK_TYPES.get(k, k))}: {_fmt(g['views'])} ({g['posts']})" for k, g in hooks]

    slots = sorted(group_stats(stats, "slot").items(), key=lambda kv: kv[1]["views"], reverse=True)
    if len(slots) > 1:
        lines.append(f"\n🕐 הסלוט החזק: {slots[0][0]} ({_fmt(slots[0][1]['views'])}) · "
                     f"החלש: {slots[-1][0]} ({_fmt(slots[-1][1]['views'])})")

    slots_cmp = slot_comparison(stats)
    if slots_cmp:
        lines.append("\n<b>core מול wildcard</b> (לפוסט: צפיות · הזמנות · עמלה)")
        for key in ("core", "wildcard"):
            g = slots_cmp.get(key)
            if g:
                lines.append(f"• {SLOT_NAMES[key]}: {_fmt(g['views'])} · {g['orders']:.2f} · "
                             f"${g['commission']:.2f} ({g['posts']})")
        if len(slots_cmp) == 2:
            better = max(slots_cmp, key=lambda k: (slots_cmp[k]["commission"], slots_cmp[k]["views"]))
            lines.append(f"→ מוביל כרגע: {SLOT_NAMES[better]}")

    templates = template_comparison(stats)
    if templates:
        lines.append("\n<b>תבניות ריל</b> (לפוסט: צפיות · הקלקות · הזמנות)")
        ranked_t = sorted(templates.items(), key=lambda kv: kv[1]["views"], reverse=True)
        for key, g in ranked_t:
            lines.append(f"• {html.escape(template_name(key))}: {_fmt(g['views'])} · {g['clicks']:.1f} · "
                         f"{g['orders']:.2f} ({g['posts']})")
        ready = {k: g for k, g in templates.items() if g["posts"] >= int(cfg["min_posts"])}
        if len(ready) >= 2:
            best = max(ready, key=lambda k: (ready[k]["clicks"] + ready[k]["orders"], ready[k]["views"]))
            lines.append(f"→ תבנית מובילה: {html.escape(template_name(best))}")
        else:
            lines.append(f"→ עוד מוקדם להשוות (צריך {cfg['min_posts']} פוסטים לכל תבנית)")

    strong = [n for n, w in weights.items() if w > 1]
    weak = [n for n, w in weights.items() if w < 1]
    lines.append("\n✅ עובד: " + (", ".join(map(html.escape, strong)) if strong else "עוד מוקדם לקבוע"))
    lines.append("⚠️ פחות עובד: " + (", ".join(map(html.escape, weak)) if weak else "אין קטגוריה חלשה בולטת"))
    lines.append(f"🎲 {float(cfg['explore']):.0%} מהבחירות נשארות אקראיות (exploration)")
    return "\n".join(lines)
