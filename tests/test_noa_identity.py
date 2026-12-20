"""הזהות של נועה נעולה (assets/avatar/noa_identity.yaml): ערכים, קבצים, שימוש בקוד, ועצירה כשהקול לא זמין.

שינוי מכוון בזהות = עריכת noa_identity.yaml + `python -m src.core.noa_identity relock` + עדכון PINNED כאן.
כל שינוי אחר (ערך שזז, קובץ שהוחלף, דריסה מ-settings / lab / add-on) מכשיל את הטסטים האלה.
"""

import json
import shutil
from pathlib import Path

import pytest
import yaml

from src.core import noa_identity
from src.voice import VoiceError, VoiceUnavailable, build_voice
from src.voice.elevenlabs import ElevenLabsVoice, check_voice

ROOT = Path(__file__).resolve().parent.parent

# הערכים שאושרו (19.12.2026). שינוי כאן = החלטה מפורשת, יחד עם עריכת noa_identity.yaml ו-relock
PINNED = {
    "voice_id": "DwEX1bYIaaaG9Hn19vOi",           # Maya - Warm, Natural & Engaging
    "model": "eleven_v4_turbo",
    "language_code": "he",
    "speed": 1.1,
    "stability": 0.4,
    "similarity_boost": 0.8,
    "style": 0.4,
    "pronunciation": [{"grapheme": "מקרר", "alias": "מְקָרֵר"}],   # מילון ההגייה (20.12.2026)
}


@pytest.fixture(autouse=True)
def fresh_identity():
    noa_identity._load.cache_clear()
    yield
    noa_identity._load.cache_clear()


# ---------- הנעילה ----------

def test_identity_file_is_locked_and_files_match():
    assert noa_identity.problems() == []


def test_pinned_voice_values():
    assert noa_identity.voice_profile() == PINNED
    data = noa_identity.identity()
    assert data["image"]["canonical"] == "assets/avatar/noa_canonical.png"
    assert data["talk_library"] == "assets/avatar/talk_library/talk_library.yaml"
    assert data["veo"]["model"] == "fal-ai/veo3.1/fast/image-to-video"
    assert (ROOT / data["voice"]["reference"]).is_file()


def test_problem_prompt_keeps_lips_closed_for_lipsync():
    """19.12.2026: קליפים חדשים בשפתיים סגורות (פה שזז בעצמו נלחם ב-lip-sync); הנוסח שממנו נוצר
    problem_1 נשאר מתועד בקובץ הזהות."""
    prompt = noa_identity.veo_prompt("problem")
    assert prompt.startswith("Keep the woman exactly as in the image")
    assert "'you know this?'. Calm, warm, natural. Lips gently closed, listening, slight smile." in prompt
    assert prompt.endswith("Minimal head movement. Static camera.")
    assert noa_identity.veo_negative().startswith("talking, speaking, lip movement, open mouth")
    text = Path("assets/avatar/noa_identity.yaml").read_text(encoding="utf-8")
    assert "Calm, warm, natural. Eyes open looking into the camera. Minimal head" in text   # הנוסח של problem_1
    with pytest.raises(KeyError):
        noa_identity.veo_prompt("excited")      # אין עדיין פרומפט מאושר - לא ממציאים


def _copy_identity(tmp_path, monkeypatch) -> Path:
    """עותק של הקובץ והנכסים בתיקייה זמנית, כדי לשנות בלי לגעת במקור."""
    for rel in [*noa_identity.identity()["files"], "assets/avatar/noa_identity.yaml"]:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / rel, tmp_path / rel)
    monkeypatch.setattr(noa_identity, "ROOT", tmp_path)
    monkeypatch.setattr(noa_identity, "IDENTITY_FILE", tmp_path / "assets/avatar/noa_identity.yaml")
    noa_identity._load.cache_clear()
    return tmp_path / "assets/avatar/noa_identity.yaml"


def test_value_changed_without_relock_fails(tmp_path, monkeypatch):
    path = _copy_identity(tmp_path, monkeypatch)
    path.write_text(path.read_text(encoding="utf-8").replace("speed: 1.1", "speed: 1.15"), encoding="utf-8")
    noa_identity._load.cache_clear()
    assert noa_identity.problems() == ["ערכים ב-noa_identity.yaml השתנו בלי relock"]
    noa_identity.relock()                                  # עדכון מפורש
    assert noa_identity.problems() == [] and noa_identity.voice_profile()["speed"] == 1.15


def test_replaced_asset_without_relock_fails(tmp_path, monkeypatch):
    _copy_identity(tmp_path, monkeypatch)
    (tmp_path / "assets/avatar/noa_canonical.png").write_bytes(b"another face")
    assert noa_identity.problems() == ["הקובץ הוחלף: assets/avatar/noa_canonical.png"]
    (tmp_path / "assets/avatar/voice_reference.mp3").unlink()
    assert "חסר קובץ: assets/avatar/voice_reference.mp3" in noa_identity.problems()


