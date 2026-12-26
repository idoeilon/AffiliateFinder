"""מעבדה בלבד (feature/greenscreen): חיתוך של נועה מהרקע (portrait matting) עם MODNet ב-ONNX.

המודל: Xenova/modnet (Apache-2.0), commit מקובע ו-SHA-256 שנבדק בכל טעינה - קובץ אחר = עוצרים.
onnxruntime / numpy / cv2 - רק במחשב הפיתוח, נטענים בתוך הפונקציות (לא על ה-Pi).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

MODEL_PATH = Path("output/models/modnet.onnx")
COMMIT = "fa2fa546052fba4c08921230a26cc69a333fca12"
URL = f"https://huggingface.co/Xenova/modnet/resolve/{COMMIT}/onnx/model.onnx"
SHA256 = "07c308cf0fc7e6e8b2065a12ed7fc07e1de8febb7dc7839d7b7f15dd66584df9"


class MattingError(RuntimeError):
    pass


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ensure_model(path: Path = MODEL_PATH, session=None) -> Path:
    """מוריד פעם אחת ובודק SHA-256. לא תואם = הקובץ נמחק ו-MattingError."""
    if not path.exists():
        import requests
        http = session or requests
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        try:
            r = http.get(URL, timeout=120)
            r.raise_for_status()
            tmp.write_bytes(r.content)
        except Exception as exc:   # noqa: BLE001
            tmp.unlink(missing_ok=True)
            raise MattingError(f"הורדת MODNet נכשלה ({type(exc).__name__})") from None
        tmp.replace(path)
    digest = _sha256(path)
    if digest != SHA256:
        path.unlink(missing_ok=True)
        raise MattingError(f"SHA-256 של MODNet לא תואם ({digest[:12]}…) - הקובץ נמחק")
    return path


class Matter:
    """alpha(rgb) -> מפת שקיפות 0-1 בגודל התמונה. smooth = ערבוב עם הפריים הקודם (פחות הבהוב)."""

    def __init__(self, path: Path = MODEL_PATH, smooth: float = 0.3):
        import onnxruntime as ort
        self.session = ort.InferenceSession(str(ensure_model(path)), providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        self.smooth = smooth
        self.prev = None

    def alpha(self, rgb):
        import cv2
        import numpy as np
        h, w = rgb.shape[:2]
        scale = 512 / max(h, w)
        sh, sw = max(32, round(h * scale / 32) * 32), max(32, round(w * scale / 32) * 32)
        x = cv2.resize(rgb, (sw, sh), interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
        x = ((x - 0.5) / 0.5).transpose(2, 0, 1)[None]
        out = self.session.run(None, {self.input: x})[0][0, 0]
        a = cv2.resize(out, (w, h), interpolation=cv2.INTER_LINEAR).clip(0, 1)
        if self.prev is not None and self.smooth > 0:
            a = (1 - self.smooth) * a + self.smooth * self.prev
        self.prev = a
        return a
