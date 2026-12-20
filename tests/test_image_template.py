"""תבנית התמונות: קצב החיתוכים, תבניות המשנה, מעברים, רינדור אמיתי עם ffmpeg ושמירה על כללי הפריסה."""

import shutil
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from src.content import image_template as it
from src.content.image_prep import ImageInfo
from src.content.video import FPS, SAFE_BOTTOM, SAFE_TOP, SAFE_X, W, render_reel
from src.content.writer import Draft
from src.core.models import Product
from src.voice.base import Word
from tests.test_image_prep import busy_product, plain_product

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "assets" / "fonts" / "Heebo.ttf"
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg לא מותקן")


def speech(seconds: float, step: float = 0.35) -> list[Word]:
    """מילים כל step שניות (הפסקה קטנה ביניהן) עד seconds."""
    out, t = [], 0.1
    while t + 0.25 < seconds:
        out.append(Word("מילה", round(t, 3), round(t + 0.25, 3)))
        t += step
    return out


def info(key="image_1", cutout=False, full=True) -> ImageInfo:
    i = ImageInfo(key=key, path=Path(f"{key}.jpg"), size=(800, 800), bbox=(200, 200, 600, 600),
                  clean_box=(0, 0, 800, 800))
    i.cutout = Path("cut.png") if cutout else None
    i.big_text = not full
    return i


# ---------- קצב ----------

def test_cuts_every_one_to_one_and_half_seconds_on_word_gaps():
    words = speech(12)
    gaps = it.word_gaps(words)
    cuts = it.pace_cuts(0.0, 12.0, gaps)
    edges = [0.0, *cuts, 12.0]
    lengths = [b - a for a, b in zip(edges, edges[1:])]
    assert all(1.0 - 1e-6 <= x <= 1.5 + 1e-6 for x in lengths[:-1]) and 1.0 <= lengths[-1] <= 2.0
    for cut in cuts:   # כל חיתוך בהפסקה בין מילים (בדיוק של פריים)
        assert any(abs(cut - g) <= 1 / FPS for g in gaps)
        assert not any(w.start < cut - 1 / FPS and cut + 1 / FPS < w.end for w in words)


def test_cuts_without_words_and_remainders():
    assert it.pace_cuts(0.0, 1.4, []) == []                    # קצר: shot אחד
    assert it.pace_cuts(0.0, 1.9, []) == []                    # 1.5-2: אחד (לא שניים קצרים)
    two = it.pace_cuts(0.0, 2.4, [])
    assert len(two) == 1 and abs(two[0] - 1.2) < 0.05          # 2-2.5: שני חצאים
    cuts = it.pace_cuts(0.0, 10.0, [])
    edges = [0.0, *cuts, 10.0]
    assert all(1.0 - 1e-6 <= b - a <= 2.0 for a, b in zip(edges, edges[1:]))


def test_card_start_snaps_to_gap_in_range():
    assert it.card_start(15.0, [], 3.0) == 12.5                # עד 2.5 שניות
    assert it.card_start(15.0, [], 1.0) == 13.5                # לפחות 1.5
    assert abs(it.card_start(15.0, [12.9], 2.0) - 12.9) < 1 / FPS


# ---------- תבניות משנה ----------

@pytest.mark.parametrize("variant", list(it.VARIANTS))
def test_plan_covers_reel_and_ends_with_card(variant):
    infos = [info("image_1", cutout=True), info("image_2"), info("image_3", full=False)]
    shots = it.plan_shots(variant, infos, 15.0, [0.0, 3.0, 8.0, 12.0], speech(14.3))
    assert shots[0].start == 0 and abs(shots[-1].end - 15.0) < 0.01
    for a, b in zip(shots, shots[1:]):
        assert abs(a.end - b.start) < 0.01
    assert shots[-1].kind == "card" and 1.5 <= shots[-1].duration <= 2.5
    assert all(s.duration <= 2.0 + 1e-6 for s in shots[:-1])
    assert len(shots) >= 9                                     # קצב: לא 4 סצנות ארוכות
    assert shots[0].enter == "punch"
    assert {s.enter for s in shots[1:]} <= {"whip", "punch"} and "" not in {s.enter for s in shots[1:]}
    # תמונה עם טקסט גדול - רק בתקריבים (crop של האזור הנקי), לא כ-shot רחב
    assert all(s.kind == "detail" for s in shots if s.image == "image_3")


