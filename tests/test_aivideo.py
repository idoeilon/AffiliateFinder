"""וידאו AI של המוצר (scripts/aivideo_lab.py) ווריאנט המעבדה img_aivideo."""
import sys as _sys
_sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

np = pytest.importorskip("numpy")
from PIL import Image  # noqa: E402

import aivideo_lab as a  # noqa: E402


def product_png(path: Path, color=(200, 30, 30), box=(260, 500, 460, 780), size=a.CANVAS) -> Path:
    img = Image.new("RGB", size, (255, 255, 255))
    img.paste(Image.new("RGB", (box[2] - box[0], box[3] - box[1]), color), box[:2])
    img.save(path)
    return path


def test_pixel_check_allows_push_in_but_not_recolor_or_reshape(tmp_path):
    src = product_png(tmp_path / "src.png")
    push = product_png(tmp_path / "push.png", box=(240, 470, 480, 806))           # אותו מוצר, קרוב יותר
    recolor = product_png(tmp_path / "blue.png", color=(30, 30, 200))
    reshape = product_png(tmp_path / "wide.png", box=(160, 560, 560, 720))
    assert a.pixel_check(src, [(0.2, push)])["ok"]
    bad = a.pixel_check(src, [(1.0, recolor), (2.0, reshape)])
    assert not bad["ok"] and any("צבע" in p for p in bad["problems"]) and any("גובה-רוחב" in p for p in bad["problems"])
    gone = Image.new("RGB", a.CANVAS, (255, 255, 255))
    gone.save(tmp_path / "gone.png")
    assert "לא נמצא" in a.pixel_check(src, [(3.0, tmp_path / "gone.png")])["problems"][0]


def test_canvas_keeps_product_whole_on_its_own_background(tmp_path):
    square = product_png(tmp_path / "sq.png", size=(800, 800), box=(100, 100, 700, 700))
    out = a.canvas_916(square, tmp_path / "c.png")
    im = Image.open(out)
    assert im.size == a.CANVAS and im.getpixel((5, 5)) == (255, 255, 255)
    assert a.region_stats(out)["aspect"] == pytest.approx(1.0, abs=0.02)        # לא נחתך ולא נמתח


class FakeClient:
    def __init__(self, answer):
        self.messages = SimpleNamespace(create=lambda **k: SimpleNamespace(
            stop_reason="end_turn", usage=SimpleNamespace(input_tokens=5000, output_tokens=300),
            content=[SimpleNamespace(type="text", text=json.dumps(answer))]))


GOOD = {"shape_same": True, "color_same": True, "parts_same": True, "logos_text_same": True, "new_objects": [],
        "hands_or_people": False, "changes": [], "verdict": "pass"}


def test_vision_any_change_fails_even_if_model_says_pass(tmp_path):
    src = product_png(tmp_path / "s.png")
    shots = [(0.2, src)]
    ok, cost = a.vision(FakeClient(GOOD), a.VISION_MODEL, src, shots)
    assert ok["verdict"] == "pass" and cost == pytest.approx((5000 * 4 + 300 * 20) / 1e6)
    for change in ({"logos_text_same": False}, {"new_objects": ["כף"]}, {"hands_or_people": True},
                   {"changes": ["הכפתור זז (פריים 3)"]}):
        assert a.vision(FakeClient({**GOOD, **change}), a.VISION_MODEL, src, shots)[0]["verdict"] == "fail"


def test_vision_error_is_fail_not_pass(tmp_path):
    src = product_png(tmp_path / "s.png")

    def boom(**k):
        raise RuntimeError("secret-ish details")
    c, cost = a.vision(SimpleNamespace(messages=SimpleNamespace(create=boom)), a.VISION_MODEL, src, [(0.2, src)])
    assert c["verdict"] == "fail" and "RuntimeError" in c["changes"][0] and "secret" not in c["changes"][0]


def test_payloads_are_silent_720p_vertical_and_prompt_forbids_changes():
    assert a.payload("veo31_ref", "p", "s", "r") == {"prompt": "p", "image_urls": ["r"], "aspect_ratio": "9:16",
                                                    "resolution": "720p", "generate_audio": False, "duration": "8s"}
    assert a.payload("kling_v4", "p", "s", "r")["start_image_url"] == "s"
    assert a.payload("pixverse_v7", "p", "s", "r")["generate_audio_switch"] is False
    for word in ("No hands", "no other objects", "identical"):
        assert word in a.PROMPT
    assert a.seconds_for("veo31_ref") == 8 and a.seconds_for("kling_v4") == a.SECONDS


def test_aivideo_clips_only_passing(tmp_path):
    from src.lab import runner
    folder = tmp_path / "P1"
    folder.mkdir()
    (folder / "kling_v4.mp4").write_bytes(b"v")
    assert runner.aivideo_clips("P1", tmp_path)[0] == []
    (folder / "aivideo.json").write_text(json.dumps({"clips": [
        {"file": "kling_v4.mp4", "name": "kling_v4", "approved": False}]}), encoding="utf-8")
    clips, note = runner.aivideo_clips("P1", tmp_path)
    assert clips == [] and "לא עבר" in note                  # קליפ שנכשל לא נכנס גם לתצוגה
    (folder / "aivideo.json").write_text(json.dumps({"clips": [
        {"file": "kling_v4.mp4", "name": "kling_v4", "approved": True, "start": 0.3, "seconds": 2.5}]}),
        encoding="utf-8")
    clips, note = runner.aivideo_clips("P1", tmp_path)
    assert clips[0]["seconds"] == 2.5 and note.startswith("✅")
    assert runner.parse_variants("img_aivideo") == ["img_aivideo"] and "img_aivideo" not in runner.parse_variants("all")


def test_img_aivideo_plan_opening_clip_photos_card():
    from src.content import image_template as it
    from test_image_template import info, speech
    shots = it.plan_shots("img_aivideo", [info(), info("image_2", cutout=True)], 15.0, [0.0, 5.0], speech(14.3),
                          hidden=2.5, broll=[{"file": "ai.mp4", "start": 0.3, "seconds": 2.5}])
    kinds = [s.kind for s in shots]
    assert kinds[:2] == ["hidden", "broll"] and kinds[-1] == "card" and "broll" not in kinds[2:]
    assert (shots[1].start, shots[1].duration, shots[1].video_start) == (2.5, 2.5, 0.3)
    assert "img_aivideo" not in it.VARIANTS and "img_aivideo" in it.LAB_VARIANTS
