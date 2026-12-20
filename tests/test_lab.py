"""מעבדת התוכן (src/lab): כפתורי הסגנון, תקרת העלות, --reuse, "נועה מדברת" וקבצי הפלט.

בלי רשת ובלי ffmpeg: התסריט, הקריינות, הרינדור ו-fal מוחלפים בזיופים."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from src.content import captions, image_template, video
from src.content.image_template import Shot, _transitions, pace_cuts
from src.content.writer import Draft
from src.core.models import Product
from src.core.storage import save_sqlite
from src.finance.ledger import CostLedger, get_ledger, set_ledger
from src.lab import identity, runner, style, talk
from src.lab.runner import Budget, BudgetStop, LabOptions, draft_from_state, draft_state, run_lab
from src.voice.base import VoiceResult, Word


def product(pid="1005001", **kw) -> Product:
    base = dict(source="aliexpress", id=pid, title="Sink Drain Rack", price=6.59, orders=15448,
                commission_rate=7.0, category="kitchen_storage", image_url="https://img.example/1.jpg",
                affiliate_url="https://s.click.example/1", commission_verified=True)
    base.update(kw)
    return Product(**base)


def make_draft(p: Product) -> Draft:
    return Draft(product=p, price_ils=25, facebook_post="פוסט", instagram_caption="אינסטגרם",
                 reel_script="סצנה", reel_caption="כיתוב לריל #פרסומת", facebook_first_comment="לינק",
                 short_name="מתקן לספוג", structure="question", voiceover="מכירים את זה? מתקן קטן לכיור.",
                 scenes=[{"start_sec": 0, "end_sec": 2, "on_screen_text": "מכירים את זה?", "media": "image_1"}],
                 editor_score=8, editor_reason="hook חזק", editor_scores={"hook": 8},
                 hook_options=[{"text": "מכירים את זה?", "type": "question"},
                               {"text": "ספוג רטוב?", "type": "problem"}],
                 hook_choice="A", hook_type="question")


# ---------- כפתורי הסגנון ----------

def test_defaults_match_production_constants():
    cfg = style.load_lab(Path("does-not-exist.yaml"))
    for module, name, value in style.overrides(cfg["style"]):
        assert getattr(module, name) == value, f"{module.__name__}.{name}"


def test_repo_lab_yaml_is_valid_and_matches_defaults():
    cfg = style.load_lab(Path(__file__).resolve().parent.parent / "lab.yaml")
    assert cfg["style"] == style.LAB_DEFAULTS["style"]
    assert cfg["cost_cap_usd"] == 5.0 and cfg["talk"]["max_clips"] == 3


@pytest.mark.parametrize("path, value", [
    (("captions", "position"), "left"), (("transitions",), "fade"), (("captions", "color"), "yellow"),
    (("cuts", "shot_min"), 2.0), (("price_card", "max"), 0.5)])
def test_invalid_style_rejected(tmp_path, path, value):
    data = {"style": {}}
    node = data["style"]
    for key in path[:-1]:
        node = node.setdefault(key, {})
    node[path[-1]] = value
    (tmp_path / "lab.yaml").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        style.load_lab(tmp_path / "lab.yaml")


def test_applied_patches_and_restores_even_on_error():
    s = style.load_lab(Path("none.yaml"))["style"]
    s["captions"].update(size=90, color="#00FF00", max_words=3)
    s["cuts"].update(shot_min=0.6, shot_target=0.8, shot_max=1.0)
    s["price_card"].update(min=1.0, max=1.5)
    s.update(transitions="cut", music_volume=0.3)
    with pytest.raises(RuntimeError):
        with style.applied(s):
            assert captions.CAPTION_SIZE == 90 and captions.HIGHLIGHT == (0, 255, 0)
            assert captions.MAX_WORDS == 3
            assert image_template.SHOT_MAX == 1.0 and video.CARD_MAX == 1.5
            assert image_template.TRANSITIONS == "cut" and video.MUSIC_VOLUME == 0.3
            raise RuntimeError("boom")
    assert captions.CAPTION_SIZE == 76 and captions.MAX_WORDS == 4
    assert image_template.SHOT_MAX == 1.5 and video.CARD_MAX == 2.5
    assert image_template.TRANSITIONS == "whip_punch" and video.MUSIC_VOLUME == 0.55


def test_pace_and_card_follow_module_values(monkeypatch):
    normal = pace_cuts(0.0, 6.0, [])
    monkeypatch.setattr(image_template, "SHOT_MIN", 0.5)
    monkeypatch.setattr(image_template, "SHOT_TARGET", 0.6)
    monkeypatch.setattr(image_template, "SHOT_MAX", 0.75)
    fast = pace_cuts(0.0, 6.0, [])
    assert len(fast) > len(normal)
    assert video.card_durations([3.0, 4.0]) == [4.5, 2.5]
    monkeypatch.setattr(video, "CARD_MAX", 1.5)
    assert video.card_durations([3.0, 4.0]) == [5.5, 1.5]


def test_music_volume_in_mix():
    assert "volume=0.55" in video.voice_mix_filter(0, 10, True)


def _shots():
    return [Shot(0, 1, "hero"), Shot(1, 1, "hero"), Shot(2, 1, "detail"), Shot(3, 1, "card")]


@pytest.mark.parametrize("mode, enters", [
    ("whip_punch", ["", "whip", "punch", "punch"]), ("punch", ["", "punch", "punch", "punch"]),
    ("cut", ["", "", "", ""])])
def test_transition_modes(monkeypatch, mode, enters):
    monkeypatch.setattr(image_template, "TRANSITIONS", mode)
    shots = _shots()
    _transitions(shots)
    assert [s.enter for s in shots] == enters
    if mode != "whip_punch":
        assert all(s.exit == "" for s in shots)


def test_layout_voice_and_opening_helpers():
    s = style.load_lab(Path("none.yaml"))["style"]
    assert style.layout_for(s) == {}
    s["captions"]["position"] = "middle"
    assert style.layout_for(s) == {"caption_position": "middle"}
    assert not hasattr(style, "voice_config") and "speech_speed" not in s   # הקול נעול בקובץ הזהות
    intro = {"intro": "x.mp4", "intro_seconds": 3.0}
    s["opening_seconds"] = 2.0
    assert style.cap_opening(intro, s)["intro_seconds"] == 2.0
    s["opening_seconds"] = 0
    assert style.cap_opening(intro, s) == {}


# ---------- תקרת העלות ----------

def test_budget_asks_before_going_over(tmp_path):
    ledger = CostLedger(tmp_path / "lab.db")
    questions = []
    budget = Budget(1.0, ledger, ask=lambda q: questions.append(q) or False)
    budget.need(0.9, "שלב")
    ledger.record("claude", 100, "tokens", 0.8)
    with pytest.raises(BudgetStop):
        budget.need(0.3, "השלב הבא")
    assert "$1" in questions[0] and "0.80" in questions[0]
    yes = Budget(1.0, ledger, ask=lambda q: True)
    yes.need(0.3, "השלב הבא")
    assert yes.cap > 1.1


# ---------- טיוטה, ריצות קודמות ----------

def test_draft_round_trip():
    d = make_draft(product(video_url="https://v.example/1.mp4", image_urls=["a", "b"]))
    back = draft_from_state(json.loads(json.dumps(draft_state(d), ensure_ascii=False)))
    assert back == d


# ---------- נועה מדברת ----------

class FakeFal:
    def __init__(self):
        self.calls = []

    def run(self, model, payload):
        self.calls.append((model, payload))
        return {"video": {"url": f"https://v3.fal.media/{len(self.calls)}.mp4"}}

    def upload(self, path):
        self.calls.append(("upload", path.name))
        return f"https://v3.fal.media/up/{path.name}"

    def save_video(self, result, out):
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return out


def words(text="רגע, תראו! ועוד משפט ארוך"):
    out, t = [], 0.0
    for w in text.split():
        out.append(Word(w, t, t + 0.4))
        t += 0.5
    return out


@pytest.fixture
def talk_maker(tmp_path, monkeypatch):
    image = tmp_path / "noa.png"
    from PIL import Image
    Image.new("RGB", (72, 128), (200, 150, 120)).save(image)
    monkeypatch.setattr(talk, "cut_audio", lambda voice, s, out, ffmpeg="ffmpeg": (out.write_bytes(b"mp3"), out)[1])
    monkeypatch.setattr(talk, "probe_seconds", lambda path, ffmpeg="ffmpeg": 4.0)
    cfg = {**style.LAB_DEFAULTS["talk"], "images": [str(tmp_path / "missing.png"), str(image)]}
    fal = FakeFal()
    return talk.TalkMaker("k", cfg, tmp_path / "cache", client=fal,
                          identity=lambda path: identity.IdentityResult(True, 0.8, 0.7, 8, 8)), fal


def test_talk_clip_veo_then_lipsync_with_cache_and_costs(talk_maker, tmp_path):
    maker, fal = talk_maker
    ledger = CostLedger(tmp_path / "lab.db")
    set_ledger(ledger)
    try:
        assert maker.estimate(words()) == pytest.approx(0.4 + 1 * 0.0833, abs=1e-4)   # hook + 0.08 = 0.98s, מחויב כשנייה שלמה
        clip = maker.clip(words(), tmp_path / "voice.mp3", tmp_path / "w")
        assert clip.text == "רגע, תראו!" and clip.seconds == pytest.approx(1.28)   # סוף ה-hook (1.2) + 0.08
        veo, upload, sync = fal.calls
        assert upload == ("upload", "talk_hook.mp3")
        assert veo[0] == "fal-ai/veo3.1/fast/image-to-video"
        assert veo[1]["duration"] == "4s" and veo[1]["aspect_ratio"] == "9:16"
        assert veo[1]["generate_audio"] is False and veo[1]["image_url"].startswith("data:image/jpeg;base64,")
        assert sync[0] == "fal-ai/sync-lipsync/v2/pro"
        assert sync[1]["video_url"] == "https://v3.fal.media/1.mp4"   # בלי להעלות שוב
        assert sync[1]["audio_url"] == "https://v3.fal.media/up/talk_hook.mp3"   # לא data URI (422)
        assert clip.cost_usd == pytest.approx(0.4 + 1 * 0.0833, abs=1e-4)   # hook + 0.08 = 0.98s, מחויב כשנייה שלמה
        assert ledger.totals["fal"][1] == pytest.approx(clip.cost_usd, abs=1e-3)
        # אותו hook: מה-cache, בלי קריאות ובלי עלות
        again = maker.clip(words(), tmp_path / "voice.mp3", tmp_path / "w")
        assert again.cost_usd == 0 and len(fal.calls) == 3 and maker.estimate(words()) == 0
        # hook אחר: רק lip-sync (קליפ ה-Veo מה-cache)
        other = maker.clip(words("וואו, מצאתי משהו."), tmp_path / "voice.mp3", tmp_path / "w")
        assert [c[0] for c in fal.calls[3:]] == ["upload", "fal-ai/sync-lipsync/v2/pro"]
        assert other.veo_cached and maker.made == 2
    finally:
        set_ledger(None)


def test_talk_requires_image(tmp_path):
    cfg = {**style.LAB_DEFAULTS["talk"], "images": [str(tmp_path / "none.png")]}
    with pytest.raises(talk.TalkError):
        talk.TalkMaker("k", cfg, tmp_path, client=FakeFal())


# ---------- ריצה מלאה (עם זיופים) ----------

class FakeVoice:
    def __init__(self):
        self.calls = 0

    def synthesize(self, text, out):
        self.calls += 1
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp3")
        return VoiceResult(out, words(), characters=len(text))


def prod_db(tmp_path) -> Path:
    db = tmp_path / "out" / "affiliate_finder.db"
    db.parent.mkdir(parents=True)
    save_sqlite([product("1005001"), product("1005002", title="Egg Box"), product("1005003")], db,
                "2026-12-18T06:00:00")
    return db


def fake_render(calls):
    def render(draft, variant, pdir, ctx, track=None, offset=0.0, talk=None):
        calls.append((draft.product.id, variant, bool(talk and talk["ok"])))
        (pdir / f"{variant}.mp4").write_bytes(b"mp4")
        return {"variant": variant, "label": runner.LABELS[variant], "file": f"{pdir.name}/{variant}.mp4",
                "frames": f"{pdir.name}/{variant}_frames.jpg", "qa_line": "✅ עבר", "seconds": 15.0}
    return render


CONFIG = {"content": {"editor": {"enabled": False}, "music_dir": ""}}


def test_run_lab_full_then_reuse(tmp_path, monkeypatch):
    db = prod_db(tmp_path)
    ledger_before = get_ledger()
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    written, renders = [], []

    def fake_write(client, p, rate, prompt, cfg, structure="", used=None, feedback=None):
        written.append(p.id)
        get_ledger().record("claude", 1000, "tokens", 0.05, "fake")
        return make_draft(p)

    monkeypatch.setattr("src.content.writer.write_draft", fake_write)
    monkeypatch.setattr(runner, "render_variant", fake_render(renders))
    monkeypatch.setattr("src.content.fx.get_usd_to_ils", lambda default, session=None: (3.5, "test"))
    voice = FakeVoice()
    opts = LabOptions(products=["1005001", "1005002"], variants=["img_parallax", "img_details"])
    out = tmp_path / "out"
    from datetime import datetime
    index = run_lab(opts, CONFIG, db, out, {}, now=datetime(2026, 12, 18, 10, 0, 0), client=object(),
                    voice=voice, lab_file=tmp_path / "none.yaml")
    run_dir = index.parent
    assert run_dir == out / "lab" / "20261218-100000"
    assert written == ["1005001", "1005002"] and voice.calls == 2
    # נועה מדברת פעילה תמיד; בלי FAL_KEY היא נכשלת - הסרטונים בלי פתיחה (ו-❌ בחוקים), בלי fallback
    assert renders == [("1005001", "img_parallax", False), ("1005001", "img_details", False),
                       ("1005002", "img_parallax", False), ("1005002", "img_details", False)]
    script = (run_dir / "1005001" / "script.txt").read_text(encoding="utf-8")
    assert "A. מכירים את זה?" in script and "← נבחר" in script and "ציון: 8/10" in script
    assert "== קריינות ==" in script and "== פייסבוק ==" in script
    page = index.read_text(encoding="utf-8")
    assert 'dir="rtl"' in page and "1005001/img_parallax.mp4" in page and "hook חזק" in page
    assert "❌ לא מוכן" in page and "approved.md" in page and "נועה מדברת לא זמינה" in page
    assert (out / "lab" / "approved.md").exists()
    costs = (run_dir / "costs.txt").read_text(encoding="utf-8")
    assert "Claude" in costs and "$ 0.1000" in costs and "ElevenLabs" in costs
    assert (out / "lab" / "feedback.md").exists() and (out / "lab" / "lab.db").exists()
    assert json.loads((run_dir / "run.json").read_text(encoding="utf-8"))["products"] == ["1005001", "1005002"]
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before   # ה-DB של הייצור לא השתנה
    assert get_ledger() is ledger_before   # היומן הקודם חזר

    # --reuse: בלי Claude ובלי ElevenLabs, אותם מוצרים מהריצה הקודמת, רינדור מחדש
    written.clear()
    renders.clear()
    index2 = run_lab(LabOptions(reuse=True, variants=["img_problem"]), CONFIG, db, out, {},
                     now=datetime(2026, 12, 18, 11, 0, 0), voice=voice, lab_file=tmp_path / "none.yaml")
    assert written == [] and voice.calls == 2
    assert [r[:2] for r in renders] == [("1005001", "img_problem"), ("1005002", "img_problem")]
    second = index2.parent
    assert (second / "1005001" / "voice.mp3").exists()
    assert "20261218-100000" in (second / "1005001" / "script.txt").read_text(encoding="utf-8")
    assert "$ 0.0000" in (second / "costs.txt").read_text(encoding="utf-8")


def test_reuse_fills_missing_voice(tmp_path, monkeypatch):
    db = prod_db(tmp_path)
    monkeypatch.setattr("src.content.writer.write_draft", lambda client, p, *a, **k: make_draft(p))
    monkeypatch.setattr(runner, "render_variant", fake_render([]))
    monkeypatch.setattr("src.content.fx.get_usd_to_ils", lambda default, session=None: (3.5, "test"))
    from datetime import datetime
    out = tmp_path / "out"
    run_lab(LabOptions(products=["1005001"], variants=["img_details"]), CONFIG, db, out, {},
            now=datetime(2026, 12, 18, 10, 0), client=object(), voice=False, lab_file=tmp_path / "none.yaml")
    voice = FakeVoice()
    index = run_lab(LabOptions(reuse=True, variants=["img_details"]), CONFIG, db, out, {},
                    now=datetime(2026, 12, 18, 11, 0), voice=voice, lab_file=tmp_path / "none.yaml")
    assert voice.calls == 1 and (index.parent / "1005001" / "voice.mp3").exists()
    state = json.loads((index.parent / "1005001" / "draft.json").read_text(encoding="utf-8"))
    assert state["voice_path"].endswith("voice.mp3") and not state["warnings"]


def test_run_lab_stops_at_cap(tmp_path, monkeypatch):
    db = prod_db(tmp_path)
    (tmp_path / "lab.yaml").write_text("cost_cap_usd: 0.1\n", encoding="utf-8")
    monkeypatch.setattr("src.content.writer.write_draft",
                        lambda *a, **k: pytest.fail("לא אמורים לכתוב מעבר לתקרה"))
    monkeypatch.setattr("src.content.fx.get_usd_to_ils", lambda default, session=None: (3.5, "test"))
    asked = []
    index = run_lab(LabOptions(products=["1005001"]), CONFIG, db, tmp_path / "out", {},
                    ask=lambda q: asked.append(q) or False, client=object(), voice=FakeVoice(),
                    lab_file=tmp_path / "lab.yaml")
    assert asked and "⛔" in index.read_text(encoding="utf-8")
    assert "⛔" in (index.parent / "costs.txt").read_text(encoding="utf-8")


class FakeTalk:
    """talk_maker למבחן: קליפ לכל מוצר, חוץ ממוצר שנכשל."""

    def __init__(self, fail: str = ""):
        self.made, self.calls, self.fail = 0, [], fail

    def estimate(self, words, voice=None, clip_name=""):
        return 0.15

    def clip(self, words, voice, workdir, hook_type="", clip_name=""):
        product = workdir.name
        self.calls.append((product, hook_type))
        if product == self.fail:
            raise talk.TalkError("בדיקת הזהות נכשלה")
        self.made += 1
        get_ledger().record("fal", 1.8, "seconds", 0.15, "fake lipsync")
        out = workdir / "talk.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return talk.TalkClip(out, "מכירים את זה?", 1.2, 0.15, True, "SFace 0.71", "curious (curious_1)",
                             info={"hook_end": 1.0, "next_start": 1.3, "clip_seconds": 1.15})


def test_run_lab_talk_is_default_one_clip_per_product_no_fallback(tmp_path, monkeypatch):
    db = prod_db(tmp_path)
    renders = []
    monkeypatch.setattr("src.content.writer.write_draft", lambda client, p, *a, **k: make_draft(p))
    monkeypatch.setattr(runner, "render_variant", fake_render(renders))
    monkeypatch.setattr("src.content.fx.get_usd_to_ils", lambda default, session=None: (3.5, "test"))
    asked = []
    maker = FakeTalk(fail="1005002")
    index = run_lab(LabOptions(products=["1005001", "1005002", "1005003"], variants=["img_details", "img_problem"]),
                    CONFIG, db, tmp_path / "out", {}, ask=lambda q: asked.append(q) or False, client=object(),
                    voice=FakeVoice(), talk_maker=maker, lab_file=tmp_path / "none.yaml")
    # 3 מוצרים = 3 קליפים (max_clips 3) בלי לשאול; קליפ אחד לכל מוצר, משותף לשני הווריאנטים
    assert not asked and [c[0] for c in maker.calls] == ["1005001", "1005002", "1005003"]
    assert renders == [("1005001", "img_details", True), ("1005001", "img_problem", True),
                       ("1005002", "img_details", False), ("1005002", "img_problem", False),
                       ("1005003", "img_details", True), ("1005003", "img_problem", True)]
    page = index.read_text(encoding="utf-8")
    assert "בדיקת הזהות נכשלה" in page and "רגש: curious" in page
    costs = (index.parent / "costs.txt").read_text(encoding="utf-8")
    assert "fal" in costs and "$ 0.3000" in costs


def test_unknown_product_and_variant(tmp_path):
    db = prod_db(tmp_path)
    with pytest.raises(runner.LabError):
        runner.parse_variants("video_first,slideshow")
    assert runner.parse_variants("all") == style.ALL_VARIANTS
    with pytest.raises(runner.LabError):
        runner.load_by_ids(db, ["999"])
    assert [p.id for p in runner.load_by_ids(db, ["1005002"])] == ["1005002"]


def test_frames_sheet_and_times(tmp_path):
    from src.lab import report
    assert report.frame_times(8.0) == [0.5, 1.5, 2.5, 3.5, 4.5, 5.5, 6.5, 7.5]
    assert report.frame_times(0) == []
    assert report.qa_text({"ok": True, "vision": "pass", "reasons": []}) == "בדיקה ויזואלית: עברה · vision: pass"
    assert report.qa_text({"ok": False, "retried": True, "vision": "fail", "reasons": ["טקסט על פנים"]}) == (
        "בדיקה ויזואלית: נכשלה (אחרי רינדור חוזר) · vision: fail - טקסט על פנים")


def test_main_lab_flags(monkeypatch, tmp_path):
    import main
    seen = {}

    def fake_run(opts, config, db_path, output_dir, credentials, **kw):
        seen.update(opts=opts, db=db_path)
        return tmp_path / "index.html"

    monkeypatch.setattr("src.lab.runner.run_lab", fake_run)
    monkeypatch.setattr(main, "prepare_accounts", lambda *a: pytest.fail("--lab לא נוגע ב-DB של הייצור"))
    assert main.main(["--lab", "--products", "1,2", "--variants", "img_parallax", "--talk", "--reuse",
                      "--output", str(tmp_path)]) == 0
    opts = seen["opts"]
    assert opts.products == ["1", "2"] and opts.variants == ["img_parallax"] and opts.talk is True and opts.reuse
    assert main.main(["--lab", "--no-talk", "--output", str(tmp_path)]) == 0
    assert seen["opts"].talk is False
    assert main.main(["--lab", "--variants", "nope", "--output", str(tmp_path)]) == 1


def test_lab_output_is_gitignored():
    assert "output/" in (Path(__file__).resolve().parent.parent / ".gitignore").read_text(encoding="utf-8")
    assert os.path.basename(runner.__file__) == "runner.py"


def test_fal_upload_sends_key_only_to_initiate(tmp_path):
    from types import SimpleNamespace

    from src.avatar.fal import STORAGE_INITIATE, FalAvatar
    image = tmp_path / "noa.png"
    image.write_bytes(b"png")
    audio = tmp_path / "hook.mp3"
    audio.write_bytes(b"mp3")
    seen = []

    class Session:
        def request(self, method, url, headers=None, timeout=None, **kw):
            seen.append((method, url, headers, kw.get("json")))
            return SimpleNamespace(status_code=200, json=lambda: {
                "upload_url": "https://storage.example/put?sig=1", "file_url": "https://v3.fal.media/f/hook.mp3"})

        def put(self, url, data=None, headers=None, timeout=None):
            seen.append(("PUT", url, headers, data))
            return SimpleNamespace(status_code=200)

    fal = FalAvatar("secret-key", {"image_path": str(image)}, tmp_path, session=Session())
    assert fal.upload(audio) == "https://v3.fal.media/f/hook.mp3"
    (m1, u1, h1, body), (m2, u2, h2, data) = seen
    assert (m1, u1) == ("POST", STORAGE_INITIATE) and h1["Authorization"] == "Key secret-key"
    assert body == {"content_type": "audio/mpeg", "file_name": "hook.mp3"}
    assert (m2, u2, data) == ("PUT", "https://storage.example/put?sig=1", b"mp3")
    assert "secret-key" not in str(h2)


def test_identity_judge():
    ok = identity.judge([0.7, 0.8, 0.65, None, 0.75, 0.72, 0.9, 0.68], 0.6)
    assert ok.ok and ok.faces == 7 and ok.median == 0.72 and ok.lowest == 0.65
    low = identity.judge([0.5, 0.55, 0.58, 0.62], 0.6)
    assert not low.ok and "0.6" in low.reason and low.median == 0.565
    few = identity.judge([0.9, None, None, None], 0.6)
    assert not few.ok and "מחצית" in few.reason
    assert not identity.judge([], 0.6).ok
    assert "נכשלה" in low.text() and "מתחת לסף 0.6" in low.text()


def test_canonical_image_is_default():
    from src.avatar.fal import AVATAR_DEFAULTS
    root = Path(__file__).resolve().parent.parent
    assert (root / "assets/avatar/noa_canonical.png").exists()
    from src.avatar.fal import avatar_settings
    assert avatar_settings({})["image_path"] == "assets/avatar/noa_canonical.png" and not AVATAR_DEFAULTS["image_path"]
    assert style.LAB_DEFAULTS["talk"]["images"][0] == "assets/avatar/noa_canonical.png"
    assert "Do not change her identity" in style.LAB_DEFAULTS["talk"]["prompt"]


def test_veo_with_wrong_face_is_rejected_before_lipsync(talk_maker, tmp_path):
    maker, fal = talk_maker
    maker._identity = lambda path: identity.judge([0.4] * 8, 0.6)
    with pytest.raises(talk.TalkError, match="Veo"):
        maker.clip(words(), tmp_path / "voice.mp3", tmp_path / "w")
    assert [c[0] for c in fal.calls] == ["fal-ai/veo3.1/fast/image-to-video"]   # בלי lip-sync
    assert not (tmp_path / "cache" / f"veo_{maker.veo_key()}.mp4").exists()   # לא נשאר ב-cache
    assert list((tmp_path / "cache").glob("veo_*.rejected.mp4"))


def test_lipsync_result_with_wrong_face_is_not_used(talk_maker, tmp_path):
    maker, fal = talk_maker
    checks = iter([identity.judge([0.8] * 8, 0.6), identity.judge([0.3] * 8, 0.6)])
    maker._identity = lambda path: next(checks)
    with pytest.raises(talk.TalkError, match="lip-sync"):
        maker.clip(words(), tmp_path / "voice.mp3", tmp_path / "w")
    assert maker.cached(words()) is None and maker.made == 1


def test_identity_unavailable_means_no_clip(talk_maker, tmp_path):
    maker, fal = talk_maker

    def broken(path):
        raise identity.IdentityError("אין OpenCV")
    maker._identity = broken
    with pytest.raises(talk.TalkError, match="בדיקת הזהות לא רצה"):
        maker.clip(words(), tmp_path / "voice.mp3", tmp_path / "w")


def test_lab_runs_claude_vision_also_with_reuse():
    assert style.load_lab(Path("none.yaml"))["reuse_vision"] is True
    assert style.load_lab(Path(__file__).resolve().parent.parent / "lab.yaml")["reuse_vision"] is True


def test_tried_products_lists_products_from_earlier_runs(tmp_path):
    for run, pid in (("20261201-100000", "111"), ("20261202-100000", "222"), ("20261203-100000", "333")):
        (tmp_path / run / pid).mkdir(parents=True)
        (tmp_path / run / pid / "draft.json").write_text("{}", encoding="utf-8")
    (tmp_path / "20261202-100000" / "empty").mkdir()            # בלי draft.json - לא נחשב
    assert runner.tried_products(tmp_path, tmp_path / "20261203-100000") == {"111", "222"}


def test_broll_clips_prefers_approved_and_marks_preview(tmp_path):
    import json as _json
    folder = tmp_path / "P1"
    folder.mkdir()
    for name in ("b1.mp4", "b2.mp4"):
        (folder / name).write_bytes(b"v")
    def write(clips):
        (folder / "broll.json").write_text(_json.dumps({"clips": clips}), encoding="utf-8")
    write([{"file": "b1.mp4", "name": "b1", "approved": False, "problems": ["יד מעוותת"]},
           {"file": "b2.mp4", "name": "b2", "approved": False, "preview": False}])
    clips, note = runner.broll_clips("P1", tmp_path)
    assert [Path(c["file"]).name for c in clips] == ["b1.mp4"] and note.startswith("❌") and "יד מעוותת" in note
    write([{"file": "b1.mp4", "name": "b1", "approved": False}, {"file": "b2.mp4", "name": "b2", "approved": True}])
    clips, note = runner.broll_clips("P1", tmp_path)
    assert [Path(c["file"]).name for c in clips] == ["b2.mp4"] and note.startswith("✅")
    assert runner.broll_clips("NOPE", tmp_path)[0] == []
    assert runner.parse_variants("img_broll") == ["img_broll"] and "img_broll" not in runner.parse_variants("all")
