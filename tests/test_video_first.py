"""בדיקות לתבנית "וידאו קודם": בדיקת וידאו המוכר, תכנון הקטעים, פתיחת נועה מקליפ התגובה, בונוס בבחירה."""

import json
import random
import subprocess
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from src.avatar import reaction
from src.content import runner, video_check as vc
from src.content.selector import select_for_content
from src.content.video import card_durations, plan_clips, render_reel, voice_mix_filter
from src.content.writer import write_draft
from src.voice.base import Word
from tests.test_content import CFG, PROMPT, RATE, FakeClient, good_data, product, response

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "assets" / "fonts" / "Heebo.ttf"
VCFG = dict(vc.CHECK_DEFAULTS)


def words(*spec):
    return [Word(t, s, e) for t, s, e in spec]


# ---------- OCR ----------

def test_parse_tsv_keeps_confident_words_only():
    tsv = ("level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
           "5\t1\t1\t1\t1\t1\t0\t0\t10\t10\t91\tSALE\n"
           "5\t1\t1\t1\t1\t2\t0\t0\t10\t10\t40\tNOISE\n"        # ביטחון נמוך
           "5\t1\t1\t1\t1\t3\t0\t0\t10\t10\t95\t|:\n"           # סימנים, לא מילה
           "5\t1\t1\t1\t1\t4\t0\t0\t10\t10\t88\t准确把控\n"
           "4\t1\t1\t1\t1\t0\t0\t0\t10\t10\t-1\t\n")
    assert vc.parse_tsv(tsv, 70) == ["SALE", "准确把控"]


def test_rapid_ocr_filters_by_score_and_noise(monkeypatch):
    import sys, types
    box = [[0, 0], [1, 0], [1, 1], [0, 1]]

    class FakeRapid:
        def __call__(self, path):
            return [[box, "FANTA", 0.9], [box, "aziba", 0.55], [box, "x1", 0.99], [box, "包邮", 0.3]], 0.1

    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", types.SimpleNamespace(RapidOCR=FakeRapid))
    assert vc.rapid_ocr(50)(Path("f.jpg")) == ["FANTA", "aziba"]   # "x1" קצר מדי, 包邮 בביטחון נמוך
    assert vc.make_ocr({**VCFG, "ocr_engine": "rapidocr"}) is not None


def test_make_ocr_falls_back_to_tesseract(monkeypatch):
    monkeypatch.setattr(vc, "rapid_ocr", lambda conf: None)
    monkeypatch.setattr(vc, "tesseract_ocr", lambda langs, conf: "tess")
    assert vc.make_ocr(VCFG) == "tess"
    assert vc.make_ocr({**VCFG, "ocr_engine": "rapidocr"}) is None


# ---------- החלטה ----------

def test_low_resolution_is_unusable():
    result = vc.decide(20, 320, 240, [], [], [], VCFG)
    assert result.usable_seconds == 0 and "רזולוציה" in result.reason and not result.usable()


def test_text_frames_are_cut_out():
    times = [0.5 + i for i in range(20)]
    text = [["Mazola"] if t in (0.5, 9.5, 19.5) else [] for t in times]
    result = vc.decide(20, 720, 720, times, text, [False] * 20, VCFG)
    assert not result.ad_like
    assert result.ranges == [(1.5, 8.5), (10.5, 18.5)]   # חצי שנייה מכל צד של כל פריים פסול
    assert result.usable_seconds == 15 and result.usable()


def test_too_little_left_falls_back_to_images():
    times = [0.5 + i for i in range(10)]
    overlay = [i % 3 == 0 for i in range(10)]
    result = vc.decide(10, 720, 720, times, [[]] * 10, overlay, VCFG)
    assert result.usable_seconds < 6 and not result.usable() and "שניות שמישות" in result.reason


