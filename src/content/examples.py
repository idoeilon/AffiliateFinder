"""נועה לומדת מעצמה: ספריית דוגמאות מהטיוטות שעבדו הכי טוב (וגם החלשות, לכיול העורך).

- הציון של פוסט: צפיות ביחס לממוצע ומעורבות ביחס לממוצע (מהאנליסט), ועוד נקודה לכל הזמנה
  שקושרה לפוסט לפי sub ID (כשיש כאלה. הערכה לפי זמן לא נספרת כאן).
- הספרייה נבנית מחדש בכל ריצת תוכן לטבלה example_library: pool הטובות ו-pool החלשות.
- הקופירייטר מקבל 2-3 דוגמאות טובות (קודם מאותה קטגוריה) כ-few-shot לסגנון ולקצב בלבד.
- העורך מקבל דוגמאות טובות וחלשות, עם התוצאות שלהן, כדי לכייל את הציון.
- מופעל רק כשיש לפחות min_posts (10) פוסטים עם נתונים. לפני זה, וכשכבוי - אין שום שינוי.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULTS = {
    "enabled": False,
    "min_posts": 10,      # מינימום פוסטים עם נתונים לפני שהספרייה פעילה
    "pool": 5,            # כמה טובות וכמה חלשות נשמרות
    "shots": 3,           # דוגמאות לקופירייטר (נשלחות רק אם יש לפחות 2)
    "editor_good": 2,     # דוגמאות טובות לעורך
    "editor_weak": 2,     # ודוגמאות חלשות
    "max_chars": 700,     # אורך מקסימלי לכל טקסט בדוגמה
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS example_library (
    draft_id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,            -- good / weak
    score REAL,
    category TEXT,
    hook TEXT,
    facebook_post TEXT,
    voiceover TEXT,
    views INTEGER,
    orders INTEGER,
    editor_score INTEGER,
    updated_at TEXT,
    account_id TEXT NOT NULL DEFAULT 'default'
);
"""


def settings(config: dict, options: dict | None = None) -> dict:
    cfg = {**DEFAULTS, **((config or {}).get("self_learning") or {})}
    if options and options.get("self_learning_enabled") is not None:
        cfg["enabled"] = bool(options["self_learning_enabled"])
    cfg["enabled"] = bool(cfg["enabled"])
    return cfg


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def sub_id_orders(db_path: Path) -> dict[int, int]:
    """הזמנות שקושרו לפוסט לפי sub ID בלבד (מדויק)."""
    if not db_path.exists():
        return {}
    with sqlite3.connect(db_path) as conn:
        try:
            return {int(d): int(n) for d, n in conn.execute(
                "SELECT draft_id, COUNT(*) FROM orders WHERE matched_by = 'sub_id'"
                " AND draft_id IS NOT NULL GROUP BY draft_id")}
        except sqlite3.OperationalError:
            return {}


def scored_posts(db_path: Path) -> list[dict]:
    """פוסטים עם נתונים מהאנליסט, עם ציון ביצועים, מהטוב לחלש."""
    from src.analytics.summary import post_stats
    stats = post_stats(db_path)
    if not stats:
        return []
    orders = sub_id_orders(db_path)
    avg_views = sum(s["views"] for s in stats) / len(stats)
    avg_eng = sum(s["engagement"] for s in stats) / len(stats)
    for s in stats:
        ratios = [s["views"] / avg_views] if avg_views > 0 else []
        if avg_eng > 0:
            ratios.append(s["engagement"] / avg_eng)
        s["orders"] = orders.get(s["id"], 0)
        s["score"] = round((sum(ratios) / len(ratios) if ratios else 0.0) + s["orders"], 3)
    return sorted(stats, key=lambda s: (s["score"], s["views"]), reverse=True)


