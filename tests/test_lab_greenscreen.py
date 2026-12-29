"""greenscreen (מעבדה בלבד): אותם חוקים כמו שאר התבניות - בדיקת תמונות המקור, חיתוך לוגו, 3 שימושים לתמונה,
visual_qa על הקומפוזיציה וכל החוקים של approved.md. Claude, ההורדות וה-lip-sync הם mock; הרינדור אמיתי (ffmpeg)."""

import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from src.content import reel_qa, video
from src.content.image_template import MAX_PER_VIDEO
from src.content.runner import CONTENT_DEFAULTS
from src.lab import approved
from src.lab import greenscreen as gs
from src.voice.base import Word
from tests.test_approval import a_draft

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "assets" / "fonts" / "Heebo.ttf"
FACE = [0.3, 0.2, 0.7, 0.45]
WORDS = [Word("ספוג", 0.0, 0.4), Word("רטוב?", 0.45, 1.0), Word("יש", 1.4, 1.6), Word("מתקן.", 1.65, 2.3),
         Word("עשרים", 2.7, 3.1), Word("שקלים.", 3.15, 3.6)]
VOICE_END, TOTAL = 3.6, 4.8
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="אין ffmpeg")


# ---------- תכנון ----------

@pytest.mark.parametrize("images, phrases", [(1, 2), (1, 9), (2, 6), (2, 11), (3, 5), (4, 20)])
def test_each_image_at_most_three_times_and_timeline_is_continuous(images, phrases):
    keys = [f"image_{n}" for n in range(1, images + 1)]
    starts = [round(1.3 * n, 3) for n in range(phrases)]
    shots = gs.plan(starts, 1.3 * phrases, keys)
    assert max(Counter(s["image"] for s in shots).values()) <= MAX_PER_VIDEO
    assert shots[0]["start"] == 0 and shots[-1]["end"] == pytest.approx(1.3 * phrases)
    assert all(a["end"] == b["start"] for a, b in zip(shots, shots[1:]))
    if images > 1:
        assert all(a["image"] != b["image"] for a, b in zip(shots, shots[1:]))
    assert len(shots) == min(phrases, MAX_PER_VIDEO * images)


def test_plan_without_images():
    assert gs.plan([0.0], 3.0, []) == []


def test_window_is_full_screen_ratio_inside_clean_area_with_product_above_noa():
    region, product = (0, 0, 1000, 1000), (380, 600, 620, 800)       # המוצר נמוך: היה מוסתר ע"י נועה
    x0, y0, x1, y1 = gs.product_window(region, product)
    assert 0 <= x0 < x1 <= 1000 and 0 <= y0 < y1 <= 1000
    assert (x1 - x0) / (y1 - y0) == pytest.approx(9 / 16, abs=0.01)
    assert (product[3] - y0) / (y1 - y0) <= gs.PRODUCT_BOTTOM + 0.16   # רוב המוצר מעל הראש שלה
    cx0, cy0, cx1, cy1 = gs.product_window((200, 100, 700, 900), (300, 200, 500, 400))
    assert cx0 >= 200 and cy0 >= 100 and cx1 <= 700 and cy1 <= 900     # רק האזור הנקי מטקסט


# ---------- נועה המדברת מול החוקים ----------

def talk(**kw):
    base = dict(identity=0.85, closed=0.02, clip_seconds=VOICE_END, voice_end=VOICE_END, text="ספוג רטוב?")
    return gs.talk_check(**{**base, **kw})


GOOD_QA = {"ok": True, "vision": "pass", "reasons": [], "vision_failed": [], "vision_bad": []}


def rules(talk_info, qa=GOOD_QA):
    found = approved.check_video({"intro": [0.0, TOTAL], "shots": []}, qa, talk_info, WORDS, FONT)
    return {r["id"]: r for r in found}


def test_talking_through_the_whole_narration_passes():
    assert approved.all_ok(list(rules(talk()).values()))


@pytest.mark.parametrize("change, rule", [
    ({"identity": 0.6}, "talk_opening"), ({"closed": 0.4}, "talk_opening"),
    ({"identity": None}, "talk_opening"), ({"closed": None}, "talk_opening"),
    ({"clip_seconds": 2.0}, "no_silent_face"), ({"clip_seconds": 0}, "no_silent_face"),
    ({"voice_end": 0}, "no_silent_face"),
])
def test_bad_or_unmeasured_noa_is_red(change, rule):
    assert not rules(talk(**change))[rule]["ok"]


def test_vision_that_did_not_run_is_red():
    found = rules(talk(), {"ok": True, "vision": "error"})
    assert not found["vision"]["ok"] and not found["clean_images"]["ok"] and not found["full_frame"]["ok"]


# ---------- הרינדור + הבדיקות על הקומפוזיציה ----------

