"""/check: בדיקת כל החיבורים, ✅ / ❌ / ⚪ (לא מוגדר) לכל אחד, בלי לחשוף סודות.

כל בדיקה היא קריאה זולה אחת, בלי יצירת תוכן ובלי עלות:
  Meta        GET /me/permissions (הטוקן ב-header) - תקינות + אילו הרשאות חסרות
  AliExpress  aliexpress.affiliate.category.get     - המפתחות והחתימה
  ElevenLabs  GET /v1/user/subscription              - המפתח + כמה תווים נשארו
  קול נועה    GET /v1/voices/{id} + /v1/models       - ה-voice_id מ-noa_identity.yaml קיים וזמין, המודל לא
                                                        הוצא משימוש. לא זמין = ❌ והתוכן נעצר (בלי קול חלופי)
  זהות נועה   noa_identity.yaml מול הנעילה           - ערכים / קבצים ששונו בלי relock
  וידאו מוכרים  הורדה של סרטון מוכר ידוע (src/content/seller_video.py) - OK / timeout לכל מקור
  fal         GET לסטטוס של בקשה שלא קיימת           - 401/403 = המפתח נדחה (בדיקה עקיפה)
  Claude      models.list(limit=1)                   - המפתח, בלי טוקנים
  GitHub      GET /rate_limit (לא נספר במכסה)        - הטוקן של דף הביו + תאריך התפוגה מה-header
טקסט שגיאה עובר מיסוך של כל ערכי המפתחות, ושגיאות רשת מדווחות רק בשם הסוג.
"""

from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

OK, FAIL, OFF, WARN = "✅", "❌", "⚪", "⚠️"

# הרשאות Meta לפי שימוש (לדוח "מה חסר")
META_NEEDED = {
    "פרסום": ["pages_manage_posts", "pages_read_engagement", "instagram_basic", "instagram_content_publish"],
    "ביצועים": ["read_insights", "instagram_manage_insights"],
    "תגובה→לינק": ["pages_read_user_content", "pages_manage_engagement", "instagram_manage_comments"],
    "DM באינסטגרם": ["instagram_manage_messages", "pages_messaging"],
}
FAL_PROBE = "https://queue.fal.run/fal-ai/kling-video/requests/00000000-0000-0000-0000-000000000000/status"


