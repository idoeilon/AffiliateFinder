"""TikTok: Content Posting API (direct post), או מצב ידני דרך טלגרם.

direct post (https://open.tiktokapis.com, כל הטוקנים ב-header בלבד):
  1. POST /v2/oauth/token/           refresh_token -> access_token (תקף 24 שעות). הסודות בגוף הבקשה
  2. POST /v2/post/publish/creator_info/query/   רמות הפרטיות המותרות ואורך מקסימלי
  3. POST /v2/post/publish/video/init/           post_info + source_info (FILE_UPLOAD) -> publish_id, upload_url
  4. PUT  upload_url                             הסרטון בחלקים (Content-Range)
  5. POST /v2/post/publish/status/fetch/         עד PUBLISH_COMPLETE / FAILED
אפליקציה שעוד לא עברה audit יכולה לפרסם רק SELF_ONLY (פרטי), ולכן זו ברירת המחדל.

מצב ידני (tiktok_manual): עד שיש אישור API, הבוט שולח לטלגרם את הסרטון ואת הכיתוב
מוכן להעתקה, להעלאה ידנית מהנייד.

הכיתוב: גוף הכיתוב של הריל, "הלינק בפרופיל", עד 5 האשטגים, ושורת הגילוי (פרסומת + דמות AI) תמיד בסוף.
"""

from __future__ import annotations

import html
import logging
import re
import time
from pathlib import Path

log = logging.getLogger(__name__)

API = "https://open.tiktokapis.com"
TIMEOUT = 60
CAPTION_LIMIT = 2200
MIN_CHUNK, MAX_CHUNK = 5 * 1024 * 1024, 64 * 1024 * 1024
CHUNK = 10 * 1024 * 1024
LINK_NOTE = "🔗 הלינק בפרופיל"

DEFAULTS = {
    "enabled": False,            # direct post (צריך אפליקציה מאושרת ב-TikTok for Developers)
    "manual": False,             # שולח לטלגרם להעלאה ידנית
    "privacy_level": "SELF_ONLY",  # עד ה-audit מותר רק פרטי. אחר כך: PUBLIC_TO_EVERYONE
    "is_aigc": True,             # תווית "AI-generated" (נועה היא דמות AI)
    "brand_content": True,       # Branded content (קישורי שותפים). לא אפשרי עם SELF_ONLY
    "disable_comment": False,
    "disable_duet": False,
    "disable_stitch": False,
    "hashtags_max": 5,
    "extra_hashtags": [],
    "interactive": False,        # בחירת פרטיות ואפשרויות בטלגרם לפני כל פרסום (נדרש ל-audit)
    "status_checks": 10,
    "status_wait": 6,
}

CREDENTIAL_KEYS = {
    "tiktok_client_key": "TIKTOK_CLIENT_KEY",
    "tiktok_client_secret": "TIKTOK_CLIENT_SECRET",
    "tiktok_refresh_token": "TIKTOK_REFRESH_TOKEN",
}


class TikTokError(RuntimeError):
    pass


STATE_TOKEN = "tiktok_refresh_token"
STATE_ORIGIN = "tiktok_refresh_origin"   # hash של הטוקן מה-options שממנו נגזר הטוקן השמור


def _fingerprint(token: str) -> str:
    import hashlib
    return hashlib.sha256(token.encode()).hexdigest()[:16] if token else ""


class TokenStore:
    """ה-refresh token האחרון, כי TikTok יכולה להחליף אותו בכל רענון.

    נשמר בקובץ הסודות הפרטי (/data של ה-add-on, הרשאות 600), לא ב-DB שב-/share.
    בהפעלה: קודם מהקובץ, ורק אם אין שם - מה-options. אם הטוקן ב-options הוחלף ידנית
    (התחברות מחדש), הוא גובר על השמור. הטוקן לא נכתב ללוג.
    """

    def __init__(self, store, options_token: str = ""):
        self.store = store
        self.options_token = options_token

    def initial(self) -> str:
        saved = self.store.get(STATE_TOKEN)
        origin = self.store.get(STATE_ORIGIN)
        if saved and (not self.options_token or origin == _fingerprint(self.options_token)):
            return saved
        if saved:
            log.info("TikTok: הטוקן ב-options הוחלף, משתמשים בו ולא בשמור")
        return self.options_token or saved

    def save(self, token: str) -> None:
        self.store.update({STATE_TOKEN: token, STATE_ORIGIN: _fingerprint(self.options_token)})


