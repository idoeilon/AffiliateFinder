"""Adapter ל-fal.ai: talking-head של כ-3 שניות לפתיחת הריל.

הזרימה (Queue API של fal):
  POST https://queue.fal.run/<model>        -> request_id + status_url + response_url
  GET  status_url  (עד status == COMPLETED)
  GET  response_url                          -> {"video": {"url": ...}}
  הורדת הקליפ.

הקלט: תמונת הבסיס של נועה (avatar.image_path) ואודיו של משפט הפתיחה, שנחתך מתוך
הקריינות לפי תזמון המילים. שניהם נשלחים כ-data URI (בלי העלאה לאחסון נפרד).

cache: משפט פתיחה זהה (עם אותה תמונה ואותו מודל) = אותו קובץ, בלי לייצר מחדש.
המפתח (FAL_KEY) נשלח רק ב-header, ולא מופיע בלוג או בהודעות שגיאה.

ברירת המחדל: Kling AI Avatar v2 Standard. שם המודל ושמות שדות הקלט ניתנים להחלפה
בהגדרות (avatar.model / image_field / audio_field / extra_input), כי הם משתנים בין מודלים.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import mimetypes
import re
import shutil
import subprocess
import time
from pathlib import Path

import requests

log = logging.getLogger(__name__)

QUEUE_URL = "https://queue.fal.run"
# העלאת קובץ לאחסון של fal (כמו storage.upload ב-@fal-ai/client): כתובת ציבורית לקובץ,
# למודלים שלא מקבלים data URI (למשל sync-lipsync)
STORAGE_INITIATE = "https://rest.fal.ai/storage/upload/initiate?storage_type=fal-cdn-v3"
AVATAR_DEFAULTS = {
    "enabled": False,
    "mode": "talk",            # פתיחת הריל: talk (נועה מדברת, src/avatar/talk.py) / reactions
    "image_path": "",          # תמיד noa_identity.canonical_image() (avatar_settings)
    # Kling AI Avatar v2 Standard. הסכמה (image_url, audio_url, prompt -> video.url, duration)
    # נלקחה מהטיפוסים הרשמיים של @fal-ai/client 1.11.0 (src/types/endpoints.d.ts).
    "model": "fal-ai/kling-video/ai-avatar/v2/standard",
    "image_field": "image_url",
    "audio_field": "audio_url",
    "extra_input": {"prompt": "."},  # פרמטרים נוספים למודל (prompt, enable_safety_checker...)
    "max_seconds": 3.0,
    "crossfade": 0.4,
    "poll_seconds": 3,
    "timeout_seconds": 300,
}
SENTENCE_END = re.compile(r"[.?!…]$")
HOOK_TAIL = 0.08   # אחרי המילה האחרונה של ה-hook: הפה נסגר, והפנים יורדות (סוכם: סוף המילה + 0.08s)
MAX_CLIP_BYTES = 50 * 1024 * 1024


class AvatarError(RuntimeError):
    pass


def avatar_settings(config: dict, options: dict | None = None) -> dict:
    """הגדרות avatar מ-settings.yaml; avatar_enabled / avatar_mode ב-add-on דורסים.
    התמונה תמיד הקנונית מקובץ הזהות של נועה: avatar.image_path / avatar_image_path לא דורסים (אזהרה בלוג)."""
    from src.core import noa_identity
    cfg = {**AVATAR_DEFAULTS, **(config.get("avatar") or {})}
    options = options or {}
    if "avatar_enabled" in options:
        cfg["enabled"] = bool(options["avatar_enabled"])
    canonical = noa_identity.canonical_image()
    for source, value in (("avatar.image_path", cfg.get("image_path")),
                          ("avatar_image_path", options.get("avatar_image_path"))):
        if value and value != canonical:
            log.warning("%s (%s) לא בשימוש: התמונה של נועה נעולה ב-noa_identity.yaml", source, value)
    cfg["image_path"] = canonical
    if options.get("avatar_mode"):
        cfg["mode"] = str(options["avatar_mode"])
    return cfg


def opening_line(words: list, max_seconds: float = 3.0) -> tuple[str, float]:
    """משפט הפתיחה מתוך תזמון הקריינות: עד סוף המשפט הראשון, ולא יותר מ-max_seconds.

    מחזיר (טקסט, שניות): השניות = סוף המילה האחרונה + HOOK_TAIL (האודיו ל-lip-sync נחתך שם).
    משפט ארוך מדי נחתך במילה האחרונה שנגמרת לפני max_seconds.
    """
    chosen = []
    for word in words:
        if word.end > max_seconds:
            break
        chosen.append(word)
        if SENTENCE_END.search(word.text):
            break
    if not chosen:
        return "", 0.0
    return " ".join(w.text for w in chosen), round(min(max_seconds, chosen[-1].end + HOOK_TAIL), 3)


def cache_key(text: str, image: Path, model: str) -> str:
    digest = hashlib.sha256()
    digest.update(" ".join(text.split()).encode("utf-8"))
    digest.update(image.read_bytes())
    digest.update(model.encode("utf-8"))
    return digest.hexdigest()[:20]


def data_uri(path: Path) -> str:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def cut_audio(voice: Path, seconds: float, out: Path, ffmpeg: str = "ffmpeg") -> Path:
    """האודיו של משפט הפתיחה: מתחילת הקריינות עד seconds."""
    binary = shutil.which(ffmpeg)
    if not binary:
        raise AvatarError("ffmpeg לא מותקן")
    result = subprocess.run([binary, "-y", "-v", "error", "-i", str(voice), "-t", f"{seconds:.3f}",
                             "-ac", "1", "-ar", "44100", str(out)], capture_output=True, text=True)
    if result.returncode != 0:
        raise AvatarError(f"חיתוך אודיו הפתיחה נכשל: {result.stderr[-300:]}")
    return out


class FalAvatar:
    def __init__(self, key: str, cfg: dict, cache_dir: Path, session=None, sleep=time.sleep):
        if not key:
            raise AvatarError("חסר FAL_KEY (fal_key ב-add-on או ב-.env)")
        self.key = key
        self.cfg = {**AVATAR_DEFAULTS, **cfg}
        self.image = Path(self.cfg["image_path"])
        if not self.image.is_file():
            raise AvatarError(f"תמונת הבסיס של נועה לא נמצאה: {self.image}")
        self.cache_dir = cache_dir
        self.session = session or requests.Session()
        self.sleep = sleep

    # ----- HTTP -----

    def _headers(self) -> dict:
        return {"Authorization": f"Key {self.key}", "Content-Type": "application/json"}

    def _safe(self, text: str) -> str:
        return str(text).replace(self.key, "***")

    def _json(self, method: str, url: str, **kwargs) -> dict:
        try:
            resp = self.session.request(method, url, headers=self._headers(), timeout=60, **kwargs)
        except requests.RequestException as exc:
            raise AvatarError(f"fal: שגיאת רשת ({type(exc).__name__})") from None
        if resp.status_code >= 400:
            detail = ""
            try:
                detail = str(resp.json().get("detail", ""))[:200]
            except ValueError:
                pass
            raise AvatarError(self._safe(f"fal: HTTP {resp.status_code} {detail}".strip()))
        try:
            return resp.json()
        except ValueError:
            raise AvatarError("fal: תשובה לא תקינה") from None

    def _download(self, url: str, out: Path) -> Path:
        try:
            with self.session.get(url, timeout=120, stream=True) as resp:
                resp.raise_for_status()
                size = 0
                with open(out, "wb") as f:
                    for chunk in resp.iter_content(64 * 1024):
                        size += len(chunk)
                        if size > MAX_CLIP_BYTES:
                            raise AvatarError("fal: הקליפ גדול מדי")
                        f.write(chunk)
        except requests.RequestException as exc:
            out.unlink(missing_ok=True)
            raise AvatarError(f"fal: הורדת הקליפ נכשלה ({type(exc).__name__})") from None
        return out

    # ----- הפקה -----

    def run(self, model: str, payload: dict) -> dict:
        """שולח בקשה לתור של fal ומחכה לסיום. מחזיר את התשובה (JSON) - לכל מודל בתור."""
        job = self._json("POST", f"{QUEUE_URL}/{model}", json=payload)
        status_url, response_url = job.get("status_url"), job.get("response_url")
        if not status_url or not response_url:
            raise AvatarError("fal: התור לא החזיר status_url / response_url")
        if not all(u.startswith(QUEUE_URL + "/") for u in (status_url, response_url)):
            # המפתח נשלח ב-header לכתובות האלה - רק לשרת של fal
            raise AvatarError("fal: התור החזיר כתובת מחוץ ל-queue.fal.run")
        deadline = time.monotonic() + float(self.cfg["timeout_seconds"])
        while True:
            status = self._json("GET", status_url).get("status")
            if status == "COMPLETED":
                break
            if status not in ("IN_QUEUE", "IN_PROGRESS"):
                raise AvatarError(f"fal: סטטוס לא צפוי ({status})")
            if time.monotonic() > deadline:
                raise AvatarError("fal: חרגנו מזמן ההמתנה לקליפ")
            self.sleep(float(self.cfg["poll_seconds"]))
        return self._json("GET", response_url)

    def upload(self, path: Path) -> str:
        """מעלה קובץ לאחסון של fal ומחזיר כתובת https ציבורית אליו.

        המפתח נשלח רק לבקשת ה-initiate (rest.fal.ai); ההעלאה עצמה לכתובת חתומה, בלי המפתח."""
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        info = self._json("POST", STORAGE_INITIATE, json={"content_type": mime, "file_name": path.name})
        upload_url, file_url = info.get("upload_url", ""), info.get("file_url", "")
        if not upload_url.startswith("https://") or not file_url.startswith("https://"):
            raise AvatarError("fal: ההעלאה לא החזירה כתובות https")
        try:
            resp = self.session.put(upload_url, data=path.read_bytes(), headers={"Content-Type": mime}, timeout=120)
        except requests.RequestException as exc:
            raise AvatarError(f"fal: העלאת הקובץ נכשלה ({type(exc).__name__})") from None
        if resp.status_code >= 400:
            raise AvatarError(f"fal: העלאת הקובץ נכשלה (HTTP {resp.status_code})")
        return file_url

    def save_video(self, result: dict, out: Path) -> Path:
        """מוריד את video.url מהתשובה של fal ל-out."""
        url = (result.get("video") or {}).get("url") if isinstance(result.get("video"), dict) else None
        if not url:
            raise AvatarError("fal: בתשובה אין video.url")
        out.parent.mkdir(parents=True, exist_ok=True)
        return self._download(url, out)

    def generate(self, audio: Path, out: Path, seconds: float | None = None) -> Path:
        """שולח לתור של fal, מחכה לסיום ומוריד את הקליפ.

        העלות נרשמת לפי המשך בפועל (duration בתשובה של fal); בלי - לפי seconds (אורך האודיו)."""
        payload = {**(self.cfg.get("extra_input") or {}),
                   self.cfg["image_field"]: data_uri(self.image),
                   self.cfg["audio_field"]: data_uri(audio)}
        result = self.run(self.cfg["model"], payload)
        self.save_video(result, out)
        from src.finance.ledger import track_fal_seconds
        track_fal_seconds(_duration(result) or seconds, self.cfg["model"])
        log.info("קליפ פתיחה נוצר ב-fal (%s)", self.cfg["model"])
        return out

    def clip_for(self, words: list, voice: Path, workdir: Path) -> tuple[Path, float] | None:
        """קליפ הפתיחה לריל (מה-cache אם המשפט כבר יוצר). None אם אין משפט פתיחה."""
        text, seconds = opening_line(words, float(self.cfg["max_seconds"]))
        if not text or seconds < 1.0:
            return None
        cached = self.cache_dir / f"avatar_{cache_key(text, self.image, self.cfg['model'])}.mp4"
        if cached.exists() and cached.stat().st_size > 0:
            log.info("קליפ פתיחה מה-cache: \"%s\"", text)
            return cached, seconds
        workdir.mkdir(parents=True, exist_ok=True)   # בהתקנה חדשה התיקייה עוד לא קיימת
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        audio = cut_audio(voice, seconds, workdir / "opening.mp3")
        tmp = cached.with_suffix(".part.mp4")
        self.generate(audio, tmp, seconds)
        tmp.replace(cached)
        return cached, seconds


def _duration(result: dict) -> float | None:
    """משך הקליפ בשניות מהתשובה של fal (duration, או video.duration). None = לא הוחזר."""
    video = result.get("video") if isinstance(result.get("video"), dict) else {}
    for value in (result.get("duration"), video.get("duration")):
        try:
            if value is not None and float(value) > 0:
                return float(value)
        except (TypeError, ValueError):
            continue
    return None


def build_avatar(config: dict, credentials: dict, cache_dir: Path, options: dict | None = None):
    """ה-adapter אם avatar_enabled, אחרת None. הגדרה חסרה נרשמת ללוג ולא עוצרת את התוכן."""
    cfg = avatar_settings(config, options)
    if not cfg["enabled"]:
        return None
    try:
        return FalAvatar(credentials.get("fal_key", ""), cfg, cache_dir)
    except AvatarError as exc:
        log.error("פתיחה עם נועה כבויה: %s", exc)
        return None
