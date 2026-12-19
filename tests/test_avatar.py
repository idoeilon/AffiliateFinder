"""בדיקות לפתיחה עם נועה: adapter ל-fal.ai (mock), cache, ושילוב בתחילת הריל עם crossfade."""

import base64
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from src.avatar.fal import (
    AvatarError, FalAvatar, avatar_settings, build_avatar, cache_key, opening_line,
)
from src.content.video import final_video_graph
from src.finance import ledger
from src.voice.base import Word
from src.voice.mock import MockVoice

ROOT = Path(__file__).resolve().parents[1]
KEY = "FAL-SECRET-KEY"
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg לא מותקן")


class FakeFal:
    """fal מזויף: תור -> סטטוסים -> תוצאה -> הורדת קליפ."""

    def __init__(self, statuses=("IN_QUEUE", "IN_PROGRESS", "COMPLETED"), submit_status=200,
                 clip=b"MP4DATA", result=None):
        self.statuses, self.submit_status, self.clip = list(statuses), submit_status, clip
        self.result = result if result is not None else {"video": {"url": "https://fal.media/clip.mp4"}}
        self.requests, self.downloads = [], []

    @staticmethod
    def _resp(status, payload):
        return SimpleNamespace(status_code=status, json=lambda: payload)

    def request(self, method, url, headers=None, timeout=None, json=None):
        self.requests.append({"method": method, "url": url, "headers": headers, "json": json})
        if method == "POST":
            if self.submit_status != 200:
                return self._resp(self.submit_status, {"detail": f"bad key {KEY}"})
            return self._resp(200, {"request_id": "r1", "status_url": "https://queue.fal.run/m/requests/r1/status",
                                    "response_url": "https://queue.fal.run/m/requests/r1"})
        if url.endswith("/status"):
            return self._resp(200, {"status": self.statuses.pop(0)})
        return self._resp(200, self.result)

    def get(self, url, timeout=None, stream=False):
        self.downloads.append(url)
        data = self.clip

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, size):
                yield data
        return Resp()

    def posts(self):
        return [r for r in self.requests if r["method"] == "POST"]


@pytest.fixture
def noa_image(tmp_path):
    from PIL import Image
    path = tmp_path / "noa.png"
    Image.new("RGB", (64, 64), (200, 150, 120)).save(path)
    return path


def make_avatar(tmp_path, noa_image, fal, **cfg):
    return FalAvatar(KEY, {"image_path": str(noa_image), "model": "fal-ai/test-model",
                           "extra_input": {"still_mode": True}, **cfg},
                     tmp_path / "cache", session=fal, sleep=lambda s: None)


# ---------- הגדרות ----------

def test_off_by_default_and_addon_options_override(tmp_path):
    assert avatar_settings({})["enabled"] is False
    # התמונה נעולה בקובץ הזהות: לא settings ולא ה-option של ה-add-on דורסים
    cfg = avatar_settings({"avatar": {"image_path": "a.png"}},
                          {"avatar_enabled": True, "avatar_image_path": "/share/noa.png"})
    assert cfg["enabled"] is True and cfg["image_path"] == "assets/avatar/noa_canonical.png"
    assert avatar_settings({"avatar": {"image_path": "a.png"}}, {"avatar_image_path": ""})["image_path"] == \
        "assets/avatar/noa_canonical.png"
    assert build_avatar({}, {"fal_key": KEY}, tmp_path) is None                       # כבוי
    assert build_avatar({"avatar": {"enabled": True}}, {}, tmp_path) is None          # בלי מפתח