def test_problem_variant_starts_with_problem_then_solution_punch():
    infos = [info("image_1", cutout=True), info("image_2")]
    shots = it.plan_shots("img_problem", infos, 15.0, [0.0, 3.0, 8.0, 12.0], speech(14.3))
    kinds = [s.kind for s in shots]
    first = kinds.index("solution")
    assert first >= 1 and set(kinds[:first]) == {"problem"}
    assert shots[first].enter == "punch" and shots[first].start >= 2.0
    assert "problem" not in kinds[first:]


def test_variants_differ():
    infos = [info("image_1", cutout=True), info("image_2")]
    plans = {v: [s.kind for s in it.plan_shots(v, infos, 15.0, [0.0, 3.0, 8.0, 12.0], speech(14.3))]
             for v in it.VARIANTS}
    assert plans["img_parallax"].count("parallax") > plans["img_details"].count("parallax")
    assert plans["img_details"].count("detail") > plans["img_parallax"].count("detail")
    assert "problem" in plans["img_problem"] and "problem" not in plans["img_parallax"]


def test_hidden_intro_is_one_cheap_shot():
    shots = it.plan_shots("img_parallax", [info()], 15.0, [0.0, 5.0], speech(14.3), hidden=3.0)
    assert shots[0].kind == "hidden" and shots[0].duration == 3.0 and shots[1].start == 3.0
    assert shots[1].enter == ""     # המעבר מהפתיחה הוא ה-crossfade של נועה


def test_broll_comes_right_after_the_opening_then_photos():
    clips = [{"file": "b1.mp4", "start": 1.0, "seconds": 2.0}, {"file": "b2.mp4", "start": 0.5, "seconds": 1.5}]
    shots = it.plan_shots("img_broll", [info()], 15.0, [0.0, 5.0], speech(14.3), hidden=2.0, broll=clips)
    assert [s.kind for s in shots[:3]] == ["hidden", "broll", "broll"]
    assert (shots[1].start, shots[1].duration, shots[1].video, shots[1].video_start) == (2.0, 2.0, "b1.mp4", 1.0)
    assert shots[2].start == 4.0 and shots[2].duration == 1.5
    assert shots[1].enter == "" and shots[2].enter == "" and shots[3].enter == "punch"   # חיתוך נקי לווידאו
    assert shots[3].kind not in ("broll", "card") and shots[-1].kind == "card"
    assert all(s.image == "" for s in shots if s.kind == "broll")       # לא נספר כתמונה (image_spans)
    assert it.describe(shots)[1]["video"] == "b1.mp4"
    assert "img_broll" not in it.VARIANTS                                # לא בסבב של הייצור


def test_next_variant_rotates_and_persists(tmp_path):
    db = tmp_path / "a.db"
    seen = [it.next_variant(db) for _ in range(4)]
    assert seen == ["img_parallax", "img_problem", "img_details", "img_parallax"]
    assert it.next_variant(None, "abc") == it.next_variant(None, "abc")


def test_motion_expression_has_whip_blur_and_punch():
    expr = it.motion(1.2, 1.0, 1.1, (0.5, 0.6), (0.5, 0.4), "punch", "whip", 1)
    assert "avgblur" in expr and "gt(t,1.12)" in expr and "0.18" in expr
    assert "avgblur" not in it.motion(1.2, 1.0, 1.1, (0.5, 0.5), (0.5, 0.5))


# ---------- רינדור אמיתי ----------

class LocalSession:
    class _Resp:
        def __init__(self, path):
            self.data = Path(path).read_bytes()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            yield self.data

    def get(self, url, timeout=None, stream=False):
        return self._Resp(url.replace("file://", ""))


def draft_with(images: list[Path], scenes=None) -> Draft:
    product = Product(source="t", id="p1", title="x", price=7.5, image_url=f"file://{images[0]}",
                      image_urls=[f"file://{p}" for p in images[1:]])
    scenes = scenes or [{"start_sec": 0, "end_sec": 3, "on_screen_text": "מכירים את זה?"},
                        {"start_sec": 3, "end_sec": 6, "on_screen_text": "הפתרון"},
                        {"start_sec": 6, "end_sec": 8, "on_screen_text": "הלינק בביו"}]
    return Draft(product=product, price_ils=25, facebook_post="", instagram_caption="", reel_script="",
                 reel_caption="", short_name="x", scenes=scenes)


def probe(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True).stdout
    return float(out)