def photo(path: Path, color, box=(300, 250, 500, 500)):
    """צילום "עמוס" (פסים אלכסוניים) עם מוצר."""
    img = Image.new("RGB", (800, 800), color)
    draw = ImageDraw.Draw(img)
    for n in range(-800, 800, 40):
        draw.line((n, 0, n + 800, 800), fill=tuple(max(0, c - 40) for c in color), width=12)
    draw.rectangle(box, fill=(30, 30, 30), outline=(250, 250, 250), width=8)
    img.save(path, "JPEG", quality=92)
    return path


COLORS = {"image_1": (200, 60, 60), "image_2": (60, 160, 70), "image_3": (60, 80, 200)}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """מוצר עם 3 תמונות, קול, ונועה חתוכה (עיגול ורוד עם שקיפות)."""
    def fake_media(draft, folder, session=None, video_file=None, use_video=True):
        assert use_video is False
        return {key: photo(Path(folder) / f"{key}.jpg", color) for key, color in COLORS.items()}

    monkeypatch.setattr(video, "collect_media", fake_media)
    monkeypatch.setattr("src.content.faces.available", lambda: False)
    monkeypatch.setattr("src.content.image_prep.make_ocr_boxes", lambda *a, **k: None)
    noa_png, noa, voice = tmp_path / "noa.png", tmp_path / "noa.mov", tmp_path / "voice.mp3"
    img = Image.new("RGBA", (gs.NOA_W, gs.NOA_H), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((150, 40, gs.NOA_W - 150, gs.NOA_H), fill=(230, 180, 170, 255))
    img.save(noa_png)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", "30", "-t", str(TOTAL), "-i",
                    str(noa_png), "-c:v", "qtrle", str(noa)], check=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=f=300:d={VOICE_END}", str(voice)],
                   check=True)
    draft = a_draft("1")
    draft.short_name, draft.price_ils = "מתקן לספוג", 25
    cfg = {**CONTENT_DEFAULTS, "font_file": str(FONT)}

    def make(client, talk_info=None):
        return gs.make(draft, tmp_path / "out.mp4", cfg, talk_info or talk(), noa=noa, face=FACE, voice=voice,
                       words=WORDS, total=TOTAL, client=client, db=tmp_path / "lab.db", work=tmp_path / "work")
    return SimpleNamespace(make=make, out=tmp_path / "out.mp4", draft=draft)


class FakeVision:
    """Claude: תשובה לבדיקת תמונות המקור (לפי issues / logos) ותשובות לפי הסדר לבדיקת הריל."""

    def __init__(self, issues=None, logos=None, frames=(), fail_frames=False):
        self.issues, self.logos, self.fail_frames = issues or {}, logos or {}, fail_frames
        self.frames, self.frame_calls = list(frames), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        if kw["system"] == reel_qa.VET_SYSTEM:
            data = {"images": [{"image": key, "issue": self.issues.get(key, "ok"),
                                "logo_box": self.logos.get(key, []), "scene": "product", "detail_box": [],
                                "product_box": []} for key in COLORS]}
        else:
            assert kw["system"] == reel_qa.VISION_SYSTEM
            self.frame_calls.append(kw["messages"][0]["content"])
            if self.fail_frames:
                raise ValueError("boom")
            data = {**reel_qa.CHECKLIST, "problems": [], "bad_frames": [],
                    **(self.frames.pop(0) if self.frames else {})}
        return SimpleNamespace(stop_reason="end_turn", usage=None,
                               content=[SimpleNamespace(type="text", text=json.dumps(data))])


def frame(path: Path, t: float, out: Path) -> Image.Image:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", str(t), "-i", str(path), "-frames:v", "1", str(out)], check=True)
    return Image.open(out).convert("RGB")


@needs_ffmpeg
def test_good_reel_gets_green_and_fills_the_screen(lab, tmp_path):
    client = FakeVision()
    made = lab.make(client)
    assert made["ok"], made
    assert [r["id"] for r in made["rules"]] == [i for i, _ in approved.RULES]
    assert len(client.frame_calls) == 1
    # ה-vision קיבל את הפריימים של הריל המורכב ואת ההסבר על הפריסה
    sent = client.frame_calls[0]
    assert sum(c["type"] == "image" for c in sent) == 6 and gs.VISION_NOTE in sent[-1]["text"]
    assert video._probe_duration(shutil.which("ffprobe"), lab.out) == pytest.approx(TOTAL, abs=0.1)
    # התמונה מגיעה עד כל ארבע הפינות (בלי פס), ונועה על המסך
    img = frame(lab.out, 0.5, tmp_path / "f.png")
    assert img.size == (1080, 1920)
    dominant = COLORS[made["shots"][0]["image"]].index(max(COLORS[made["shots"][0]["image"]]))
    for xy in ((5, 5), (1074, 5), (5, 1914), (1074, 1914)):
        px = img.getpixel(xy)
        assert px.index(max(px)) == dominant, (xy, px)
    r, g, b = img.getpixel((540, 1600))
    assert r > 200 and g > 140 and b > 130