def test_default_model_is_kling_avatar_v2_standard(tmp_path, noa_image):
    cfg = avatar_settings({})
    assert cfg["model"] == "fal-ai/kling-video/ai-avatar/v2/standard"
    fal = FakeFal()
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    FalAvatar(KEY, {"image_path": str(noa_image)}, tmp_path / "cache", session=fal,
              sleep=lambda s: None).generate(audio, tmp_path / "c.mp4")
    post = fal.posts()[0]
    assert post["url"] == "https://queue.fal.run/fal-ai/kling-video/ai-avatar/v2/standard"
    assert set(post["json"]) == {"image_url", "audio_url", "prompt"}
    settings = yaml.safe_load((ROOT / "settings.yaml").read_text(encoding="utf-8"))
    assert settings["avatar"]["model"] == cfg["model"]                 # ניתן להחלפה בהגדרות
    custom = avatar_settings({"avatar": {"model": "fal-ai/other", "image_field": "face"}})
    assert custom["model"] == "fal-ai/other" and custom["image_field"] == "face"


def test_settings_addon_and_env_example_have_avatar():
    settings = yaml.safe_load((ROOT / "settings.yaml").read_text(encoding="utf-8"))
    assert settings["avatar"]["enabled"] is False and "image_path" not in settings["avatar"]   # בקובץ הזהות
    addon = yaml.safe_load((ROOT / "addon" / "config.yaml").read_text(encoding="utf-8"))
    assert addon["options"]["avatar_enabled"] is False
    assert addon["schema"]["fal_key"] == "password" and addon["options"]["fal_key"] == ""
    assert "FAL_KEY=" in (ROOT / ".env.example").read_text(encoding="utf-8")
    from src.core.settings import CONTENT_CREDENTIAL_KEYS
    assert CONTENT_CREDENTIAL_KEYS["fal_key"] == "FAL_KEY"


# ---------- משפט הפתיחה ו-cache ----------

def test_opening_line_until_sentence_end_or_three_seconds():
    words = [Word("מכירים", 0.1, 0.5), Word("את", 0.6, 0.8), Word("זה?", 0.9, 1.3), Word("יש", 1.7, 1.9)]
    assert opening_line(words) == ("מכירים את זה?", 1.38)       # סוף המילה האחרונה + 0.08
    long = [Word(f"מילה{i}", i * 0.5, i * 0.5 + 0.4) for i in range(10)]
    text, seconds = opening_line(long, 3.0)
    assert text.split()[-1] == "מילה5" and seconds == 2.98   # 2.9 + 0.08, מתחת ל-3.0
    assert opening_line([]) == ("", 0.0)


def test_cache_key_ignores_spacing_but_not_text_image_or_model(tmp_path, noa_image):
    other = tmp_path / "other.png"
    other.write_bytes(noa_image.read_bytes() + b"x")
    base = cache_key("מכירים את זה?", noa_image, "m")
    assert base == cache_key(" מכירים  את זה? ", noa_image, "m")
    assert len({base, cache_key("מכירים את זה", noa_image, "m"), cache_key("מכירים את זה?", other, "m"),
                cache_key("מכירים את זה?", noa_image, "m2")}) == 4


# ---------- תור fal ----------

def test_generate_submits_polls_downloads_and_records_cost(tmp_path, noa_image):
    fal = FakeFal()
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3audio")
    db = tmp_path / "db.sqlite"
    ledger.set_ledger(ledger.CostLedger(db))
    try:
        out = make_avatar(tmp_path, noa_image, fal).generate(audio, tmp_path / "clip.mp4")
    finally:
        ledger.set_ledger(None)
    assert out.read_bytes() == b"MP4DATA"
    post = fal.posts()[0]
    assert post["url"] == "https://queue.fal.run/fal-ai/test-model"
    assert post["headers"]["Authorization"] == f"Key {KEY}"
    assert post["json"]["still_mode"] is True
    assert post["json"]["image_url"].startswith("data:image/png;base64,")
    audio_uri = post["json"]["audio_url"]
    assert audio_uri.startswith("data:audio/mpeg;base64,")
    assert base64.b64decode(audio_uri.split(",", 1)[1]) == b"ID3audio"
    assert len([r for r in fal.requests if r["url"].endswith("/status")]) == 3
    assert fal.downloads == ["https://fal.media/clip.mp4"]
    with __import__("sqlite3").connect(db) as conn:
        assert conn.execute("SELECT service, unit, detail FROM costs").fetchone() == (
            "fal", "clips", "fal-ai/test-model")


