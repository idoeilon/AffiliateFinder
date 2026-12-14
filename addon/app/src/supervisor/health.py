"""/check: בדיקת כל החיבורים, ✅ / ❌ / ⚪ (לא מוגדר) לכל אחד, בלי לחשוף סודות.

כל בדיקה היא קריאה זולה אחת, בלי יצירת תוכן ובלי עלות:
  Meta        GET /me/permissions (הטוקן ב-header) - תקינות + אילו הרשאות חסרות
  AliExpress  aliexpress.affiliate.category.get     - המפתחות והחתימה
  ElevenLabs  GET /v1/user/subscription              - המפתח + כמה תווים נשארו
  fal         GET לסטטוס של בקשה שלא קיימת           - 401/403 = המפתח נדחה (בדיקה עקיפה)
  Claude      models.list(limit=1)                   - המפתח, בלי טוקנים
טקסט שגיאה עובר מיסוך של כל ערכי המפתחות, ושגיאות רשת מדווחות רק בשם הסוג.
"""

from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

OK, FAIL, OFF = "✅", "❌", "⚪"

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
    """שגיאות שלנו (כבר ממוסכות) - הטקסט; כל השאר (רשת, SDK) - רק שם הסוג."""
    from src.publish.meta import MetaError
    from src.sources.aliexpress import AliExpressError
    if isinstance(exc, (MetaError, AliExpressError, RuntimeError)) and type(exc).__module__.startswith(("src.", "builtins")):
        return _mask(str(exc), secrets)[:160]
    return type(exc).__name__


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


def check_fal(key: str, session=None) -> tuple[str, str]:
    if not key:
        return OFF, "אין מפתח"
    import requests
    session = session or requests.Session()
    try:
        resp = session.get(FAL_PROBE, headers={"Authorization": f"Key {key}"}, timeout=20)
    except requests.RequestException as exc:
        return FAIL, f"שגיאת רשת ({type(exc).__name__})"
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


def run_checks(checks: dict, secrets: list[str]) -> str:
    """checks = שם -> פונקציה בלי פרמטרים שמחזירה (סטטוס, פירוט). מחזיר הודעת טלגרם."""
    lines = ["🩺 <b>בדיקת חיבורים</b>"]
    for name, fn in checks.items():
        try:
            status, detail = fn()
        except Exception as exc:
            log.warning("בדיקת %s נכשלה: %s", name, type(exc).__name__)
            status, detail = FAIL, _error(exc, secrets)
        lines.append(f"{status} <b>{html.escape(name)}</b>: {html.escape(_mask(detail, secrets))}")
    return "\n".join(lines)
