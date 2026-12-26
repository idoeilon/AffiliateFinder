"""בדיקת העיניים בלי mediapipe (src/avatar/landmarks.py): Face Mesh V2 ב-ONNX, fail closed."""

import sys
from pathlib import Path

import pytest

from src.avatar import eyes, landmarks
from src.avatar.eyes import Frame

ROOT = Path(__file__).resolve().parent.parent


class FakeResponse:
    def __init__(self, body: bytes):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def raise_for_status(self):
        pass

    def iter_content(self, size):
        yield self.body


class FakeSession:
    def __init__(self, body: bytes):
        self.body, self.urls = body, []

    def get(self, url, **kw):
        self.urls.append(url)
        return FakeResponse(self.body)


def test_download_with_wrong_hash_is_refused(tmp_path):
    path = tmp_path / "face_mesh_v2.onnx"
    session = FakeSession(b"not the model")
    with pytest.raises(landmarks.LandmarkError, match="SHA-256"):
        landmarks.ensure_model(path, session)
    assert not path.exists() and not path.with_suffix(".part").exists()
    assert session.urls == [landmarks.MODEL_URL] and "/resolve/" in landmarks.MODEL_URL   # commit קבוע


def test_wrong_model_file_cannot_measure(tmp_path):
    path = tmp_path / "face_mesh_v2.onnx"
    path.write_bytes(b"something else")
    assert "SHA-256" in landmarks.missing(path)
    with pytest.raises(landmarks.LandmarkError, match="SHA-256"):
        landmarks.FaceMesh(path)


def test_missing_model_explains(tmp_path):
    assert "חסר המודל" in landmarks.missing(tmp_path / "none.onnx")


def test_no_face_counts_as_closed():
    """פריים בלי פנים = עיניים עצומות: קליפ שלא נמדד לא עובר."""
    frames = [Frame(n / 24, None, 1.0) for n in range(96)]
    assert not eyes.judge(frames, 24, 0.5, 4.0).ok


def test_check_clip_rejects_sigh(monkeypatch, tmp_path):
    frames = [Frame(n / 24, 0.05 if 1.0 <= n / 24 < 1.5 else 0.3) for n in range(96)]
    monkeypatch.setattr(eyes, "measure", lambda video, mesh=None, matcher=None: (frames, 24.0))
    w = eyes.check_clip(tmp_path / "c.mp4", mesh=object())
    assert not w.ok and any("ברצף" in r for r in w.reasons)


def test_library_script_stops_before_paying(monkeypatch):
    """make_talk_library: בלי בדיקת עיניים - עוצרים לפני fal, עם קוד 2 והודעה ברורה."""
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_talk_library as mtl

    def blocked():
        raise landmarks.LandmarkError("בדיקת העיניים לא יכולה לרוץ: onnxruntime לא נטען (OSError)")
    called = []
    monkeypatch.setattr(mtl.landmarks, "load", blocked)
    monkeypatch.setattr(mtl, "fal_client", lambda: called.append("fal"))
    monkeypatch.setattr(mtl, "NEUTRAL", ROOT / "assets/avatar/noa_canonical.png")   # קיים
    with pytest.raises(landmarks.LandmarkError):
        mtl.make_library(1.0)
    with pytest.raises(landmarks.LandmarkError):
        mtl.make_reaction(1.0)
    assert called == []
    assert "אף קליפ לא עובר" in landmarks.STOP.format(reason="x")


@pytest.mark.skipif(landmarks.missing() != "", reason="אין OpenCV / onnxruntime / מודל במחשב הזה")
def test_real_model_matches_the_approved_library_clip():
    """talk_problem_1 (אושר עם mediapipe): ב-talk_library.yaml - "מצמוץ טבעי 0.21s ב-2.05s, hook עד 2.05s נקי".
    ה-ONNX רואה בדיוק את זה: עד 2.0s נקי, וכל הקליפ נפסל על הרצף של 0.21s."""
    frames, fps = eyes.measure(ROOT / "assets/avatar/talk_library/talk_problem_1.mp4")
    frames = [Frame(f.t, f.ear, 1.0) for f in frames]
    assert eyes.judge(frames, fps, 0.0, 2.0).ok
    blink = eyes.judge(frames, fps, 0.0, len(frames) / fps)
    assert not blink.ok and 0.15 < blink.closed_run < 0.25
    assert all(f.t >= 1.9 for f in frames if f.closed)                 # המצמוץ אחרי ה-hook


@pytest.mark.skipif(landmarks.missing() != "", reason="אין OpenCV / onnxruntime / מודל במחשב הזה")
def test_real_model_needs_a_face():
    import cv2
    image = cv2.imread(str(ROOT / "assets/avatar/noa_canonical.png"))
    mesh = landmarks.FaceMesh()
    assert len(mesh.detect(image)) == 478
    assert mesh.detect(image * 0) is None