@needs_ffmpeg
def test_marketing_image_never_enters_and_edge_logo_is_cropped(lab, monkeypatch):
    # המדד הדטרמיניסטי מסכים עם ה-vision שיש כותרת שיווקית / שרטוט, והלוגו אמיתי (לא שטח חלק)
    monkeypatch.setattr(reel_qa, "_deterministic", lambda path, issue: True)
    monkeypatch.setattr(reel_qa, "_flat_logo", lambda path, box: False)
    made = lab.make(FakeVision(issues={"image_2": "text_graphic", "image_3": "logo"},
                               logos={"image_3": [0.02, 0.02, 0.2, 0.08]}))
    assert made["ok"], made
    assert made["excluded"] == {"image_2": "text_graphic"} and made["logo_cropped"] == ["image_3"]
    assert {s["image"] for s in made["shots"]} == {"image_1", "image_3"}


@needs_ffmpeg
def test_image_flagged_in_final_frames_is_removed_and_rerendered(lab):
    client = FakeVision(frames=[{"logo": True, "bad_frames": [{"frame": 1, "issue": "logo", "severity": "blocking"}],
                                 "problems": [{"check": "logo", "severity": "blocking", "text": "לוגו (פריים 1)"}]}])
    made = lab.make(client)
    assert made["ok"], made
    assert len(client.frame_calls) == 2 and list(made["excluded"].values()) == ["logo"]
    assert not {s["image"] for s in made["shots"]} & set(made["excluded"])


@needs_ffmpeg
def test_blocking_problem_or_vision_failure_stays_red(lab):
    blocked = lab.make(FakeVision(frames=[{"readable": False, "problems": [
        {"check": "readable", "severity": "blocking", "text": "הכתוביות לא קריאות"}]}]))
    assert not blocked["ok"]
    assert "הכתוביות לא קריאות" in blocked["qa"]["vision_reasons"]
    assert not next(r for r in blocked["rules"] if r["id"] == "vision")["ok"]
    failed = lab.make(FakeVision(fail_frames=True))
    assert not failed["ok"] and failed["qa"]["vision"] == "error"


@needs_ffmpeg
def test_text_layers_never_touch_noas_face(lab, tmp_path):
    from src.content import image_prep
    manifest: dict = {}
    gs.render(lab.draft, lab.out, FONT, "ffmpeg", manifest, noa=tmp_path / "noa.mov", face=FACE,
              voice=tmp_path / "voice.mp3", words=WORDS, total=TOTAL)
    assert {layer["kind"] for layer in manifest["layers"]} == {"caption", "price"}
    assert all(not image_prep.overlap(tuple(layer["box"]), tuple(manifest["intro_faces"][0]))
               for layer in manifest["layers"])
    assert reel_qa.auto_check(manifest) == []
    # התמונה שמאחורי נועה מזוהה, כדי שה-vision יוכל להוציא אותה
    assert reel_qa.image_at(manifest, 0.5) == manifest["shots"][0]["image"]


@needs_ffmpeg
def test_all_images_excluded_is_an_error_not_a_reel(lab, tmp_path):
    with pytest.raises(video.VideoError, match="אין תמונות נקיות"):
        gs.render(lab.draft, lab.out, FONT, noa=tmp_path / "noa.mov", face=FACE, voice=tmp_path / "voice.mp3",
                  words=WORDS, total=TOTAL, exclude_images=list(COLORS))
    assert not lab.out.exists()


# ---------- הגלריה ----------

def gallery_html(tmp_path, monkeypatch, found):
    from scripts import greenscreen_lab as script
    monkeypatch.setattr(script, "OUT", tmp_path)
    monkeypatch.setattr(script, "frames_sheet", lambda *a: None)
    r = {"name": "מתקן", "file": "1/greenscreen.mp4", "rules": found, "identity": {"median": 0.8, "min": 0.7},
         "closed": None, "images": {"image_2": "text_graphic"}, "logo_cropped": ["image_3"]}
    return script.gallery({"1": r}, tmp_path / "run", 0.0, 4.5)


def test_gallery_green_only_when_every_rule_ran_and_passed(tmp_path, monkeypatch):
    passed = [{"id": i, "ok": True, "reason": ""} for i, _ in approved.RULES]
    html = gallery_html(tmp_path, monkeypatch, passed)
    assert "✅ greenscreen" in html and "image_2 (text_graphic)" in html and "לוגו בשוליים נחתך: image_3" in html
    failed = [dict(r, ok=r["id"] != "vision", reason="לוגו") for r in passed]
    for found in (failed, passed[:-1], [], None):
        html = gallery_html(tmp_path, monkeypatch, found)
        assert "❌ greenscreen" in html and "✅ greenscreen" not in html