def tiktok_settings(config: dict, options: dict | None = None) -> dict:
    """tiktok מ-settings.yaml; tiktok_enabled / tiktok_manual / tiktok_interactive ב-add-on דורסים."""
    cfg = {**DEFAULTS, **((config or {}).get("tiktok") or {})}
    for key, option in (("enabled", "tiktok_enabled"), ("manual", "tiktok_manual"),
                        ("interactive", "tiktok_interactive")):
        if options and option in options:
            cfg[key] = bool(options[option])
    return cfg


# ---------- כיתוב ----------

_HASHTAG = re.compile(r"#[^\s#]+")


def tiktok_caption(data: dict, cfg: dict | None = None) -> str:
    """כיתוב מותאם ל-TikTok מטיוטה שמורה. שורת הגילוי תמיד בסוף ולא נחתכת."""
    from src.content.writer import DISCLOSURE, STORE_NAMES
    cfg = {**DEFAULTS, **(cfg or {})}
    caption = (data.get("reel_caption") or data.get("instagram_caption") or "").strip()
    body = caption.split("\n\n")[0].strip()
    tags = [t for t in _HASHTAG.findall(caption) if t != "#פרסומת"]
    tags = list(dict.fromkeys(tags))[:int(cfg["hashtags_max"])] + list(cfg["extra_hashtags"] or [])
    store = STORE_NAMES.get(data.get("source", ""), data.get("source", "") or "AliExpress")
    disclosure = DISCLOSURE.format(store=store)
    tail = f"\n\n{LINK_NOTE}\n\n{' '.join(tags)}\n{disclosure}".replace("\n\n\n", "\n\n")
    room = CAPTION_LIMIT - len(tail)
    if len(body) > room:
        body = body[:max(room - 1, 0)].rstrip() + "…"
    return body + tail


# ---------- direct post ----------

