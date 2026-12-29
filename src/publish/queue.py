"""טבלת הטיוטות ותור הפרסום (SQLite, באותו DB של האיתור).

מחזור החיים של טיוטה:
  pending   - נשלחה לטלגרם, מחכה ל-✅ / ❌
  queued    - אושרה ושובצה לסלוט פרסום (scheduled_for). auto=1 = שובצה אוטומטית (publish_mode auto):
              שעה לפני הפרסום נשלחת תזכורת עם ❌ ביטול, וביטול מחזיר אותה ל-pending
  skipped   - דולגה
  expired   - לא אושרה תוך approval_hours
  publishing - בתהליך פרסום ב-Meta
  published - פורסמה לפחות בפלטפורמה אחת (fb_url / ig_url). פלטפורמה שנכשלה: ig_error / error
  failed    - הפרסום נכשל בכל הפלטפורמות (error), אפשר לנסות שוב

כל פלטפורמה נשמרת בנפרד (fb_* / ig_*). ניסיון חוזר מפרסם רק במה שעוד לא פורסם.

כל מעבר סטטוס הוא UPDATE עם תנאי על הסטטוס הנוכחי, כך שלחיצה כפולה
או עדכון שמגיע פעמיים מטלגרם לא משנים כלום בפעם השנייה.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from src.core.migrations import add_column

DRAFTS_SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    title TEXT,
    price_ils INTEGER,
    created_at TEXT NOT NULL,
    status TEXT NOT NULL,
    data TEXT,
    video_path TEXT,
    music_track TEXT,
    short_name TEXT,
    telegram_message_id INTEGER,
    scheduled_for TEXT,
    published_at TEXT,
    error TEXT,
    updated_at TEXT,
    fb_video_id TEXT,
    fb_post_id TEXT,
    fb_url TEXT,
    fb_comment_id TEXT,
    fb_comment_url TEXT,
    fb_published_at TEXT,
    ig_container_id TEXT,
    ig_media_id TEXT,
    ig_url TEXT,
    ig_published_at TEXT,
    ig_error TEXT,
    editor_score INTEGER,
    auto INTEGER,
    reminder_sent_at TEXT,
    reminder_message_id INTEGER,
    tt_publish_id TEXT,
    tt_status TEXT,          -- published / processing / manual_sent / failed / awaiting / skipped
                             -- uploading = באמצע העלאה. אם התהליך נעצר: interrupted בעלייה
                             -- הבאה (עם הודעה), ולא מנסים שוב לבד
    tt_post_id TEXT,
    tt_error TEXT,
    tt_at TEXT,
    sub_id TEXT,             -- המזהה בלינק השותפים (custom_parameters), לקישור הזמנות
    fb_deleted_at TEXT,      -- Graph החזיר שהפוסט כבר לא קיים (נמחק): מפסיקים לבדוק אותו
    ig_deleted_at TEXT,
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
CREATE INDEX IF NOT EXISTS drafts_status ON drafts(status);
"""

PUBLISH_DEFAULTS = {
    "timezone": "Asia/Jerusalem",
    "slots": ["12:30", "17:30", "20:30"],
    "approval_hours": 48,
    "poll_seconds": 50,
    "report_time": "21:00",   # דוח יומי בטלגרם ("" = כבוי)
    "mode": "approve",        # auto = טיוטה שעברה הכול מתפרסמת לבד; approve = רק אחרי ✅
    "auto_min_score": 7,      # ציון עורך מינימלי לפרסום אוטומטי
    "reminder_minutes": 60,   # כמה זמן לפני פרסום אוטומטי נשלחת הודעה עם ❌ ביטול
}
PUBLISH_MODES = ("auto", "approve")

