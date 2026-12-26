"""נקודות face mesh (478) בלי mediapipe: YuNet (OpenCV) מוצא את הפנים, Face Mesh V2 ב-ONNX (onnxruntime) מוצא את הנקודות.

למה: ב-Windows, Smart App Control חוסם את libmediapipe.dll (לא חתום). זה אותו מודל של mediapipe
(Face Landmarks Detector, Face Mesh V2, Apache-2.0) בהמרה ל-ONNX, ולכן המספור של הנקודות זהה
(העיניים ב-src/avatar/eyes.py, הפה ב-src/avatar/mouth.py) והכיול (EAR < 0.18) נשאר.

כמו ב-mediapipe: ריבוע סביב הפנים, פי 1.5 מהגודל של YuNet, מסובב כך שקו העיניים אופקי, מוקטן ל-256x256.
אחר כך סבב שני: הריבוע מחושב מחדש מהנקודות עצמן (כמו ה-tracking של mediapipe), כדי שהחיתוך יהיה יציב.

המודל (~4.9MB) לא נכנס ל-git ול-add-on: יורד פעם אחת ל-output/models/ ונבדק מול SHA-256 קבוע
(כמו SFace). קובץ שלא תואם = שגיאה, אף פעם לא מודל אחר. רץ רק במחשב הפיתוח / ה-lab (ב-Pi אין OpenCV).
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import NamedTuple

log = logging.getLogger(__name__)

# commit קבוע ב-Hugging Face, כדי שהקובץ לא ישתנה מתחתינו
MODEL_URL = ("https://huggingface.co/fernandotonon/QtMeshEditor-facemesh-onnx/resolve/"
             "32714088ed9830a98df6ee653ad406a3b83ef014/face_landmarks.onnx")
MODEL_SHA256 = "d16e5a55e6a480284d468ee32469692464049518c311662ab3956681de31e3e9"
MODEL_PATH = Path("output/models/face_mesh_v2.onnx")
YUNET = Path(__file__).resolve().parents[2] / "assets/models/face_detection_yunet_2023mar.onnx"

SIZE = 256            # הקלט של המודל
SCALE = 1.5           # כמה מסביב לפנים נכנס לחיתוך (כמו mediapipe)
MIN_PRESENCE = 0.5    # מתחת לזה המודל אומר שאין פנים בחיתוך
MIN_DETECTION = 0.7   # הסף של YuNet


class LandmarkError(RuntimeError):
    pass


class Point(NamedTuple):
    """נקודה כשבר מהפריים (כמו ב-mediapipe: x, y בין 0 ל-1)."""
    x: float
    y: float


def ensure_model(path: Path = MODEL_PATH, session=None) -> Path:
    """המודל: מהדיסק, או הורדה חד-פעמית עם בדיקת SHA-256."""
    from src.avatar.identity import _sha256
    path = Path(path)
    if path.exists() and _sha256(path) == MODEL_SHA256:
        return path
    import requests
    path.parent.mkdir(parents=True, exist_ok=True)
    log.info("מוריד את מודל Face Mesh V2 (ONNX, ~4.9MB) לבדיקת העיניים")
    tmp = path.with_suffix(".part")
    try:
        with (session or requests).get(MODEL_URL, timeout=300, stream=True) as resp:
            resp.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in resp.iter_content(1 << 20):
                    f.write(chunk)
    except requests.RequestException as exc:
        tmp.unlink(missing_ok=True)
        raise LandmarkError(f"הורדת מודל Face Mesh נכשלה ({type(exc).__name__})") from None
    if _sha256(tmp) != MODEL_SHA256:
        tmp.unlink(missing_ok=True)
        raise LandmarkError("קובץ Face Mesh שהורד לא תואם ל-SHA-256 הצפוי")
    tmp.replace(path)
    return path


def missing(path: Path = MODEL_PATH) -> str:
    """למה אי אפשר למדוד ("" = אפשר): ספרייה חסרה, או מודל חסר / לא תואם ל-SHA-256."""
    for name in ("cv2", "numpy", "onnxruntime"):
        try:
            __import__(name)
        except Exception as exc:          # גם DLL שנחסם (OSError), לא רק ImportError
            return f"{name} לא נטען ({type(exc).__name__})"
    import cv2
    if not hasattr(cv2, "FaceDetectorYN"):
        return "חסר YuNet ב-OpenCV"
    if not YUNET.is_file():
        return f"חסר {YUNET.name}"
    from src.avatar.identity import _sha256
    path = Path(path)
    if not path.is_file():
        return f"חסר המודל {path} (scripts מורידים אותו עם landmarks.ensure_model)"
    if _sha256(path) != MODEL_SHA256:
        return f"{path.name} לא תואם ל-SHA-256 הצפוי"
    return ""


def _crop_to_image(cx: float, cy: float, size: float, angle: float):
    """מטריצה 2x3 מנקודה בחיתוך (פיקסלים של 256) לנקודה בפריים."""
    import numpy as np
    k = size / SIZE
    c, s = math.cos(angle) * k, math.sin(angle) * k
    half = SIZE / 2
    return np.array([[c, -s, cx - c * half + s * half],
                     [s, c, cy - s * half - c * half]], dtype=np.float64)


class FaceMesh:
    """מוצא 478 נקודות בפריים אחד (BGR של OpenCV). None = לא נמצאו פנים."""

    def __init__(self, model: Path = MODEL_PATH):
        reason = missing(model)
        if reason:
            raise LandmarkError(f"בדיקת העיניים לא יכולה לרוץ: {reason}")
        import cv2
        import onnxruntime as ort
        self.session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        self.detector = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), MIN_DETECTION)

    def _run(self, rgb, cx: float, cy: float, size: float, angle: float):
        """נקודות (478x2, פיקסלים של הפריים) וההסתברות שיש פנים בחיתוך."""
        import cv2
        import numpy as np
        to_image = _crop_to_image(cx, cy, size, angle)
        crop = cv2.warpAffine(rgb, cv2.invertAffineTransform(to_image), (SIZE, SIZE),
                              flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
        batch = (crop.astype(np.float32) / 255.0)[None]
        mesh, presence = self.session.run(None, {self.input: batch})[:2]
        uv = mesh.reshape(-1, 3)[:, :2].astype(np.float64)
        points = uv @ to_image[:, :2].T + to_image[:, 2]
        return points, 1 / (1 + math.exp(-float(presence.ravel()[0])))

    def detect(self, bgr) -> list[Point] | None:
        import cv2
        h, w = bgr.shape[:2]
        self.detector.setInputSize((w, h))
        _, faces = self.detector.detect(bgr)
        if faces is None or not len(faces):
            return None
        face = max(faces, key=lambda f: f[2] * f[3])
        x, y, fw, fh = (float(v) for v in face[:4])
        # YuNet: עין ימין של הדמות (בצד שמאל של התמונה), ואז עין שמאל
        rx, ry, lx, ly = (float(v) for v in face[4:8])
        angle = math.atan2(ly - ry, lx - rx)
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        points, presence = self._run(rgb, x + fw / 2, y + fh / 2, max(fw, fh) * SCALE, angle)
        # סבב שני: ריבוע מהנקודות עצמן (פינות העיניים 33 / 263 לזווית), כמו ה-tracking של mediapipe
        ex, ey = points[263] - points[33]
        angle = math.atan2(ey, ex)
        lo, hi = points.min(axis=0), points.max(axis=0)
        center = (lo + hi) / 2
        points, presence = self._run(rgb, center[0], center[1], max(hi - lo) * SCALE, angle)
        if presence < MIN_PRESENCE:
            return None
        return [Point(px / w, py / h) for px, py in points]


def load(path: Path = MODEL_PATH) -> FaceMesh:
    """לסקריפטים שבונים ספרייה: מוריד את המודל אם צריך (עם SHA-256) וטוען. זורק LandmarkError עם סיבה ברורה."""
    try:
        ensure_model(path)
    except LandmarkError:
        raise
    except Exception as exc:
        raise LandmarkError(f"מודל Face Mesh לא זמין ({type(exc).__name__})") from None
    return FaceMesh(path)


STOP = "⛔ בדיקת העיניים לא יכולה לרוץ, עוצר: {reason}. אף קליפ לא עובר בלי בדיקת עיניים."
