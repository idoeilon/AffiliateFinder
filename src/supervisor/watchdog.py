"""מפקח (watchdog): בודק תקלות ומתריע בטלגרם, בלי הצפה.

בדיקות:
  no_drafts        - לא נוצרה אף טיוטה היום עד drafts_deadline (ברירת מחדל 10:00)
  publish_failures - N כישלונות פרסום רצופים (ברירת מחדל 2)
  meta_token       - הטוקן של Meta לא תקין. נבדק דרך /me/permissions (הטוקן ב-header בלבד),
                     וההרשאות שניתנו נשמרות ב-state (meta_scopes) לדוח של תגובה->לינק
  aliexpress       - שגיאה חדשה מ-AliExpress ביומן האירועים (איתור / הזמנות)
  elevenlabs_quota - נשארו פחות מ-20% תווים במנוי ElevenLabs
  github_token     - הטוקן של GitHub (דף הביו) פג בעוד github_warn_days (14) ימים או פחות.
                     התאריך מה-header github-authentication-token-expiration (GET /rate_limit,
                     לא נספר במכסה). טוקן בלי תאריך תפוגה = אין header = אין התראה.

אותה התראה נשלחת פעם אחת ב-repeat_hours (6) לכל היותר. הזמן נשמר ב-state, כך שגם
הפעלה מחדש לא שולחת שוב. התראות יומיות (DAILY_ALERTS: no_drafts) - פעם אחת ביום לכל היותר,
ושוב באותו יום רק אם המצב השתנה: ההודעה אחרת, או שהבעיה נפתרה (הבדיקה עברה) וחזרה. גיבוי יומי של ה-DB רץ מאותה עבודה (ראו backup.py).
"""

from __future__ import annotations

import html
import logging
import sqlite3
import threading
from datetime import datetime, time, timedelta
from pathlib import Path
from typing import Callable

from src.core.events import events, get_state, set_state
from src.supervisor.backup import backup_db

log = logging.getLogger(__name__)

DEFAULTS = {
    "enabled": True,
    "interval_minutes": 10,
    "repeat_hours": 6,
    "drafts_deadline": "10:00",
    "publish_failures": 2,
    "elevenlabs_min_ratio": 0.2,
    "token_check_hours": 6,       # כל כמה זמן בודקים את הטוקן של Meta
    "quota_check_hours": 6,       # וכל כמה זמן את המכסה ב-ElevenLabs
    "github_warn_days": 14,       # התראה (פעם ביום) כשהטוקן של GitHub פג בעוד N ימים או פחות
    "backup_dir": "",             # ריק = <תיקיית ה-DB>/backups (ב-add-on: /share/affiliate-finder/backups)
    "backup_keep": 14,
    "check_drafts": True,         # כבוי אוטומטית כשמחולל התוכן כבוי (אין טיוטות לצפות להן)
}

ELEVENLABS_API = "https://api.elevenlabs.io"
ALIEXPRESS_KINDS = ("איתור", "הזמנות")
STATE_PREFIX = "alert:"
DAILY_ALERTS = ("no_drafts", "github_token")   # בעיה של "היום": לא חוזרים עליה כל repeat_hours
STATE_LAST_EVENT = "supervisor_last_event_id"
STATE_SCOPES = "meta_scopes"   # נקרא ע"י src.engage.comment_links
STATE_GITHUB_EXPIRY = "github_token_expiration"   # התאריך האחרון שנקרא מה-header
GITHUB_API = "https://api.github.com"
GITHUB_EXPIRY_HEADER = "github-authentication-token-expiration"


def settings(config: dict) -> dict:
    return {**DEFAULTS, **((config or {}).get("supervisor") or {})}


# ---------- בדיקות (כל אחת מחזירה הודעה, או None כשהכול תקין) ----------