@pytest.mark.parametrize("text, overlay, why", [
    ([["Buy", "Now"]] + [[]] * 9, [False] * 10, "מילים של מודעה"),
    ([[]] * 10, [True] * 7 + [False] * 3, "overlay קבוע"),
    ([["多功能精准"]] * 6 + [[]] * 4, [False] * 10, "טקסט על רוב"),
])
def test_ad_like_videos_are_rejected(text, overlay, why):
    times = [0.5 + i for i in range(10)]
    result = vc.decide(10, 720, 720, times, text, overlay, VCFG)
    assert result.ad_like and why in result.reason and not result.usable() and result.ranges == []


# ---------- overlay / REC ----------

def scene(seed: int, rec: bool) -> Image.Image:
    """פריים סינתטי: כל seed = "סצנה" אחרת (צבע ומיקום אחרים), ו-REC קבוע בפינה."""
    rng = random.Random(seed)
    img = Image.new("RGB", (720, 720), tuple(rng.randrange(40, 200) for _ in range(3)))
    draw = ImageDraw.Draw(img)
    for _ in range(6):
        x, y = rng.randrange(100, 560), rng.randrange(100, 560)
        draw.ellipse((x, y, x + rng.randrange(40, 160), y + rng.randrange(40, 160)),
                     fill=tuple(rng.randrange(256) for _ in range(3)))
    if rec:
        draw.rectangle((560, 640, 700, 700), fill=(90, 90, 90))
        draw.ellipse((572, 660, 590, 678), fill=(255, 0, 0))
        draw.text((600, 652), "REC", fill=(255, 255, 255), font_size=36)
    return img


def test_static_rec_overlay_is_detected():
    frames = [scene(i, rec=True) for i in range(8)]
    mask = vc.overlay_mask(frames)
    assert mask is not None
    left, top, right, bottom = mask.getbbox()
    assert left > 150 and top > 180                   # בפינה הימנית התחתונה (240 פיקסלים רוחב)
    assert all(vc.overlay_in_frame(f, mask) for f in frames)
    assert not vc.overlay_in_frame(scene(99, rec=False), mask)


def test_clean_video_and_static_shot_have_no_overlay():
    assert vc.overlay_mask([scene(i, rec=False) for i in range(8)]) is None
    still = scene(1, rec=False)
    assert vc.overlay_mask([still.copy() for _ in range(8)]) is None   # צילום סטטי: אי אפשר לקבוע


# ---------- analyze / cache (ffmpeg אמיתי) ----------

def make_video(path: Path, seconds: int = 10, size: str = "640x640") -> Path:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30",
                    "-t", str(seconds), "-pix_fmt", "yuv420p", str(path)], check=True)
    return path


def test_analyze_uses_ocr_per_frame(tmp_path):
    video = make_video(tmp_path / "v.mp4")
    seen = []

    def fake_ocr(frame):
        seen.append(frame.name)
        return ["包邮"] if len(seen) == 3 else []        # פריים שלישי (2.5s) עם טקסט

    result = vc.analyze(video, {**VCFG, "sample_seconds": 1.0}, ocr=fake_ocr)
    assert len(seen) == 10
    assert result.ad_like and "מודעה" in result.reason      # "包邮" = משלוח חינם: מילה של מודעה


def test_analyze_without_tesseract_is_not_used_and_not_cached(tmp_path, monkeypatch):
    video = make_video(tmp_path / "v.mp4", seconds=2)
    monkeypatch.setattr(vc, "make_ocr", lambda cfg: None)   # אין מנוע OCR מותקן
    result = vc.analyze(video, VCFG)
    assert not result.usable() and "OCR" in result.reason and result.cache is False


def test_check_product_caches_by_url(tmp_path, monkeypatch):
    calls = []

    def fake_download(url, dest, limit, session=None):
        dest.write_bytes(b"x")
        return dest

    def fake_analyze(path, cfg, ffmpeg):
        calls.append(path)
        return vc.VideoCheck(usable_seconds=8, ranges=[(0.0, 8.0)], width=720, height=720, duration=8)

    monkeypatch.setattr("src.content.video._download", fake_download)
    p = product(id="9", video_url="https://v.example/9.mp4")
    db = tmp_path / "a.db"
    first = vc.check_product(p, db, VCFG, tmp_path / "cache", analyzer=fake_analyze)
    second = vc.check_product(p, db, VCFG, tmp_path / "cache", analyzer=fake_analyze)
    assert len(calls) == 1 and second.ranges == [(0.0, 8.0)] and second.usable()
    assert Path(first.path).name == "aliexpress_9.mp4" and second.path == first.path
    p.video_url = "https://v.example/9-new.mp4"           # סרטון חדש = בדיקה חדשה
    vc.check_product(p, db, VCFG, tmp_path / "cache", analyzer=fake_analyze)
    assert len(calls) == 2


