"""תנועת הפה בקליפ של נועה, ומדד הסנכרון פה-קול אחרי lip-sync.

פתיחת הפה לכל פריים = המרחק בין השפתיים הפנימיות (נקודות 13, 14 של face mesh) חלקי רוחב הפה
(61, 291). מעטפת הקול = RMS של האודיו בחלונות באורך פריים. מדד הסנכרון = קורלציית פירסון בין
השתיים, הטובה ביותר בהזזה של עד MAX_LAG פריימים (lip-sync לא תמיד מיושר לפריים).

כיול (19.12.2026, שלושה קליפים מאותו קליפ ספרייה): המסננת - נראה מושלם - 0.36; האספרסו
והביצים - הפה זז אבל לא בצורת המילים - 0.01 ו-0.17. SYNC_MIN = 0.25 ביניהם.

המדידה (mediapipe face landmarker + OpenCV) רצה רק במחשב הפיתוח / ה-lab. בלי הספריות או בלי
המודל - None (לא נמדד), והשער לא חוסם. החישובים עצמם (corr, envelope, motion) טהורים.
"""

from __future__ import annotations

import logging
import subprocess
from array import array
from pathlib import Path

log = logging.getLogger(__name__)

LIPS = (13, 14)            # שפה עליונה / תחתונה פנימית
CORNERS = (61, 291)        # פינות הפה
OPEN = 0.12                # פתיחה (ביחס לרוחב הפה) מעליה הפה "פתוח"
MAX_LAG = 2                # פריימים
SYNC_MIN = 0.25            # מתחת לזה - lip-sync חלש (הפה לא בצורת המילים)
MODEL = Path("output/models/face_landmarker.task")


def opening(lm, w: int, h: int) -> float:
    """פתיחת הפה (0 = סגור) מנקודות ה-landmarks של פריים אחד."""
    def pt(i):
        return lm[i].x * w, lm[i].y * h

    def dist(a, b):
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
    width = dist(pt(CORNERS[0]), pt(CORNERS[1]))
    return dist(pt(LIPS[0]), pt(LIPS[1])) / width if width else 0.0


def motion(values: list[float | None]) -> tuple[float, float]:
    """(תנועה ממוצעת בין פריימים, חלק הפריימים עם פה פתוח). בלי ערכים - (0, 0)."""
    vals = [v for v in values if v is not None]
    if len(vals) < 2:
        return 0.0, 0.0
    moves = sum(abs(b - a) for a, b in zip(vals, vals[1:])) / (len(vals) - 1)
    return moves, sum(v > OPEN for v in vals) / len(vals)


def _pearson(x: list[float], y: list[float]) -> float | None:
    n = len(x)
    if n < 8:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sx = sum((a - mx) ** 2 for a in x) ** 0.5
    sy = sum((b - my) ** 2 for b in y) ** 0.5
    if not sx or not sy:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def sync_corr(mouth: list[float | None], envelope: list[float], max_lag: int = MAX_LAG) -> float | None:
    """הקורלציה הטובה ביותר בין פתיחת הפה למעטפת הקול, בהזזה של עד max_lag פריימים
    (חיובי = הפה מאחר אחרי הקול). None = אין מספיק נתונים."""
    best = None
    for lag in range(-max_lag, max_lag + 1):
        pairs = [(mouth[i + lag], envelope[i]) for i in range(len(envelope))
                 if 0 <= i + lag < len(mouth) and mouth[i + lag] is not None]
        if not pairs:
            continue
        c = _pearson([p[0] for p in pairs], [p[1] for p in pairs])
        if c is not None and (best is None or c > best):
            best = c
    return None if best is None else round(best, 3)


def envelope(audio: Path, fps: float, frames: int, ffmpeg: str = "ffmpeg") -> list[float]:
    """RMS של האודיו לכל פריים (מונו, 16kHz)."""
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "16000",
                          "-f", "s16le", "-"], capture_output=True, check=True, timeout=60).stdout
    samples = array("h")
    samples.frombytes(raw[:len(raw) // 2 * 2])
    hop = 16000 / fps
    out = []
    for i in range(frames):
        chunk = samples[int(i * hop):int((i + 1) * hop)]
        out.append((sum(s * s for s in chunk) / len(chunk)) ** 0.5 / 32768 if len(chunk) else 0.0)
    return out


def available(model: Path = MODEL) -> bool:
    try:
        import cv2  # noqa: F401
        import mediapipe  # noqa: F401
    except ImportError:
        return False
    return Path(model).is_file()


def measure(video: Path, model: Path = MODEL) -> tuple[list[float | None], float]:
    """פתיחת הפה לכל פריים (None = לא נמצאו פנים) וה-fps של הקליפ."""
    import cv2
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    options = vision.FaceLandmarkerOptions(base_options=BaseOptions(model_asset_path=str(model)),
                                           running_mode=vision.RunningMode.VIDEO, num_faces=1)
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    values: list[float | None] = []
    with vision.FaceLandmarker.create_from_options(options) as marker:
        n = 0
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            h, w = bgr.shape[:2]
            image = mp.Image(image_format=mp.ImageFormat.SRGB, data=cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            found = marker.detect_for_video(image, int(n * 1000 / fps))
            values.append(round(opening(found.face_landmarks[0], w, h), 4) if found.face_landmarks else None)
            n += 1
    cap.release()
    return values, fps


def sync_score(video: Path, audio: Path, ffmpeg: str = "ffmpeg", model: Path = MODEL) -> float | None:
    """מדד הסנכרון פה-קול של קליפ אחרי lip-sync. None = לא נמדד (אין mediapipe / מודל, או כשל)."""
    if not available(model):
        return None
    try:
        mouth, fps = measure(video, model)
        return sync_corr(mouth, envelope(audio, fps, len(mouth), ffmpeg))
    except Exception as exc:   # מדידה שנכשלה לא עוצרת את הריל
        log.warning("מדידת הסנכרון נכשלה: %s", type(exc).__name__)
        return None
