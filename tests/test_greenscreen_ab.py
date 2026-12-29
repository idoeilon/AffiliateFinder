"""greenscreen בייצור כזרוע A/B (src/content/greenscreen_ab.py) + תיקון הכתוביות למעלה."""

import ast
import hashlib
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.content import greenscreen_ab as gs

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "assets" / "fonts" / "Heebo.ttf"
NOW = datetime(2026, 12, 29, 9, 0)


def test_settings_defaults_and_addon_option():
    cfg = gs.settings({})
    assert cfg["every_days"] == 2 and cfg["cap_usd"] == 1.5 and cfg["min_identity"] == 0.74 and cfg["enabled"]
    assert gs.settings({}, {"greenscreen_enabled": False})["enabled"] is False
    from src.core.features import FEATURES
    assert FEATURES["greenscreen"][0] == "greenscreen_enabled"


def test_due_once_every_two_days(tmp_path):
    db = tmp_path / "db.sqlite"
    cfg = gs.settings({})
    assert gs.due(db, NOW, cfg)
    gs.mark(db, NOW)
    assert not gs.due(db, NOW.replace(hour=23), cfg)
    assert not gs.due(db, datetime(2026, 12, 30, 9), cfg)
    assert gs.due(db, datetime(2026, 12, 31, 8, 59), cfg)        # לפי תאריך, לא 48 שעות בדיוק
    assert not gs.due(None, NOW, cfg)


def clip(tmp_path, name="problem_1"):
    path = tmp_path / f"{name}.mp4"
    path.write_bytes(b"clip")
    from src.avatar.talk import LibraryClip
    return LibraryClip(path, name, "", 0.9, 3.2, [0.3, 0.2, 0.7, 0.45])


def test_matte_missing_or_changed_clip_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(gs, "MATTE_DIR", tmp_path)
    c = clip(tmp_path)
    with pytest.raises(gs.GreenscreenError, match="אין alpha"):
        gs.matte_for(c)
    (tmp_path / "problem_1_alpha.mp4").write_bytes(b"a")
    (tmp_path / "problem_1_alpha.json").write_text(json.dumps({"clip_sha256": "other"}), encoding="utf-8")
    with pytest.raises(gs.GreenscreenError, match="השתנה"):
        gs.matte_for(c)
    (tmp_path / "problem_1_alpha.json").write_text(
        json.dumps({"clip_sha256": hashlib.sha256(b"clip").hexdigest()}), encoding="utf-8")
    assert gs.matte_for(c) == tmp_path / "problem_1_alpha.mp4"


def test_committed_matte_matches_library_clip():
    """ה-alpha ב-git תואם לקליפ שבספרייה (אחרת הייצור מסרב, וזה צריך להיתפס כאן)."""
    from src.avatar.talk import load_library
    from src.core import noa_identity
    clips = {c.name: c for c in load_library(noa_identity.talk_library())}
    if "problem_1" not in clips:
        pytest.skip("ספריית נועה מדברת לא במחשב הזה")
    meta = json.loads((gs.MATTE_DIR / "problem_1_alpha.json").read_text(encoding="utf-8"))
    assert meta["frames"] == 2 * meta["forward_frames"] and meta["fps"] == 30
    assert gs.matte_for(clips["problem_1"]).exists()


class FakeFal:
    def __init__(self):
        self.calls = []

    def upload(self, path):
        return f"https://fal/{Path(path).name}"

    def run(self, model, payload):
        self.calls.append((model, payload))
        return {"video": {"url": "x", "duration": 15.2}}

    def save_video(self, result, out):
        Path(out).write_bytes(b"synced")
        return out


def talk(tmp_path, fal):
    from src.avatar.talk import TALK_DEFAULTS
    return SimpleNamespace(fal=fal, cfg=dict(TALK_DEFAULTS), cache_dir=tmp_path / "cache", ffmpeg="ffmpeg",
                           reference=tmp_path / "ref.png", clips=[])