# ---------- תכנון הקטעים והכרטיס ----------

def test_card_is_at_most_2_5_seconds():
    assert card_durations([3.0, 4.0, 5.2]) == [3.0, 6.7, 2.5]
    assert card_durations([3.0, 2.0]) == [3.0, 2.0]


def test_plan_clips_stays_inside_usable_ranges():
    ranges = [(0.0, 5.0), (7.0, 9.0), (12.0, 20.0)]
    plan = plan_clips(ranges, [3.0, 3.0, 1.5, 4.0])
    assert plan == [(0.0, False), (12.0, False), (15.0, False), (0.0, False)]   # 4s לא נכנס ב-16.5: חוזר להתחלה
    for (start, padded), d in zip(plan, [3.0, 3.0, 1.5, 4.0]):
        assert any(a <= start and start + d <= b for a, b in ranges)
    # סצנה ארוכה מכל קטע: הקטע הארוך ביותר, עם הקפאת הפריים האחרון
    assert plan_clips([(0.0, 2.0), (5.0, 8.0)], [4.0]) == [(5.0, True)]


def test_voice_delay_in_mix():
    assert "adelay=530:all=1" in voice_mix_filter(0, 15, True, 0.53)
    assert "adelay" not in voice_mix_filter(0, 15, True)


# ---------- פתיחת נועה ----------

def wait_clip():
    return reaction.load_reaction(ROOT / "assets" / "avatar" / "reactions" / "wait.yaml")


def test_reaction_yaml_and_clip_exist():
    data = wait_clip()
    assert data["path"].exists()
    g = data["gestures"]
    assert g["finger_up"] < g["hold_end"] < g["point"] < g["point_end"] <= data["end"]


def test_align_puts_first_word_on_finger_and_second_on_point():
    clip = wait_clip()
    hook = words(("רגע,", 0.05, 0.4), ("לפני", 0.7, 0.95), ("שאתם", 1.0, 1.3), ("גוללים", 1.35, 1.8))
    timing = reaction.align(hook, clip)
    g = clip["gestures"]
    assert timing["voice_offset"] + 0.05 == pytest.approx(g["finger_up"])
    # ההצבעה (אחרי הקיצור) מגיעה עם המילה השנייה
    assert g["point"] - timing["trim"] == pytest.approx(timing["voice_offset"] + 0.7, abs=0.01)
    assert timing["seconds"] == pytest.approx(clip["end"] - timing["trim"])
    assert 2.0 <= timing["seconds"] <= 4.0


def test_align_without_trim_when_speech_is_slow():
    clip = wait_clip()
    timing = reaction.align(words(("רגע", 0.0, 0.5), ("תראו", 2.0, 2.4)), clip)
    assert timing["trim"] == 0 and timing["seconds"] == clip["end"]    # הקליפ כולו (בלי חיתוך)


def test_build_clip_is_shorter_by_trim(tmp_path):
    clip = wait_clip()
    out = reaction.build_clip(clip, 0.8, tmp_path)
    duration = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                                     "-of", "csv=p=0", str(out)], capture_output=True, text=True).stdout)
    assert duration == pytest.approx(clip["end"] - 0.8, abs=0.08)
    assert reaction.build_clip(clip, 0.8, tmp_path) == out          # מה-cache
    assert reaction.build_clip(clip, 0.0, tmp_path) == clip["path"]