@pytest.mark.parametrize("result, seconds, expected", [
    ({"video": {"url": "https://fal.media/clip.mp4"}, "duration": 3.04}, 2.9, 3.04),   # המשך מ-fal
    ({"video": {"url": "https://fal.media/clip.mp4", "duration": "2.5"}}, None, 2.5),
    ({"video": {"url": "https://fal.media/clip.mp4"}}, 2.9, 2.9),                      # אורך האודיו
])
def test_generate_records_fal_cost_by_actual_seconds(tmp_path, noa_image, result, seconds, expected):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3audio")
    db = tmp_path / "db.sqlite"
    ledger.set_ledger(ledger.CostLedger(db))
    try:
        make_avatar(tmp_path, noa_image, FakeFal(result=result)).generate(audio, tmp_path / "c.mp4", seconds)
    finally:
        ledger.set_ledger(None)
    with __import__("sqlite3").connect(db) as conn:
        units, unit, usd = conn.execute("SELECT units, unit, amount_usd FROM costs").fetchone()
    assert (units, unit) == (expected, "seconds") and usd == pytest.approx(expected * 0.0562)


@pytest.mark.parametrize("fal, message", [
    (FakeFal(submit_status=401), "HTTP 401"),
    (FakeFal(statuses=("IN_QUEUE", "FAILED")), "סטטוס לא צפוי"),
    (FakeFal(result={"images": []}), "אין video.url"),
])
def test_generate_errors_never_leak_key(tmp_path, noa_image, fal, message):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    with pytest.raises(AvatarError) as err:
        make_avatar(tmp_path, noa_image, fal).generate(audio, tmp_path / "clip.mp4")
    assert message in str(err.value) and KEY not in str(err.value)


def test_generate_times_out(tmp_path, noa_image):
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    fal = FakeFal(statuses=["IN_QUEUE"] * 50)
    with pytest.raises(AvatarError, match="זמן ההמתנה"):
        make_avatar(tmp_path, noa_image, fal, timeout_seconds=0).generate(audio, tmp_path / "c.mp4")


@needs_ffmpeg
def test_clip_for_uses_cache_for_same_opening(tmp_path, noa_image):
    fal = FakeFal(statuses=["COMPLETED"] * 4)
    avatar = make_avatar(tmp_path, noa_image, fal)
    first = MockVoice().synthesize("מכירים את זה? מתקן קטן.", tmp_path / "v1.mp3")
    again = MockVoice().synthesize("מכירים את זה? משהו אחר לגמרי.", tmp_path / "v2.mp3")
    other = MockVoice().synthesize("שלום לכולם! מה קורה?", tmp_path / "v3.mp3")
    fresh = tmp_path / "new" / "avatar"        # התקנה חדשה: תיקיית העבודה עוד לא קיימת
    clip1, seconds = avatar.clip_for(first.words, first.audio_path, fresh)
    clip2, _ = avatar.clip_for(again.words, again.audio_path, tmp_path)
    assert clip1 == clip2 and len(fal.posts()) == 1                 # אותו משפט פתיחה: מה-cache
    clip3, _ = avatar.clip_for(other.words, other.audio_path, tmp_path)
    assert clip3 != clip1 and len(fal.posts()) == 2
    assert 1.0 < seconds <= 3.0 and clip1.parent == tmp_path / "cache"
    assert not list((tmp_path / "cache").glob("*.part.mp4"))


# ---------- שילוב בריל ----------

