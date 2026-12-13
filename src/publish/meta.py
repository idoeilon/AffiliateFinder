"""פרסום ב-Meta Graph API: Reel לדף פייסבוק + תגובה ראשונה עם הלינק.

Reel לדף נעלה בשלושה שלבים (Reels Publishing API):
  1. POST /{page_id}/video_reels  upload_phase=start   -> video_id + upload_url
  2. POST upload_url (rupload.facebook.com) עם הקובץ
  3. POST /{page_id}/video_reels  upload_phase=finish  video_state=PUBLISHED + הטקסט
     + is_ai_generated=true (תווית "AI info" של Meta: נועה דמות AI עם קול AI)
ואז מחכים שהעיבוד והפרסום יסתיימו (GET /{video_id}?fields=status).

אבטחה: הטוקן נשלח רק ב-header (לא ב-URL), ולא נכתב ללוג או להודעות שגיאה.
הפרסום הוא בשם הדף, עם page access token שמתקבל מטוקן ה-System User.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Callable

import requests

log = logging.getLogger(__name__)

GRAPH = "https://graph.facebook.com"
FACEBOOK = "https://www.facebook.com"


# תווית "AI info" של Meta. חובה לפי הכללים שלהם לאודיו/וידאו ריאליסטי שנוצר ב-AI
# (הקריינות של נועה). באינסטגרם: אותו פרמטר ביצירת ה-media container.
AI_LABEL = {"is_ai_generated": "true"}


class MetaError(RuntimeError):
    """כשל בפרסום. ההודעה בטוחה להצגה (בלי טוקנים)."""


class MetaPublisher:
    def __init__(self, token: str, page_id: str, session=None,
                 sleep: Callable[[float], None] = time.sleep,
                 poll_interval: float = 5, poll_timeout: float = 600, timeout: float = 120,
                 retry_delays: tuple[float, ...] = (5, 15, 30)):
        if not token or not page_id:
            raise MetaError("חסרים meta_access_token / facebook_page_id")
        self.token = token
        self.page_id = str(page_id)
        self.session = session or requests.Session()
        self.sleep = sleep
        self.poll_interval = poll_interval
        self.poll_timeout = poll_timeout
        self.timeout = timeout
        self.retry_delays = retry_delays
        self._page_token: str | None = None

    # ---------- HTTP ----------

    def _request(self, method: str, url: str, token: str, *, auth_scheme: str = "Bearer",
                 headers: dict | None = None, rewind=None, **kwargs) -> dict:
        """בקשה ל-Graph. שגיאת רשת (ניתוק, timeout, אין פורט פנוי) -> עד 3 ניסיונות נוספים.

        rewind = קובץ שצריך לחזור לתחילתו לפני כל ניסיון (העלאת הריל).
        """
        full = url if url.startswith("http") else f"{GRAPH}/{url.lstrip('/')}"
        all_headers = {"Authorization": f"{auth_scheme} {token}", **(headers or {})}
        short = f"{method} {url.split('?')[0]}"
        attempts = len(self.retry_delays) + 1
        for attempt in range(1, attempts + 1):
            if rewind is not None:
                rewind.seek(0)
            try:
                resp = self.session.request(method, full, headers=all_headers, timeout=self.timeout,
                                            **kwargs)
                break
            except requests.RequestException as exc:
                reason = _network_reason(exc)
                if attempt == attempts:
                    raise MetaError(f"{short}: {reason} (אחרי {attempts} ניסיונות)") from None
                delay = self.retry_delays[attempt - 1]
                log.warning("Meta %s: ניסיון %d/%d נכשל (%s), מנסים שוב בעוד %g שניות",
                            short, attempt, attempts, reason, delay)
                self.sleep(delay)
        try:
            data = resp.json()
        except ValueError:
            raise MetaError(f"{method} {url.split('?')[0]}: תשובה לא תקינה (HTTP {resp.status_code})") from None
        if isinstance(data, dict) and "error" in data:
            err = data["error"]
            message = str(err.get("error_user_msg") or err.get("message") or "שגיאה")
            raise MetaError(f"{err.get('type', '')} {err.get('code', '')}: {message}".strip()
                            .replace(token, "***").replace(self.token, "***"))
        return data

    def page_token(self) -> str:
        """page access token לפרסום בשם הדף (נשמר בזיכרון בלבד)."""
        if not self._page_token:
            data = self._request("GET", f"{self.page_id}", self.token, params={"fields": "access_token"})
            self._page_token = data.get("access_token") or ""
            if not self._page_token:
                raise MetaError("לא התקבל page access token (לבדוק שה-System User משויך לדף)")
        return self._page_token

    # ---------- Reel ----------

    def publish_reel(self, video_path: str | Path, description: str) -> dict:
        """מעלה ומפרסם Reel בדף. מחזיר video_id, post_id ו-url."""
        path = Path(video_path)
        if not path.is_file():
            raise MetaError(f"קובץ הריל לא נמצא: {path}")
        token = self.page_token()
        start = self._request("POST", f"{self.page_id}/video_reels", token,
                              data={"upload_phase": "start"})
        video_id, upload_url = start.get("video_id"), start.get("upload_url")
        if not video_id or not upload_url:
            raise MetaError("שלב start לא החזיר video_id / upload_url")
        log.info("פייסבוק: מעלים ריל %s (%d KB)", video_id, path.stat().st_size // 1024)

        with open(path, "rb") as f:
            uploaded = self._request("POST", upload_url, token, auth_scheme="OAuth",
                                     headers={"offset": "0", "file_size": str(path.stat().st_size)},
                                     data=f, rewind=f)
        if not uploaded.get("success"):
            raise MetaError("העלאת הקובץ לא הצליחה")

        self._request("POST", f"{self.page_id}/video_reels", token,
                      data={"upload_phase": "finish", "video_id": video_id,
                            "video_state": "PUBLISHED", "description": description,
                            **AI_LABEL})
        self.wait_until_published(video_id, token)

        info = self._request("GET", video_id, token, params={"fields": "permalink_url,post_id"})
        return {"video_id": video_id, "post_id": str(info.get("post_id") or ""),
                "url": absolute_url(info.get("permalink_url") or f"/reel/{video_id}")}

    def wait_until_published(self, video_id: str, token: str) -> None:
        """מחכה שהעיבוד והפרסום יסתיימו. שגיאה בשלב כלשהו -> MetaError."""
        waited = 0.0
        while True:
            status = self._request("GET", video_id, token, params={"fields": "status"}).get("status") or {}
            for phase in ("uploading_phase", "processing_phase", "publishing_phase"):
                info = status.get(phase) or {}
                if info.get("status") == "error":
                    detail = (info.get("errors") or [{}])[0].get("message", "")
                    raise MetaError(f"הריל נכשל בשלב {phase}: {detail}".strip())
            if status.get("video_status") == "error":
                raise MetaError("הריל נכשל בעיבוד (video_status=error)")
            publishing = status.get("publishing_phase") or {}
            if publishing.get("status") == "complete" or publishing.get("publish_status") == "published":
                log.info("פייסבוק: ריל %s פורסם (%.0f שניות עיבוד)", video_id, waited)
                return
            if waited >= self.poll_timeout:
                raise MetaError(f"הריל עדיין לא פורסם אחרי {self.poll_timeout:.0f} שניות "
                                f"(video_status={status.get('video_status')}) - לבדוק בדף")
            self.sleep(self.poll_interval)
            waited += self.poll_interval

    # ---------- תגובה ----------

    def comment(self, object_id: str, message: str) -> dict:
        """תגובה בשם הדף. מחזיר comment_id ו-url."""
        token = self.page_token()
        created = self._request("POST", f"{object_id}/comments", token, data={"message": message})
        comment_id = created.get("id")
        if not comment_id:
            raise MetaError("התגובה לא נוצרה")
        url = ""
        try:
            url = absolute_url(self._request("GET", comment_id, token,
                                             params={"fields": "permalink_url"}).get("permalink_url", ""))
        except MetaError as exc:  # הלינק לתגובה הוא רק נוחות
            log.warning("לא התקבל לינק לתגובה %s: %s", comment_id, exc)
        return {"comment_id": comment_id, "url": url}

    # ---------- הכול ביחד ----------

    def publish_facebook(self, video_path: str, post_text: str, first_comment: str) -> dict:
        """Reel + תגובה ראשונה. כשל בתגובה לא מבטל ריל שכבר פורסם (comment_error)."""
        reel = self.publish_reel(video_path, post_text)
        result = {**reel, "comment_id": "", "comment_url": "", "comment_error": ""}
        try:
            comment = self.first_comment(reel, first_comment)
            result.update(comment_id=comment["comment_id"], comment_url=comment["url"])
        except MetaError as exc:
            log.error("הריל פורסם אבל התגובה הראשונה נכשלה: %s", exc)
            result["comment_error"] = str(exc)
        return result

    def first_comment(self, reel: dict, message: str) -> dict:
        """תגובה על פוסט הדף של הריל ({page_id}_{post_id}), ואם נכשל - על אובייקט הווידאו.

        תגובה על הווידאו עצמו דורשת pages_read_user_content (נכשל בבדיקה הראשונה).
        """
        targets = [f"{self.page_id}_{reel['post_id']}"] if reel.get("post_id") else []
        targets.append(reel["video_id"])
        error: MetaError | None = None
        for target in targets:
            try:
                return self.comment(target, message)
            except MetaError as exc:
                log.warning("תגובה על %s נכשלה: %s", target, exc)
                error = exc
        raise error


def _network_reason(exc: Exception) -> str:
    """סיבה קצרה לשגיאת רשת, בלי URL (שעלול להכיל פרטים רגישים)."""
    text = str(exc)
    for marker in ("WinError 10048", "Name or service not known", "getaddrinfo failed",
                   "Connection refused", "Connection reset", "timed out"):
        if marker in text:
            return f"{type(exc).__name__} ({marker})"
    return type(exc).__name__


def absolute_url(url: str) -> str:
    if not url:
        return ""
    return url if url.startswith("http") else f"{FACEBOOK}{url if url.startswith('/') else '/' + url}"


def build_publisher(settings: dict) -> MetaPublisher | None:
    """מהגדרות publish + הטוקן (META_ACCESS_TOKEN ב-.env / meta_access_token ב-add-on).

    None = אין טוקן או מזהה דף: הבוט ממשיך לעבוד, אבל טיוטות שאושרו נשארות בתור.
    """
    from src.core.settings import load_ha_options

    options = load_ha_options()
    if options and not options.get("publish_enabled", False):
        log.info("פרסום ב-Meta כבוי (publish_enabled ב-add-on)")
        return None
    token = os.environ.get("META_ACCESS_TOKEN") or str(options.get("meta_access_token") or "")
    page_id = str(options.get("meta_page_id") or settings.get("facebook_page_id") or "")
    if not token or not page_id:
        return None
    return MetaPublisher(token.strip(), page_id)