def inside_safe_zone(box) -> bool:
    x0, y0, x1, y1 = box
    return x0 >= SAFE_X and x1 <= W - SAFE_X and y0 >= SAFE_TOP and y1 <= SAFE_BOTTOM


@needs_ffmpeg
def test_render_image_template_without_voice_keeps_layout(tmp_path):
    images = [plain_product(tmp_path / "a.jpg"), busy_product(tmp_path / "b.jpg")]
    manifest: dict = {}
    out = render_reel(draft_with(images), tmp_path / "r.mp4", FONT, session=LocalSession(), preset="ultrafast",
                      image_variant="img_problem", manifest=manifest)
    assert abs(probe(out) - 8.0) < 0.15 and abs(manifest["duration"] - 8.0) < 0.05
    assert manifest["template_variant"] == "img_problem"
    assert len(manifest["shots"]) >= 5 and manifest["shots"][-1]["kind"] == "card"
    layers = manifest["layers"]
    assert all(inside_safe_zone(l["box"]) for l in layers)
    for a, b in zip(layers, layers[1:]):           # אף פעם שתי שכבות טקסט באותו רגע
        assert a["end"] <= b["start"] + 0.01
    assert layers[0]["kind"] == "hook" and layers[-1]["kind"] == "price"


@needs_ffmpeg
def test_render_image_template_with_captions_only_price_card(tmp_path):
    from src.voice.mock import MockVoice
    voice = MockVoice().synthesize("מכירים את זה? יש פתרון קטן שעושה סדר במטבח, וזה עולה רק עשרים וחמישה שקלים.",
                                   tmp_path / "v.mp3")
    images = [plain_product(tmp_path / "a.jpg")]
    manifest: dict = {}
    out = render_reel(draft_with(images), tmp_path / "r.mp4", FONT, session=LocalSession(), preset="ultrafast",
                      voice=voice.audio_path, voice_seconds=voice.duration, words=voice.words,
                      image_variant="img_parallax", manifest=manifest)
    assert out.exists()
    kinds = {l["kind"] for l in manifest["layers"]}
    assert kinds == {"caption", "price"}                       # שכבה אחת: בלי קופסאות טקסט בסצנות
    card = next(l for l in manifest["layers"] if l["kind"] == "price")
    assert all(l["end"] <= card["start"] + 0.01 for l in manifest["layers"] if l["kind"] == "caption")
    assert any(s["kind"] == "parallax" for s in manifest["shots"])


@needs_ffmpeg
def test_render_without_variant_is_unchanged(tmp_path):
    manifest: dict = {}
    render_reel(draft_with([plain_product(tmp_path / "a.jpg")]), tmp_path / "r.mp4", FONT,
                session=LocalSession(), preset="ultrafast", manifest=manifest)
    assert "shots" not in manifest and len(manifest["layers"]) == 3


@needs_ffmpeg
def test_text_image_used_only_as_clean_crop(tmp_path):
    images = [plain_product(tmp_path / "a.jpg"), plain_product(tmp_path / "t.jpg")]
    ocr = lambda p: [(40, 40, 760, 130)] if Path(p).name.startswith("image_2") else []
    manifest: dict = {}
    render_reel(draft_with(images), tmp_path / "r.mp4", FONT, session=LocalSession(), preset="ultrafast",
                image_variant="img_details", ocr=ocr, manifest=manifest)
    assert all(s["kind"] == "detail" for s in manifest["shots"] if s["image"] == "image_2")


def _product_height(layer: Image.Image) -> int:
    """גובה המוצר בשכבה (בלי הצל ובלי השוליים השקופים)."""
    a = layer.getchannel("A").point(lambda v: 255 if v > 200 else 0).getbbox()
    return a[3] - a[1]


def test_parallax_layers_fill_60_percent_of_height(tmp_path):
    from src.content.image_prep import analyze
    i = analyze("image_1", plain_product(tmp_path / "a.jpg"), tmp_path)
    bg, fg, (cx, cy) = it.parallax_layers(i, tmp_path)
    with Image.open(bg) as b, Image.open(fg) as f:
        assert b.size == (1080, 1920) and f.mode == "RGBA"
        assert _product_height(f) >= 0.60 * 1920
        assert cx == 540 and 0 < cy - _product_height(f) / 2 and cy + _product_height(f) / 2 < 1920


