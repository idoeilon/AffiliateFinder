"""תאימות ל-Pi: ה-add-on רץ על HA OS, aarch64, Alpine (musl).

ל-OpenCV ול-onnxruntime אין wheel ל-aarch64 musl, ו-numpy לא ב-requirements.txt. הקוד של הייצור (ריצת התוכן,
/check, נועה מדברת / lip-sync) חייב להיטען ולעבוד בלעדיהם. Face Mesh (src/avatar/landmarks.py) נטען רק בתוך
eyes.measure / mouth.measure (סקריפטים של בניית הספרייה וה-lab במחשב הפיתוח), ו-cv2 רק עם fallback (בלי SFace - השוואה לקליפ המאומת).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# אין להם wheel ל-aarch64 musl (או שהם לא ב-requirements.txt) - אסור שהייצור ייטען איתם
UNAVAILABLE_ON_PI = ("mediapipe", "cv2", "numpy", "scipy", "matplotlib", "absl", "sounddevice",
                     "onnxruntime", "rapidocr_onnxruntime", "torch")

# החבילות מ-requirements.txt והתלויות שלהן (לכולן יש wheel ל-musllinux aarch64, נבדק 20.12.2026)
ALLOWED_THIRD_PARTY = {
    "requests", "urllib3", "idna", "certifi", "charset_normalizer",          # requests
    "yaml",                                                                  # PyYAML
    "anthropic", "httpx", "httpcore", "h11", "anyio", "sniffio", "distro", "jiter", "pydantic",
    "pydantic_core", "typing_extensions", "typing_inspection", "annotated_types", "docstring_parser",
    "PIL", "bidi", "tzdata",
}

PROBE = r"""
import importlib, json, pkgutil, sys
BLOCKED = set(json.loads(sys.argv[1]))

class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} לא זמין על ה-Pi (נחסם בטסט)")

sys.meta_path.insert(0, Block())
sys.path.insert(0, ".")
import main
import src
loaded = ["main"]
for info in pkgutil.walk_packages(src.__path__, "src."):
    if info.name.startswith("src.lab"):      # המעבדה רצה רק במחשב הפיתוח
        continue
    importlib.import_module(info.name)
    loaded.append(info.name)

third = {n.split(".")[0] for n, m in list(sys.modules.items()) if m is not None} - set(sys.stdlib_module_names)
third -= {"src", "main", "__main__", "sitecustomize", "usercustomize", "cython_runtime"}
print(json.dumps({"loaded": loaded, "third": sorted(third),
                  "blocked_loaded": sorted(n for n in sys.modules if n.split(".")[0] in BLOCKED)}))
"""


def test_production_imports_without_mediapipe_or_opencv():
    out = subprocess.run([sys.executable, "-c", PROBE, json.dumps(UNAVAILABLE_ON_PI)], cwd=ROOT,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    for module in ("main", "src.content.runner", "src.avatar.talk", "src.avatar.identity", "src.avatar.fal",
                   "src.avatar.eyes", "src.avatar.landmarks", "src.supervisor.health", "src.core.noa_identity", "src.voice.elevenlabs"):
        assert module in result["loaded"]
    assert result["blocked_loaded"] == []
    extra = {n for n in result["third"] if not n.startswith("_")} - ALLOWED_THIRD_PARTY
    assert not extra, f"חבילות שנטענות בייצור ולא ב-requirements.txt: {sorted(extra)}"


CHECK_PROBE = r"""
import json, sys
BLOCKED = set(json.loads(sys.argv[1]))

class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in BLOCKED:
            raise ImportError(f"{name} לא זמין על ה-Pi (נחסם בטסט)")

sys.meta_path.insert(0, Block())
sys.path.insert(0, ".")
import main
from src.core.settings import load_config
from src.supervisor import watchdog
from src.voice import elevenlabs
KEY = "el-test-key-0123456789"
# רק הרשת מדומה: כל השאר - הנתיב האמיתי של /check (check_text -> check_noa_voice -> build_voice)
calls = []
elevenlabs.check_voice = lambda key, voice_id, model, session=None: calls.append((voice_id, model)) or "Maya · " + model
watchdog.elevenlabs_quota = lambda key, session=None: (0, 1000)
main.load_ha_options = lambda: {}
main.get_credentials = lambda: {}
main.get_content_credentials = lambda: {"elevenlabs_api_key": KEY}
main.build_order_source = lambda config: None
from src.content import seller_video   # "וידאו מוכרים": רק ה-GET מדומה, כל המסלול אמיתי
seller_video._get = lambda url, dest, limit, session, timeout: dest.write_bytes(b"mp4") or 3
text = main.check_text(load_config("settings.yaml"))
print(json.dumps({"text": text, "calls": calls,
                  "blocked_loaded": sorted(n for n in sys.modules if n.split(".")[0] in BLOCKED)}))