class TikTokPublisher:
    def __init__(self, client_key: str, client_secret: str, refresh_token: str, cfg: dict | None = None,
                 session=None, sleep=time.sleep, token_store: TokenStore | None = None):
        self.token_store = token_store
        if token_store:
            refresh_token = token_store.initial() or refresh_token
        if not (client_key and client_secret and refresh_token):
            raise TikTokError("חסרים tiktok_client_key / tiktok_client_secret / tiktok_refresh_token")
        import requests
        self.client_key, self._secret, self._refresh = client_key, client_secret, refresh_token
        self.cfg = {**DEFAULTS, **(cfg or {})}
        self.session = session or requests.Session()
        self.sleep = sleep
        self._access: str = ""
        self._expires = 0.0

    def _mask(self, text: str) -> str:
        options_token = self.token_store.options_token if self.token_store else ""
        for secret in (self._secret, self._refresh, self._access, options_token):
            if secret:
                text = text.replace(secret, "***")
        return text

    def access_token(self) -> str:
        """מרענן לפי הצורך. נשמר בזיכרון בלבד."""
        if self._access and time.time() < self._expires - 300:
            return self._access
        resp, data = self._refresh_request(self._refresh)
        options_token = self.token_store.options_token if self.token_store else ""
        if (resp.status_code != 200 or not data.get("access_token")) and options_token \
                and options_token != self._refresh:
            # הטוקן השמור נדחה: ניסיון אחד עם הטוקן מה-options
            log.warning("TikTok: הטוקן השמור נדחה, מנסים את הטוקן מה-options")
            resp, data = self._refresh_request(options_token)
            if resp.status_code == 200 and data.get("access_token"):
                self._refresh = options_token
        if resp.status_code != 200 or not data.get("access_token"):
            raise TikTokError(self._mask(f"רענון הטוקן נכשל: HTTP {resp.status_code} "
                                         f"{data.get('error', '')} {data.get('error_description', '')}".strip()))
        self._access = data["access_token"]
        self._expires = time.time() + float(data.get("expires_in") or 86400)
        new_refresh = data.get("refresh_token") or ""
        if new_refresh:   # TikTok יכולה להחזיר refresh token חדש - נשמר ב-DB לפעם הבאה
            self._refresh = new_refresh
        if self.token_store and self._refresh:
            try:
                self.token_store.save(self._refresh)
            except Exception as exc:
                log.error("שמירת הטוקן של TikTok נכשלה: %s", type(exc).__name__)
        return self._access

    def _http(self, step: str, method: str, url: str, **kw):
        """קריאת רשת. שגיאת רשת מדווחת רק בשם הסוג: הטקסט של requests כולל את ה-URL,
        ו-upload_url של TikTok מכיל upload_token."""
        try:
            return getattr(self.session, method)(url, **kw)
        except Exception as exc:
            if type(exc).__module__.split(".")[0] not in ("requests", "urllib3"):
                raise
            raise TikTokError(f"{step}: שגיאת רשת ({type(exc).__name__})") from None

    def _refresh_request(self, refresh_token: str):
        resp = self._http("רענון טוקן", "post", f"{API}/v2/oauth/token/", timeout=TIMEOUT,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"},
                                 data={"client_key": self.client_key, "client_secret": self._secret,
                                       "grant_type": "refresh_token", "refresh_token": refresh_token})
        return resp, _json(resp)

    def _api(self, path: str, body: dict) -> dict:
        resp = self._http(path.rsplit('/', 2)[-2], "post", f"{API}{path}", json=body, timeout=TIMEOUT,
                                 headers={"Authorization": f"Bearer {self.access_token()}",
                                          "Content-Type": "application/json; charset=UTF-8"})
        payload = _json(resp)
        error = payload.get("error") or {}
        if resp.status_code != 200 or error.get("code", "ok") != "ok":
            raise TikTokError(self._mask(f"{path.rsplit('/', 2)[-2]}: HTTP {resp.status_code} "
                                         f"{error.get('code', '')} {error.get('message', '')}".strip()))
        return payload.get("data") or {}

    def creator_info(self) -> dict:
        return self._api("/v2/post/publish/creator_info/query/", {})

    def post_info_choice(self, caption: str, creator: dict, choice: dict) -> dict:
        """post_info לפי מה שנבחר בטלגרם (tiktok_interactive): פרטיות, תגובות/דואט/סטיץ' ותוכן ממותג.
        אפשרות שהחשבון חוסם (creator_info) נשארת כבויה."""
        allowed = creator.get("privacy_level_options") or []
        privacy = choice.get("privacy") or ""
        if not privacy:
            raise TikTokError("לא נבחרה רמת פרטיות")
        if allowed and privacy not in allowed:
            raise TikTokError(f"privacy_level {privacy} לא מותר לחשבון (מותר: {allowed})")
        brand = bool(choice.get("brand"))
        if brand and privacy == "SELF_ONLY":
            raise TikTokError("תוכן ממותג לא יכול להיות פרטי (SELF_ONLY)")
        return {"title": caption, "privacy_level": privacy,
                "disable_comment": not choice.get("comment") or bool(creator.get("comment_disabled")),
                "disable_duet": not choice.get("duet") or bool(creator.get("duet_disabled")),
                "disable_stitch": not choice.get("stitch") or bool(creator.get("stitch_disabled")),
                "is_aigc": bool(self.cfg["is_aigc"]),
                "brand_content_toggle": brand, "brand_organic_toggle": False}

    def post_info(self, caption: str, creator: dict) -> dict:
        allowed = creator.get("privacy_level_options") or []
        privacy = self.cfg["privacy_level"]
        if allowed and privacy not in allowed:
            raise TikTokError(f"privacy_level {privacy} לא מותר לחשבון (מותר: {allowed})")
        brand = bool(self.cfg["brand_content"])
        if brand and privacy == "SELF_ONLY":
            # TikTok לא מאפשרת תוכן ממותג פרטי. הגילוי (#פרסומת) נשאר בכיתוב
            log.warning("TikTok: brand_content כבוי בפרסום פרטי (SELF_ONLY)")
            brand = False
        return {"title": caption, "privacy_level": privacy,
                "disable_comment": bool(self.cfg["disable_comment"]) or bool(creator.get("comment_disabled")),
                "disable_duet": bool(self.cfg["disable_duet"]) or bool(creator.get("duet_disabled")),
                "disable_stitch": bool(self.cfg["disable_stitch"]) or bool(creator.get("stitch_disabled")),
                "is_aigc": bool(self.cfg["is_aigc"]),
                "brand_content_toggle": brand, "brand_organic_toggle": False}

    def publish(self, video_path: str | Path, caption: str, choice: dict | None = None) -> dict:
        """choice = הבחירות מטלגרם (tiktok_interactive). בלי = לפי settings, כמו קודם."""
        video = Path(video_path)
        if not video.exists():
            raise TikTokError("אין קובץ וידאו לפרסום")
        creator = self.creator_info()
        check_duration(video, creator)
        size = video.stat().st_size
        chunk, count = chunk_plan(size)
        post_info = (self.post_info_choice(caption, creator, choice) if choice is not None
                     else self.post_info(caption, creator))
        init = self._api("/v2/post/publish/video/init/", {
            "post_info": post_info,
            "source_info": {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk,
                            "total_chunk_count": count}})
        publish_id, upload_url = init.get("publish_id"), init.get("upload_url")
        if not publish_id or not upload_url:
            raise TikTokError("init לא החזיר publish_id / upload_url")
        self._upload(video, upload_url, size, chunk, count)
        return {"publish_id": publish_id, **self.wait(publish_id)}

    def _upload(self, video: Path, url: str, size: int, chunk: int, count: int) -> None:
        with open(video, "rb") as f:
            for i in range(count):
                start = i * chunk
                end = size - 1 if i == count - 1 else start + chunk - 1   # החלק האחרון לוקח את השארית
                f.seek(start)
                resp = self._http(f"העלאה {i + 1}/{count}", "put", url, data=f.read(end - start + 1), timeout=TIMEOUT * 5,
                                        headers={"Content-Type": "video/mp4",
                                                 "Content-Range": f"bytes {start}-{end}/{size}"})
                if resp.status_code not in (200, 201, 206):
                    raise TikTokError(f"העלאת הסרטון נכשלה (חלק {i + 1}/{count}): HTTP {resp.status_code}")

    def wait(self, publish_id: str) -> dict:
        status = {}
        for _ in range(int(self.cfg["status_checks"])):
            status = self._api("/v2/post/publish/status/fetch/", {"publish_id": publish_id})
            state = status.get("status", "")
            if state == "PUBLISH_COMPLETE":
                ids = status.get("publicaly_available_post_id") or status.get("publicly_available_post_id") or []
                return {"status": "published", "post_id": str(ids[0]) if ids else ""}
            if state == "FAILED":
                raise TikTokError(f"TikTok דחתה את הסרטון: {status.get('fail_reason', '')}")
            self.sleep(float(self.cfg["status_wait"]))
        return {"status": "processing", "post_id": ""}