def _corners(img: Image.Image) -> list[tuple]:
    w, h = img.size
    return [img.getpixel(p) for p in ((5, 5), (w - 6, 5), (5, h - 6), (w - 6, h - 6), (5, h // 2))]


def test_white_background_becomes_studio_plate(tmp_path):
    """תמונה על רקע לבן: המוצר חתוך על רקע מעוצב (לא לבן), ממלא 60% מהגובה, בלי מתיחה."""
    from src.content.image_prep import analyze
    i = analyze("image_1", plain_product(tmp_path / "a.jpg"), tmp_path)
    assert i.white_bg
    plate, focus, wide = it.hero_plate(i, tmp_path / "hero.jpg")
    with Image.open(plate) as p:
        img = p.convert("RGB")
    assert img.size == (1080, 1920) and not wide
    assert all(min(c) < 240 for c in _corners(img))          # אין פסים / שוליים לבנים
    # המוצר הכחול: גובה >= 60% מהמסך, ויחס הרוחב/גובה נשמר (בלי מתיחה)
    mask = img.convert("HSV").getchannel("S").point(lambda v: 255 if v > 120 else 0)
    x0, y0, x1, y1 = mask.getbbox()
    assert (y1 - y0) >= 0.60 * 1920
    assert abs((x1 - x0) / (y1 - y0) - 300 / 450) < 0.03
    assert abs(focus[1] - it.STUDIO_CY) < 0.01


def test_wide_white_product_gets_wide_plate_and_keeps_60_percent(tmp_path):
    from src.content.image_prep import analyze
    img = Image.new("RGB", (1000, 600), (252, 252, 252))
    from PIL import ImageDraw
    ImageDraw.Draw(img).rectangle((80, 180, 920, 420), fill=(200, 60, 60))   # מוצר רחב (3.5:1)
    img.save(tmp_path / "w.jpg")
    i = analyze("image_1", tmp_path / "w.jpg", tmp_path)
    plate, _, wide = it.hero_plate(i, tmp_path / "hero.jpg")
    with Image.open(plate) as p:
        assert p.height == 1920 and p.width <= round(1080 * it.MAX_WIDE / 2) * 2 + 2
    assert wide        # מוצר רחב: הלוח רחב מהמסך וה-pan עובר לאורכו


def test_white_detail_plate_replaces_white_background(tmp_path):
    from src.content.image_prep import analyze, detail_boxes
    i = analyze("image_1", plain_product(tmp_path / "a.jpg"), tmp_path)
    box = (150, 100, 150 + 360, 100 + 640)        # תקריב שחורג מהמוצר אל הרקע הלבן
    out = it.detail_plate(i, box, tmp_path / "d.jpg")
    with Image.open(out) as p:
        assert p.size == (1080, 1920)
        assert all(min(c) < 240 for c in _corners(p.convert("RGB")))


def test_colored_background_keeps_its_own_studio(tmp_path):
    """רקע אחיד שאינו לבן (שולחן עץ, קיר צבעוני): לא "רקע לבן" - התמונה מוצגת כמו קודם."""
    from src.content.image_prep import analyze
    img = Image.new("RGB", (800, 800), (178, 157, 126))
    from PIL import ImageDraw
    ImageDraw.Draw(img).rounded_rectangle((250, 200, 550, 650), 40, fill=(60, 120, 200))
    img.save(tmp_path / "c.jpg")
    i = analyze("image_1", tmp_path / "c.jpg", tmp_path)
    assert i.plain_bg and i.cutout and not i.white_bg


def test_palette_contrasts_with_product():
    from PIL import Image as I
    steel = I.new("RGBA", (40, 40), (190, 192, 195, 255))
    assert it.product_palette(steel) == "peach"
    green = I.new("RGBA", (40, 40), (60, 160, 70, 255))
    assert it.product_palette(green) != "sage"


# ---------- "וידאו קודם" עם סרטון קצר מהקריינות ----------

def test_plan_clips_unique_never_repeats():
    from src.content.video import plan_clips_unique
    plan = plan_clips_unique([(0.0, 5.0), (7.0, 9.0), (12.0, 20.0)], [3.0, 3.0, 1.5, 4.0, 2.0])
    assert plan == [(0.0, False), (12.0, False), (15.0, False), None, (16.5, False)]
    used = [(s, s + d) for p, d in zip(plan, [3.0, 3.0, 1.5, 4.0, 2.0]) if p for s in [p[0]]]
    for i, (a0, a1) in enumerate(used):          # אין חפיפה בין קטעים
        assert all(a1 <= b0 or b1 <= a0 for b0, b1 in used[i + 1:])


def test_shots_between_fill_scene_with_pacing():
    infos = [info("image_1", cutout=True), info("image_2")]
    shots = it.shots_between(4.0, 9.0, infos, speech(10))
    assert shots[0].start == 4.0 and abs(shots[-1].end - 9.0) < 0.01
    assert shots[0].enter == "punch" and {s.kind for s in shots} <= {"detail", "parallax", "hero"}
    assert all(1.0 - 1e-6 <= s.duration <= 2.0 for s in shots)


@needs_ffmpeg
def test_video_first_short_video_fills_with_image_shots(tmp_path):
    video = tmp_path / "seller.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=540x960:rate=30:duration=4",
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    images = [plain_product(tmp_path / "a.jpg")]
    scenes = [{"start_sec": 0, "end_sec": 3, "on_screen_text": "רגע!"},
              {"start_sec": 3, "end_sec": 6, "on_screen_text": ""},
              {"start_sec": 6, "end_sec": 9, "on_screen_text": ""},
              {"start_sec": 9, "end_sec": 11, "on_screen_text": "הלינק בביו"}]
    manifest: dict = {}
    out = render_reel(draft_with(images, scenes), tmp_path / "r.mp4", FONT, session=LocalSession(),
                      preset="ultrafast", video_ranges=[(0.0, 4.0)], video_file=video, manifest=manifest)
    assert abs(probe(out) - 11.0) < 0.2
    # 4 שניות וידאו: הסצנה הראשונה מהסרטון, השנייה והשלישית מתמונות המוצר (בלי חזרה)
    assert manifest["image_fill"] == [[3.0, 6.0], [6.0, 9.0]]


@needs_ffmpeg
def test_video_first_without_images_keeps_old_behavior(tmp_path, monkeypatch):
    import src.content.video as video_mod
    video = tmp_path / "seller.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=540x960:rate=30:duration=4",
                    "-pix_fmt", "yuv420p", str(video)], check=True)
    scenes = [{"start_sec": 0, "end_sec": 3, "on_screen_text": "רגע!"},
              {"start_sec": 3, "end_sec": 6, "on_screen_text": ""},
              {"start_sec": 6, "end_sec": 8, "on_screen_text": "הלינק בביו"}]
    monkeypatch.setattr(video_mod, "collect_media", lambda *a, **k: {"video": video})
    manifest: dict = {}
    out = render_reel(draft_with([tmp_path / "none.jpg"], scenes), tmp_path / "r.mp4", FONT,
                      preset="ultrafast", video_ranges=[(0.0, 4.0)], video_file=video, manifest=manifest)
    assert out.exists() and "image_fill" not in manifest


# ---------- runner: סבב, שמירה בטיוטה, רינדור מאוחר ----------

def test_runner_rotates_variants_and_keeps_existing(tmp_path, monkeypatch):
    from src.content import image_prep, runner
    monkeypatch.setattr(image_prep, "tesseract_boxes", lambda *a, **k: None)
    db = tmp_path / "a.db"
    seen = []
    for _ in range(3):
        d = draft_with([tmp_path / "x.jpg"])
        params = runner.choose_template(d, {}, tmp_path, db)
        assert params["image_variant"] == d.template_variant and d.to_dict()["template_variant"] == d.template_variant
        seen.append(d.template_variant)
    assert sorted(seen) == sorted(it.VARIANTS)
    again = draft_with([tmp_path / "x.jpg"])
    again.template_variant = "img_details"                     # רינדור חוזר: אותה תבנית
    assert runner.choose_template(again, {}, tmp_path, db)["image_variant"] == "img_details"


def test_runner_passes_ocr_when_tesseract_present(tmp_path, monkeypatch):
    from src.content import image_prep, runner
    monkeypatch.setattr(image_prep, "make_ocr_boxes", lambda langs="", engine="auto": "OCR")
    params = runner.choose_template(draft_with([tmp_path / "x.jpg"]), {}, tmp_path, None)
    assert params["ocr"] == "OCR"
    off = {"image_template": {"ocr": False}}
    assert "ocr" not in runner.choose_template(draft_with([tmp_path / "x.jpg"]), off, tmp_path, None)


def test_late_render_keeps_variant_and_saves_template(tmp_path):
    import json
    from src.content.render import draft_from_data
    from src.publish import queue
    d = draft_with([tmp_path / "x.jpg"])
    d.template, d.template_variant = "images", "img_problem"
    assert draft_from_data(d.to_dict()).template_variant == "img_problem"
    db = tmp_path / "q.db"
    from datetime import datetime
    draft_id = queue.add_draft(db, d, datetime(2026, 12, 16, 9, 0))
    queue.set_video(db, draft_id, "v.mp4", "", None, "images", "img_details")
    data = json.loads(queue.get_draft(db, draft_id)["data"])
    assert data["template"] == "images" and data["template_variant"] == "img_details"


@needs_ffmpeg
def test_render_excludes_images_flagged_by_vision_and_maps_spans(tmp_path):
    images = [plain_product(tmp_path / "a.jpg"), busy_product(tmp_path / "b.jpg")]
    manifest: dict = {}
    render_reel(draft_with(images), tmp_path / "r.mp4", FONT, session=LocalSession(), preset="ultrafast",
                image_variant="img_details", manifest=manifest)
    used = {s["image"] for s in manifest["image_spans"]}
    assert len(used) == 2 and manifest["image_spans"][0]["start"] == 0.0
    from src.content.reel_qa import image_at
    assert image_at(manifest, manifest["image_spans"][0]["start"] + 0.01) == manifest["image_spans"][0]["image"]
    drop = sorted(used)[0]
    manifest2: dict = {}
    render_reel(draft_with(images), tmp_path / "r2.mp4", FONT, session=LocalSession(), preset="ultrafast",
                image_variant="img_details", manifest=manifest2, exclude_images=[drop])
    assert drop not in {s["image"] for s in manifest2["image_spans"]}


def test_whip_blur_is_at_most_two_tenths_of_a_second():
    from src.content.image_template import MAX_WHIP_BLUR, WHIP_BLUR, whip_blur_seconds
    shots = [it.Shot(0.0, 1.2, "hero", "image_1"), it.Shot(1.2, 1.3, "hero", "image_2"), it.Shot(2.5, 1.2, "hero", "image_1")]
    it._transitions(shots)
    described = it.describe(shots)
    assert any(s["exit"] == "whip" for s in described)
    assert whip_blur_seconds(described) == pytest.approx(2 * WHIP_BLUR) and 2 * WHIP_BLUR <= MAX_WHIP_BLUR
    expr = it.motion(1.2, 1.0, 1.1, (0.5, 0.5), (0.5, 0.5), enter="whip", exit="whip")
    assert f"lt(t,{WHIP_BLUR:g})" in expr and f"gt(t,{1.2 - WHIP_BLUR:g})" in expr


@needs_ffmpeg
def test_render_refuses_when_every_image_was_excluded(tmp_path):
    from src.content.video import VideoError
    images = [plain_product(tmp_path / "a.jpg"), busy_product(tmp_path / "b.jpg")]
    with pytest.raises(VideoError, match="אין תמונות נקיות"):
        render_reel(draft_with(images), tmp_path / "r.mp4", FONT, session=LocalSession(), preset="ultrafast",
                    image_variant="img_details", exclude_images=["image_1", "image_2"])


def _runs(shots, attr="image") -> int:
    """הרצף הארוך ביותר של אותו ערך (בלי פתיחה מוסתרת וכרטיס מחיר)."""
    body = [getattr(s, attr) if attr != "look" else it._look(s) for s in shots if s.kind not in ("hidden", "card")]
    best = run = 1
    for a, b in zip(body, body[1:]):
        run = run + 1 if a == b else 1
        best = max(best, run)
    return best


@pytest.mark.parametrize("variant", list(it.VARIANTS))
@pytest.mark.parametrize("infos", [
    [info("image_1", cutout=True), info("image_2"), info("image_3")],
    [info("image_1", cutout=True), info("image_2", cutout=True)],
    # תמונה אחת במלואה, השאר רק לתקריבים (טקסט גדול)
    [info("image_1", cutout=True), info("image_2", full=False), info("image_3", full=False)],
])
def test_same_image_at_most_twice_in_a_row(variant, infos):
    shots = it.plan_shots(variant, infos, 20.0, [0.0, 5.0, 12.0], speech(20))
    assert _runs(shots) <= it.MAX_REPEAT


@pytest.mark.parametrize("variant", list(it.VARIANTS))
def test_single_image_changes_framing_every_shot(variant):
    shots = it.plan_shots(variant, [info("image_1", cutout=True)], 20.0, [0.0, 5.0, 12.0], speech(20))
    assert _runs(shots, "look") == 1      # תמונה אחת: כל shot במסגור אחר מהקודם (תקריב / חלון אחר)


@pytest.mark.parametrize("variant", list(it.VARIANTS))
def test_in_use_image_with_detail_gets_one_wide_shot(variant):
    """צילום בשימוש עם פרט מה-vision (המשקל מתחת לצלחת): shot רחב אחד, השאר על הפרט."""
    jam = info("image_1")
    jam.scene, jam.focus = "in_use", (300, 450, 500, 560)
    infos = [jam, info("image_2", cutout=True)]
    shots = it.plan_shots(variant, infos, 20.0, [0.0, 5.0, 12.0], speech(20))
    body = [s for s in shots if s.kind not in ("hidden", "card")]
    jam_wide = [s for s in body if s.image == "image_1" and not s.box]
    jam_close = [s for s in body if s.image == "image_1" and s.box]
    assert len(jam_wide) <= it.MAX_WIDE_IN_USE and jam_close
    focus_box = it._Picker(infos).boxes["image_1"][0]
    assert all(s.box == focus_box for s in jam_close)
    assert _runs(shots) <= it.MAX_REPEAT and _runs(shots, "look") == 1


@pytest.mark.parametrize("variant", list(it.VARIANTS))
def test_same_image_at_most_three_times_per_video(variant):
    """תמונה אחת שמותר להציג במלואה + ארבע לתקריבים בלבד: אף תמונה לא ביותר מ-3 shots."""
    infos = [info("image_1", cutout=True), *(info(f"image_{n}", full=False) for n in range(2, 6))]
    shots = it.plan_shots(variant, infos, 20.0, [0.0, 5.0, 12.0], speech(20))
    body = [s.image for s in shots if s.kind not in ("hidden", "card")]
    assert len(body) > 3 * 2 and max(body.count(k) for k in set(body)) <= it.MAX_PER_VIDEO
    assert _runs(shots) <= it.MAX_REPEAT


def test_cap_gives_way_when_there_is_no_other_image():
    shots = it.plan_shots("img_details", [info("image_1", cutout=True)], 20.0, [0.0, 5.0, 12.0], speech(20))
    assert len([s for s in shots if s.kind not in ("hidden", "card")]) > it.MAX_PER_VIDEO   # אין ברירה


def test_white_close_up_of_non_white_image_goes_on_studio(tmp_path):
    """תמונה שכולה לא "רקע לבן" (צילום בצד שמאל, כמו "Step 1 / Step 2"), ותקריב על החלק הלבן שלה:
    הרקע הלבן של התקריב מוחלף ברקע המעוצב."""
    import random

    from PIL import ImageDraw

    from src.content.image_prep import analyze
    rnd = random.Random(3)
    img = Image.new("RGB", (800, 800), (252, 252, 252))
    draw = ImageDraw.Draw(img)
    for y in range(0, 800, 10):                                     # צילום "עמוס" בחצי השמאלי
        for x in range(0, 380, 10):
            draw.rectangle((x, y, x + 9, y + 9), fill=(rnd.randint(40, 200), rnd.randint(60, 160), 90))
    draw.rectangle((520, 400, 700, 650), fill=(40, 40, 40))         # המוצר (מסננת כהה) על הלבן
    img.save(tmp_path / "s.jpg")
    i = analyze("image_1", tmp_path / "s.jpg", tmp_path)
    assert not i.white_bg
    out = it.detail_plate(i, (430, 300, i.size[0], 780), tmp_path / "d.jpg")   # בתוך התמונה (אחרי חיתוך השוליים)
    with Image.open(out) as p:
        assert all(min(c) < 240 for c in _corners(p.convert("RGB")))     # לא לבן בשוליים
    # תקריב על הצילום העמוס - כמו קודם (crop רגיל)
    out2 = it.detail_plate(i, (0, 0, 360, 640), tmp_path / "d2.jpg")
    with Image.open(out2) as p, Image.open(tmp_path / "s.jpg") as src:
        a = p.convert("RGB").resize((360, 640)).getpixel((185, 205))
        b = src.convert("RGB").getpixel((185, 205))
        assert sum(abs(x - y) for x, y in zip(a, b)) < 60
