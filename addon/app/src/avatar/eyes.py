"""עיניים פקוחות בקליפ מדבר: Eye Aspect Ratio (EAR) לכל פריים ובחירת חלון בלי עיניים עצומות.

Veo נוטה "לשחק" אנחה עם עיניים עצומות, בעיקר בהתחלה. מכל קליפ של 4 שניות בוחרים את החלון באורך
ה-hook עם הכי מעט פריימים של עיניים עצומות, ומבין החלונות שעוברים - זה שהפה בו הכי שקט (סגור / לא זז):
פה שזז בעצמו בקליפ הבסיס "נלחם" ב-lip-sync (נמדד 19.12.2026, src/avatar/mouth.py). חלון נפסל אם יש בו עיניים עצומות ברצף יותר מ-0.15s,
או יותר מ-10% מהפריימים עצומים, או זהות (חציון SFace מול הקנונית) מתחת ל-0.75. תמיד מדלגים על
0.5 השניות הראשונות.

המדידה (Face Mesh V2 ב-ONNX דרך onnxruntime + YuNet, src/avatar/landmarks.py) רצה רק במחשב הפיתוח;
בחירת החלון עצמה היא פונקציה טהורה. אם אי אפשר למדוד (ספרייה / מודל חסרים, קליפ שלא נקרא) - measure
זורק LandmarkError, ואף פעם לא מחזיר "עבר": סקריפטים שבונים ספרייה עוצרים עם שגיאה ברורה.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# נקודות העין ב-face mesh (478 נקודות, אותו מספור כמו mediapipe): פינה, עליון, עליון, פינה, תחתון, תחתון
RIGHT_EYE = (33, 160, 158, 133, 153, 144)
LEFT_EYE = (362, 385, 387, 263, 373, 380)

# מתחת לזה העין נחשבת עצומה. 0.18 כויל עם mediapipe; עם ה-ONNX (חיתוך קצת אחר) ה-EAR יוצא מעט גבוה יותר.
# 0.22 כויל 26.12.2026 על 5 קליפי ה-v2 שנמדדו ב-mediapipe: אותן הכרעות בכל החלונות, ובכל קליפ לפחות
# אותו חלק של פריימים "עצומים" (אף פעם לא מקל יותר). ב-0.23 כבר נפסל i2v_2 שאושר.
CLOSED_EAR = 0.22
MAX_CLOSED_RUN = 0.15      # שניות ברצף
MAX_CLOSED_SHARE = 0.10    # חלק מהפריימים בחלון
MIN_IDENTITY = 0.75        # חציון הזהות בחלון מול noa_canonical
SKIP_START = 0.5           # תמיד מדלגים על ההתחלה


def ear(points) -> float:
    """Eye Aspect Ratio לעין אחת: (|p2-p6| + |p3-p5|) / (2|p1-p4|)."""
    def dist(a, b):
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
    p1, p2, p3, p4, p5, p6 = points
    width = dist(p1, p4)
    return (dist(p2, p6) + dist(p3, p5)) / (2 * width) if width else 0.0


@dataclass
class Frame:
    t: float
    ear: float | None            # None = לא נמצאו פנים
    identity: float | None = None
    mouth: float | None = None   # פתיחת הפה (src/avatar/mouth.py), None = לא נמדד

    @property
    def closed(self) -> bool:
        return self.ear is None or self.ear < CLOSED_EAR


@dataclass
class Window:
    start: float
    end: float
    closed_share: float
    closed_run: float
    identity: float
    identity_min: float
    reasons: list[str] = field(default_factory=list)
    mouth_motion: float = 0.0    # תנועת הפה הממוצעת בין פריימים
    mouth_open: float = 0.0      # חלק הפריימים עם פה פתוח

    @property
    def ok(self) -> bool:
        return not self.reasons


def _run_seconds(frames: list[Frame], fps: float) -> float:
    longest = run = 0
    for f in frames:
        run = run + 1 if f.closed else 0
        longest = max(longest, run)
    return longest / fps


def judge(frames: list[Frame], fps: float, start: float, end: float) -> Window:
    """מדדי החלון [start, end) ורשימת הסיבות לפסילה (ריקה = עובר)."""
    import statistics
    inside = [f for f in frames if start - 1e-6 <= f.t < end - 1e-6]
    if not inside:
        return Window(start, end, 1.0, end - start, 0.0, 0.0, ["אין פריימים"])
    share = sum(f.closed for f in inside) / len(inside)
    run = _run_seconds(inside, fps)
    ids = [f.identity for f in inside if f.identity is not None]
    idn = statistics.median(ids) if ids else 0.0
    reasons = []
    if run > MAX_CLOSED_RUN + 1e-6:
        reasons.append(f"עיניים עצומות {run:.2f}s ברצף")
    if share > MAX_CLOSED_SHARE + 1e-6:
        reasons.append(f"{share:.0%} מהפריימים עם עיניים עצומות")
    if idn < MIN_IDENTITY:
        reasons.append(f"זהות {idn:.2f} מתחת ל-{MIN_IDENTITY}")
    from src.avatar.mouth import motion
    moves, opened = motion([f.mouth for f in inside])
    return Window(round(start, 3), round(end, 3), round(share, 3), round(run, 3), round(idn, 3),
                  round(min(ids), 3) if ids else 0.0, reasons, round(moves, 4), round(opened, 3))


def best_window(frames: list[Frame], fps: float, length: float, duration: float) -> Window | None:
    """החלון שעובר (עיניים + זהות) עם הפה הכי שקט: הכי מעט תנועת פה, ואז הכי מעט פה פתוח. אחר כך
    הכי מעט פריימים עצומים, זהות גבוהה, ומוקדם יותר. בלי מדידת פה - כמו קודם (עיניים, זהות, מוקדם).

    מחזיר את החלון הכי טוב גם אם נפסל (window.reasons מסביר למה); None אם הקליפ קצר מדי.
    """
    step = 1 / fps
    last = duration - length
    if last < SKIP_START - 1e-6:
        return None
    best = None
    start = SKIP_START
    while start <= last + 1e-6:
        w = judge(frames, fps, start, start + length)
        key = (not w.ok, round(w.mouth_motion, 3), round(w.mouth_open, 2), w.closed_share, w.closed_run,
               -w.identity, w.start)
        if best is None or key < best[0]:
            best = (key, w)
        start += step
    return best[1]


def measure(video: Path, mesh=None, matcher=None, identity_every: int = 3) -> tuple[list[Frame], float]:
    """EAR לכל פריים של הקליפ (ממוצע שתי העיניים), וזהות SFace כל identity_every פריימים.

    mesh = landmarks.FaceMesh (נוצר כאן אם לא הועבר). זורק LandmarkError אם אי אפשר למדוד."""
    from src.avatar.landmarks import FaceMesh, LandmarkError

    mesh = mesh or FaceMesh()             # בלי OpenCV / onnxruntime / מודל - LandmarkError עם הסיבה
    import cv2

    from src.avatar.mouth import opening

    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise LandmarkError(f"בדיקת העיניים: לא הצלחתי לפתוח את {Path(video).name}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    frames: list[Frame] = []
    try:
        n = 0
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            h, w = bgr.shape[:2]
            lm = mesh.detect(bgr)
            value = mouth = None
            if lm:
                pts = lambda idx: [(lm[i].x * w, lm[i].y * h) for i in idx]  # noqa: E731
                value = round((ear(pts(RIGHT_EYE)) + ear(pts(LEFT_EYE))) / 2, 4)
                mouth = round(opening(lm, w, h), 4)
            score = None
            if matcher is not None and n % identity_every == 0:
                score = matcher.score(bgr)
                score = None if score is None else round(score, 3)
            frames.append(Frame(round(n / fps, 4), value, score, mouth))
            n += 1
    finally:
        cap.release()
    if not frames:
        raise LandmarkError(f"בדיקת העיניים: אין פריימים ב-{Path(video).name}")
    return frames, fps


def check_clip(video: Path, mesh=None, matcher=None) -> Window:
    """כל הקליפ (אחרי SKIP_START) כחלון אחד, לקליפים שנכנסים לספרייה בשלמותם. זורק LandmarkError."""
    frames, fps = measure(video, mesh, matcher)
    if matcher is None:            # בלי מדידת זהות כאן (נבדקה בנפרד) - לא נפסל על זהות
        frames = [Frame(f.t, f.ear, 1.0, f.mouth) for f in frames]
    return judge(frames, fps, SKIP_START, len(frames) / fps)