# עמודות שנוספו אחרי הגרסה הראשונה של הטבלה (מיגרציה ל-DB קיים)
_ADDED_COLUMNS = ["music_track", "short_name", "fb_video_id", "fb_post_id", "fb_url", "fb_comment_id",
                  "fb_comment_url", "fb_published_at", "ig_container_id", "ig_media_id", "ig_url",
                  "ig_published_at", "ig_error", "editor_score", "auto", "reminder_sent_at",
                  "reminder_message_id", "tt_publish_id", "tt_status", "tt_post_id", "tt_error", "tt_at", "sub_id",
                  "fb_deleted_at", "ig_deleted_at"]

# סטטוסים שתופסים סלוט
_SLOT_TAKEN = ("queued", "publishing", "published")


def publish_settings(config: dict) -> dict:
    """publish מ-settings.yaml, ומעליו: options של ה-add-on, ואז משתני סביבה (PUBLISH_MODE)."""
    import os
    from src.core import settings as core_settings

    result = {**PUBLISH_DEFAULTS, **(config.get("publish") or {})}
    options = core_settings.load_ha_options()
    for key, option in (("mode", "publish_mode"), ("report_time", "report_time")):
        if options.get(option) is not None:
            result[key] = str(options[option])
    if os.environ.get("PUBLISH_MODE"):
        result["mode"] = os.environ["PUBLISH_MODE"]
    # /mode מטלגרם גובר גם על PUBLISH_MODE ב-.env, עד /reset mode
    if core_settings.runtime_overrides().get("publish_mode"):
        result["mode"] = core_settings.runtime_overrides()["publish_mode"]
    result["mode"] = str(result["mode"]).strip().lower()
    if result["mode"] not in PUBLISH_MODES:
        raise ValueError(f"publish_mode לא תקין: {result['mode']} (auto או approve)")
    return result


def local_now(tz_name: str) -> datetime:
    return datetime.now(ZoneInfo(tz_name))


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(DRAFTS_SCHEMA)
    # DB מגרסה קודמת: מוסיפים עמודות שנוספו מאז
    columns = {row[1] for row in conn.execute("PRAGMA table_info(drafts)")}
    for column in _ADDED_COLUMNS:
        if column not in columns:
            add_column(conn, "drafts", f"{column} TEXT")
    return conn


def add_draft(db_path: Path, draft, created_at: datetime) -> int:
    """רושם טיוטה שנשלחה לטלגרם (סטטוס pending) ומחזיר את המזהה שלה."""
    p = draft.product
    stamp = created_at.isoformat(timespec="seconds")
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO drafts (source, product_id, title, price_ils, created_at, status, data,"
            " video_path, music_track, short_name, updated_at, editor_score, sub_id)"
            " VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?)",
            (p.source, p.id, p.title, draft.price_ils, stamp,
             json.dumps(draft.to_dict(), ensure_ascii=False), draft.video_path,
             draft.music_track, draft.short_name, stamp, getattr(draft, "editor_score", None),
             getattr(draft, "sub_id", "") or None))
        return int(cur.lastrowid)


def set_video(db_path: Path, draft_id: int, video_path: str, music_track: str = "",
              visual_qa: dict | None = None, template: str = "", template_variant: str = "",
              noa_opening: str = "") -> None:
    """ריל שרונדר אחרי השליחה (רינדור מראש): בעמודה ובנתוני הטיוטה (כולל הבדיקה הוויזואלית
    והתבנית שנבחרה - ללולאת הלמידה)."""
    row = get_draft(db_path, draft_id) or {}
    data = json.loads(row.get("data") or "{}")
    data["video_path"] = video_path
    if visual_qa:
        data["visual_qa"] = visual_qa
    if music_track:
        data["music_track"] = music_track
    if template:
        data["template"] = template
        data["template_variant"] = template_variant
    if noa_opening:
        data["noa_opening"] = noa_opening   # תגית A/B
    with _connect(db_path) as conn:
        conn.execute("UPDATE drafts SET video_path = ?, music_track = COALESCE(NULLIF(?, ''), music_track),"
                     " data = ? WHERE id = ?",
                     (video_path, music_track, json.dumps(data, ensure_ascii=False), draft_id))