def test_opening_params_for_render(tmp_path):
    cfg = reaction.reaction_settings({"reaction": {"enabled": True,
                                                   "clip": str(ROOT / "assets/avatar/reactions/wait.yaml")}})
    params = reaction.opening(words(("רגע", 0.0, 0.4), ("לפני", 0.6, 0.9)), cfg, tmp_path)
    assert set(params) == {"intro", "intro_seconds", "crossfade", "voice_offset", "intro_faces"}
    # הפנים של נועה מה-YAML: מעל פס הכתוביות (הסנטר מעל ראש הכתובית)
    (x0, y0, x1, y1), = params["intro_faces"]
    assert 300 < y0 < y1 < 1100 and x0 < 540 < x1
    assert Path(params["intro"]).exists() and params["voice_offset"] > 0
    assert reaction.opening([], cfg, tmp_path) == {}


# ---------- בחירה ----------

def test_video_bonus_lifts_product_in_selection():
    with_video = product(id="v", category="a", orders=10000)
    better = product(id="b", category="a", orders=12000)
    assert select_for_content([with_video, better], 1)[0].id == "b"
    assert select_for_content([with_video, better], 1, bonus={("aliexpress", "v"): 1.3})[0].id == "v"


def test_video_bonus_checks_top_candidates_only(tmp_path, monkeypatch):
    checked = []

    def fake_check(p, db, cfg, cache, ffmpeg="ffmpeg", **kw):
        checked.append(p.id)
        return vc.VideoCheck(usable_seconds=10 if p.id == "v1" else 2, ranges=[(0.0, 10.0)])

    monkeypatch.setattr(vc, "check_product", fake_check)
    products = [product(id=f"v{i}", orders=20000 - i, video_url=f"https://v/{i}.mp4") for i in range(5)]
    products.append(product(id="none", orders=99999))
    cfg = {"video_check": {"check_top": 3}}
    bonus = runner.video_bonus(products, cfg, tmp_path / "a.db", tmp_path, {("aliexpress", "v0")})
    assert checked == ["v1", "v2", "v3"]                 # v0 ב-cooldown, "none" בלי וידאו
    assert bonus == {("aliexpress", "v1"): 1.3}


# ---------- בחירת תבנית ----------

def draft_with_video(**kw):
    draft = write_draft(FakeClient(response(good_data())), product(video_url="https://v/1.mp4", **kw),
                        RATE, PROMPT, CFG)
    draft.short_name = "קופסת ביצים"
    return draft


def test_template_video_first_when_usable(tmp_path, monkeypatch):
    monkeypatch.setattr(vc, "check_product", lambda *a, **k: vc.VideoCheck(
        usable_seconds=12, ranges=[(1.0, 13.0)], path=str(tmp_path / "v.mp4")))
    draft = draft_with_video()
    params = runner.choose_template(draft, {}, tmp_path, None)
    assert draft.template == "video_first" and params["video_ranges"] == [(1.0, 13.0)]
    assert draft.to_dict()["template"] == "video_first"


def test_ad_like_video_is_not_used_and_flagged(tmp_path, monkeypatch):
    monkeypatch.setattr(vc, "check_product", lambda *a, **k: vc.VideoCheck(
        usable_seconds=0, ad_like=True, reason="לוגו / overlay קבוע על הסרטון"))
    alerts = []
    draft = draft_with_video()
    params = runner.choose_template(draft, {}, tmp_path, None, alerts.append)
    assert params["use_video"] is False and draft.template == "images"
    assert params["image_variant"] == draft.template_variant != ""      # תבנית התמונות בקצב
    assert len(alerts) == 1 and "פרסומת" in alerts[0] and "קופסת ביצים" in alerts[0]


def test_short_video_and_no_video_use_images(tmp_path, monkeypatch):
    monkeypatch.setattr(vc, "check_product", lambda *a, **k: vc.VideoCheck(usable_seconds=4, ranges=[(0, 4)]))
    alerts = []
    draft = draft_with_video()
    off = {"image_template": {"enabled": False}}     # בלי תבנית התמונות החדשה = כמו קודם
    assert runner.choose_template(draft, off, tmp_path, None, alerts.append) == {"use_video": False}
    assert alerts == []
    plain = write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    assert runner.choose_template(plain, off, tmp_path, None) == {} and plain.template == "images"
    assert "image_variant" in runner.choose_template(plain, {}, tmp_path, None)


