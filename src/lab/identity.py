"""בדיקת זהות לקליפים של נועה: הפנים בפריימים מול תמונת הבסיס (OpenCV YuNet + SFace).

- YuNet (assets/models, כבר בפרויקט) מוצא את הפנים ונקודות הציון; SFace מיישר ומחשב embedding.
- דמיון cosine בין כל פריים לתמונת הבסיס. הקליפ עובר אם ברוב הפריימים יש פנים, והחציון מעל הסף.
- מודל SFace (opencv_zoo, Apache-2.0, ~37MB) לא נכנס ל-git ול-add-on: יורד בפעם הראשונה
  ל-output/models/ ונבדק מול SHA-256 קבוע. זה כלי מקומי (ל-Alpine ב-Pi אין OpenCV).
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

SFACE_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/"
             "face_recognition_sface_2021dec.onnx")
SFACE_SHA256 = "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79"
SFACE_PATH = Path("output/models/face_recognition_sface_2021dec.onnx")


class IdentityError(RuntimeError):
    pass


@dataclass
class IdentityResult:
    ok: bool
    median: float = 0.0
    lowest: float = 0.0
    faces: int = 0               # בכמה פריימים נמצאו פנים
    frames: int = 0
    scores: list[float] = field(default_factory=list)
    reason: str = ""

    def text(self) -> str:
        if not self.frames:
            return f"בדיקת זהות: {self.reason}"
        verdict = "עברה" if self.ok else "נכשלה"
        return (f"בדיקת זהות {verdict}: דמיון {self.median:.2f} (חציון, הנמוך {self.lowest:.2f}), "
                f"פנים ב-{self.faces}/{self.frames} פריימים" + (f" - {self.reason}" if self.reason else ""))


def ensure_model(path: Path = SFACE_PATH, session=None) -> Path:
    """המודל של SFace: מהדיסק, או הורדה חד-פעמית עם בדיקת SHA-256."""
    path = Path(path)
    if path.exists() and _sha256(path) == SFACE_SHA256:
        return path
    import requests
    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("מוריד את מודל SFace לבדיקת הזהות (~37MB)")
    tmp = path.with_suffix(".part")
    try:
        with (session or requests).get(SFACE_URL, timeout=300, stream=True) as resp:
            resp.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(1 << 20):
                    f.write(chunk)
    except requests.RequestException as exc:
        tmp.unlink(missing_ok=True)
        raise IdentityError(f"הורדת SFace נכשלה ({type(exc).__name__})") from None
    if _sha256(tmp) != SFACE_SHA256:
        tmp.unlink(missing_ok=True)
        raise IdentityError("קובץ SFace שהורד לא תואם ל-SHA-256 הצפוי")
    tmp.replace(path)
    return path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


class FaceMatcher:
    """embedding של תמונת הבסיס, והשוואה של פריימים אליה."""

    def __init__(self, reference: Path, model: Path | None = None):
        try:
            import cv2
        except ImportError:
            raise IdentityError("אין OpenCV (opencv-python) - בדיקת הזהות לא זמינה") from None
        from src.content.faces import MODEL as YUNET
        if not hasattr(cv2, "FaceRecognizerSF") or not YUNET.exists():
            raise IdentityError("חסר YuNet / FaceRecognizerSF ב-OpenCV")
        self.cv2 = cv2
        self.detector = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), 0.7)
        self.recognizer = cv2.FaceRecognizerSF.create(str(model or ensure_model()), "")
        image = cv2.imread(str(reference))
        self.reference = self.feature(image) if image is not None else None
        if self.reference is None:
            raise IdentityError(f"לא נמצאו פנים בתמונת הבסיס: {reference}")

    def feature(self, image):
        """embedding של הפנים הגדולות בתמונה (מערך BGR), או None."""
        h, w = image.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(image)
        if faces is None or len(faces) == 0:
            return None
        face = max(faces, key=lambda f: float(f[2]) * float(f[3]))
        aligned = self.recognizer.alignCrop(image, face)
        return self.recognizer.feature(aligned)

    def score(self, image) -> float | None:
        feat = self.feature(image)
        if feat is None:
            return None
        return float(self.recognizer.match(self.reference, feat, self.cv2.FaceRecognizerSF_FR_COSINE))


def judge(scores: list[float | None], threshold: float, min_face_share: float = 0.5) -> IdentityResult:
    """ההחלטה מתוך הציונים לכל פריים (None = לא נמצאו פנים)."""
    found = sorted(s for s in scores if s is not None)
    result = IdentityResult(ok=False, faces=len(found), frames=len(scores), scores=[round(s, 3) for s in found])
    if not scores:
        result.reason = "לא חולצו פריימים"
        return result
    if len(found) < max(1, min_face_share * len(scores)):
        result.reason = "בפחות ממחצית הפריימים נמצאו פנים"
        if not found:
            return result
    mid = len(found) // 2
    result.median = round(found[mid] if len(found) % 2 else (found[mid - 1] + found[mid]) / 2, 3)
    result.lowest = round(found[0], 3)
    if result.median < threshold:
        result.reason = f"מתחת לסף {threshold:g}"
    result.ok = not result.reason
    return result


def check_clip(video: Path, matcher: FaceMatcher, threshold: float, frames: int = 8,
               ffmpeg: str = "ffmpeg") -> IdentityResult:
    """frames פריימים לאורך הקליפ, ציון לכל אחד, והחלטה."""
    from src.lab.report import _probe, frame_times
    binary = shutil.which(ffmpeg) or ffmpeg
    times = frame_times(_probe(Path(video), binary), frames)
    scores: list[float | None] = []
    with tempfile.TemporaryDirectory(prefix="identity_") as tmp:
        for i, t in enumerate(times):
            out = Path(tmp) / f"f{i}.png"
            subprocess.run([binary, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                            str(out)], capture_output=True)
            image = matcher.cv2.imread(str(out)) if out.exists() else None
            if image is not None:
                scores.append(matcher.score(image))
    return judge(scores, threshold)