def update_data(db_path: Path, draft_id: int, **fields) -> None:
    """מעדכן שדות בנתוני הטיוטה (עמודת data, JSON) - למשל no_noa אחרי רינדור בלי נועה."""
    row = get_draft(db_path, draft_id) or {}
    data = json.loads(row.get("data") or "{}")
    data.update(fields)
    with _connect(db_path) as conn:
        conn.execute("UPDATE drafts SET data = ? WHERE id = ?", (json.dumps(data, ensure_ascii=False), draft_id))


def set_message_id(db_path: Path, draft_id: int, message_id: int) -> None:
    with _connect(db_path) as conn:
        conn.execute("UPDATE drafts SET telegram_message_id = ? WHERE id = ?", (message_id, draft_id))


def get_draft(db_path: Path, draft_id: int) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return dict(row) if row else None


def transition(db_path: Path, draft_id: int, from_statuses: tuple[str, ...], to_status: str,
               now: datetime, **fields) -> bool:
    """מעבר סטטוס אטומי. False = הטיוטה לא הייתה באחד מ-from_statuses (כבר טופלה)."""
    sets = ", ".join(["status = ?", "updated_at = ?"] + [f"{k} = ?" for k in fields])
    marks = ", ".join("?" for _ in from_statuses)
    with _connect(db_path) as conn:
        cur = conn.execute(
            f"UPDATE drafts SET {sets} WHERE id = ? AND status IN ({marks})",
            (to_status, now.isoformat(timespec="seconds"), *fields.values(), draft_id, *from_statuses))
        return cur.rowcount == 1


def taken_slots(db_path: Path) -> set[str]:
    marks = ", ".join("?" for _ in _SLOT_TAKEN)
    with _connect(db_path) as conn:
        rows = conn.execute(f"SELECT scheduled_for FROM drafts WHERE status IN ({marks})"
                            " AND scheduled_for IS NOT NULL", _SLOT_TAKEN)
        return {r[0] for r in rows}


def next_free_slot(now: datetime, slots: list[str], taken: set[str], days: int = 30) -> datetime:
    """הסלוט הפנוי הבא אחרי now (now עם אזור זמן). שעה שכבר עברה היום -> מחר."""
    for day in range(days):
        date = (now + timedelta(days=day)).date()
        for slot in sorted(slots):
            hour, minute = (int(x) for x in slot.split(":"))
            candidate = datetime(date.year, date.month, date.day, hour, minute, tzinfo=now.tzinfo)
            if candidate > now and candidate.isoformat(timespec="seconds") not in taken:
                return candidate
    raise RuntimeError(f"אין סלוט פנוי ב-{days} הימים הקרובים")


def approve(db_path: Path, draft_id: int, now: datetime, slots: list[str]) -> datetime | None:
    """pending -> queued בסלוט הפנוי הבא. None = הטיוטה כבר לא ממתינה."""
    slot = next_free_slot(now, slots, taken_slots(db_path))
    ok = transition(db_path, draft_id, ("pending",), "queued", now,
                    scheduled_for=slot.isoformat(timespec="seconds"))
    return slot if ok else None


def auto_queue(db_path: Path, draft_id: int, now: datetime, slots: list[str],
               lead_minutes: float = 60) -> datetime | None:
    """מצב auto: pending -> queued (auto=1) בסלוט הפנוי הבא שרחוק לפחות lead_minutes,
    כדי שתמיד תהיה הודעה עם ❌ ביטול לפני הפרסום."""
    slot = next_free_slot(now + timedelta(minutes=lead_minutes), slots, taken_slots(db_path))
    ok = transition(db_path, draft_id, ("pending",), "queued", now,
                    scheduled_for=slot.isoformat(timespec="seconds"), auto=1,
                    reminder_sent_at=None, reminder_message_id=None)
    return slot if ok else None