def _mask(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret and len(secret) >= 6:
            text = text.replace(secret, "***")
    return text


def _error(exc: Exception, secrets: list[str]) -> str:
    """הסוג וההודעה של השגיאה (ממוסכת), כדי ש-/check יגיד מה קרה ולא רק "NameError"."""
    message = _mask(str(exc), secrets).strip()
    return f"{type(exc).__name__}: {message}"[:200] if message else type(exc).__name__


def _traceback(exc: Exception, secrets: list[str]) -> str:
    """ה-traceback המלא ללוג, ממוסך (הודעות של ספריות עלולות לכלול ערכים)."""
    import traceback
    return _mask("".join(traceback.format_exception(exc)), secrets)


def check_meta(publisher) -> tuple[str, str]:
    if publisher is None:
        return OFF, "אין טוקן / מזהה דף"
    data = publisher._request("GET", "me/permissions", publisher.token)
    granted = {p.get("permission") for p in data.get("data") or [] if p.get("status") == "granted"}
    missing = {use: [p for p in perms if p not in granted] for use, perms in META_NEEDED.items()}
    lines = [f"{use}: {'הכול קיים' if not gaps else 'חסר ' + ', '.join(gaps)}" for use, gaps in missing.items()]
    return (OK if not missing["פרסום"] else FAIL), " · ".join(lines)


def check_aliexpress(source) -> tuple[str, str]:
    if source is None:
        return OFF, "חסרים app_key / app_secret / tracking_id"
    return OK, f"{len(source.list_categories())} קטגוריות"


def check_elevenlabs(key: str, session=None) -> tuple[str, str]:
    if not key:
        return OFF, "אין מפתח"
    from src.supervisor.watchdog import elevenlabs_quota
    used, limit = elevenlabs_quota(key, session)
    left = max(limit - used, 0)
    return OK, f"נשארו {left:,} מתוך {limit:,} תווים" if limit else "המפתח תקין"


def check_noa_voice(config: dict, credentials: dict, profile: str, session=None) -> tuple[str, str]:
    """הקול של נועה (voice_id + מודל מקובץ הזהות) זמין בחשבון ElevenLabs."""
    from src.voice import VoiceUnavailable, verify_voice
    try:
        detail = verify_voice(config, credentials, profile, session=session)
    except VoiceUnavailable as exc:
        log.warning("בדיקת קול נועה: %s", exc, exc_info=True)
        return FAIL, f"{exc} · התוכן נעצר עד שזה מתוקן (אין מעבר לקול אחר)"
    if not detail:
        return OFF, "הקריינות כבויה או שאין מפתח"
    return OK, detail


def check_noa_identity() -> tuple[str, str]:
    """קובץ הזהות תואם את הנעילה (ערכים וקבצים)."""
    from src.core import noa_identity
    issues = noa_identity.problems()
    return (FAIL, " · ".join(issues)) if issues else (OK, "נעולה ותואמת")


def check_seller_video(session=None, url: str | None = None) -> tuple[str, str]:
    """מוריד סרטון מוכר ידוע (כמו מה-API) מהמקור הציבורי, עם timeout התחברות של 8 שניות ומעבר למקור הבא."""
    import tempfile
    from pathlib import Path
    from urllib.parse import urlparse

    from src.content import seller_video
    with tempfile.TemporaryDirectory() as tmp:
        result = seller_video.probe(Path(tmp), session, url or seller_video.KNOWN_VIDEO)
    failed = " · ".join(f"{host}: {err}" for host, err in result.errors)
    if result.path is None:
        kind = "timeout" if result.timed_out else "נכשל"
        return FAIL, f"{kind} ({failed})" if failed else kind
    detail = (f"OK · {result.size / (1024 * 1024):.1f}MB ב-{result.seconds:g} שניות "
              f"מ-{urlparse(result.used).netloc}")
    return OK, detail + (f" (לפני כן: {failed})" if failed else "")


def check_fal(key: str, session=None) -> tuple[str, str]:
    if not key:
        return OFF, "אין מפתח"
    import requests
    session = session or requests.Session()
    try:
        resp = session.get(FAL_PROBE, headers={"Authorization": f"Key {key}"}, timeout=20)
    except requests.RequestException as exc:
        from src.supervisor.watchdog import net_message
        log.warning("בדיקת fal: %s", net_message(exc, key), exc_info=True)
        return FAIL, f"שגיאת רשת ({net_message(exc, key)})"
    if resp.status_code in (401, 403):
        return FAIL, f"המפתח נדחה (HTTP {resp.status_code})"
    return OK, f"המפתח התקבל (HTTP {resp.status_code}, בדיקה עקיפה)"


def check_claude(key: str, client=None) -> tuple[str, str]:
    if not key:
        return OFF, "אין מפתח"
    if client is None:
        import anthropic
        client = anthropic.Anthropic(api_key=key, timeout=20, max_retries=0)
    page = client.models.list(limit=1)
    first = next(iter(getattr(page, "data", []) or []), None)
    return OK, f"המפתח תקין{' · ' + first.id if first is not None and getattr(first, 'id', '') else ''}"


def check_github(token: str, session=None, now=None, warn_days: int = 14) -> tuple[str, str]:
    """הטוקן של GitHub (דף הביו) ומתי הוא פג. warn_days ימים או פחות = ⚠️."""
    if not token:
        return OFF, "אין טוקן (bio_github_token)"
    from datetime import datetime
    from src.supervisor.watchdog import days_left, expiry_date, github_token_expiration
    expiry = github_token_expiration(token, session)
    if expiry is None:
        return OK, "הטוקן תקין · בלי תאריך תפוגה"
    now = now or datetime.now().astimezone()
    left, date = days_left(expiry, now), expiry_date(expiry, now)
    if left < 0:
        return FAIL, f"הטוקן פג ב-{date}"
    return (WARN if left <= warn_days else OK), f"בתוקף עד {date} (עוד {left} ימים)"


def run_checks(checks: dict, secrets: list[str]) -> str:
    """checks = שם -> פונקציה בלי פרמטרים שמחזירה (סטטוס, פירוט). מחזיר הודעת טלגרם."""
    lines = ["🩺 <b>בדיקת חיבורים</b>"]
    for name, fn in checks.items():
        try:
            status, detail = fn()
        except Exception as exc:
            log.warning("בדיקת %s נכשלה: %s\n%s", name, _error(exc, secrets), _traceback(exc, secrets))
            status, detail = FAIL, _error(exc, secrets)
        lines.append(f"{status} <b>{html.escape(name)}</b>: {html.escape(_mask(detail, secrets))}")
    return "\n".join(lines)