def test_lipsync_refuses_over_cap_before_any_call(tmp_path, monkeypatch):
    fal = FakeFal()
    monkeypatch.setattr(gs, "pingpong", lambda *a, **k: pytest.fail("לא אמור להכין קליפ נהיגה"))
    voice = tmp_path / "v.mp3"
    voice.write_bytes(b"v")
    with pytest.raises(gs.GreenscreenError, match="מעל התקרה"):
        gs.lipsync(talk(tmp_path, fal), clip(tmp_path), voice, 18.5, tmp_path / "w", gs.settings({}))   # 19s = $1.58
    assert fal.calls == []


def test_lipsync_tracks_cost_verifies_and_caches(tmp_path, monkeypatch):
    from src.finance import ledger
    fal = FakeFal()
    spent = []
    monkeypatch.setattr(gs, "pingpong", lambda src, s, out, ffmpeg="ffmpeg": out)
    monkeypatch.setattr(ledger, "track_fal_usd", lambda *a: spent.append(a))
    checked = []
    monkeypatch.setattr(gs, "verify", lambda t, v, d, m: checked.append((Path(v).name, m)) or "זהות 0.91")
    voice = tmp_path / "v.mp3"
    voice.write_bytes(b"v")
    t, c, cfg = talk(tmp_path, fal), clip(tmp_path), gs.settings({})
    out, cost, text = gs.lipsync(t, c, voice, 15.0, tmp_path / "w", cfg)
    assert out.exists() and cost == pytest.approx(16 * 0.0833) and text == "זהות 0.91"
    assert len(fal.calls) == 1 and fal.calls[0][1]["sync_mode"] == "cut_off"
    assert len(spent) == 1 and checked[0][1] == 0.74
    again = gs.lipsync(t, c, voice, 15.0, tmp_path / "w", cfg)
    assert again[0] == out and again[1] == 0.0 and len(fal.calls) == 1      # cache: לא משלמים שוב


def test_lipsync_rejected_identity_is_not_cached(tmp_path, monkeypatch):
    from src.finance import ledger
    monkeypatch.setattr(gs, "pingpong", lambda src, s, out, ffmpeg="ffmpeg": out)
    monkeypatch.setattr(ledger, "track_fal_usd", lambda *a: None)

    def bad(*a):
        raise gs.GreenscreenError("בדיקת הזהות נכשלה: 0.70")
    monkeypatch.setattr(gs, "verify", bad)
    voice = tmp_path / "v.mp3"
    voice.write_bytes(b"v")
    t = talk(tmp_path, FakeFal())
    with pytest.raises(gs.GreenscreenError, match="הזהות"):
        gs.lipsync(t, clip(tmp_path), voice, 10.0, tmp_path / "w", gs.settings({}))
    assert not [p for p in t.cache_dir.iterdir() if p.name.endswith(".mp4") and "rejected" not in p.name]


def draft():
    from src.content.writer import Draft
    from src.core.models import Product
    p = Product(source="aliexpress", id="1", title="t", price=3.0)
    d = Draft(product=p, price_ils=10, facebook_post="f", instagram_caption="i", reel_script="s",
              reel_caption="c", short_name="x")
    d.template, d.template_variant = "images", "img_parallax"
    return d


def attempt(tmp_path, monkeypatch, make, now=NOW):
    from src.content import runner
    from src.core import settings as core_settings
    monkeypatch.setattr(core_settings, "load_ha_options", lambda: {})
    monkeypatch.setattr(gs, "make_reel", make)
    voice = tmp_path / "v.mp3"
    voice.write_bytes(b"v")
    d = draft()
    got = runner.greenscreen_attempt(d, {}, tmp_path / "o.mp4", object(), ["w"], voice, None, 0.0, None,
                                     tmp_path / "db.sqlite", tmp_path, now)
    return d, got


