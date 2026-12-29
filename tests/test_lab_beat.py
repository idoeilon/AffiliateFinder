"""img_beat (מעבדה בלבד, feature/greenscreen): ביטים, חיתוכים על הביט, callout ואפקטים."""

import shutil
import subprocess

import pytest

from src.content import image_template as it
from src.lab import beat
from tests.test_image_template import info


def test_cuts_snap_to_beats_within_shot_limits():
    beats = [round(0.5 * k, 3) for k in range(40)]          # 120 BPM
    shots = it.plan_shots("img_beat", [info("image_1"), info("image_2")], 14.0, [0.0, 4.0], beats=beats)
    body = [s for s in shots if s.kind not in ("card", "hidden")]
    for s in body[1:]:
        assert s.start in beats
    assert all(it.SHOT_MIN - 1e-6 <= s.duration <= it.SHOT_MAX + 0.5 for s in body)


def test_callout_on_feature_scene_shot_with_vision_detail():
    a, b = info("image_1"), info("image_2")
    b.focus = (300, 300, 400, 380)
    beats = [round(0.5 * k, 3) for k in range(40)]
    shots = it.plan_shots("img_beat", [a, b], 14.0, [0.0, 4.0], beats=beats)
    called = [s for s in shots if s.callout]
    assert len(called) == 1 and called[0].start >= 4.0 - 1e-6 and called[0].image == "image_2"
    x0, y0, x1, y1 = called[0].box
    assert x0 <= 300 and y0 <= 300 and x1 >= 400 and y1 >= 380
    assert abs((x1 - x0) / (y1 - y0) - 9 / 16) < 0.02
    assert "callout" in it.describe(shots)[shots.index(called[0])]


def test_other_variants_ignore_beats():
    beats = [0.37 * k for k in range(60)]
    plain = it.plan_shots("img_parallax", [info("image_1")], 14.0, [0.0, 4.0])
    with_beats = it.plan_shots("img_parallax", [info("image_1")], 14.0, [0.0, 4.0], beats=beats)
    assert [s.start for s in plain] == [s.start for s in with_beats]
    assert not any(s.callout for s in with_beats)


def test_sfx_times_from_manifest():
    shots = [{"start": 0, "kind": "hero"}, {"start": 1.2, "kind": "detail"},
             {"start": 2.5, "kind": "detail", "callout": [1, 2, 3, 4]}, {"start": 12, "kind": "card"}]
    assert beat.sfx_times(shots) == ([1.2], [2.5])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="אין ffmpeg")
def test_beats_found_on_click_track(tmp_path):
    pytest.importorskip("numpy")
    track = tmp_path / "clicks.wav"
    # קליק כל 0.5s (120 BPM)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "aevalsrc='if(lt(mod(t,0.5),0.02),sin(2*PI*1000*t),0)':s=22050:d=8", str(track)], check=True)
    found = beat.beats(track, 0.0, 7.0)
    gaps = [b - a for a, b in zip(found, found[1:])]
    assert len(found) >= 10 and all(abs(g - 0.5) < 0.05 for g in gaps)
    sfx = beat.ensure_sfx(tmp_path / "sfx")
    assert sfx["whoosh"].exists() and sfx["pop"].exists() and "CC0" in (tmp_path / "sfx/LICENSE.txt").read_text("utf-8")


def test_image_params_keeps_lab_variant_and_rotation_never_picks_it(tmp_path):
    from src.content.runner import image_params
    from tests.test_approval import a_draft
    d = a_draft("1")
    d.template, d.template_variant = "images", "img_beat"
    params = image_params(d, {"image_template": {"ocr": False}}, tmp_path / "db.sqlite", {})
    assert params["image_variant"] == "img_beat"
    picked = {it.next_variant(tmp_path / "db.sqlite", str(i)) for i in range(12)}
    assert "img_beat" not in picked