# ---------- רינדור (ffmpeg אמיתי) ----------

def duration_of(path: Path) -> float:
    return float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                 str(path)], capture_output=True, text=True).stdout)


def test_render_video_first_with_voice_offset_and_card(tmp_path):
    video = make_video(tmp_path / "seller.mp4", seconds=12, size="540x960")
    voice = tmp_path / "voice.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=6",
                    str(voice)], check=True)
    spoken = words(("רגע", 0.0, 0.4), ("לפני", 0.6, 1.0), ("שאתם", 1.1, 1.6), ("גוללים", 1.7, 2.4),
                   ("זה", 3.0, 3.3), ("מעולה", 3.4, 4.2), ("הלינק", 4.6, 5.2), ("בביו", 5.3, 5.8))
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 3, "on_screen_text": "רגע!", "media": "image_1"},
                    {"start_sec": 3, "end_sec": 6, "on_screen_text": "טקסט שלא יופיע", "media": "image_1"},
                    {"start_sec": 6, "end_sec": 8, "on_screen_text": "הלינק בביו", "media": "image_1"}]
    out = render_reel(draft, tmp_path / "reel.mp4", FONT, voice=voice, voice_seconds=6.0, words=spoken,
                      voice_offset=0.5, video_ranges=[(0.0, 4.0), (6.0, 12.0)], video_file=video)
    # הקול מתחיל ב-0.5 ונגמר ב-6.3, + חצי שנייה: לפחות 6.8 שניות
    assert 6.7 <= duration_of(out) <= 8.6


def test_render_images_template_ignores_video(tmp_path):
    video = make_video(tmp_path / "seller.mp4", seconds=3)
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 1, "on_screen_text": "מכירים?", "media": "video"},
                    {"start_sec": 1, "end_sec": 2, "on_screen_text": "הלינק בביו", "media": "video"}]
    out = render_reel(draft, tmp_path / "reel.mp4", FONT, video_file=video, use_video=False)
    assert 1.9 <= duration_of(out) <= 2.2


def test_render_video_first_with_opening_keeps_full_length(tmp_path):
    """רגרסיה: פתיחה (xfade) + סצנות וידאו + כרטיס תמונה - הכרטיס לא נחתך מהסוף."""
    video = make_video(tmp_path / "seller.mp4", seconds=12, size="540x960")
    image = tmp_path / "card.jpg"
    Image.new("RGB", (800, 800), (200, 120, 60)).save(image)
    voice = tmp_path / "voice.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=6",
                    str(voice)], check=True)
    spoken = words(("רגע", 0.0, 0.4), ("לפני", 0.6, 1.0), ("זה", 3.0, 3.3), ("בביו", 5.3, 5.8))
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 3, "on_screen_text": "רגע!", "media": "image_1"},
                    {"start_sec": 3, "end_sec": 6, "on_screen_text": "", "media": "image_1"},
                    {"start_sec": 6, "end_sec": 8, "on_screen_text": "הלינק בביו", "media": "image_1"}]
    import src.content.video as video_mod
    real = video_mod.collect_media
    video_mod.collect_media = lambda d, folder, session=None, **kw: {**real(d, folder, session, **kw),
                                                                     "image_1": image}
    try:
        opening = reaction.opening(spoken, reaction.reaction_settings(
            {"reaction": {"enabled": True, "clip": str(ROOT / "assets/avatar/reactions/wait.yaml")}}),
            tmp_path / "av")
        out = render_reel(draft, tmp_path / "reel.mp4", FONT, voice=voice, voice_seconds=6.0, words=spoken,
                          video_ranges=[(0.0, 12.0)], video_file=video, **opening)
    finally:
        video_mod.collect_media = real
    expected = opening["voice_offset"] + 5.8 + 0.5
    assert duration_of(out) >= expected - 0.1