def video_seconds(path: str | Path) -> float:
    """אורך הסרטון לפי ffprobe. 0 = לא ידוע (אין ffprobe / קובץ לא תקין) - לא חוסמים."""
    import shutil
    from src.content.video import _probe_duration
    try:
        return _probe_duration(shutil.which("ffprobe"), Path(path))
    except OSError:
        return 0.0


def check_duration(video: str | Path, creator: dict, seconds: float | None = None) -> None:
    """מגבלת האורך של החשבון (max_video_post_duration_sec מ-creator_info)."""
    limit = float(creator.get("max_video_post_duration_sec") or 0)
    seconds = video_seconds(video) if seconds is None else seconds
    if limit and seconds and seconds > limit:
        raise TikTokError(f"הסרטון ארוך מהמותר לחשבון: {seconds:.0f} שניות (מקסימום {limit:.0f})")


def chunk_plan(size: int) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) לפי הכללים: עד 64MB בחלק אחד, אחרת חלקים של 10MB."""
    if size <= MAX_CHUNK:
        return size, 1
    return CHUNK, size // CHUNK


def _json(resp) -> dict:
    try:
        return resp.json() or {}
    except ValueError:
        return {}


# ---------- מצב ידני ----------

class ManualTikTok:
    """שולח לטלגרם את הסרטון ואת הכיתוב, להעלאה ידנית מהנייד."""

    def __init__(self, sender):
        self.sender = sender

    def publish(self, video_path: str | Path, caption: str) -> dict:
        if video_path and Path(video_path).exists():
            self.sender.send_video(video_path, "🎵 TikTok · להעלאה ידנית")
        self.sender.send_text("🎵 <b>TikTok · הכיתוב להעתקה</b>\n"
                              "בהעלאה: לסמן \"AI-generated content\" ו-\"Branded content\"\n\n"
                              f"<code>{html.escape(caption)}</code>")
        return {"status": "manual_sent", "publish_id": "", "post_id": ""}


def build_tiktok(config: dict, sender, options: dict | None = None, db_path: Path | None = None,
                 secrets=None):
    """(מפרסם, הגדרות), או (None, הגדרות) כשכבוי / חסרים מפתחות. ידני גובר על direct post.

    secrets = SecretStore לשמירת ה-refresh token המתחלף (ראו TokenStore). db_path = רק כדי
    להעביר טוקן שנשמר ב-DB בגרסה קודמת לקובץ ולמחוק אותו משם."""
    from src.core.settings import get_credentials, load_ha_options
    options = load_ha_options() if options is None else options
    cfg = tiktok_settings(config, options)
    if cfg["manual"]:
        return ManualTikTok(sender), cfg
    if not cfg["enabled"]:
        return None, cfg
    creds = get_credentials(keys=CREDENTIAL_KEYS)
    try:
        from src.core.secrets_store import SecretStore, migrate_db_secrets
        secrets = secrets or SecretStore()
        if db_path:
            migrate_db_secrets(db_path, secrets)
        store = TokenStore(secrets, creds["tiktok_refresh_token"])
        return TikTokPublisher(creds["tiktok_client_key"], creds["tiktok_client_secret"],
                               creds["tiktok_refresh_token"], cfg, token_store=store), cfg
    except TikTokError as exc:
        log.error("TikTok כבוי: %s", exc)
        return None, cfg