# ---------- כל הקוד קורא מהקובץ, בלי דריסות ----------

def _settings() -> dict:
    return yaml.safe_load((ROOT / "settings.yaml").read_text(encoding="utf-8"))


def test_production_voice_comes_from_identity():
    config = _settings()
    profile = config["content"]["voice_profile"]
    voice = build_voice(config, {"elevenlabs_api_key": "k" * 12}, profile)
    assert voice.voice_id == PINNED["voice_id"] and voice.model == PINNED["model"]
    assert voice.language_code == "he"
    assert voice.pronunciation == PINNED["pronunciation"]
    assert voice.settings == {k: PINNED[k] for k in ("speed", "stability", "similarity_boost", "style")}


def test_settings_cannot_override_identity_voice():
    config = {"voice": {"enabled": True, "profiles": {"noa_he": {"identity": "noa", "voice_id": "OTHER",
                                                                  "speed": 0.9}}}}
    voice = build_voice(config, {"elevenlabs_api_key": "k" * 12}, "noa_he")
    assert voice.voice_id == PINNED["voice_id"] and voice.settings["speed"] == 1.1


def test_no_identity_values_left_in_settings_or_lab():
    text = (ROOT / "settings.yaml").read_text(encoding="utf-8") + (ROOT / "lab.yaml").read_text(encoding="utf-8")
    for value in (PINNED["voice_id"], "s0T0DT6EAPeX57MQpn3I", "noa_canonical.png", "talk_library.yaml"):
        for line in text.splitlines():
            assert value not in line.split("#")[0], f"{value} מוגדר מחוץ לקובץ הזהות: {line.strip()}"


def test_avatar_talk_and_lab_use_identity():
    from src.avatar.fal import avatar_settings
    from src.avatar.talk import VEO_NEGATIVE, VEO_PROMPT, talk_settings
    from src.lab import style
    canonical = noa_identity.canonical_image()
    acfg = avatar_settings(_settings(), {"avatar_image_path": "/share/other.png"})
    assert acfg["image_path"] == canonical
    assert talk_settings({"talk": {"library": "x.yaml"}})["library"] == noa_identity.talk_library()
    assert VEO_PROMPT == noa_identity.veo_prompt() and VEO_NEGATIVE == noa_identity.veo_negative()
    lab = style.load_lab(ROOT / "lab.yaml")
    assert lab["talk"]["images"] == [canonical] and lab["talk"]["prompt"] == VEO_PROMPT
    assert lab["talk"]["negative_prompt"] == VEO_NEGATIVE and "speech_speed" not in lab["style"]


