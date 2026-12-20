"""נועה מדברת בייצור (src/avatar/talk.py): ספרייה, בחירה בלי חזרה, lip-sync, בדיקת זהות ו-fallback."""

import random
from pathlib import Path

import pytest

from src.avatar import identity, talk
from src.avatar.fal import AvatarError
from src.content import image_template
from src.voice.base import Word


def _library(tmp_path: Path, names=("problem_1", "problem_2", "fact_1")) -> Path:
    folder = tmp_path / "lib"
    folder.mkdir(exist_ok=True)
    rows = []
    for name in names:
        (folder / f"talk_{name}.mp4").write_bytes(b"veo")
        rows.append(f"  - {{file: talk_{name}.mp4, name: {name}, emotion: {name.split('_')[0]}, description: x,"
                    f" identity: 0.8, seconds: 4.0, face: [0.3, 0.2, 0.7, 0.45]}}")
    (folder / "talk_library.yaml").write_text("clips:\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return folder / "talk_library.yaml"


class FakeFal:
    def __init__(self, fail=False):
        self.fail = fail
        self.runs = []
        self.uploads = []

    def upload(self, path):
        self.uploads.append(Path(path).name)
        return f"https://fal.media/{Path(path).name}"

    def run(self, model, payload):
        if self.fail:
            raise AvatarError("fal: HTTP 500")
        self.runs.append((model, payload))
        return {"video": {"url": "https://fal.media/out.mp4", "duration": 1.6}}

    def save_video(self, result, out):
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(b"synced")
        return out


WORDS = [Word("ארון", 0.0, 0.4), Word("שכולו", 0.45, 0.9), Word("בלגן?", 0.95, 1.4), Word("יש", 1.6, 1.8)]


@pytest.fixture
def maker(tmp_path, monkeypatch):
    monkeypatch.setattr(talk, "cut_audio", lambda voice, s, out, ffmpeg="ffmpeg": (out.write_bytes(b"a"), out)[1])
    spent = []
    monkeypatch.setattr("src.finance.ledger.track_fal_usd", lambda *a, **k: spent.append(a[2]))
    ok = identity.IdentityResult(True, 0.9, 0.85, 8, 8, method="השוואה לקליפ המאומת")

    def build(fal=None, check=ok, rng=None, sync=None):
        clips = talk.load_library(_library(tmp_path))
        m = talk.TalkOpening(fal or FakeFal(), talk.talk_settings({}), clips, tmp_path / "noa.png",
                             tmp_path / "cache", rng=rng or random.Random(1), sface=lambda p: ok,
                             consistency=lambda p, c: check, sync=sync or (lambda video, audio: None))
        m.spent = spent
        return m
    return build


def test_library_loads_only_existing_files(tmp_path):
    path = _library(tmp_path)
    (path.parent / "talk_problem_2.mp4").unlink()
    clips = talk.load_library(path)
    assert [c.name for c in clips] == ["problem_1", "fact_1"]
    assert clips[0].face_box() == (324, 384, 756, 864)
    assert talk.load_library(tmp_path / "missing.yaml") == []


def test_pick_never_repeats_last():
    clips = [talk.LibraryClip(Path(n), n, "", 0.8, 4, [0, 0, 1, 1]) for n in ("a", "b", "c")]
    rng = random.Random(0)
    last = ""
    for _ in range(50):
        clip = talk.pick(clips, last, rng)
        assert clip.name != last
        last = clip.name
    single = clips[:1]
    assert talk.pick(single, "a", rng).name == "a"


def test_opening_lipsyncs_hook_and_caches(maker, tmp_path):
    m = maker()
    intro = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert intro["intro"].exists() and intro["talk"]["text"] == "ארון שכולו בלגן?"
    # הפנים עד סוף ה-hook + 0.08s (HOOK_TAIL: הפה נסגר), לפני שהקריינית ממשיכה ב-1.6
    assert intro["intro_seconds"] == pytest.approx(1.48, abs=0.01)
    assert intro["talk"]["hook_end"] == 1.4 and intro["talk"]["next_start"] == 1.6
    assert intro["intro_faces"] == [(324, 384, 756, 864)]
    model, payload = m.fal.runs[0]
    assert model == "fal-ai/sync-lipsync/v2/pro" and payload["video_url"].startswith("https://")
    assert m.spent == [pytest.approx(2 * 0.0833, abs=1e-4)]   # 1.6s מחויב כ-2 שניות שלמות
    first = intro["talk"]["clip"]
    # אותו hook שוב: מה-cache, בלי fal ובלי עלות
    again = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert again["intro"] == intro["intro"] and again["talk"]["cost_usd"] == 0
    assert len(m.fal.runs) == 1
    assert m.last() == first


def test_consecutive_reels_use_different_clips(maker, tmp_path):
    m = maker()
    used = []
    for i in range(6):
        words = [Word(f"מילה{i}", 0.0, 0.5), Word("שנייה.", 0.6, 1.2)]
        used.append(m.opening(words, tmp_path / "voice.mp3", tmp_path / "work", "problem")["talk"]["clip"])
    assert all(a != b for a, b in zip(used, used[1:]))


def test_identity_fail_rejects_clip(maker, tmp_path):
    bad = identity.IdentityResult(False, 0.5, 0.4, 8, 8, reason="מתחת לסף", method="השוואה לקליפ המאומת")
    m = maker(check=bad)
    with pytest.raises(talk.TalkError, match="בדיקת הזהות נכשלה"):
        m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert not list((tmp_path / "cache").glob("talk_*[!d].mp4"))   # רק .rejected.mp4
    assert list((tmp_path / "cache").glob("*.rejected.mp4"))
    assert m.cached("ארון שכולו בלגן?") is None


def test_fal_failure_is_talk_error(maker, tmp_path):
    with pytest.raises(talk.TalkError):
        maker(fal=FakeFal(fail=True)).opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")


def test_render_falls_back_to_reaction(maker, tmp_path):
    from src.content.runner import talk_for

    class D:
        class product:
            id = "p1"
        warnings: list = []
    d = D()
    d.warnings = []
    bad = identity.IdentityResult(False, 0.5, 0.4, 8, 8, reason="מתחת לסף")
    assert talk_for(d, maker(check=bad), WORDS, tmp_path / "v.mp3", tmp_path / "w") == {}
    assert "נועה מדברת נכשלה" in d.warnings[0]
    ok = talk_for(d, maker(), WORDS, tmp_path / "v.mp3", tmp_path / "w")
    assert "talk" not in ok and ok["intro"].exists()


def test_build_talk_modes(tmp_path, monkeypatch):
    # הספרייה תמיד מקובץ הזהות של נועה: avatar.talk.library ב-settings לא דורס
    lib = _library(tmp_path)
    cfg = {"avatar": {"talk": {"library": str(lib)}}}
    built = talk.build_talk(cfg, {"fal_key": "k"}, tmp_path / "c")
    assert isinstance(built, talk.TalkOpening) and built.clips[0].path.parent.name == "talk_library"
    assert talk.build_talk(cfg, {}, tmp_path / "c") is None                       # בלי מפתח
    assert talk.build_talk(cfg, {"fal_key": "k"}, tmp_path / "c", {"avatar_mode": "reactions"}) is None
    monkeypatch.setitem(talk.TALK_DEFAULTS, "library", str(tmp_path / "none.yaml"))
    monkeypatch.setattr(talk.noa_identity, "talk_library", lambda: str(tmp_path / "none.yaml"))
    assert talk.build_talk({}, {"fal_key": "k"}, tmp_path / "c") is None          # ספרייה ריקה
    assert talk.avatar_mode({}) == "talk" and talk.avatar_mode({"mode": "weird"}) == "talk"


def test_repo_settings_default_to_talk():
    import yaml
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    assert config["avatar"]["mode"] == "talk"
    assert config["avatar"]["talk"]["identity"]["threshold"] == 0.60


def test_consistency_similarity(tmp_path):
    from PIL import Image
    a, b, c = tmp_path / "a.png", tmp_path / "b.png", tmp_path / "c.png"
    Image.new("RGB", (90, 160), (200, 150, 120)).save(a)
    img = Image.new("RGB", (90, 160), (200, 150, 120))
    img.paste((20, 20, 20), (30, 60, 60, 70))   # "הפה" משתנה - מתחת לחלק העליון
    img.save(b)
    Image.new("RGB", (90, 160), (40, 60, 200)).save(c)
    box = [0.2, 0.15, 0.8, 0.5]
    assert identity.frame_similarity(a, b, box) == 1.0
    assert identity.frame_similarity(a, c, box) < 0.5


def test_fill_window_always_fills_and_widens_for_wide_products():
    w = image_template.fill_window((0, 0, 1000, 1000), (100, 300, 900, 700), 9 / 16)
    assert (w[2] - w[0], w[3] - w[1]) == (562, 1000)       # 9:16 מלא, בלי רקע מטושטש
    wide = image_template.wide_window((0, 0, 1000, 1000), (100, 300, 900, 700), w)
    assert wide[3] - wide[1] == 1000 and (wide[2] - wide[0]) / (w[2] - w[0]) == pytest.approx(1.35, abs=0.01)
    narrow = image_template.wide_window((0, 0, 1000, 1000), (400, 300, 600, 700), w)
    assert narrow == w


def test_emotion_follows_hook_type(maker, tmp_path):
    assert talk.emotion_for("problem") == "problem" and talk.emotion_for("number") == "fact"
    assert talk.emotion_for("question") == "curious" and talk.emotion_for("price") == "excited"
    assert talk.emotion_for("") == "fact"
    m = maker()
    seen = set()
    for i in range(4):
        words = [Word(f"בעיה{i}", 0.0, 0.5), Word("מוכרת?", 0.6, 1.2)]
        info = m.opening(words, tmp_path / "v.mp3", tmp_path / "w", "problem")["talk"]
        assert info["emotion"] == "problem"
        seen.add(info["clip"])
    assert seen == {"problem_1", "problem_2"}        # שני הקליפים, בלי חזרה ברצף
    fact = m.opening([Word("עובדה.", 0.0, 1.0)], tmp_path / "v.mp3", tmp_path / "w", "number")["talk"]
    assert fact["clip"] == "fact_1"
    # אין קליפ לרגש (curious) = מכל הספרייה
    other = m.opening([Word("רגע,", 0.0, 0.5), Word("תראו.", 0.6, 1.1)], tmp_path / "v.mp3", tmp_path / "w",
                      "question")["talk"]
    assert other["clip"] in {"problem_1", "problem_2", "fact_1"}


def test_lab_library_talk_adapter(maker, tmp_path):
    from src.lab.talk import LibraryTalk
    lab = LibraryTalk("", {"lipsync_per_second": 0.083}, tmp_path, opening=maker())
    assert lab.estimate(WORDS) == pytest.approx(2 * 0.083, abs=1e-4)     # סוף ה-hook + 0.08 = 1.48s = 2 שניות
    clip = lab.clip(WORDS, tmp_path / "v.mp3", tmp_path / "w", "problem")
    assert clip.emotion.startswith("problem") and lab.made == 1 and clip.faces
    assert lab.estimate(WORDS) == 0.0                 # אותו hook - מה-cache
    assert "intro_faces" in clip.intro(0.3)


def test_prompts_are_understated():
    # הסגנון העדין מקובץ הזהות (noa_identity.yaml): עיניים פקוחות, מעט תנועה, בלי הגזמה
    assert "Eyes open looking into the camera" in talk.VEO_PROMPT and "Minimal head movement" in talk.VEO_PROMPT
    for bad in ("big grin", "closed eyes", "squinting", "over-acting", "wink", "exaggerated emotion"):
        assert bad in talk.VEO_NEGATIVE


def test_cache_ignored_when_library_clip_was_replaced(maker, tmp_path):
    # קליפ ספרייה שהוחלף באותו שם (problem_1 החדש מהקנונית): lip-sync ישן שלו לא חוזר מה-cache
    import os
    m = maker()
    first = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert m.cached(first["talk"]["text"]) is not None
    clip = next(c for c in m.clips if c.name == first["talk"]["clip"])
    newer = first["intro"].stat().st_mtime + 60
    os.utime(clip.path, (newer, newer))               # הקליפ בספרייה הוחלף אחרי שה-cache נוצר
    assert m.cached(first["talk"]["text"]) is None


def test_low_sync_score_retries_once_and_keeps_the_better(maker, tmp_path):
    scores = iter([0.05, 0.41])
    m = maker(sync=lambda video, audio: next(scores))
    intro = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert len(m.fal.runs) == 2 and intro["talk"]["sync"] == 0.41 and intro["talk"]["sync_tries"] == [0.05, 0.41]
    assert intro["talk"]["cost_usd"] == pytest.approx(2 * 2 * 0.0833, abs=1e-4) and len(m.spent) == 2   # 1.6s = 2 שניות, פעמיים
    assert intro["intro"].exists() and not list((tmp_path / "cache").glob("*.try*.mp4"))


def test_retry_worse_keeps_the_first(maker, tmp_path):
    scores = iter([0.2, 0.1])
    m = maker(sync=lambda video, audio: next(scores))
    intro = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert len(m.fal.runs) == 2 and intro["talk"]["sync"] == 0.2


@pytest.mark.parametrize("score", [0.36, None])
def test_good_or_unmeasured_sync_needs_one_lipsync(maker, tmp_path, score):
    """מעל הסף - בלי ניסיון נוסף; לא נמדד (ה-Pi, בלי mediapipe) - לא חוסם ולא משלם עוד."""
    m = maker(sync=lambda video, audio: score)
    intro = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert len(m.fal.runs) == 1 and intro["talk"]["sync"] == score


def test_new_voiceover_for_same_hook_is_not_served_from_cache(maker, tmp_path):
    # אותו טקסט בקריינות חדשה (הגייה אחרת): הפה מסונכרן לאודיו הישן - lip-sync חדש
    m = maker()
    voice = tmp_path / "voice.mp3"
    voice.write_bytes(b"old voice")
    first = m.opening(WORDS, voice, tmp_path / "work")
    assert m.cached(first["talk"]["text"], voice) is not None
    voice.write_bytes(b"new voice, alias rules")
    assert m.cached(first["talk"]["text"], voice) is None
    m.opening(WORDS, voice, tmp_path / "work")
    assert len(m.fal.runs) == 2


def test_chosen_clip_is_used_and_the_hook_fits_it(maker, tmp_path):
    m = maker()
    clip2 = next(c for c in m.clips if c.name == "problem_2")
    clip2.seconds = 2.0                                 # המשפט מותאם לאורך הקליפ שנבחר, גם בלי הרגש שלו
    intro = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work", "fact", clip_name="problem_2")
    assert intro["talk"]["clip"] == "problem_2" and intro["talk"]["text"] == "ארון שכולו בלגן?"
    with pytest.raises(talk.TalkError):
        m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work", clip_name="problem_9")


def test_parse_talk_clips():
    from src.lab.runner import LabError, parse_talk_clips
    assert parse_talk_clips("1005=problem_2, 1006=fact_1") == {"1005": "problem_2", "1006": "fact_1"}
    assert parse_talk_clips(None) == {}
    with pytest.raises(LabError):
        parse_talk_clips("1005")
