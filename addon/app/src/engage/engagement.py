"""סוכן מעורבות: הרחבה של תגובה -> לינק. כבוי כברירת מחדל (engagement_enabled).

כל תגובה חדשה על פוסט מהימים האחרונים:
- פייסבוק: לייק בשם הדף על כל תגובה שאינה ספאם.
- אינסטגרם: אין API ללייק על תגובה. התגובות נאספות, ופעם ביום נשלחת רשימה
  "תגובות שמחכות ללב ❤️" עם קישור לפוסט, ללייק ידני.
- סיווג עם Claude זול, קריאה אחת לכל batch:
  link_request / product_question / praise / complaint / spam_abuse / is_ai_question / other.
  באותה קריאה נכתבת טיוטת תשובה קצרה בקול של נועה (מגוונת: מקבלת את התשובות האחרונות כדי לא לחזור).
- מה עושים עם כל סוג:
  link_request    - תשובה עם הלינק + גילוי נאות (באינסטגרם: הלינק בפרטי, כמו comment_links)
  product_question- רק מנתוני המוצר ב-DB. אין נתון -> אליי, בלי טיוטה
  praise          - לייק, ותודה רק ל-thanks_ratio (~30%)
  is_ai_question  - תשובה כנה: נועה היא דמות AI
  complaint/other - אליי בטלגרם עם טיוטה וכפתורים ✅ שלח / ✏️ ערוך / ❌ דלג
  spam_abuse      - לא עונים; אליי עם כפתור 🙈 הסתר
- engagement_mode: approve (ברירת מחדל) = כל תשובה מחכה לאישור בטלגרם.
  auto = תודה, לינק ו-is_ai נשלחים לבד; השאר עדיין לאישור.
- מגבלות: עיכוב אקראי 2–15 דקות לפני כל תשובה, עד max_per_hour (20) תשובות בשעה,
  תשובה אחת למשתמש בכל פוסט (גם מול comment_replies של תגובה->לינק), לא עונים לעצמנו,
  וכל תשובה עם לינק כוללת גילוי נאות.
- פרטיות: תוכן התגובה ושם המשתמש נמחקים scrub_days (14) ימים אחרי סיום הטיפול;
  שאר הרשומה (מזהים, סיווג, תשובה) נמחקת אחרי retention_days. מתואר בדף הפרטיות כשהסוכן דלוק.

כשהסוכן פועל, עבודת תגובה->לינק הנפרדת לא נרשמת (הסוכן מטפל גם בבקשות לינק).
"""

from __future__ import annotations

import html
import json
import logging
import random
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from src.core import events as ev
from src.engage import comment_links as cl
from src.publish.meta import MetaError

log = logging.getLogger(__name__)

CATEGORIES = ("link_request", "product_question", "praise", "complaint", "spam_abuse",
              "is_ai_question", "other")
AUTO_CATEGORIES = ("praise", "link_request", "is_ai_question")   # נשלחות לבד ב-auto
CATEGORY_NAMES = {"link_request": "בקשת לינק", "product_question": "שאלה על המוצר", "praise": "מחמאה",
                  "complaint": "תלונה", "spam_abuse": "ספאם / פוגעני", "is_ai_question": "שאלה אם נועה AI",
                  "other": "אחר"}
PLATFORM_NAMES = {"facebook": "📘 פייסבוק", "instagram": "📸 אינסטגרם"}
DISCLOSURE = "#פרסומת · קישור שותפים"

DEFAULTS = {
    "enabled": False,
    "mode": "approve",              # approve / auto. engagement_mode ב-add-on דורס
    "model": "claude-haiku-5-5",    # מודל זול: סיווג + תשובה קצרה
    "effort": "low",
    "max_tokens": 4000,
    "batch_size": 25,               # תגובות בקריאה אחת ל-Claude
    "lookback_days": 7,             # פוסטים מהימים האחרונים
    "max_age_hours": 48,            # תגובה ישנה מזה נרשמת בלי טיפול (בהפעלה הראשונה לא עונים לשבוע אחורה)
    "fetch_minutes": 15,            # כל כמה זמן מושכים תגובות מ-Meta
    "interval_minutes": 2,          # כל כמה זמן שולחים תשובות שהגיע זמנן
    "delay_min_minutes": 2,         # עיכוב אקראי לפני כל תשובה
    "delay_max_minutes": 15,
    "max_per_hour": 20,
    "thanks_ratio": 0.3,            # חלק המחמאות שמקבלות "תודה"
    "retention_days": 90,           # רשומות (מזהים, סיווג ותשובה) נמחקות אחרי N ימים
    "scrub_days": 14,               # תוכן התגובה ושם המשתמש נמחקים N ימים אחרי סיום הטיפול
    "instagram_public_reply": "שלחתי לך בפרטי 💌",
    "instagram_public_link_reply": "הלינק בביו 🔗",
    "instagram_dm": "היי! הנה הלינק למוצר 👇\n{link}\n(קישור שותפים - ייתכן שאקבל עמלה, בלי עלות נוספת לך)",
}

