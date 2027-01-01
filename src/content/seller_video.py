"""הורדת סרטוני המוכרים של AliExpress ממקור ציבורי.

הבעיה (נמדד 01.01.2027 מה-PC ומה-Pi): ה-API (hotproduct.query וגם productdetail.get) מחזיר רק שדה
וידאו אחד, product_video_url, ובו כתובת internalPullVideo ב-video-offline-sg.aliexpress-media.com.
השם הזה מצביע רק על 33.17.175.85 (טווח פנימי של Alibaba, בלי AAAA): כל חיבור נגמר ב-timeout.

המקור שעובד: נקודת ה-play הציבורית video.aliexpress-media.com/play/.../<videoId>.mp4, עם אותו
videoId. היא מחזירה 302 ל-CDN הציבורי gv-vod-cdn.aliexpress-media.com (video/mp4). מקטע ה-u בנתיב
לא משנה (נבדק עם 0, 123 ו-id אמיתי - אותו קובץ); videoId שלא קיים = 404.

סדר המקורות: ה-play הציבורי, ואז הכתובת המקורית (למקרה שתחזור לעבוד). לכל מקור timeout התחברות
קצר (8 שניות), כדי שמקור מת לא יתקע את הריצה, ומעבר למקור הבא.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

log = logging.getLogger(__name__)

CONNECT_TIMEOUT = 8      # שניות עד שהחיבור נפתח (מקור מת נכשל מהר)
READ_TIMEOUT = 30        # שניות בין חלקים של הקובץ
PLAY_URL = "https://video.aliexpress-media.com/play/u/ae_sg_item/0/p/1/e/6/t/10301/{video_id}.mp4"
INTERNAL_HOST = "video-offline-sg.aliexpress-media.com"
# סרטון מוכר ידוע ל-/check (כתובת בדיוק כמו מה-API, 6.6MB, 33 שניות) - בודק את כל המסלול
KNOWN_VIDEO = ("https://video-offline-sg.aliexpress-media.com/internalPullVideo"
               "?appKey=ae_sg@aefeedsg&videoId=4000102026154")


def video_id(url: str) -> str:
    """ה-videoId מכתובת internalPullVideo ("" אם אין)."""
    parsed = urlparse(url or "")
    if "internalpullvideo" not in parsed.path.lower():
        return ""
    found = parse_qs(parsed.query).get("videoId") or [""]
    value = found[0].strip()
    return value if value.isdigit() else ""


def sources(url: str) -> list[str]:
    """הכתובות לנסות, לפי הסדר. internalPullVideo -> ה-play הציבורי ואז המקורית; אחרת רק המקורית."""
    if not url:
        return []
    vid = video_id(url)
    if not vid:
        return [url]
    return [PLAY_URL.format(video_id=vid), url]


def public_url(url: str) -> str:
    """הכתובת הציבורית (לאתר / לצפייה): הראשונה ברשימת המקורות."""
    found = sources(url)
    return found[0] if found else ""


@dataclass
class Fetch:
    path: Path | None = None
    used: str = ""                                   # המקור שהצליח
    errors: list[tuple[str, str]] = field(default_factory=list)   # (host, שגיאה) לכל מקור שנכשל
    seconds: float = 0.0
    size: int = 0

    @property
    def timed_out(self) -> bool:
        return any("timeout" in err.lower() for _, err in self.errors)


def _error_text(exc: Exception) -> str:
    """שגיאה קצרה בלי הכתובת המלאה (שם הסוג, ו-HTTP status אם יש)."""
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f"HTTP {exc.response.status_code}"
    if isinstance(exc, (requests.ConnectTimeout, requests.ReadTimeout, requests.Timeout)):
        return f"timeout ({type(exc).__name__})"
    return type(exc).__name__


def _get(url: str, dest: Path, limit: int, session, timeout: tuple[float, float]) -> int:
    size = 0
    with session.get(url, timeout=timeout, stream=True) as resp:
        resp.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in resp.iter_content(64 * 1024):
                size += len(chunk)
                if size > limit:
                    raise ValueError(f"קובץ גדול מ-{limit // (1024 * 1024)}MB")
                f.write(chunk)
    if size == 0:
        raise ValueError("קובץ ריק")
    return size


def fetch(url: str, dest: Path, limit: int, session=None, connect_timeout: float = CONNECT_TIMEOUT,
          read_timeout: float = READ_TIMEOUT) -> Fetch:
    """מוריד מהמקור הראשון שעובד. נכשל = path None, ולכל מקור השגיאה שלו."""
    session = session or requests
    result = Fetch()
    started = time.monotonic()
    for source in sources(url):
        host = urlparse(source).netloc
        try:
            result.size = _get(source, dest, limit, session, (connect_timeout, read_timeout))
        except Exception as exc:   # noqa: BLE001 - כל כשל = המקור הבא
            dest.unlink(missing_ok=True)
            result.errors.append((host, _error_text(exc) if not isinstance(exc, ValueError) else str(exc)))
            log.info("סרטון מוכר: %s נכשל (%s) - מנסים את המקור הבא", host, result.errors[-1][1])
            continue
        result.path, result.used = dest, source
        break
    result.seconds = round(time.monotonic() - started, 1)
    if result.path is None and result.errors:
        log.warning("סרטון מוכר לא ירד: %s", " · ".join(f"{h}: {e}" for h, e in result.errors))
    return result


def download(url: str, dest: Path, limit: int, session=None) -> Path | None:
    """כמו video._download, עם המקורות החלופיים. None = לא ירד מאף מקור."""
    return fetch(url, dest, limit, session).path


def probe(folder: Path, session=None, url: str = KNOWN_VIDEO) -> Fetch:
    """ל-/check: מוריד את הסרטון הידוע לתיקייה זמנית ומוחק אותו."""
    from src.content.video import MAX_VIDEO_BYTES
    folder.mkdir(parents=True, exist_ok=True)
    dest = folder / "seller_video_check.mp4"
    try:
        return fetch(url, dest, MAX_VIDEO_BYTES, session)
    finally:
        dest.unlink(missing_ok=True)


@dataclass
class VideoStats:
    """לכל ריצה: כמה מועמדים עם סרטון, כמה נבדקו, כמה ירדו (או כבר היו ב-cache) וכמה נכשלו."""
    with_video: int = 0
    checked: int = 0
    downloaded: int = 0
    cached: int = 0
    failed: int = 0

    def line(self) -> str:
        return (f"וידאו מוכרים: {self.with_video} מועמדים עם וידאו · נבדקו {self.checked} · "
                f"הורדו {self.downloaded} · מה-cache {self.cached} · נכשלו {self.failed}")