def _texts(db_path: Path, draft_id: int, limit: int) -> dict:
    with sqlite3.connect(db_path) as conn:
        row = conn.execute("SELECT data, editor_score FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    data = json.loads((row[0] if row else "") or "{}")
    scenes = data.get("reel_scenes") or [{}]
    return {"hook": str(scenes[0].get("on_screen_text") or "")[:200],
            "facebook_post": str(data.get("facebook_post") or "")[:limit],
            "voiceover": str(data.get("voiceover") or "")[:limit],
            "editor_score": row[1] if row else None}


def refresh_library(db_path: Path, cfg: dict, now: datetime) -> int:
    """בונה מחדש את הספרייה. מחזיר כמה פוסטים עם נתונים יש (0 = עוד אין מספיק, הספרייה ריקה)."""
    posts = scored_posts(db_path)
    with _connect(db_path) as conn:
        conn.execute("DELETE FROM example_library")
        if len(posts) < int(cfg["min_posts"]):
            return 0
        pool = int(cfg["pool"])
        good = posts[:pool]
        weak = [p for p in posts[::-1][:pool] if p not in good]
        stamp = now.isoformat(timespec="seconds")
        for kind, items in (("good", good), ("weak", weak)):
            for p in items:
                texts = _texts(db_path, p["id"], int(cfg["max_chars"]))
                conn.execute(
                    "INSERT OR REPLACE INTO example_library (draft_id, kind, score, category, hook,"
                    " facebook_post, voiceover, views, orders, editor_score, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (p["id"], kind, p["score"], p["category"], texts["hook"], texts["facebook_post"],
                     texts["voiceover"], int(p["views"]), p["orders"], texts["editor_score"], stamp))
    log.info("ספריית דוגמאות: %d טובות, %d חלשות (מתוך %d פוסטים עם נתונים)", len(good), len(weak), len(posts))
    return len(posts)


def library(db_path: Path, kind: str) -> list[dict]:
    if not db_path.exists():
        return []
    with _connect(db_path) as conn:
        order = "DESC" if kind == "good" else "ASC"
        return [dict(r) for r in conn.execute(
            f"SELECT * FROM example_library WHERE kind = ? ORDER BY score {order}", (kind,))]


def _result(e: dict) -> str:
    parts = [f"{e['views']:,} צפיות"]
    if e.get("orders"):
        parts.append(f"{e['orders']} הזמנות")
    return ", ".join(parts)


def writer_examples(db_path: Path, category: str, cfg: dict) -> str:
    """few-shot לקופירייטר: 2-3 דוגמאות טובות, קודם מאותה קטגוריה. ריק = אין מספיק."""
    good = library(db_path, "good")
    ordered = [e for e in good if e["category"] == category] + [e for e in good if e["category"] != category]
    chosen = ordered[:int(cfg["shots"])]
    if len(chosen) < 2:
        return ""
    blocks = []
    for i, e in enumerate(chosen, 1):
        blocks.append(f"דוגמה {i} ({e['category'] or '-'}, {_result(e)}):\n"
                      f"פתיחה: {e['hook']}\nפייסבוק: {e['facebook_post']}\nקריינות: {e['voiceover']}")
    return ("פוסטים שלך שעבדו הכי טוב, לסגנון, לקצב ולסוג הפתיחה בלבד. אסור להעתיק משפטים,"
            " מחירים, מספרים או פרטי מוצר מהדוגמאות - רק מנתוני המוצר הנוכחי:\n\n" + "\n\n".join(blocks))


def editor_examples(db_path: Path, cfg: dict) -> str:
    """לכיול העורך: טובות וחלשות, עם התוצאות בפועל. ריק = אין."""
    good = library(db_path, "good")[:int(cfg["editor_good"])]
    weak = library(db_path, "weak")[:int(cfg["editor_weak"])]
    if not good or not weak:
        return ""

    def block(label: str, items: list[dict]) -> str:
        return "\n".join(f"- {label} ({_result(e)}, ציון עורך אז: {e['editor_score'] or '-'}): "
                         f"פתיחה: {e['hook']} | {e['facebook_post'][:300]}" for e in items)

    return ("כיול: פוסטים קודמים והתוצאות שלהם בפועל. השתמש בהם כדי לכייל את הציון לפי מה שעובד"
            " אצל הקהל שלנו:\n" + block("עבד טוב", good) + "\n" + block("עבד חלש", weak))
