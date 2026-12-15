"""זיהוי פנים בפריימים (OpenCV YuNet), לפריסת הכתוביות ולבדיקה הוויזואלית.

- המודל: assets/models/face_detection_yunet_2023mar.onnx (opencv_zoo, MIT).
- OpenCV הוא תלות אופציונלית: אין לו גרסה ל-Alpine (ה-add-on על ה-Pi). בלעדיו available() = False,
  והבדיקה הוויזואלית נשענת על מיקום הפנים של נועה שנשמר ב-YAML של קליפ התגובה
  (scripts/annotate_faces.py, פעם אחת לכל קליפ) ועל בדיקת Claude vision.
- מלבן = (x0, y0, x1, y1) בפיקסלים של הפריים.
"""

from __future__ import annotations

import logging
from pathlib import Path

log = logging.getLogger(__name__)

MODEL = Path(__file__).resolve().parents[2] / "assets" / "models" / "face_detection_yunet_2023mar.onnx"
MIN_SCORE = 0.7

_detector = None
_checked = False


def _cv2():
    try:
        import cv2
    except ImportError:
        return None
    return cv2 if hasattr(cv2, "FaceDetectorYN") else None


def available() -> bool:
    return _cv2() is not None and MODEL.exists()


def detect(image, min_score: float = MIN_SCORE) -> list[tuple[int, int, int, int]]:
    """פנים בתמונה (נתיב או מערך BGR של OpenCV). בלי OpenCV - רשימה ריקה."""
    global _detector, _checked
    cv2 = _cv2()
    if cv2 is None or not MODEL.exists():
        if not _checked:
            log.info("זיהוי פנים לא זמין (אין OpenCV / מודל) - נשענים על מיקום הפנים מה-YAML")
            _checked = True
        return []
    frame = cv2.imread(str(image)) if isinstance(image, (str, Path)) else image
    if frame is None:
        return []
    h, w = frame.shape[:2]
    if _detector is None:
        _detector = cv2.FaceDetectorYN.create(str(MODEL), "", (w, h), min_score)
    _detector.setInputSize((w, h))
    _detector.setScoreThreshold(min_score)
    _, faces = _detector.detect(frame)
    boxes = []
    for face in faces if faces is not None else []:
        x, y, fw, fh = (int(round(float(v))) for v in face[:4])
        boxes.append((max(0, x), max(0, y), min(w, x + fw), min(h, y + fh)))
    return boxes


def union(boxes: list) -> tuple[int, int, int, int] | None:
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def overlap(a, b) -> int:
    """שטח החפיפה בין שני מלבנים (0 = לא חופפים)."""
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)