def test_lab_yaml_override_is_an_error(tmp_path):
    from src.lab import style
    bad = tmp_path / "lab.yaml"
    bad.write_text("style:\n  speech_speed: 0.9\n", encoding="utf-8")
    with pytest.raises(ValueError, match="נעול"):
        style.load_lab(bad)
    bad.write_text("talk:\n  images: [other.png]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="נעול"):
        style.load_lab(bad)


# ---------- הקול זמין? (ElevenLabs) ----------

class Resp:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data = status, data
        self.text = text or json.dumps(data or {})
        self.ok = status < 400

    def json(self):
        return self._data


class FakeSession:
    def __init__(self, voice=None, models=None, post=None):
        self.voice = voice or Resp(200, {"voice_id": PINNED["voice_id"], "name": "Maya - Warm, Natural & Engaging",
                                         "sharing": {"disable_at_unix": None}})
        self.models = models or Resp(200, [{"model_id": "eleven_v4_turbo", "can_do_text_to_speech": True}])
        self.post_resp = post
        self.urls = []

    def get(self, url, headers=None, timeout=None, params=None):
        assert "xi-api-key" in headers and "k" * 12 not in url      # המפתח רק ב-header
        self.urls.append(url)
        return self.voice if "/v1/voices/" in url else self.models

    def post(self, url, params=None, headers=None, json=None, timeout=None):
        self.urls.append(url)
        return self.post_resp


KEY = "k" * 12


def test_check_voice_ok():
    detail = check_voice(KEY, PINNED["voice_id"], "eleven_v4_turbo", FakeSession())
    assert detail == "Maya - Warm, Natural & Engaging · eleven_v4_turbo"


def test_voice_not_found_is_unavailable():
    gone = Resp(400, text='{"detail": {"status": "voice_not_found", "message": "A voice with ID ... was not found"}}')
    with pytest.raises(VoiceUnavailable, match="לא זמין"):
        check_voice(KEY, PINNED["voice_id"], "eleven_v4_turbo", FakeSession(voice=gone))


def test_model_missing_or_deprecated_is_unavailable_no_upgrade():
    missing = Resp(200, [{"model_id": "eleven_v5_turbo", "can_do_text_to_speech": True}])
    with pytest.raises(VoiceUnavailable, match="אין שדרוג אוטומטי"):
        check_voice(KEY, PINNED["voice_id"], "eleven_v4_turbo", FakeSession(models=missing))
    flagged = Resp(200, [{"model_id": "eleven_v4_turbo", "can_do_text_to_speech": True, "is_deprecated": True}])
    with pytest.raises(VoiceUnavailable, match="הוצא משימוש"):
        check_voice(KEY, PINNED["voice_id"], "eleven_v4_turbo", FakeSession(models=flagged))


def test_network_or_key_problem_is_not_unavailable():
    with pytest.raises(VoiceError) as info:
        check_voice(KEY, PINNED["voice_id"], "eleven_v4_turbo", FakeSession(voice=Resp(401, {"detail": "bad key"})))
    assert not isinstance(info.value, VoiceUnavailable)


def test_tts_says_model_deprecated_stops_without_retry_or_fallback(tmp_path):
    session = FakeSession(post=Resp(400, text='{"detail": {"status": "model_deprecated", "message": "..."}}'))
    voice = ElevenLabsVoice(KEY, PINNED["voice_id"], "eleven_v4_turbo", "he", session=session,
                            sleep=lambda s: None)
    with pytest.raises(VoiceUnavailable):
        voice.synthesize("העוגה שוב יצאה יבשה?", tmp_path / "v.mp3")
    assert len(session.urls) == 1 and PINNED["voice_id"] in session.urls[0]      # ניסיון אחד, אותו קול


# ---------- /check ועצירת התוכן ----------

def test_health_check_reports_unavailable_voice(monkeypatch):
    from src.supervisor import health
    from src import voice as voice_pkg

    def gone(*a, **k):
        raise VoiceUnavailable("הקול DwEX1bYIaaaG9Hn19vOi לא זמין בחשבון (voice_not_found)")
    monkeypatch.setattr(voice_pkg, "verify_voice", gone)
    status, detail = health.check_noa_voice({}, {}, "noa_he")
    assert status == health.FAIL and "התוכן נעצר" in detail and "אין מעבר לקול אחר" in detail
    monkeypatch.setattr(voice_pkg, "verify_voice", lambda *a, **k: "Maya · eleven_v4_turbo")
    assert health.check_noa_voice({}, {}, "noa_he") == (health.OK, "Maya · eleven_v4_turbo")
    assert health.check_noa_identity() == (health.OK, "נעולה ותואמת")


class Sender:
    def __init__(self):
        self.texts = []

    def send_text(self, text):
        self.texts.append(text)

    def send_draft(self, *a, **k):
        raise AssertionError("לא אמורה להישלח טיוטה כשהקול לא זמין")


def test_content_stops_before_drafts_when_voice_unavailable(tmp_path, monkeypatch):
    from src.content import runner

    def gone(*a, **k):
        raise VoiceUnavailable("הקול DwEX1bYIaaaG9Hn19vOi לא זמין בחשבון (voice_not_found)")
    monkeypatch.setattr("src.voice.verify_voice", gone)
    monkeypatch.setattr(runner, "learning_for", lambda *a, **k: pytest.fail("התוכן היה צריך להיעצר לפני הבחירה"))
    sender = Sender()
    drafts = runner.run_content([], {"content": {"video_enabled": True}}, tmp_path / "db.sqlite", tmp_path,
                                {"elevenlabs_api_key": KEY}, send=True, sender=sender, client=object())
    assert drafts == []
    assert len(sender.texts) == 1 and "הקול של נועה לא זמין - התוכן נעצר" in sender.texts[0]
    assert "voice_not_found" in sender.texts[0] and KEY not in sender.texts[0]


def test_synthesis_unavailable_is_raised_not_swallowed(tmp_path):
    from datetime import datetime

    from src.content import runner

    class Gone:
        def synthesize(self, text, out):
            raise VoiceUnavailable("model_deprecated")

    class D:
        voiceover = "העוגה שוב יצאה יבשה?"
        warnings: list = []

        class product:
            id = "1"
    with pytest.raises(VoiceUnavailable):
        runner.synthesize_voices([D()], Gone(), {"video_keep_days": 7}, tmp_path, datetime(2026, 12, 19))


def test_line_endings_do_not_count_as_replaced(tmp_path, monkeypatch):
    # git ב-Windows (autocrlf) הופך LF ל-CRLF בקבצי טקסט - זה לא "הקובץ הוחלף"
    _copy_identity(tmp_path, monkeypatch)
    lib = tmp_path / "assets/avatar/talk_library/talk_library.yaml"
    lib.write_bytes(lib.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert noa_identity.problems() == []
