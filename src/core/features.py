"""פיצ'רים שאפשר להדליק ולכבות מטלגרם בזמן ריצה.

לכל פיצ'ר יש אפשרות add-on (options). /enable ו-/disable שומרים ערך ב-DB (טבלת state,
מפתח "override:<option>"), והוא גובר על ה-options עד /reset. גם /mode נשמר כך
("override:publish_mode"). כל שינוי נרשם ב-events.

ההחלה: settings.load_ha_options() ממזג את הערכים מה-DB מעל ה-options (אחרי
register_overrides), כך שכל קוד שקורא options רואה את המצב העדכני.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

PREFIX = "override:"
MODE_OPTION = "publish_mode"

# שם בטלגרם -> (אפשרות ב-add-on, תיאור)
FEATURES: dict[str, tuple[str, str]] = {
    "content": ("content_enabled", "מחולל התוכן (טיוטות יומיות)"),
    "publish": ("publish_enabled", "פרסום ב-Meta (פייסבוק + אינסטגרם)"),
    "comment_links": ("comment_links_enabled", "תגובה → לינק"),
    "engagement": ("engagement_enabled", "סוכן מעורבות: לייקים, סיווג תגובות ותשובות בקול של נועה"),
    "bio": ("bio_enabled", "דף הלינק בביו"),
    "bio_extras": ("bio_extras_enabled", "דף הביו: סינון לפי נישה, Open Graph ודף לכל מוצר"),
    "catalog": ("catalog_enabled", "אתר הקטלוג Shopping time (חיפוש, סינון, דף לכל מוצר ומועדפים) במקום דף הביו"),
    "legal": ("legal_enabled", "דפים משפטיים (פרטיות ותנאי שימוש) לצד דף הביו"),
    "avatar": ("avatar_enabled", "פתיחה עם נועה (fal)"),
    "tiktok": ("tiktok_enabled", "TikTok - פרסום ישיר"),
    "tiktok_manual": ("tiktok_manual", "TikTok - שליחה לטלגרם להעלאה ידנית"),
    "tiktok_interactive": ("tiktok_interactive", "TikTok - בחירת פרטיות ואפשרויות בטלגרם לפני כל פרסום"),
    "product_links": ("product_links_enabled", "מוצר לפי לינק ששולחים לבוט"),
    "ha_sensors": ("ha_sensors_enabled", "חיישנים ב-Home Assistant"),
    "seasonal": ("seasonal_enabled", "לוח עונתי (חגים ועונות: משקל, חיפוש והקשר לנועה)"),
    "prerender": ("prerender_enabled", "רינדור מראש בלילה לטיוטות שאושרו (רק ב-/mode auto; ב-approve מרונדר לפני האישור)"),
    "render_alerts": ("render_alerts_enabled", "התראה על רינדור שנכשל או איטי"),
    "self_learning": ("self_learning_enabled", "נועה לומדת מעצמה (דוגמאות מהפוסטים הטובים)"),
    "telegram_channel": ("telegram_channel_enabled", "פרסום כל פוסט גם בערוץ הטלגרם"),
    "whatsapp_copy": ("whatsapp_copy_enabled", "הודעה מוכנה להעתקה לערוץ הוואטסאפ אחרי כל פרסום"),
    "greenscreen": ("greenscreen_enabled", "A/B: ריל greenscreen אחד ליומיים (נועה מדברת לאורך כל הריל, עד $1.5 fal לריל)"),
    "benchmark": ("benchmark_enabled", "חוכמת ההמונים: \"מה עובד השבוע\" מרילס של עמודים אחרים (שבועי, Claude)"),
}


def _connect(db_path: Path) -> sqlite3.Connection:
    from src.core.events import _connect as connect
    return connect(db_path)


def overrides(db_path: Path) -> dict:
    """option -> ערך (bool לפיצ'רים, מחרוזת ל-publish_mode). ריק כשאין DB."""
    if not db_path or not Path(db_path).exists():
        return {}
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM state WHERE key LIKE ?", (PREFIX + "%",)).fetchall()
    result = {}
    for key, value in rows:
        option = key[len(PREFIX):]
        if option == MODE_OPTION:
            result[option] = value
        elif value in ("1", "0"):
            result[option] = value == "1"
    return result


def set_feature(db_path: Path, name: str, on: bool, now=None) -> str:
    """מחזיר את שם ה-option. ValueError לשם לא מוכר."""
    from src.core.events import record_event, set_state
    if name not in FEATURES:
        raise ValueError(name)
    option = FEATURES[name][0]
    set_state(db_path, PREFIX + option, "1" if on else "0")
    record_event(db_path, "שליטה", f"/{'enable' if on else 'disable'} {name}", at=now, level="info")
    return option


def set_mode(db_path: Path, mode: str, now=None) -> None:
    from src.core.events import record_event, set_state
    if mode not in ("auto", "approve"):
        raise ValueError(mode)
    set_state(db_path, PREFIX + MODE_OPTION, mode)
    record_event(db_path, "שליטה", f"/mode {mode}", at=now, level="info")


def reset(db_path: Path, name: str, now=None) -> bool:
    """מוחק את הערך מה-DB (חוזרים ל-options). name = פיצ'ר או mode. False אם לא היה."""
    from src.core.events import record_event
    option = MODE_OPTION if name == "mode" else (FEATURES.get(name) or (None,))[0]
    if not option:
        raise ValueError(name)
    with _connect(db_path) as conn:
        removed = conn.execute("DELETE FROM state WHERE key = ?", (PREFIX + option,)).rowcount
    record_event(db_path, "שליטה", f"/reset {name}", at=now, level="info")
    return bool(removed)