# גיבוי כשאין טיוטה מתאימה מ-Claude (והגיוון נשמר)
FALLBACK = {
    "link_request": ["הנה 👇", "בשמחה! 👇", "שלחתי פה 👇", "בבקשה 😊👇"],
    "praise": ["תודה! 🙏", "איזה כיף לשמוע 💛", "תודה רבה! 😊", "שמחה שאהבת ✨"],
    "is_ai_question": [
        "שאלה מצוינת 🙂 כן, נועה היא דמות AI. את המוצרים בוחרים ובודקים לפי נתונים, והכול כאן שקוף.",
        "כן 🤖 אני דמות AI, לא אישה אמיתית. ממליצה רק לפי נתוני המוצר, בלי לספר שניסיתי.",
        "בכנות - נועה היא פרסונת AI 🙂 לא ניסיתי בעצמי את המוצרים, אבל הנתונים אמיתיים.",
    ],
}
AI_WORDS = ("AI", "בינה מלאכותית", "בינה-מלאכותית")
# כוונת רכישה ("איך רוכשים", "לינק", "כמה עולה"): תמיד link_request, גם אם Claude סיווג אחרת (חוץ מספאם).
# באינסטגרם לינק בתגובה לא לחיץ - התשובה מפנה ללינק בביו / לאתר (או לינק בפרטי כשיש הרשאת DM).
PURCHASE_INTENT = re.compile(
    r"(איך|איפה|מאיפה)\s*(אפשר\s*)?(ל?רוכשים|לרכוש|קונים|לקנות|מזמינים|להזמין)|לינק|קישור|"
    r"כמה\s*(זה\s*)?(עולה|עולים|כסף)|מה\s*המחיר|\blink\b|\bprice\b|how\s+(much|to\s+buy)",
    re.IGNORECASE)


def purchase_intent(text: str) -> bool:
    return bool(PURCHASE_INTENT.search(text or ""))
_URL = re.compile(r"(https?://|www\.)\S+", re.IGNORECASE)
EDITING_KEY = "engagement:editing"
FETCH_KEY = "engagement:last_fetch"

SCHEMA = """
CREATE TABLE IF NOT EXISTS engagement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    platform TEXT NOT NULL,
    comment_id TEXT NOT NULL,
    parent_id TEXT,                -- פייסבוק: תגובה בתוך שרשור -> עונים לשורש
    draft_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    user_name TEXT,
    text TEXT,
    written_at TEXT,
    seen_at TEXT NOT NULL,
    category TEXT,
    state TEXT NOT NULL,           -- new / old / awaiting / approved / sent / failed / skipped / hidden / no_reply
    reply TEXT,
    due_at TEXT,
    sent_at TEXT,
    liked INTEGER NOT NULL DEFAULT 0,
    heart TEXT,                    -- אינסטגרם: pending (מחכה ללב ידני) / listed (נשלח ברשימה היומית)
    telegram_message_id INTEGER,
    error TEXT,
    handled_at TEXT,               -- מתי הטיפול הסתיים (נשלח / דולג / הוסתר / בלי תשובה)
    account_id TEXT NOT NULL DEFAULT 'default',  -- חשבון (ריבוי חשבונות)
    UNIQUE (platform, comment_id)
);
"""

