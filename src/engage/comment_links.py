"""תגובה -> לינק: מי שמגיב "לינק" / "קישור" / "איפה קונים" מקבל את הלינק הקצר של המוצר.

- פייסבוק: הדף עונה בתגובה (reply) עם הלינק וגילוי נאות.
- אינסטגרם: הלינק נשלח בהודעה פרטית (private reply), ובתגובה הציבורית: "שלחתי לך בפרטי 💌".
  בלי הרשאת instagram_manage_messages: עונים רק בתגובה ציבורית "הלינק בביו 🔗", בלי לנסות DM.
  ידוע שחסרה = לפי ההרשאות שהמפקח שמר (meta_scopes), או אחרי DM שנדחה בשגיאת הרשאה.
- כל משתמש מקבל תשובה פעם אחת לכל פוסט (טבלת comment_replies), בלי תשובה לתגובות של הדף.
- מגבלת קצב: עד max_per_run תשובות בסבב, עד max_per_hour בשעה, והמתנה בין תשובות.
- רץ כל interval_minutes (15) על פוסטים מ-lookback_days (7) הימים האחרונים. ברירת מחדל: כבוי.
- שגיאת הרשאה: הפלטפורמה נעצרת לסבב הזה, ההרשאה החסרה נשמרת (state) ומופיעה בדוח.
  המשתמש לא נרשם כמי שקיבל תשובה, כך שיקבל אותה אחרי שההרשאה תתווסף.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

from src.core import events as ev
from src.publish.meta import MetaError

log = logging.getLogger(__name__)

DEFAULTS = {
    "enabled": False,
    "keywords": ["לינק", "קישור", "איפה קונים"],
    "lookback_days": 7,
    "retention_days": 90,         # רשומות התשובות נמחקות אחרי N ימים (כמו שכתוב במדיניות הפרטיות)
    "interval_minutes": 15,
    "max_per_run": 10,
    "max_per_hour": 30,
    "pause_seconds": 3,
    "facebook_reply": "הנה הלינק 👇\n{link}\n#פרסומת · קישור שותפים",
    "instagram_public_reply": "שלחתי לך בפרטי 💌",
    "instagram_public_link_reply": "הלינק בביו 🔗",     # כשאין הרשאת DM
    "instagram_dm": "היי! הנה הלינק למוצר 👇\n{link}\n(קישור שותפים - ייתכן שאקבל עמלה, בלי עלות נוספת לך)",
}

# ההרשאות הנדרשות לכל פלטפורמה (לדוח: מה חסר)
REQUIRED_PERMISSIONS = {
    "facebook": ["pages_read_engagement", "pages_read_user_content", "pages_manage_engagement"],
    "instagram": ["instagram_basic", "instagram_manage_comments", "instagram_manage_messages",
                  "pages_messaging"],
}
PERMISSION_CODES = {10, 200, 190, 3, 230}  # קודי Graph של הרשאה / טוקן
MISSING_KEY = "comment_links_missing"
DM_PERMISSION = "instagram_manage_messages"
DM_DENIED_KEY = "comment_links_dm_denied"   # DM נדחה בשגיאת הרשאה (זמן), עד שההרשאות יראו אחרת
SCOPES_KEY = "meta_scopes"  # נשמר ע"י המפקח (בדיקת הטוקן, /me/permissions)

SCHEMA = """
CREATE TABLE IF NOT EXISTS comment_replies (
    platform TEXT NOT NULL,
    draft_id INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    comment_id TEXT NOT NULL,
    replied_at TEXT NOT NULL,
    status TEXT NOT NULL,        -- sent / failed
    error TEXT,
    account_id TEXT NOT NULL DEFAULT 'default',  -- חשבון (ריבוי חשבונות)
    PRIMARY KEY (platform, draft_id, user_id)
);
"""


def purge_old(db_path: Path, now: datetime, days: int) -> int:
    """מחיקת רשומות תשובה ישנות (מדיניות הפרטיות: נשמרות retention_days ימים)."""
    cutoff = (now - timedelta(days=days)).isoformat(timespec="seconds")
    with _connect(db_path) as conn:
        removed = conn.execute("DELETE FROM comment_replies WHERE replied_at < ?", (cutoff,)).rowcount
    if removed:
        log.info("תגובה->לינק: נמחקו %d רשומות ישנות מ-%d ימים", removed, days)
    return removed


def forget_user(db_path: Path, ident: str) -> int:
    """בקשת מחיקה: כל הרשומות של משתמש, לפי המזהה שלו בפלטפורמה או לפי מזהה התגובה."""
    with _connect(db_path) as conn:
        row = conn.execute("SELECT user_id FROM comment_replies WHERE comment_id = ?", (str(ident),)).fetchone()
        user = row[0] if row else str(ident)
        return conn.execute("DELETE FROM comment_replies WHERE user_id = ?", (user,)).rowcount


def settings(config: dict, options: dict | None = None) -> dict:
    """הגדרות settings.yaml, ו-comment_links_enabled מה-add-on גובר כשהוא קיים."""
    cfg = {**DEFAULTS, **(config.get("comment_links") or {})}
    if options and "comment_links_enabled" in options:
        cfg["enabled"] = bool(options["comment_links_enabled"])
    return cfg


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def has_keyword(text: str, keywords: list[str]) -> bool:
    text = " ".join(str(text or "").lower().split())
    return any(" ".join(k.lower().split()) in text for k in keywords if k.strip())


def link_for(row: dict) -> str:
    data = json.loads(row.get("data") or "{}")
    return data.get("affiliate_url") or ""


def already_replied(conn, platform: str, draft_id: int, user_id: str) -> bool:
    return conn.execute("SELECT 1 FROM comment_replies WHERE platform = ? AND draft_id = ? AND user_id = ?",
                        (platform, draft_id, user_id)).fetchone() is not None


def sent_since(db_path: Path, since: datetime) -> int:
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT replied_at FROM comment_replies WHERE status = 'sent'").fetchall()
    return sum(1 for (at,) in rows if datetime.fromisoformat(at) >= since)


def record(db_path: Path, platform: str, draft_id: int, user_id: str, comment_id: str, now: datetime,
           status: str = "sent", error: str = "") -> None:
    with _connect(db_path) as conn:
        conn.execute("INSERT OR IGNORE INTO comment_replies (platform, draft_id, user_id, comment_id, replied_at,"
                     " status, error) VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (platform, draft_id, user_id, comment_id, now.isoformat(timespec="seconds"),
                      status, error[:300] or None))


def note_missing(db_path: Path, platform: str, error: MetaError) -> None:
    """שומר אילו הרשאות כנראה חסרות (לפי שגיאת Graph) - לדוח."""
    current = set(filter(None, ev.get_state(db_path, MISSING_KEY).split(",")))
    current.update(REQUIRED_PERMISSIONS[platform])
    ev.set_state(db_path, MISSING_KEY, ",".join(sorted(current)))
    log.error("תגובה->לינק (%s): כנראה חסרה הרשאה: %s", platform, error)


def dm_allowed(db_path: Path) -> bool:
    """האם לנסות DM באינסטגרם. ההרשאות שהמפקח בדק גוברות; בלעדיהן - DM שנדחה בעבר."""
    scopes = set(filter(None, ev.get_state(db_path, SCOPES_KEY).split(",")))
    if scopes:
        return DM_PERMISSION in scopes
    return not ev.get_state(db_path, DM_DENIED_KEY)


def note_dm_denied(db_path: Path, now: datetime, error: MetaError) -> None:
    ev.set_state(db_path, DM_DENIED_KEY, now.isoformat(timespec="seconds"))
    current = set(filter(None, ev.get_state(db_path, MISSING_KEY).split(",")))
    current.update({DM_PERMISSION, "pages_messaging"})
    ev.set_state(db_path, MISSING_KEY, ",".join(sorted(current)))
    log.error("תגובה->לינק: DM באינסטגרם נדחה (%s), עוברים לתגובה ציבורית בלבד", error)


def missing_permissions(db_path: Path, platforms: tuple[str, ...] = ("facebook", "instagram")) -> list[str]:
    """הרשאות חסרות: לפי ה-scopes של הטוקן (אם המפקח בדק), אחרת לפי שגיאות שהתקבלו."""
    required = {p for platform in platforms for p in REQUIRED_PERMISSIONS[platform]}
    scopes = ev.get_state(db_path, SCOPES_KEY)
    if scopes:
        return sorted(required - set(scopes.split(",")))
    return sorted(required & set(filter(None, ev.get_state(db_path, MISSING_KEY).split(","))))


LAST_CHECK_KEY = "comment_links:last_check"


def _aware(moment: datetime) -> datetime:
    """זמן עם אזור זמן (זמן בלי אזור = שעון המערכת)."""
    return moment if moment.tzinfo else moment.astimezone()


def _parse_time(text: str | None) -> datetime | None:
    """זמן מ-Graph API ("2026-12-14T10:00:00+0000") או ISO שנשמר אצלנו. None אם אין / לא תקין."""
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S%z",):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            pass
    try:
        return _aware(datetime.fromisoformat(text))
    except ValueError:
        return None


def _is_new(comment: dict, since: datetime | None) -> bool:
    """תגובה שנכתבה אחרי הסבב הקודם (בסבב הראשון - כולן)."""
    if since is None:
        return True
    written = _parse_time(comment.get("created_time") or comment.get("timestamp"))
    return written is None or written > since


class CommentResponder:
    def __init__(self, publisher, db_path: Path, cfg: dict, sleep=time.sleep):
        self.publisher = publisher
        self.db_path = db_path
        self.cfg = {**DEFAULTS, **cfg}
        self.sleep = sleep
        self.sent = 0
        self.dm = True       # נקבע מחדש בכל סבב (dm_allowed)
        self.checked: set[int] = set()   # טיוטות שנבדקו בסבב
        self.new = 0                     # תגובות שנכתבו מאז הסבב הקודם
        self.since: datetime | None = None

    # ----- עזרים -----

    def _room(self, now: datetime) -> bool:
        if self.sent >= int(self.cfg["max_per_run"]):
            return False
        return sent_since(self.db_path, now - timedelta(hours=1)) < int(self.cfg["max_per_hour"])

    def _pause(self) -> None:
        if self.sent:
            self.sleep(float(self.cfg["pause_seconds"]))

    def _comments(self, path: str, token: str, fields: str, row: dict | None = None,
                  own: str = "") -> list[dict]:
        from src.analytics.insights import PostGone, post_gone
        try:
            data = self.publisher._request("GET", path, token, params={"fields": fields, "limit": 100,
                                                                        "filter": "stream"})
        except MetaError as exc:   # הפוסט נמחק (רק בקריאת התגובות - לא שגיאה על הדף / הטוקן)
            if post_gone(exc):
                raise PostGone(str(exc)) from None
            raise
        comments = data.get("data") or []
        if row is not None:
            self.checked.add(row["id"])
            self.new += sum(1 for c in comments if str((c.get("from") or {}).get("id") or "") != own
                            and _is_new(c, self.since))
        return comments

    # ----- פייסבוק -----

    def facebook(self, row: dict, now: datetime) -> None:
        pub = self.publisher
        if not (pub.facebook_enabled and row.get("fb_post_id")):
            return
        token = pub.page_token()
        post = f"{pub.page_id}_{row['fb_post_id']}"
        link = link_for(row)
        for c in self._comments(f"{post}/comments", token, "id,message,from{id,name},created_time",
                                row, pub.page_id):
            user = str((c.get("from") or {}).get("id") or "")
            if not user or user == pub.page_id or not has_keyword(c.get("message"), self.cfg["keywords"]):
                continue
            with _connect(self.db_path) as conn:
                if already_replied(conn, "facebook", row["id"], user):
                    continue
            if not link or not self._room(now):
                return
            self._pause()
            try:
                pub._request("POST", f"{c['id']}/comments", token,
                             data={"message": self.cfg["facebook_reply"].format(link=link)})
            except MetaError as exc:
                if exc.code in PERMISSION_CODES:
                    raise
                record(self.db_path, "facebook", row["id"], user, c["id"], now, "failed", str(exc))
                continue
            record(self.db_path, "facebook", row["id"], user, c["id"], now)
            self.sent += 1
            log.info("תגובה->לינק: פייסבוק, טיוטה %d, תגובה %s", row["id"], c["id"])

    # ----- אינסטגרם -----

    def instagram(self, row: dict, now: datetime) -> None:
        pub = self.publisher
        if not (pub.instagram_enabled and row.get("ig_media_id")):
            return
        token = pub.token
        link = link_for(row)
        for c in self._comments(f"{row['ig_media_id']}/comments", token,
                                "id,text,username,from{id,username},timestamp", row, pub.ig_user_id):
            user = str((c.get("from") or {}).get("id") or c.get("username") or "")
            if not user or user == pub.ig_user_id or not has_keyword(c.get("text"), self.cfg["keywords"]):
                continue
            with _connect(self.db_path) as conn:
                if already_replied(conn, "instagram", row["id"], user):
                    continue
            if not link or not self._room(now):
                return
            self._pause()
            if self.dm and self._dm(c, link, token, row, user, now):
                continue
            if not self.dm:
                self._public_only(c, token, row, user, now)

    def _dm(self, c: dict, link: str, token: str, row: dict, user: str, now: datetime) -> bool:
        """private reply + "שלחתי לך בפרטי". False = אין הרשאת DM (עוברים לתגובה ציבורית)."""
        pub = self.publisher
        try:
            # private reply: הודעה פרטית למגיב, לפי מזהה התגובה
            sender = pub.page_id or pub.ig_user_id
            dm_token = pub.page_token() if pub.page_id else token
            pub._request("POST", f"{sender}/messages", dm_token,
                         json={"recipient": {"comment_id": c["id"]},
                               "message": {"text": self.cfg["instagram_dm"].format(link=link)}})
        except MetaError as exc:
            if exc.code == 190:          # טוקן לא תקין - עוצרים את הפלטפורמה
                raise
            if exc.code in PERMISSION_CODES:
                note_dm_denied(self.db_path, now, exc)
                self.dm = False
                return False
            record(self.db_path, "instagram", row["id"], user, c["id"], now, "failed", str(exc))
            return True
        record(self.db_path, "instagram", row["id"], user, c["id"], now)
        self.sent += 1
        try:
            pub._request("POST", f"{c['id']}/replies", token,
                         data={"message": self.cfg["instagram_public_reply"]})
        except MetaError as exc:  # ההודעה הפרטית כבר נשלחה - זה העיקר
            log.warning("התגובה הציבורית באינסטגרם נכשלה (%s): %s", c["id"], exc)
        log.info("תגובה->לינק: אינסטגרם (DM), טיוטה %d, תגובה %s", row["id"], c["id"])
        return True

    def _public_only(self, c: dict, token: str, row: dict, user: str, now: datetime) -> None:
        """בלי הרשאת DM: רק תגובה ציבורית "הלינק בביו 🔗"."""
        try:
            self.publisher._request("POST", f"{c['id']}/replies", token,
                                    data={"message": self.cfg["instagram_public_link_reply"]})
        except MetaError as exc:
            if exc.code in PERMISSION_CODES:
                raise
            record(self.db_path, "instagram", row["id"], user, c["id"], now, "failed", str(exc))
            return
        record(self.db_path, "instagram", row["id"], user, c["id"], now, "sent", "public_only")
        self.sent += 1
        log.info("תגובה->לינק: אינסטגרם (ציבורי בלבד), טיוטה %d, תגובה %s", row["id"], c["id"])

    # ----- סבב -----

    def run(self, now: datetime) -> dict:
        from src.analytics.insights import PostGone, is_deleted, mark_deleted, recent_posts
        purge_old(self.db_path, now, int(self.cfg["retention_days"]))
        self.sent = 0
        self.dm = dm_allowed(self.db_path)
        self.checked, self.new = set(), 0
        self.since = _parse_time(ev.get_state(self.db_path, LAST_CHECK_KEY))
        started = _aware(now)
        blocked: set[str] = set()
        for row in recent_posts(self.db_path, now, int(self.cfg["lookback_days"])):
            for platform in ("facebook", "instagram"):
                if platform in blocked or is_deleted(row, platform):
                    continue
                try:
                    getattr(self, platform)(row, now)
                except PostGone as exc:
                    mark_deleted(self.db_path, row["id"], platform, now, exc)
                except MetaError as exc:
                    if exc.code in PERMISSION_CODES:
                        note_missing(self.db_path, platform, exc)
                        blocked.add(platform)
                    else:
                        log.warning("תגובה->לינק (%s) נכשל לטיוטה %d: %s", platform, row["id"], exc)
        ev.set_state(self.db_path, LAST_CHECK_KEY, started.isoformat(timespec="seconds"))
        log.info("תגובות: נבדקו %d פוסטים, %d תגובות חדשות (נשלחו %d לינקים)%s", len(self.checked), self.new,
                 self.sent, f", חסרות הרשאות: {', '.join(sorted(blocked))}" if blocked else "")
        return {"sent": self.sent, "blocked": sorted(blocked)}


def report_lines(db_path: Path, now: datetime, cfg: dict) -> list[str]:
    if not cfg.get("enabled"):
        return []
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    lines = [f"\n💬 <b>תגובה → לינק</b>: נשלחו היום {sent_since(db_path, day_start)}"]
    missing = missing_permissions(db_path)
    if missing:
        lines.append("🔐 הרשאות Meta חסרות: " + ", ".join(missing))
    if not dm_allowed(db_path):
        lines.append(f"📸 אינסטגרם בלי DM (חסרה {DM_PERMISSION}): עונים רק \"הלינק בביו 🔗\"")
    return lines