"""


def test_check_noa_voice_runs_on_pi_without_dev_packages():
    """רגרסיה (0.20.0 על ה-Pi): "❌ קול נועה: NameError" - content_settings לא היה מוגדר ב-main.check_text.
    הבדיקה האמיתית של /check, בלי mediapipe / cv2 / numpy, ובלי רשת (רק ElevenLabs מדומה)."""
    out = subprocess.run([sys.executable, "-c", CHECK_PROBE, json.dumps(UNAVAILABLE_ON_PI)], cwd=ROOT,
                         capture_output=True, text=True, timeout=180, encoding="utf-8")
    assert out.returncode == 0, out.stderr[-3000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    line = next(row for row in result["text"].splitlines() if "קול נועה" in row)
    assert line.startswith("✅"), line
    assert result["calls"] and result["calls"][0][1] == "eleven_v4_turbo"     # הקול מקובץ הזהות
    assert "NameError" not in result["text"] and "el-test-key" not in result["text"]
    assert result["blocked_loaded"] == []
    video = next(row for row in result["text"].splitlines() if "וידאו מוכרים" in row)
    assert video.startswith("✅") and "video.aliexpress-media.com" in video, video


@pytest.fixture
def no_cv(monkeypatch):
    """כמו על ה-Pi: import cv2 / onnxruntime / mediapipe נכשל."""
    for name in ("cv2", "onnxruntime", "mediapipe", "mediapipe.tasks", "mediapipe.tasks.python"):
        monkeypatch.setitem(sys.modules, name, None)


def test_identity_check_falls_back_without_opencv(no_cv, tmp_path):
    from src.avatar import identity, talk
    from src.content import faces
    assert not identity.sface_available() and not faces.available()
    with pytest.raises(identity.IdentityError):
        identity.FaceMatcher(tmp_path / "noa.png")
    used = []

    def consistency(path, clip):
        used.append(clip.name)
        return identity.IdentityResult(True, 0.9, 0.85, 8, 8, method="השוואה לקליפ המאומת")

    clip = talk.LibraryClip(tmp_path / "c.mp4", "problem_1", "problem", 0.8, 3, [0, 0, 1, 1])
    opening = talk.TalkOpening(object(), talk.talk_settings({}), [clip], tmp_path / "noa.png",
                               tmp_path / "cache", consistency=consistency)
    assert "השוואה לקליפ המאומת" in opening.verify(tmp_path / "out.mp4", clip)
    assert used == ["problem_1"]


def test_eyes_need_opencv_only_when_measuring(no_cv, tmp_path):
    from src.avatar import eyes, landmarks, mouth
    assert eyes.ear([(0, 0), (1, 1), (2, 1), (3, 0), (2, -1), (1, -1)]) == pytest.approx(2 / 3)
    with pytest.raises(landmarks.LandmarkError, match="cv2"):     # שגיאה ברורה, אף פעם לא "עבר"
        eyes.measure(tmp_path / "clip.mp4")
    assert not mouth.available()                                    # שער הסנכרון: לא נמדד (כמו קודם)


def test_requirements_have_no_dev_only_packages():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8").lower()
    lines = [line.split("#")[0].strip() for line in text.splitlines()]
    names = {line.split(">")[0].split("=")[0].split("<")[0].split("[")[0].strip() for line in lines if line}
    assert not names & {"mediapipe", "opencv-python", "opencv-python-headless", "opencv-contrib-python",
                        "numpy", "rapidocr-onnxruntime", "onnxruntime", "sounddevice", "matplotlib"}
    docker = (ROOT / "addon" / "Dockerfile").read_text(encoding="utf-8")
    assert "pip3 install --no-cache-dir -r /app/requirements.txt" in docker
    assert "requirements-dev" not in docker


def test_addon_copy_has_noa_identity_assets():
    """build_addon.py מעתיק את assets/ כולה; העותק ב-addon/app מעודכן לקבצי הזהות הנעולים."""
    import hashlib

    import yaml
    app = ROOT / "addon" / "app"
    data = yaml.safe_load((ROOT / "assets" / "avatar" / "noa_identity.yaml").read_text(encoding="utf-8"))
    paths = ["assets/avatar/noa_identity.yaml", data["voice"]["reference"], data["image"]["canonical"],
             data["talk_library"], *data["files"]]
    for rel in paths:
        assert (app / rel).is_file(), f"חסר ב-addon/app: {rel}"
        assert (app / rel).read_bytes() == (ROOT / rel).read_bytes(), f"לא מעודכן ב-addon/app: {rel}"
    for rel, digest in data["files"].items():
        assert hashlib.sha256((app / rel).read_bytes()).hexdigest() == digest
    build = (ROOT / "scripts" / "build_addon.py").read_text(encoding="utf-8")
    assert '"assets"' in build and '"src"' in build


def test_addon_build_leaves_out_dead_weight(tmp_path, monkeypatch):
    """noa_neutral.png (בסיס ספריית v1) לא נכנס ל-add-on, ושום קוד ייצור לא קורא אותו."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_addon", ROOT / "scripts" / "build_addon.py")
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    assert "assets/avatar/noa_neutral.png" in build.EXCLUDE
    assert not (ROOT / "addon" / "app" / "assets" / "avatar" / "noa_neutral.png").exists()
    for path in (ROOT / "src").rglob("*.py"):
        code = [ln for ln in path.read_text(encoding="utf-8").splitlines() if not ln.lstrip().startswith("#")]
        assert not any("noa_neutral.png\"" in ln or "noa_neutral.png'" in ln for ln in code), path