SYSTEM = """את עוזרת לנהל את התגובות של "נועה מהמטבח" - דמות AI שממליצה על מוצרים לבית ולמטבח
(קישורי שותפים). לכל תגובה החזירי:
category - אחד מ:
  link_request: מבקשים לינק / איפה קונים / כמה עולה איפה
  product_question: שאלה על המוצר (מידות, חומר, מחיר, משלוח, איך עובד)
  praise: מחמאה, התלהבות, תיוג חבר, אימוג'י חיובי
  complaint: תלונה, אכזבה, ביקורת, טענה שזה עוקץ
  spam_abuse: ספאם, פרסום של אחרים, קללות, הטרדה, תוכן פוגעני
  is_ai_question: שואלים אם נועה אמיתית / בוט / AI
  other: כל השאר
reply - תשובה קצרה (עד 20 מילים) בקול של נועה: עברית מדוברת, חמה, ישירה, אימוג'י אחד לכל היותר,
  לשון רבים או ניסוח ניטרלי. בלי לינקים ובלי כתובות. מגוונת - לא לחזור על התשובות האחרונות.
  לעולם לא לטעון שנועה ניסתה, קנתה או השתמשה במוצר.
  product_question: רק מתוך product שקיבלת. אם התשובה לא שם - answerable=false ו-reply ריק.
  is_ai_question: תשובה כנה וברורה שנועה היא דמות AI.
  link_request: משפט פתיחה קצר בלבד (הלינק והגילוי הנאות מתווספים בקוד).
  spam_abuse: reply ריק.
answerable - רק ל-product_question: האם יש תשובה בנתוני המוצר. בשאר הסוגים true.
החזירי תשובה לכל id שקיבלת."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "category": {"type": "string", "enum": list(CATEGORIES)},
                    "reply": {"type": "string"},
                    "answerable": {"type": "boolean"},
                },
                "required": ["id", "category", "reply", "answerable"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}


class EngagementError(RuntimeError):
    pass


OWNER_REPLIED = "הדף כבר ענה"


def _has_own_reply(replies: list[dict], own) -> bool:
    return any(str((c.get("from") or {}).get("id") or "") == str(own) for c in replies)


def settings(config: dict, options: dict | None = None) -> dict:
    """settings.yaml (engagement), ו-engagement_enabled / engagement_mode מה-add-on גוברים."""
    cfg = {**DEFAULTS, **((config or {}).get("engagement") or {})}
    options = options or {}
    if "engagement_enabled" in options:
        cfg["enabled"] = bool(options["engagement_enabled"])
    if options.get("engagement_mode"):
        cfg["mode"] = str(options["engagement_mode"])
    if cfg["mode"] not in ("approve", "auto"):
        log.warning("engagement_mode לא מוכר (%s) - approve", cfg["mode"])
        cfg["mode"] = "approve"
    return cfg


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    # טבלה מגרסה קודמת: עמודת handled_at נוספה אחר כך
    if "handled_at" not in {r[1] for r in conn.execute("PRAGMA table_info(engagement)")}:
        conn.execute("ALTER TABLE engagement ADD COLUMN handled_at TEXT")
    return conn


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _later(due: str | None, now: datetime) -> datetime:
    """מועד השליחה אחרי אישור: העיכוב האקראי שנקבע, או עכשיו אם כבר עבר."""
    if not due:
        return now
    planned = cl._aware(datetime.fromisoformat(due))
    return planned if planned > cl._aware(now) else now


def get(db_path: Path, row_id: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM engagement WHERE id = ?", (row_id,)).fetchone()
    return dict(row) if row else None


# מצבים סופיים: הטיפול בתגובה הסתיים, ומכאן נספרים scrub_days
DONE_STATES = ("old", "sent", "failed", "skipped", "hidden", "no_reply")


def _update(db_path: Path, row_id: int, now: datetime | None = None, **values) -> None:
    """עדכון רשומה. מעבר למצב סופי עם now רושם את handled_at."""
    if now is not None and values.get("state") in DONE_STATES:
        values["handled_at"] = _iso(now)
    sets = ", ".join(f"{k} = ?" for k in values)
    with _connect(db_path) as conn:
        conn.execute(f"UPDATE engagement SET {sets} WHERE id = ?", (*values.values(), row_id))


def purge_old(db_path: Path, now: datetime, days: int) -> int:
    """מדיניות הפרטיות: טקסט התגובות ומזהי המשתמשים נשמרים retention_days ימים."""
    with _connect(db_path) as conn:
        return conn.execute("DELETE FROM engagement WHERE seen_at < ?",
                            (_iso(now - timedelta(days=days)),)).rowcount


def scrub_handled(db_path: Path, now: datetime, days: int) -> int:
    """מדיניות הפרטיות: תוכן התגובה ושם המשתמש נמחקים days ימים אחרי סיום הטיפול.
    רשומה סופית בלי handled_at (מגרסה קודמת) נספרת מ-seen_at. ממתינות לטיפול לא נמחקות."""
    cutoff = _iso(now - timedelta(days=days))
    marks = ", ".join("?" for _ in DONE_STATES)
    with _connect(db_path) as conn:
        return conn.execute(
            f"UPDATE engagement SET text = NULL, user_name = NULL WHERE state IN ({marks})"
            " AND COALESCE(handled_at, sent_at, seen_at) < ? AND (text IS NOT NULL OR user_name IS NOT NULL)",
            (*DONE_STATES, cutoff)).rowcount


def forget_user(db_path: Path, ident: str) -> int:
    """בקשת מחיקה: כל הרשומות של משתמש, לפי מזהה המשתמש או מזהה תגובה."""
    with _connect(db_path) as conn:
        row = conn.execute("SELECT user_id FROM engagement WHERE comment_id = ?", (str(ident),)).fetchone()
        user = row[0] if row else str(ident)
        return conn.execute("DELETE FROM engagement WHERE user_id = ?", (user,)).rowcount


def strip_links(text: str) -> str:
    return " ".join(_URL.sub("", str(text or "")).split())


def with_disclosure(text: str) -> str:
    """תשובה עם לינק תמיד מסתיימת בגילוי נאות."""
    if _URL.search(text or "") and DISCLOSURE not in text:
        return text.rstrip() + "\n" + DISCLOSURE
    return text


def link_reply(intro: str, link: str) -> str:
    return with_disclosure(f"{intro}\n{link}")


def is_honest_ai(text: str) -> bool:
    return any(word.lower() in (text or "").lower() for word in AI_WORDS)


def product_facts(row: dict) -> dict:
    """נתוני המוצר מה-DB בלבד - הבסיס היחיד לתשובה על שאלה."""
    data = json.loads(row.get("data") or "{}")
    facts = {"name": row.get("short_name") or data.get("short_name") or "", "title": data.get("title") or row.get("title"),
             "price_ils": row.get("price_ils"), "category": data.get("category"),
             "orders": data.get("orders"), "positive_feedback_percent": data.get("positive_rate")}
    return {k: v for k, v in facts.items() if v not in (None, "")}


def ask_claude(client, items: list[dict], recent: list[str], cfg: dict) -> dict[str, dict]:
    """סיווג + טיוטה לכל התגובות בקריאה אחת. מחזיר id -> {category, reply, answerable}."""
    from src.content.writer import _create
    message = ("התשובות האחרונות (לא לחזור עליהן):\n" + json.dumps(recent[-10:], ensure_ascii=False)
               + "\n\nהתגובות:\n" + json.dumps(items, ensure_ascii=False))
    response = _create(
        client, model=cfg["model"], max_tokens=int(cfg["max_tokens"]), system=SYSTEM,
        messages=[{"role": "user", "content": message}],
        output_config={"effort": cfg["effort"], "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise EngagementError(f"הסיווג לא הושלם ({response.stop_reason})")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        result = {str(i["id"]): i for i in json.loads(text)["items"]}
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise EngagementError(f"JSON לא תקין מהסיווג: {exc}") from exc
    for item in result.values():
        if item.get("category") not in CATEGORIES:
            item["category"] = "other"
    return result


class EngagementAgent:
    def __init__(self, publisher, db_path: Path, cfg: dict, client, sender,
                 rand: random.Random | None = None, notify: Callable[[str], None] | None = None):
        self.publisher = publisher
        self.db_path = db_path
        self.cfg = {**DEFAULTS, **cfg}
        self.client = client
        self.sender = sender            # TelegramSender (הודעות עם כפתורים)
        self.rand = rand or random.Random()
        self.notify = notify or (lambda text: sender.send_text(text))
        self.blocked: set[str] = set()  # פלטפורמות שנעצרו בסבב (הרשאה חסרה)
        self._now = datetime.now().astimezone()

    @property
    def auto(self) -> bool:
        return self.cfg["mode"] == "auto"

    # ---------- איסוף ----------

    def _due_fetch(self, now: datetime) -> bool:
        last = cl._parse_time(ev.get_state(self.db_path, FETCH_KEY))
        return last is None or cl._aware(now) - last >= timedelta(minutes=float(self.cfg["fetch_minutes"]))

    def _get_comments(self, path: str, token: str, params: dict) -> dict:
        """GET של התגובות לפוסט. הפוסט נמחק = PostGone (רק כאן: שגיאה על הדף / הטוקן היא לא פוסט שנמחק)."""
        from src.analytics.insights import PostGone, post_gone
        try:
            return self.publisher._request("GET", path, token, params=params)
        except MetaError as exc:
            if post_gone(exc):
                raise PostGone(str(exc)) from None
            raise

    def _comments(self, platform: str, row: dict) -> list[dict]:
        """תגובות על פוסט אחד, בצורה אחידה. בלי התגובות שלנו."""
        pub = self.publisher
        if platform == "facebook":
            if not (pub.facebook_enabled and row.get("fb_post_id")):
                return []
            token = pub.page_token()
            data = self._get_comments(f"{pub.page_id}_{row['fb_post_id']}/comments", token,
                                      {"fields": "id,message,from{id,name},created_time,parent{id}",
                                       "limit": 100, "filter": "stream"})
            own = pub.page_id
            items = [{"id": c.get("id"), "text": c.get("message") or "", "user": str((c.get("from") or {}).get("id") or ""),
                      "name": (c.get("from") or {}).get("name") or "", "written": c.get("created_time"),
                      "parent": (c.get("parent") or {}).get("id")} for c in data.get("data") or []]
            # תגובה של הדף בתוך שרשור = הדף (הבעלים) כבר ענה לשורש
            answered = {c["parent"] for c in items if c["parent"] and c["user"] == str(own)}
            for c in items:
                c["owner_replied"] = c["id"] in answered
        else:
            if not (pub.instagram_enabled and row.get("ig_media_id")):
                return []
            data = self._get_comments(f"{row['ig_media_id']}/comments", pub.token,
                                      {"fields": "id,text,username,from{id,username},timestamp,"
                                                 "replies{id,from{id,username},username}", "limit": 100})
            own = pub.ig_user_id
            items = [{"id": c.get("id"), "text": c.get("text") or "",
                      "user": str((c.get("from") or {}).get("id") or c.get("username") or ""),
                      "name": c.get("username") or (c.get("from") or {}).get("username") or "",
                      "written": c.get("timestamp"), "parent": None,
                      "owner_replied": _has_own_reply((c.get("replies") or {}).get("data") or [], own)}
                     for c in data.get("data") or []]
        return [c for c in items if c["id"] and c["user"] and c["user"] != str(own)]

    def collect(self, now: datetime) -> int:
        """שומר תגובות חדשות (state=new). ישנות מ-max_age_hours נשמרות כ-old, בלי טיפול."""
        from src.analytics.insights import PostGone, is_deleted, mark_deleted, recent_posts
        added = 0
        oldest = cl._aware(now) - timedelta(hours=float(self.cfg["max_age_hours"]))
        for row in recent_posts(self.db_path, now, int(self.cfg["lookback_days"])):
            for platform in ("facebook", "instagram"):
                if platform in self.blocked or is_deleted(row, platform):
                    continue
                try:
                    comments = self._comments(platform, row)
                except PostGone as exc:   # הפוסט נמחק: מסמנים פעם אחת ולא בודקים יותר
                    mark_deleted(self.db_path, row["id"], platform, now, exc)
                    continue
                except MetaError as exc:
                    self._meta_failed(platform, exc, f"קריאת תגובות לטיוטה {row['id']}")
                    continue
                with _connect(self.db_path) as conn:
                    for c in comments:
                        written = cl._parse_time(c["written"])
                        state = "old" if written is not None and written < oldest else "new"
                        cur = conn.execute(
                            "INSERT OR IGNORE INTO engagement (platform, comment_id, parent_id, draft_id, user_id,"
                            " user_name, text, written_at, seen_at, state, handled_at)"
                            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            (platform, c["id"], c["parent"], row["id"], c["user"], c["name"][:80],
                             c["text"][:1000], c["written"], _iso(now), state,
                             _iso(now) if state == "old" else None))
                        added += cur.rowcount if state == "new" else 0
                        if c.get("owner_replied"):   # הדף כבר ענה: לא עונים (גם לתשובה שממתינה)
                            conn.execute("UPDATE engagement SET state = 'no_reply', error = ?, handled_at = ?"
                                         " WHERE platform = ? AND comment_id = ? AND state IN ('new', 'awaiting',"
                                         " 'approved')", (OWNER_REPLIED, _iso(now), platform, c["id"]))
        ev.set_state(self.db_path, FETCH_KEY, _iso(cl._aware(now)))
        return added

    def _meta_failed(self, platform: str, exc: MetaError, what: str) -> None:
        if exc.code in cl.PERMISSION_CODES:
            cl.note_missing(self.db_path, platform, exc)
            self.blocked.add(platform)
        else:
            log.warning("מעורבות (%s): %s נכשל: %s", platform, what, exc)

    # ---------- סיווג ותשובה ----------

    def _rows(self, where: str, args: tuple = ()) -> list[dict]:
        with _connect(self.db_path) as conn:
            return [dict(r) for r in conn.execute(f"SELECT * FROM engagement WHERE {where} ORDER BY id", args)]

    def _recent_replies(self) -> list[str]:
        with _connect(self.db_path) as conn:
            return [r[0] for r in conn.execute(
                "SELECT reply FROM engagement WHERE state = 'sent' AND reply IS NOT NULL ORDER BY sent_at DESC LIMIT 10")]

    def classify(self, now: datetime) -> int:
        """כל התגובות החדשות: Claude ב-batch, ואז החלטה. כשל ב-Claude = ננסה בסבב הבא."""
        from src.publish import queue
        fresh = self._rows("state = 'new'")
        size = max(1, int(self.cfg["batch_size"]))
        done = 0
        for start in range(0, len(fresh), size):
            batch = fresh[start:start + size]
            drafts = {r["draft_id"]: queue.get_draft(self.db_path, r["draft_id"]) or {} for r in batch}
            items = [{"id": str(r["id"]), "platform": r["platform"], "comment": r["text"],
                      "product": product_facts(drafts[r["draft_id"]])} for r in batch]
            try:
                answers = ask_claude(self.client, items, self._recent_replies(), self.cfg)
            except Exception as exc:
                log.error("מעורבות: הסיווג נכשל ל-%d תגובות (%s) - ננסה שוב", len(batch), exc)
                return done
            seen_users: set[tuple] = set()
            for r in batch:
                answer = answers.get(str(r["id"])) or {"category": "other", "reply": "", "answerable": True}
                if purchase_intent(r["text"]) and answer["category"] not in ("spam_abuse", "link_request"):
                    answer = {**answer, "category": "link_request", "reply": "", "answerable": True}
                self.decide(r, answer, drafts[r["draft_id"]], now, seen_users)
                done += 1
        return done

    def _already_answered(self, r: dict, seen_users: set[tuple]) -> bool:
        """תשובה אחת למשתמש בכל פוסט: תשובה שנשלחה / ממתינה, או בקשת לינק שטופלה ב-comment_links."""
        key = (r["platform"], r["draft_id"], r["user_id"])
        if key in seen_users:
            return True
        with _connect(self.db_path) as conn:
            if conn.execute("SELECT 1 FROM engagement WHERE platform = ? AND draft_id = ? AND user_id = ?"
                            " AND id != ? AND state IN ('awaiting', 'approved', 'sent')"
                            " AND COALESCE(category, '') != 'spam_abuse'",
                            (*key, r["id"])).fetchone():
                return True
        with cl._connect(self.db_path) as conn:
            return cl.already_replied(conn, *key)

    def instagram_link_text(self) -> str:
        """מה יתפרסם בפומבי באינסטגרם לבקשת לינק: "שלחתי לך בפרטי" (כשיש הרשאת DM) או "הלינק בביו"."""
        return self.cfg["instagram_public_reply"] if cl.dm_allowed(self.db_path) else self.cfg["instagram_public_link_reply"]

    def compose(self, category: str, answer: dict, draft: dict, platform: str = "facebook") -> str:
        """הנוסח הסופי לפי הסוג. "" = אין תשובה מוכנה. באינסטגרם: בדיוק מה שיתפרסם בתגובה."""
        reply = strip_links(answer.get("reply"))
        if category == "link_request" and platform == "instagram":
            return self.instagram_link_text()
        if category == "link_request":
            link = cl.link_for(draft) if draft else ""
            return link_reply(reply or self.rand.choice(FALLBACK["link_request"]), link) if link else ""
        if category == "is_ai_question":
            return reply if is_honest_ai(reply) else self.rand.choice(FALLBACK["is_ai_question"])
        if category == "praise":
            return reply or self.rand.choice(FALLBACK["praise"])
        if category == "product_question" and not answer.get("answerable", True):
            return ""
        if category == "spam_abuse":
            return ""
        return reply

    def decide(self, r: dict, answer: dict, draft: dict, now: datetime, seen_users: set[tuple]) -> None:
        category = answer["category"]
        if category != "spam_abuse":
            self.like(r)
            if r["platform"] == "instagram":
                _update(self.db_path, r["id"], heart="pending")
        if category == "spam_abuse":
            _update(self.db_path, r["id"], category=category, state="awaiting")
            self.escalate({**r, "category": category}, "", buttons=[[("🙈 הסתר", f"enghide:{r['id']}"),
                                                                      ("❌ דלג", f"engskip:{r['id']}")]])
            return
        if self._already_answered(r, seen_users):
            _update(self.db_path, r["id"], now, category=category, state="no_reply", error="כבר קיבל תשובה בפוסט")
            return
        if category == "praise" and self.rand.random() >= float(self.cfg["thanks_ratio"]):
            _update(self.db_path, r["id"], now, category=category, state="no_reply")
            return
        reply = self.compose(category, answer, draft, r["platform"])
        due = now + timedelta(minutes=self.rand.uniform(float(self.cfg["delay_min_minutes"]),
                                                        float(self.cfg["delay_max_minutes"])))
        seen_users.add((r["platform"], r["draft_id"], r["user_id"]))
        if self.auto and category in AUTO_CATEGORIES and reply:
            _update(self.db_path, r["id"], category=category, state="approved", reply=reply, due_at=_iso(due))
            log.info("מעורבות: %s (%s) - תשובה אוטומטית ב-%s", category, r["platform"], due.strftime("%H:%M"))
            return
        _update(self.db_path, r["id"], category=category, state="awaiting", reply=reply or None, due_at=_iso(due))
        buttons = [[("✅ שלח", f"engsend:{r['id']}"), ("✏️ ערוך", f"engedit:{r['id']}"),
                    ("❌ דלג", f"engskip:{r['id']}")]]
        if not reply:
            buttons = [[("✏️ ערוך", f"engedit:{r['id']}"), ("❌ דלג", f"engskip:{r['id']}")]]
        note = "" if reply else ("⚠️ אין נתון ב-DB לשאלה הזו - צריך תשובה ממך" if category == "product_question"
                                 else "⚠️ אין טיוטה מוכנה")
        self.escalate({**r, "category": category}, reply, buttons, note)

    # ---------- טלגרם ----------

    def message_text(self, r: dict, reply: str, note: str = "", status: str = "") -> str:
        from src.delivery.approval_bot import display_name
        from src.publish import queue
        draft = queue.get_draft(self.db_path, r["draft_id"]) or {}
        lines = [f"💬 <b>תגובה חדשה</b> · {PLATFORM_NAMES.get(r['platform'], r['platform'])}"
                 f" · {html.escape(display_name(draft) if draft else '-')}",
                 f"👤 {html.escape(r.get('user_name') or r['user_id'])}: «{html.escape((r.get('text') or '')[:400])}»",
                 f"🏷️ {CATEGORY_NAMES.get(r.get('category') or '', r.get('category') or '-')}"]
        if reply:
            lines.append(f"✍️ <b>טיוטה</b>: {html.escape(reply)}")
        if note:
            lines.append(note)
        if status:
            lines.append(status)
        return "\n".join(lines)

    def escalate(self, r: dict, reply: str, buttons, note: str = "") -> None:
        try:
            message_id = self.sender.send_text(self.message_text(r, reply, note), buttons)
        except Exception as exc:
            log.error("מעורבות: ההודעה לטלגרם נכשלה (%s)", type(exc).__name__)
            return
        if message_id:
            _update(self.db_path, r["id"], telegram_message_id=message_id)

    def _edit_message(self, r: dict, status: str, buttons=None) -> None:
        if not r.get("telegram_message_id"):
            return
        try:
            self.sender.edit_text(r["telegram_message_id"], self.message_text(r, r.get("reply") or "", status=status),
                                  buttons)
        except Exception as exc:
            log.warning("מעורבות: עדכון ההודעה נכשל (%s)", type(exc).__name__)

    def handle(self, action: str, row_id: int, now: datetime) -> str:
        """לחיצה על כפתור (engsend / engedit / engskip / enghide). מחזיר טקסט קצר לחלונית."""
        r = get(self.db_path, row_id)
        if not r:
            return "התגובה לא נמצאה"
        if r["state"] != "awaiting":
            return f"כבר טופלה ({r['state']})"
        if action == "engsend":
            if not r.get("reply"):
                return "אין טיוטה - ✏️ ערוך"
            due = _later(r.get("due_at"), now)
            _update(self.db_path, row_id, state="approved", due_at=_iso(due))
            self._edit_message(r, f"✅ אושר · יישלח ב-{due.strftime('%H:%M')}")
            return "✅ יישלח"
        if action == "engedit":
            ev.set_state(self.db_path, EDITING_KEY, str(row_id))
            self._edit_message(r, "✏️ מחכה לנוסח חדש - שלחי אותו כהודעה", [[("❌ דלג", f"engskip:{row_id}")]])
            return "✏️ שלחי את הנוסח החדש בהודעה"
        if action == "engskip":
            _update(self.db_path, row_id, now, state="skipped")
            if ev.get_state(self.db_path, EDITING_KEY) == str(row_id):
                ev.set_state(self.db_path, EDITING_KEY, "")
            self._edit_message(r, "❌ דולג")
            return "❌ דולג"
        if action == "enghide":
            try:
                self.hide(r)
            except MetaError as exc:
                return f"ההסתרה נכשלה: {str(exc)[:120]}"
            _update(self.db_path, row_id, now, state="hidden")
            self._edit_message(r, "🙈 הוסתרה")
            return "🙈 הוסתרה"
        return "פעולה לא מוכרת"

    def editing(self) -> int | None:
        raw = ev.get_state(self.db_path, EDITING_KEY)
        return int(raw) if raw.isdigit() else None

    def receive_edit(self, text: str, now: datetime) -> bool:
        """הודעה בטלגרם אחרי ✏️ ערוך = הנוסח החדש. False = לא מחכים לנוסח."""
        row_id = self.editing()
        ev.set_state(self.db_path, EDITING_KEY, "")
        r = get(self.db_path, row_id) if row_id else None
        if not r or r["state"] != "awaiting" or not text.strip():
            return False
        reply = with_disclosure(text.strip())
        due = _later(r.get("due_at"), now)
        _update(self.db_path, row_id, reply=reply, state="approved", due_at=_iso(due))
        self._edit_message({**r, "reply": reply}, f"✏️ נערך · יישלח ב-{due.strftime('%H:%M')}")
        self.notify(f"✏️ התשובה עודכנה ותישלח ב-{due.strftime('%H:%M')}")
        return True

    # ---------- פעולות ב-Meta ----------

    def like(self, r: dict) -> None:
        """לייק בשם הדף (פייסבוק בלבד: באינסטגרם אין API ללייק על תגובה)."""
        if r["platform"] != "facebook" or "facebook" in self.blocked:
            return
        try:
            self.publisher._request("POST", f"{r['comment_id']}/likes", self.publisher.page_token())
        except MetaError as exc:
            self._meta_failed("facebook", exc, f"לייק לתגובה {r['comment_id']}")
            return
        _update(self.db_path, r["id"], liked=1)

    def hide(self, r: dict) -> None:
        pub = self.publisher
        if r["platform"] == "facebook":
            pub._request("POST", r["comment_id"], pub.page_token(), data={"is_hidden": "true"})
        else:
            pub._request("POST", r["comment_id"], pub.token, data={"hide": "true"})

    def _sent_last_hour(self, now: datetime) -> int:
        since = cl._aware(now) - timedelta(hours=1)
        with _connect(self.db_path) as conn:
            rows = conn.execute("SELECT sent_at FROM engagement WHERE state = 'sent' AND sent_at IS NOT NULL").fetchall()
        return sum(1 for (at,) in rows if cl._aware(datetime.fromisoformat(at)) >= since)

    def send_due(self, now: datetime) -> int:
        """שולח תשובות שאושרו והגיע זמנן, עד max_per_hour בשעה."""
        sent = 0
        self._now = now
        for r in self._rows("state = 'approved'"):
            if r["due_at"] and cl._aware(datetime.fromisoformat(r["due_at"])) > cl._aware(now):
                continue
            if r["platform"] in self.blocked:
                continue
            if self._sent_last_hour(now) >= int(self.cfg["max_per_hour"]):
                log.info("מעורבות: הגענו ל-%s תשובות בשעה - השאר בסבב הבא", self.cfg["max_per_hour"])
                break
            with _connect(self.db_path) as conn:
                dup = conn.execute("SELECT 1 FROM engagement WHERE platform = ? AND draft_id = ? AND user_id = ?"
                                   " AND state = 'sent'", (r["platform"], r["draft_id"], r["user_id"])).fetchone()
            if dup:
                _update(self.db_path, r["id"], now, state="no_reply", error="כבר קיבל תשובה בפוסט")
                continue
            try:
                if self.owner_replied(r):
                    _update(self.db_path, r["id"], now, state="no_reply", error=OWNER_REPLIED)
                    self._edit_message(r, "↩️ הדף כבר ענה - לא נשלח")
                    continue
            except MetaError as exc:   # לא יודעים אם כבר ענו - לא שולחים בסבב הזה (fail closed)
                log.warning("מעורבות: בדיקת תשובה קיימת ל-%s נכשלה (%s) - ננסה בסבב הבא", r["comment_id"], exc)
                continue
            try:
                self._send(r)
            except MetaError as exc:
                self._meta_failed(r["platform"], exc, f"תשובה לתגובה {r['comment_id']}")
                if exc.code not in cl.PERMISSION_CODES:
                    _update(self.db_path, r["id"], now, state="failed", error=str(exc)[:300])
                continue
            _update(self.db_path, r["id"], now, state="sent", sent_at=_iso(now), error=None)
            cl.record(self.db_path, r["platform"], r["draft_id"], r["user_id"], r["comment_id"], now,
                      "sent", "engagement")
            sent += 1
            log.info("מעורבות: נשלחה תשובה (%s, %s)", r["platform"], r["category"])
        return sent

    def owner_replied(self, r: dict) -> bool:
        """האם הדף / החשבון שלנו כבר ענה לתגובה (גם ידנית מהאפליקציה, בזמן העיכוב)."""
        pub = self.publisher
        if r["platform"] == "facebook":
            target = r.get("parent_id") or r["comment_id"]
            data = pub._request("GET", f"{target}/comments", pub.page_token(), params={"fields": "id,from{id}",
                                                                                    "limit": 100})
            return any(str((c.get("from") or {}).get("id") or "") == str(pub.page_id) for c in data.get("data") or [])
        data = pub._request("GET", f"{r['comment_id']}/replies", pub.token,
                            params={"fields": "id,from{id,username},username", "limit": 100})
        return _has_own_reply(data.get("data") or [], pub.ig_user_id)

    def _send(self, r: dict) -> None:
        pub = self.publisher
        reply = with_disclosure(r["reply"] or "")
        if r["platform"] == "facebook":
            target = r.get("parent_id") or r["comment_id"]   # פייסבוק: שרשור של שתי רמות בלבד
            pub._request("POST", f"{target}/comments", pub.page_token(), data={"message": reply})
            return
        if r["category"] == "link_request":
            self._instagram_link(r)
            return
        pub._request("POST", f"{r['comment_id']}/replies", pub.token, data={"message": strip_links(reply)})

    def _instagram_link(self, r: dict) -> None:
        """אינסטגרם: לינק לא לחיץ בתגובה. כמו comment_links - בפרטי, או "הלינק בביו" בלי הרשאת DM.
        נוסח שהבעלים ערך (✏️) מתפרסם כמו שהוא, בלי לינקים."""
        from src.publish import queue
        pub = self.publisher
        edited = strip_links(r.get("reply") or "").replace(DISCLOSURE, "").strip(" ·\n")
        defaults = (self.cfg["instagram_public_reply"], self.cfg["instagram_public_link_reply"])
        custom = edited if edited and edited not in defaults else ""
        link = cl.link_for(queue.get_draft(self.db_path, r["draft_id"]) or {})
        if link and cl.dm_allowed(self.db_path):
            try:
                sender = pub.page_id or pub.ig_user_id
                pub._request("POST", f"{sender}/messages", pub.page_token() if pub.page_id else pub.token,
                             json={"recipient": {"comment_id": r["comment_id"]},
                                   "message": {"text": self.cfg["instagram_dm"].format(link=link)}})
                pub._request("POST", f"{r['comment_id']}/replies", pub.token,
                             data={"message": custom or self.cfg["instagram_public_reply"]})
                return
            except MetaError as exc:
                if exc.code == 190 or exc.code not in cl.PERMISSION_CODES:
                    raise
                cl.note_dm_denied(self.db_path, self._now, exc)
        pub._request("POST", f"{r['comment_id']}/replies", pub.token,
                     data={"message": custom or self.cfg["instagram_public_link_reply"]})

    # ---------- סבב ----------

    def run(self, now: datetime) -> dict:
        self.blocked = set()
        purge_old(self.db_path, now, int(self.cfg["retention_days"]))
        scrub_handled(self.db_path, now, int(self.cfg["scrub_days"]))
        added = classified = 0
        if self._due_fetch(now):
            added = self.collect(now)
            classified = self.classify(now)
        sent = self.send_due(now)
        if added or classified or sent:
            log.info("מעורבות: %d תגובות חדשות, %d סווגו, %d תשובות נשלחו", added, classified, sent)
        return {"new": added, "classified": classified, "sent": sent, "blocked": sorted(self.blocked)}

    # ---------- רשימת הלבבות היומית (אינסטגרם) ----------

    def hearts_digest(self, now: datetime) -> int:
        """פעם ביום: תגובות באינסטגרם שמחכות ללב ידני, עם קישור לפוסט."""
        from src.publish import queue
        rows = self._rows("platform = 'instagram' AND heart = 'pending'")
        if not rows:
            return 0
        lines = [f"❤️ <b>תגובות שמחכות ללב</b> ({len(rows)}) · אינסטגרם"]
        for r in rows[:40]:
            url = (queue.get_draft(self.db_path, r["draft_id"]) or {}).get("ig_url") or ""
            link = f' · <a href="{html.escape(url)}">לפוסט</a>' if url else ""
            lines.append(f"• {html.escape(r.get('user_name') or r['user_id'])}: "
                         f"«{html.escape((r.get('text') or '')[:80])}»{link}")
        if len(rows) > 40:
            lines.append(f"• ועוד {len(rows) - 40}")
        self.notify("\n".join(lines))
        with _connect(self.db_path) as conn:
            conn.execute("UPDATE engagement SET heart = 'listed' WHERE platform = 'instagram' AND heart = 'pending'")
        return len(rows)


# ---------- דוח יומי ----------

def report_lines(db_path: Path, now: datetime, cfg: dict) -> list[str]:
    if not cfg.get("enabled"):
        return []
    day = now.date().isoformat()
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM engagement WHERE state != 'old'"
                                              " AND (seen_at LIKE ? OR sent_at LIKE ?)", (day + "%", day + "%"))]
        awaiting = conn.execute("SELECT COUNT(*) FROM engagement WHERE state = 'awaiting'").fetchone()[0]
        hearts = conn.execute("SELECT COUNT(*) FROM engagement WHERE heart = 'pending'").fetchone()[0]
    today = [r for r in rows if (r["seen_at"] or "").startswith(day)]
    by_category: dict[str, int] = {}
    for r in today:
        if r["category"]:
            by_category[r["category"]] = by_category.get(r["category"], 0) + 1
    sent = sum(1 for r in rows if (r["sent_at"] or "").startswith(day) and r["state"] == "sent")
    mode = "אוטומטי 🤖" if cfg.get("mode") == "auto" else "באישור ✅"
    lines = [f"\n🤝 <b>מעורבות</b> ({mode}): {len(today)} תגובות חדשות · {sent} תשובות נשלחו"
             f" · {sum(r['liked'] for r in today)} לייקים"]
    if by_category:
        lines.append("• " + ", ".join(f"{CATEGORY_NAMES.get(k, k)} {v}"
                                      for k, v in sorted(by_category.items(), key=lambda kv: -kv[1])))
    hidden = sum(1 for r in today if r["state"] == "hidden")
    extra = [f"🗳️ ממתינות לאישור: {awaiting}" if awaiting else "",
             f"🙈 הוסתרו: {hidden}" if hidden else "",
             f"❤️ מחכות ללב באינסטגרם: {hearts}" if hearts else ""]
    extra = [e for e in extra if e]
    if extra:
        lines.append("• " + " · ".join(extra))
    return lines