def test_final_video_graph_crossfades_intro_without_shifting_timeline():
    graph = final_video_graph(3, 4, 5, intro_seconds=2.9, crossfade=0.4)
    assert "[4:v]scale=1080:1920" in graph and "trim=duration=2.900" in graph
    assert "[0:v]trim=start=2.500" in graph                         # הסצנות ממשיכות מאותה נקודה
    assert "xfade=transition=fade:duration=0.400:offset=2.500[x]" in graph
    assert "[5:v]format=rgba[hk]" in graph and "[x][cap]overlay" in graph
    assert final_video_graph(3).startswith("[3:v]format=rgba[cap];[0:v][cap]overlay")
    assert "xfade" not in final_video_graph(None, 4, None, intro_seconds=0.3, crossfade=0.4)


def test_intro_failure_leaves_reel_without_intro(tmp_path):
    from src.content.runner import intro_for
    from tests.test_approval import a_draft

    class Broken:
        cfg = {"crossfade": 0.4}

        def clip_for(self, *a):
            raise AvatarError("fal: HTTP 500")
    draft = a_draft("i1")
    assert intro_for(draft, Broken(), [Word("א", 0, 1)], tmp_path / "v.mp3", tmp_path) == {}
    assert any("הפתיחה עם נועה נכשלה" in w for w in draft.warnings)
    assert intro_for(draft, None, [Word("א", 0, 1)], tmp_path / "v.mp3", tmp_path) == {}


@needs_ffmpeg
def test_render_reel_with_intro_keeps_length_and_shows_clip_first(tmp_path):
    from PIL import Image
    from src.content.video import render_reel
    from src.content.writer import write_draft
    from tests.test_content import CFG, PROMPT, RATE, FakeClient, good_data, product, response
    voice = MockVoice().synthesize("מכירים את הספוג? מתקן קטן לכיור, ורק עשרים שקלים.", tmp_path / "v.mp3")
    clip = tmp_path / "clip.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=512x512:d=3:r=25",
                    "-pix_fmt", "yuv420p", str(clip)], check=True)
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 2, "on_screen_text": "מכירים?", "media": "image_1"},
                    {"start_sec": 2, "end_sec": 4, "on_screen_text": "הלינק בביו", "media": "image_1"}]
    out = render_reel(draft, tmp_path / "reel.mp4", ROOT / "assets" / "fonts" / "Heebo.ttf",
                      voice=voice.audio_path, voice_seconds=voice.duration, words=voice.words,
                      intro=clip, intro_seconds=1.5, crossfade=0.4)
    duration = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                     "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout)
    assert duration == pytest.approx(max(4.0, voice.duration + 0.5), abs=0.15)
    frames = {}
    for t in (0.5, 2.5):
        frame = tmp_path / f"f{t}.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(t), "-i", str(out), "-frames:v", "1",
                        str(frame)], check=True)
        with Image.open(frame) as img:
            frames[t] = img.convert("RGB").getpixel((60, 1700))   # מחוץ לטקסט ולכתוביות
    red = lambda p: p[0] > 180 and p[1] < 80 and p[2] < 80
    assert red(frames[0.5]) and not red(frames[2.5])                 # קודם נועה, אחר כך הסצנות


def test_fal_rejects_foreign_queue_urls(tmp_path, noa_image):
    """המפתח לא נשלח לכתובת status/response מחוץ ל-fal."""
    from src.avatar import fal as falmod

    class Foreign:
        def __init__(self):
            self.urls = []

        def request(self, method, url, **kw):
            self.urls.append(url)
            return type("R", (), {"status_code": 200, "json": lambda self: {
                "status_url": "https://evil.example/s", "response_url": "https://queue.fal.run/x"}})()

        post = get = None

    sess = Foreign()
    audio = tmp_path / "a.mp3"
    audio.write_bytes(b"ID3")
    client = falmod.FalAvatar("KEY", {"image_path": str(noa_image)}, tmp_path, session=sess,
                              sleep=lambda s: None)
    with pytest.raises(falmod.AvatarError, match="מחוץ"):
        client.generate(audio, tmp_path / "o.mp4")
    assert all("evil" not in u for u in sess.urls)