def test_attempt_failure_falls_back_and_still_uses_the_turn(tmp_path, monkeypatch):
    def boom(d, *a):
        d.template = "greenscreen"
        raise gs.GreenscreenError("lip-sync נכשל")
    d, got = attempt(tmp_path, monkeypatch, boom)
    assert got is None and (d.template, d.template_variant) == ("images", "img_parallax")
    assert not gs.due(tmp_path / "db.sqlite", NOW, gs.settings({}))     # לא מנסים שוב באותו יום


def test_attempt_success_and_off_turn(tmp_path, monkeypatch):
    def ok(d, *a):
        d.template, d.template_variant, d.noa_opening = "greenscreen", "greenscreen", "on"
        return {"cost_usd": 1.25, "identity": "ok"}
    d, got = attempt(tmp_path, monkeypatch, ok)
    assert got["cost_usd"] == 1.25 and d.template == "greenscreen"
    d2, got2 = attempt(tmp_path, monkeypatch, lambda *a: pytest.fail("לא בתור"), NOW.replace(hour=12))
    assert got2 is None and d2.template == "images"


def test_attempt_needs_talk_voice_and_words(tmp_path, monkeypatch):
    from src.content import runner
    from src.core import settings as core_settings
    monkeypatch.setattr(core_settings, "load_ha_options", lambda: {})
    monkeypatch.setattr(gs, "make_reel", lambda *a: pytest.fail("אין נועה מדברת"))
    assert runner.greenscreen_attempt(draft(), {}, tmp_path / "o.mp4", None, ["w"], tmp_path / "v.mp3", None,
                                      0.0, None, tmp_path / "db.sqlite", tmp_path, NOW) is None
    monkeypatch.setattr(core_settings, "load_ha_options", lambda: {"greenscreen_enabled": False})
    assert runner.greenscreen_attempt(draft(), {}, tmp_path / "o.mp4", object(), ["w"], tmp_path / "v.mp3",
                                      None, 0.0, None, tmp_path / "db.sqlite", tmp_path, NOW) is None


def test_ab_tag_for_greenscreen():
    from src.analytics import ab
    tags = ab.tags_for({"noa_opening": "on", "template": "greenscreen", "template_variant": "greenscreen"})
    assert tags == {"noa_opening": "on", "media": "images", "template": "greenscreen"}


def test_lab_threshold_is_074_with_three_decimals():
    from src.lab import greenscreen as g
    assert g.MIN_IDENTITY == 0.74
    assert g.talk_check(0.745, 0.0, 10, 10)["ok"]
    assert "0.739 מתחת ל-0.74" in g.talk_check(0.739, 0.0, 10, 10)["error"]


def test_no_heavy_imports_at_module_level():
    """ה-Pi: בלי numpy / cv2 / onnxruntime ברמת המודול (גם לא דרך src.lab)."""
    tree = ast.parse((ROOT / "src/content/greenscreen_ab.py").read_text(encoding="utf-8"))
    top = {a.name.split(".")[0] for n in tree.body if isinstance(n, ast.Import) for a in n.names}
    top |= {n.module.split(".")[0] for n in tree.body if isinstance(n, ast.ImportFrom) and n.module}
    assert not top & {"numpy", "cv2", "onnxruntime"}
    assert "noa_filter" in dir(gs) and "fps=30" in gs.noa_filter(0.2)


def test_tallest_caption_counts_two_line_captions():
    from src.content.captions import caption_box_height, tallest_caption
    from src.voice.mock import mock_timings
    one = caption_box_height(FONT)
    long = mock_timings("יותר מחמש עשרה אלף הזמנות בחודש, ספוג רטוב")
    assert tallest_caption(long, FONT) > 1.7 * one          # שתי שורות
    assert tallest_caption(mock_timings("ספוג רטוב"), FONT) <= one
    assert tallest_caption([], FONT) == one