def cancel_auto(db_path: Path, draft_id: int, now: datetime) -> bool:
    """❌ ביטול של פרסום אוטומטי: queued (auto) -> pending, הסלוט מתפנה ומחכים ל-✅ / ❌ ידני."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE drafts SET status = 'pending', scheduled_for = NULL, auto = 0, updated_at = ?"
            " WHERE id = ? AND status = 'queued' AND auto = 1", (stamp(now), draft_id))
        return cur.rowcount == 1


def reminders_due(db_path: Path, now: datetime, lead_minutes: float) -> list[dict]:
    """פרסומים אוטומטיים שנשארו להם עד lead_minutes, ועוד לא נשלחה להם תזכורת."""
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM drafts WHERE status = 'queued' AND auto = 1 AND reminder_sent_at IS NULL"
            " AND scheduled_for IS NOT NULL ORDER BY scheduled_for, id")]
    limit = now + timedelta(minutes=lead_minutes)
    return [r for r in rows if datetime.fromisoformat(r["scheduled_for"]) <= limit]


def mark_reminded(db_path: Path, draft_id: int, now: datetime, message_id: int | None) -> None:
    with _connect(db_path) as conn:
        conn.execute("UPDATE drafts SET reminder_sent_at = ?, reminder_message_id = ? WHERE id = ?",
                     (stamp(now), message_id, draft_id))


def reschedule_overdue(db_path: Path, now: datetime, slots: list[str],
                       lead_minutes: float = 60) -> list[tuple[dict, datetime]]:
    """אחרי /resume: טיוטות בתור שזמנן עבר בזמן ההשהיה עוברות לסלוטים הפנויים הבאים
    (אוטומטיות - עם מרווח לתזכורת חדשה), במקום לצאת כולן בבת אחת."""
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM drafts WHERE status = 'queued' AND scheduled_for IS NOT NULL"
            " ORDER BY scheduled_for, id")]
    moved = []
    for row in rows:
        if datetime.fromisoformat(row["scheduled_for"]) > now:
            continue
        lead = timedelta(minutes=lead_minutes) if row.get("auto") else timedelta(0)
        taken = taken_slots(db_path) - {row["scheduled_for"]}
        slot = next_free_slot(now + lead, slots, taken)
        if transition(db_path, row["id"], ("queued",), "queued", now,
                      scheduled_for=slot.isoformat(timespec="seconds"),
                      reminder_sent_at=None, reminder_message_id=None):
            moved.append((row, slot))
    return moved


def postpone(db_path: Path, draft_id: int, now: datetime, slots: list[str],
             lead_minutes: float = 60) -> datetime | None:
    """טיוטה בתור עוברת לסלוט הפנוי הבא (למשל: הריל לא רונדר בזמן). אוטומטית - עם מרווח
    לתזכורת חדשה (עם ❌ ביטול). None = הטיוטה כבר לא בתור."""
    row = get_draft(db_path, draft_id)
    if not row or row["status"] != "queued":
        return None
    lead = timedelta(minutes=lead_minutes) if row.get("auto") else timedelta(0)
    slot = next_free_slot(now + lead, slots, taken_slots(db_path) - {row.get("scheduled_for")})
    ok = transition(db_path, draft_id, ("queued",), "queued", now,
                    scheduled_for=slot.isoformat(timespec="seconds"),
                    reminder_sent_at=None, reminder_message_id=None)
    return slot if ok else None


def fail_queued(db_path: Path, draft_id: int, now: datetime, error: str) -> bool:
    """queued -> failed (למשל: הריל לא רונדר אחרי כמה סלוטים). 🔁 מחזיר לתור."""
    return transition(db_path, draft_id, ("queued",), "failed", now, error=error[:1000])


def unqueue(db_path: Path, draft_id: int, now: datetime) -> bool:
    """ביטול אישור: queued -> pending, והסלוט מתפנה."""
    return transition(db_path, draft_id, ("queued",), "pending", now, scheduled_for=None)


def skip(db_path: Path, draft_id: int, now: datetime) -> bool:
    return transition(db_path, draft_id, ("pending",), "skipped", now)


def expire_pending(db_path: Path, now: datetime, hours: float) -> list[dict]:
    """טיוטות שמחכות יותר מ-hours שעות -> expired. מחזיר את מה שפג, לעדכון ההודעות."""
    cutoff = now - timedelta(hours=hours)
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM drafts WHERE status = 'pending'")]
    expired = []
    for row in rows:
        if datetime.fromisoformat(row["created_at"]) <= cutoff and \
                transition(db_path, row["id"], ("pending",), "expired", now):
            expired.append(row)
    return expired


def stamp(now: datetime) -> str:
    return now.isoformat(timespec="seconds")


def publish_now(db_path: Path, draft_id: int, now: datetime) -> bool:
    """"🚀 פרסם עכשיו": טיוטה שבתור עוברת לזמן הנוכחי (הסלוט שלה מתפנה)."""
    return transition(db_path, draft_id, ("queued",), "queued", now, scheduled_for=stamp(now))


def retry(db_path: Path, draft_id: int, now: datetime) -> bool:
    """"🔁 נסה שוב" אחרי כישלון: חוזרת לתור, לפרסום מיידי."""
    return transition(db_path, draft_id, ("failed",), "queued", now,
                      scheduled_for=stamp(now), error=None)


def queued(db_path: Path) -> list[dict]:
    """כל הטיוטות בתור, לפי זמן הפרסום."""
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM drafts WHERE status = 'queued' AND scheduled_for IS NOT NULL"
            " ORDER BY scheduled_for, id")]


def due(db_path: Path, now: datetime) -> list[dict]:
    """טיוטות בתור שהגיע זמנן, לפי הסדר."""
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM drafts WHERE status = 'queued' AND scheduled_for IS NOT NULL"
            " ORDER BY scheduled_for, id")]
    return [r for r in rows if datetime.fromisoformat(r["scheduled_for"]) <= now]


def start_publishing(db_path: Path, draft_id: int, now: datetime) -> bool:
    """queued -> publishing. False = מישהו אחר כבר התחיל (או שבוטלה בינתיים)."""
    return transition(db_path, draft_id, ("queued",), "publishing", now)


def save_platform(db_path: Path, draft_id: int, now: datetime, fb: dict | None = None,
                  ig: dict | None = None) -> None:
    """תוצאה של פלטפורמה אחת, מיד אחרי שהצליחה (הסטטוס נשאר publishing).

    אם התהליך נעצר לפני finish_publishing, recover_interrupted יודע מה כבר עלה,
    ו-🔁 משלים רק את מה שחסר - בלי לפרסם שוב באותה פלטפורמה."""
    fields: dict = {}
    if fb:
        fields.update(fb_video_id=fb.get("video_id"), fb_post_id=fb.get("post_id"), fb_url=fb.get("url"),
                      fb_published_at=stamp(now))
    if ig:
        fields.update(ig_media_id=ig.get("media_id"), ig_container_id=ig.get("container_id"),
                      ig_url=ig.get("url") or None, ig_published_at=stamp(now))
    if fields:
        transition(db_path, draft_id, ("publishing",), "publishing", now, **fields)


def finish_publishing(db_path: Path, draft_id: int, now: datetime, fb: dict | None = None,
                      fb_error: str = "", ig: dict | None = None, ig_error: str = "") -> dict:
    """סוף ניסיון פרסום: שומר את התוצאה של כל פלטפורמה בנפרד ומחזיר את השורה המעודכנת.

    published = לפחות פלטפורמה אחת חיה (עכשיו או בניסיון קודם); אחרת failed.
    error = שגיאת פייסבוק (או התגובה הראשונה); ig_error = שגיאת אינסטגרם.
    """
    row = get_draft(db_path, draft_id) or {}
    fields: dict = {}
    if fb:
        fields.update(fb_video_id=fb.get("video_id"), fb_post_id=fb.get("post_id"),
                      fb_url=fb.get("url"), fb_comment_id=fb.get("comment_id") or None,
                      fb_comment_url=fb.get("comment_url") or None, fb_published_at=stamp(now),
                      error=fb.get("comment_error") or None)
    elif fb_error:
        fields["error"] = fb_error[:1000]
    if ig:
        fields.update(ig_media_id=ig.get("media_id"), ig_container_id=ig.get("container_id"),
                      ig_url=ig.get("url") or None, ig_published_at=stamp(now), ig_error=None)
    elif ig_error:
        fields["ig_error"] = ig_error[:1000]
    live = bool(fb or ig or row.get("fb_video_id") or row.get("ig_media_id"))
    if live:
        fields["published_at"] = row.get("published_at") or stamp(now)
    elif not fb_error and ig_error:  # רק אינסטגרם ניסה ונכשל
        fields["error"] = ig_error[:1000]
    transition(db_path, draft_id, ("publishing",), "published" if live else "failed", now, **fields)
    return get_draft(db_path, draft_id) or row


def set_tiktok(db_path: Path, draft_id: int, now: datetime, status: str, publish_id: str = "",
               post_id: str = "", error: str = "") -> None:
    """תוצאת TikTok, בלי לשנות את הסטטוס של הטיוטה (הוא נקבע לפי Meta)."""
    with _connect(db_path) as conn:
        conn.execute("UPDATE drafts SET tt_status = ?, tt_publish_id = ?, tt_post_id = ?, tt_error = ?,"
                     " tt_at = ? WHERE id = ?",
                     (status, publish_id or None, post_id or None, error[:1000] or None, stamp(now), draft_id))


def recover_tiktok(db_path: Path, now: datetime) -> list[dict]:
    """בעליית הבוט: העלאה ל-TikTok שנקטעה (uploading) -> interrupted. מחזיר אותן להודעה.
    לא מעלים שוב לבד: ייתכן שהסרטון כבר עלה."""
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM drafts WHERE tt_status = 'uploading'")]
    for row in rows:
        set_tiktok(db_path, row["id"], now, "interrupted", row.get("tt_publish_id") or "",
                   error="ההעלאה נקטעה באמצע (הבוט הופעל מחדש)")
    return rows


def retry_missing(db_path: Path, draft_id: int, now: datetime) -> bool:
    """"🔁 נסה שוב" לטיוטה שפורסמה רק בחלק מהפלטפורמות: חוזרת לתור, לפרסום מיידי.

    הפרסום החוזר מדלג על פלטפורמה שכבר פורסמה בה (fb_video_id / ig_media_id).
    """
    return transition(db_path, draft_id, ("published",), "queued", now, scheduled_for=stamp(now))


def set_comment(db_path: Path, draft_id: int, now: datetime, comment_id: str, url: str) -> bool:
    """תגובה ראשונה שנוספה בניסיון חוזר, אחרי שהריל כבר פורסם."""
    return transition(db_path, draft_id, ("published",), "published", now,
                      fb_comment_id=comment_id, fb_comment_url=url or None, error=None)


def recover_interrupted(db_path: Path, now: datetime) -> list[dict]:
    """בעליית הבוט: טיוטה שנתקעה ב-publishing (התהליך נעצר באמצע) -> failed.

    לא מנסים שוב אוטומטית, כי ייתכן שהריל כבר עלה - בודקים בדף ואז 🔁.
    """
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM drafts WHERE status = 'publishing'")]
    note = "הפרסום נקטע באמצע (הבוט הופעל מחדש). לבדוק בדף אם הריל עלה לפני ניסיון חוזר."
    for row in rows:
        if row.get("fb_video_id") or row.get("ig_media_id"):  # ניסיון חוזר על פלטפורמה חסרה
            transition(db_path, row["id"], ("publishing",), "published", now,
                       ig_error=row.get("ig_error") or (None if row.get("ig_media_id") else note))
        else:
            transition(db_path, row["id"], ("publishing",), "failed", now, error=note)
    return rows