def drafts_deadline_for(deadline: str, run_time: str, margin_hours: int = 3) -> str:
    """השעה שבה מתריעים על "אין טיוטות": לא לפני run_time + מרווח, כדי שלא תצא התראה
    כל יום לפני שהתוכן בכלל רץ (למשל run_time=10:00 מול ברירת המחדל 10:00)."""
    if not run_time:
        return deadline
    try:
        hour, minute = (int(x) for x in run_time.split(":"))
    except ValueError:
        return deadline
    earliest = min(hour + margin_hours, 23) * 60 + (minute if hour + margin_hours <= 23 else 0)
    d_hour, d_minute = (int(x) for x in deadline.split(":"))
    if d_hour * 60 + d_minute >= earliest:
        return deadline
    return f"{earliest // 60:02d}:{earliest % 60:02d}"


def check_no_drafts(db_path: Path, now: datetime, deadline: str) -> str | None:
    hour, minute = (int(x) for x in deadline.split(":"))
    if now.time() < time(hour, minute):
        return None
    if _drafts_today(db_path, now) > 0:
        return None
    return f"📭 לא נוצרו טיוטות היום עד {deadline}. כדאי לבדוק את האיתור ואת מחולל התוכן."


def _drafts_today(db_path: Path, now: datetime) -> int:
    if not db_path.exists():
        return 0
    with sqlite3.connect(db_path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'drafts'").fetchone():
            return 0
        return conn.execute("SELECT COUNT(*) FROM drafts WHERE created_at LIKE ?",
                            (now.date().isoformat() + "%",)).fetchone()[0]


def check_publish_failures(db_path: Path, limit: int) -> str | None:
    """הניסיונות האחרונים (published / failed לפי updated_at): כולם נכשלו?"""
    if limit <= 0 or not db_path.exists():
        return None
    with sqlite3.connect(db_path) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'drafts'").fetchone():
            return None
        rows = conn.execute(
            "SELECT status, error FROM drafts WHERE status IN ('published', 'failed')"
            " ORDER BY updated_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
    if len(rows) < limit or any(status != "failed" for status, _ in rows):
        return None
    last_error = html.escape(str(rows[0][1] or ""))[:300]
    return f"🚨 {limit} כישלונות פרסום רצופים. השגיאה האחרונה: {last_error}"


def check_meta_token(publisher, db_path: Path) -> str | None:
    """הטוקן ב-header בלבד. שומר את ההרשאות שניתנו ב-state (לדוח הרשאות חסרות)."""
    from src.publish.meta import MetaError
    try:
        data = publisher._request("GET", "me/permissions", publisher.token)
    except MetaError as exc:
        # 190 / 102 = טוקן לא תקין או שפג. שגיאה אחרת (Graph למטה, רשת) = הבדיקה עצמה נכשלה
        if str(exc.code) in ("190", "102"):
            return f"🔑 הטוקן של Meta לא תקין: {html.escape(str(exc))[:300]}"
        return f"⚠️ בדיקת הטוקן של Meta נכשלה (Graph לא זמין?): {html.escape(str(exc))[:300]}"
    granted = sorted(p.get("permission", "") for p in data.get("data") or []
                     if p.get("status") == "granted" and p.get("permission"))
    set_state(db_path, STATE_SCOPES, ",".join(granted))
    if not granted:
        return "🔑 הטוקן של Meta תקין, אבל בלי אף הרשאה. צריך לבדוק את ה-System User."
    return None


def check_aliexpress(db_path: Path) -> str | None:
    """שגיאות חדשות מאז הבדיקה הקודמת, ממה שקשור ל-AliExpress.

    "חדש" לפי rowid (סדר הכתיבה) ולא לפי הזמן: אירועים נכתבים באזורי זמן שונים
    (המכולה / ירושלים), ומחרוזות ISO עם offset שונה לא ממוינות נכון.
    בהפעלה הראשונה רק מסמנים נקודת התחלה, בלי התראה על שגיאות ישנות.
    """
    if not db_path.exists():
        return None
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("CREATE TABLE IF NOT EXISTS events (at TEXT NOT NULL, kind TEXT NOT NULL,"
                     " level TEXT NOT NULL, message TEXT)")
        last = get_state(db_path, STATE_LAST_EVENT)
        if not last.isdigit():
            top = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM events").fetchone()[0]
            set_state(db_path, STATE_LAST_EVENT, str(top))
            return None
        fresh = [dict(r) for r in conn.execute(
            "SELECT rowid AS id, * FROM events WHERE level = 'error' AND rowid > ? ORDER BY rowid",
            (int(last),))]
    if fresh:
        set_state(db_path, STATE_LAST_EVENT, str(fresh[-1]["id"]))
    related = [e for e in fresh if e["kind"] in ALIEXPRESS_KINDS
               and ("aliexpress" in (e["message"] or "").lower() or e["kind"] == "הזמנות")]
    if not related:
        return None
    message = html.escape(related[-1]["message"] or "")[:300]
    return f"🛒 שגיאה מ-AliExpress ({related[-1]['kind']}): {message}"


def net_message(exc: Exception, secret: str = "") -> str:
    """שגיאת רשת להודעה: הסוג וההודעה, בלי ה-URL (ובלי הסוד, ליתר ביטחון)."""
    import re
    text = str(exc).replace(secret, "***") if secret else str(exc)
    text = re.sub(r"https?://\S+", "<url>", text)
    text = re.sub(r"(?i)(url: )\S+", r"\1<url>", text)
    return f"{type(exc).__name__}: {text}"[:200]


def elevenlabs_quota(api_key: str, session=None) -> tuple[int, int]:
    """(תווים שנוצלו, מגבלה) מהמנוי. המפתח ב-header בלבד."""
    import requests
    session = session or requests.Session()
    try:
        resp = session.get(f"{ELEVENLABS_API}/v1/user/subscription",
                           headers={"xi-api-key": api_key}, timeout=30)
    except requests.RequestException as exc:   # המפתח ב-header, לא ב-URL; ממסכים בכל זאת
        raise RuntimeError(f"ElevenLabs subscription: {net_message(exc, api_key)}") from exc
    if resp.status_code != 200:
        raise RuntimeError(f"ElevenLabs subscription: HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError:
        raise RuntimeError("ElevenLabs subscription: תשובה לא תקינה") from None
    return int(data.get("character_count") or 0), int(data.get("character_limit") or 0)


def check_elevenlabs(api_key: str, min_ratio: float, session=None) -> str | None:
    try:
        used, limit = elevenlabs_quota(api_key, session)
    except Exception as exc:
        log.warning("בדיקת המכסה ב-ElevenLabs נכשלה: %s", str(exc).replace(api_key, "***"), exc_info=True)
        return f"🎙️ בדיקת המכסה ב-ElevenLabs נכשלה: {html.escape(str(exc).replace(api_key, '***'))[:200]}"
    if limit <= 0:
        return None
    left = max(limit - used, 0) / limit
    if left >= min_ratio:
        return None
    return (f"🎙️ נשארה מכסה נמוכה ב-ElevenLabs: {left:.0%} "
            f"({limit - used:,} מתוך {limit:,} תווים)")


def parse_github_expiry(value: str) -> datetime | None:
    """"2027-01-15 10:00:00 UTC" / "2027-01-15 10:00:00 +0200" -> datetime עם אזור זמן."""
    value = (value or "").strip()
    if value.endswith(" UTC"):
        value = value[:-4] + " +0000"
    for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            pass
    return None


def github_token_expiration(token: str, session=None) -> datetime | None:
    """מתי הטוקן של GitHub פג. None = טוקן בלי תאריך תפוגה (אין header). הטוקן ב-header בלבד."""
    import requests
    session = session or requests.Session()
    try:
        resp = session.get(f"{GITHUB_API}/rate_limit", timeout=30,
                           headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                    "X-GitHub-Api-Version": "2022-11-28"})
    except requests.RequestException as exc:   # הטוקן ב-header, לא ב-URL; ממסכים בכל זאת
        raise RuntimeError(f"GitHub: {net_message(exc, token)}") from exc
    if resp.status_code == 401:
        raise RuntimeError("GitHub: הטוקן נדחה (HTTP 401) - פג או בוטל")
    if resp.status_code != 200:
        raise RuntimeError(f"GitHub: HTTP {resp.status_code}")
    headers = {str(k).lower(): v for k, v in (resp.headers or {}).items()}
    raw = str(headers.get(GITHUB_EXPIRY_HEADER) or "")
    expiry = parse_github_expiry(raw) if raw else None
    if raw and expiry is None:
        log.warning("GitHub: לא הצלחתי לקרוא את תאריך התפוגה (%s)", raw[:40])
    return expiry


def days_left(expiry: datetime, now: datetime) -> int:
    """ימים קלנדריים עד התפוגה, לפי אזור הזמן של now."""
    local = expiry.astimezone(now.tzinfo) if now.tzinfo else expiry.astimezone()
    return (local.date() - now.date()).days


def expiry_date(expiry: datetime, now: datetime) -> str:
    return (expiry.astimezone(now.tzinfo) if now.tzinfo else expiry.astimezone()).strftime("%d.%m.%Y")


def check_github_token(token: str, db_path: Path, now: datetime, warn_days: int, session=None) -> str | None:
    """התראה כשהטוקן של דף הביו פג בעוד warn_days ימים או פחות (או כבר פג / נדחה)."""
    try:
        expiry = github_token_expiration(token, session)
    except RuntimeError as exc:
        log.warning("בדיקת הטוקן של GitHub נכשלה: %s", exc, exc_info=True)
        return f"🐙 בדיקת הטוקן של GitHub (דף הביו) נכשלה: {html.escape(str(exc))[:200]}"
    set_state(db_path, STATE_GITHUB_EXPIRY, expiry.isoformat() if expiry else "")
    if expiry is None:
        return None
    left, date = days_left(expiry, now), expiry_date(expiry, now)
    if left < 0:
        return f"🐙 הטוקן של GitHub (דף הביו) פג ב-{date}. צריך טוקן חדש ב-bio_github_token."
    if left > warn_days:
        return None
    when = "היום" if left == 0 else ("מחר" if left == 1 else f"בעוד {left} ימים")
    return (f"🐙 הטוקן של GitHub (דף הביו) פג {when} ({date}). "
            "כדאי ליצור טוקן חדש ולעדכן את bio_github_token.")


# ---------- המפקח ----------

class Supervisor:
    def __init__(self, db_path: Path, notify: Callable[[str], None], cfg: dict | None = None,
                 publisher=None, elevenlabs_key: str = "", http_session=None, github_token: str = ""):
        self.db_path = db_path
        self.notify = notify
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.publisher = publisher
        self.elevenlabs_key = elevenlabs_key
        self.http_session = http_session
        self.github_token = github_token   # bio_github_token (דף הביו). ריק = לא בודקים
        self._last_check: dict[str, datetime] = {}
        self.content_on: Callable[[], bool] = lambda: True   # main מחליף בבדיקה דינמית

    @property
    def backup_dir(self) -> Path:
        return Path(self.cfg["backup_dir"]) if self.cfg["backup_dir"] else self.db_path.parent / "backups"

    def _every(self, name: str, hours: float, now: datetime) -> bool:
        """בדיקות שעולות קריאת רשת: לא בכל סבב."""
        last = self._last_check.get(name)
        if last and now - last < timedelta(hours=hours):
            return False
        self._last_check[name] = now
        return True

    def checks(self, now: datetime) -> dict[str, str | None]:
        found = {
            "publish_failures": check_publish_failures(self.db_path, int(self.cfg["publish_failures"])),
            "aliexpress": check_aliexpress(self.db_path),
        }
        if self.cfg["check_drafts"] and self.content_on():
            found["no_drafts"] = check_no_drafts(self.db_path, now, str(self.cfg["drafts_deadline"]))
        if self.publisher and self._every("meta_token", float(self.cfg["token_check_hours"]), now):
            found["meta_token"] = check_meta_token(self.publisher, self.db_path)
        if self.elevenlabs_key and self._every("elevenlabs", float(self.cfg["quota_check_hours"]), now):
            found["elevenlabs_quota"] = check_elevenlabs(self.elevenlabs_key,
                                                         float(self.cfg["elevenlabs_min_ratio"]),
                                                         self.http_session)
        if self.github_token and self._every("github_token", float(self.cfg["token_check_hours"]), now):
            found["github_token"] = check_github_token(self.github_token, self.db_path, now,
                                                       int(self.cfg["github_warn_days"]), self.http_session)
        return found

    def alert(self, name: str, message: str, now: datetime) -> bool:
        """שולח, אלא אם אותה התראה נשלחה ב-repeat_hours האחרונות (יומית: היום, באותו מצב)."""
        key = STATE_PREFIX + name
        last = get_state(self.db_path, key)
        if name in DAILY_ALERTS:
            return self._daily_alert(key, last, message, now)
        try:
            recent = last and now - datetime.fromisoformat(last) < timedelta(hours=float(self.cfg["repeat_hours"]))
        except ValueError:
            recent = False
        if recent:
            return False
        self.notify("🛡️ <b>מפקח</b>\n" + message)
        set_state(self.db_path, key, now.isoformat(timespec="seconds"))
        return True

    @staticmethod
    def _daily_state(last: str) -> dict:
        import json
        try:
            data = json.loads(last) if last else {}
        except ValueError:   # ערך מגרסה קודמת (חותמת זמן)
            data = {}
        return data if isinstance(data, dict) else {}

    def _daily_alert(self, key: str, last: str, message: str, now: datetime) -> bool:
        import json
        state = self._daily_state(last)
        today = now.date().isoformat()
        if state.get("day") == today and state.get("message") == message and not state.get("cleared"):
            return False   # כבר נשלחה היום, והמצב לא השתנה
        self.notify("🛡️ <b>מפקח</b>\n" + message)
        set_state(self.db_path, key, json.dumps({"day": today, "message": message, "cleared": False},
                                                ensure_ascii=False))
        return True

    def clear(self, name: str, now: datetime) -> None:
        """התראה יומית שהבדיקה שלה עברה: אם הבעיה תחזור היום - זה מצב חדש ותישלח שוב."""
        import json
        key = STATE_PREFIX + name
        state = self._daily_state(get_state(self.db_path, key))
        if state.get("day") == now.date().isoformat() and not state.get("cleared"):
            set_state(self.db_path, key, json.dumps({**state, "cleared": True}, ensure_ascii=False))

    def run(self, now: datetime) -> dict:
        """עבודה מחזורית בבוט. בדיקה שנכשלה לא עוצרת את השאר."""
        sent = []
        try:
            found = self.checks(now)
        except Exception:
            log.exception("בדיקות המפקח נכשלו")
            found = {}
        for name, message in found.items():
            if message and self.alert(name, message, now):
                sent.append(name)
            elif not message and name in DAILY_ALERTS:
                self.clear(name, now)
        backup = None
        try:
            backup = backup_db(self.db_path, self.backup_dir, now, int(self.cfg["backup_keep"]))
        except Exception as exc:
            log.exception("הגיבוי נכשל")
            if self.alert("backup", f"💾 הגיבוי היומי של ה-DB נכשל: {html.escape(str(exc))[:200]}", now):
                sent.append("backup")
        return {"sent": sent, "backup": str(backup) if backup else ""}


# ---------- הרצה עצמאית (thread נפרד מבוט האישור) ----------

def run_forever(supervisor: Supervisor, now_fn: Callable[[], datetime],
                stop: threading.Event | None = None) -> None:
    """כל interval_minutes: בדיקות + גיבוי. כשל לא עוצר את הלולאה."""
    stop = stop or threading.Event()
    seconds = max(float(supervisor.cfg["interval_minutes"]) * 60, 1.0)
    log.info("המפקח פעיל (כל %g דקות)", seconds / 60)
    while not stop.is_set():
        try:
            supervisor.run(now_fn())
        except Exception:
            log.exception("סבב המפקח נכשל")
        stop.wait(seconds)


def start_in_thread(supervisor: Supervisor, now_fn: Callable[[], datetime],
                    stop: threading.Event | None = None) -> threading.Thread:
    thread = threading.Thread(target=run_forever, args=(supervisor, now_fn, stop),
                              name="supervisor", daemon=True)
    thread.start()
    return thread
