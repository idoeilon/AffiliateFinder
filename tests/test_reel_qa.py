"""פריסת הטקסט בריל ובדיקה ויזואלית (QA): בלי טקסט על פנים, שכבה אחת בכל רגע, safe zone,
רינדור חוזר עם תיקון פריסה, Claude vision, השורה בטלגרם - ואיסור יום/שעה בקופירייטינג."""

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from src.avatar import reaction
from src.content import reel_qa, runner
from src.content.captions import build_captions
from src.content.reel_qa import Issue
from src.content.video import SAFE_BOTTOM, alpha_box, render_overlay, render_reel
from src.content.writer import find_time_mentions, validate
from tests.test_content import CFG, PROMPT, RATE, FakeClient, good_data, product, response
from tests.test_video_first import FONT, ROOT, make_video, words

WAIT = ROOT / "assets/avatar/reactions/wait.yaml"
NOA_FACE = reaction.face_union(reaction.load_reaction(WAIT))[0]


def manifest(*layers, intro=None, faces=None, duration=6.0):
    data = {"duration": duration, "layers": [
        {"kind": k, "start": s, "end": e, "box": list(b)} for k, s, e, b in layers]}
    if intro:
        data["intro"], data["intro_faces"] = list(intro), [list(f) for f in faces or [NOA_FACE]]
    return data


# ---------- הבדיקה האוטומטית ----------

def test_old_hook_box_on_noa_face_fails(tmp_path):
    """הבאג מהפוסט: קופסת ה-hook בראש ה-safe zone, על הפנים של נועה בפתיחה - חייב להיכשל."""
    hook = render_overlay("רגע! זה שינה לי את המטבח לגמרי", FONT, tmp_path / "hook.png", hook=True)
    box = alpha_box(hook)
    issues = reel_qa.auto_check(manifest(("hook", 0.0, 2.5, box), intro=(0.0, 2.5)))
    assert any(i.kind == "face" and "hook על הפנים" in i.text for i in issues)


def test_frame_with_text_over_face_fails_with_real_detection(tmp_path):
    """פריים אמיתי מהקליפ של נועה + טקסט על הפנים: נכשל גם בזיהוי YuNet (כשיש OpenCV)."""
    from src.content import faces
    if not faces.available():
        pytest.skip("אין OpenCV (כמו ב-Pi) - הבדיקה נשענת על הפנים מה-YAML")
    frame = tmp_path / "noa.jpg"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", "0.5", "-i", str(ROOT / "assets/avatar/reactions/wait.mp4"),
                    "-frames:v", "1", "-vf", "scale=540:960", str(frame)], check=True)
    detected = {0.5: [tuple(v * 2 for v in b) for b in faces.detect(frame)]}
    assert detected[0.5], "YuNet לא מצא את הפנים של נועה"
    caption_on_face = (300, 700, 780, 830)
    issues = reel_qa.auto_check(manifest(("caption", 0.0, 6.0, caption_on_face)), detected)
    assert [i.kind for i in issues] == ["face"]


def test_two_layers_safe_zone_buttons_and_cut_fail():
    caption = (200, 1210, 880, 1344)
    issues = reel_qa.auto_check(manifest(("caption", 0.0, 6.0, caption), ("price", 4.0, 6.0, (300, 600, 780, 800)),
                                         ("text", 1.0, 2.0, (900, 1000, 1060, 1100)),
                                         ("hook", 2.0, 3.0, (0, 400, 700, 500))))
    kinds = {i.kind: i.text for i in issues}
    assert "שתי שכבות טקסט במקביל: כתוביות + כרטיס המחיר" in kinds["layers"]
    assert "באזור הכפתורים של Reels" in kinds["safe_zone"]
    assert "hook חתוך" in kinds["cut"]


def test_clean_reel_passes_and_caption_under_noa_chin():
    caption = (200, 1210, 880, 1344)
    issues = reel_qa.auto_check(manifest(("caption", 0.0, 4.0, caption), ("price", 4.0, 6.0, (300, 600, 780, 800)),
                                         intro=(0.0, 2.5)))
    assert issues == []
    assert NOA_FACE[3] < caption[1], "הסנטר של נועה מתחת לראש הכתוביות"


def test_layout_fix_by_issue_kind():
    face = [Issue("face", 3.0, "כתוביות על הפנים")]
    low_face = {3.0: [(300, 1100, 800, 1340)]}          # פנים בתחתית (סרטון מוכר) -> כתוביות למעלה
    assert reel_qa.layout_fix(face, manifest(), low_face)["caption_position"] == "top"
    everywhere = {3.0: [(0, 250, 1080, 1400)]}         # אין פס פנוי -> בלי טקסט
    assert reel_qa.layout_fix(face, manifest(), everywhere)["drop_text"] is True
    assert reel_qa.layout_fix([Issue("layers", 1, "x")], manifest())["drop_text"] is True
    assert reel_qa.layout_fix([Issue("cut", 1, "x")], manifest())["caption_scale"] == 0.8


# ---------- פריסה ברינדור אמיתי ----------

def test_render_with_opening_one_layer_no_hook_and_captions_below_chin(tmp_path):
    video = make_video(tmp_path / "seller.mp4", seconds=12, size="540x960")
    voice = tmp_path / "voice.mp3"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=6",
                    str(voice)], check=True)
    spoken = words(("רגע", 0.0, 0.4), ("לפני", 0.6, 1.0), ("שאתם", 1.1, 1.6), ("גוללים", 1.7, 2.4),
                   ("זה", 3.0, 3.3), ("מעולה", 3.4, 4.2), ("הלינק", 4.6, 5.2), ("בביו", 5.3, 5.8))
    draft = runner.write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 3, "on_screen_text": "רגע! זה שינה לי את המטבח", "media": "video"},
                    {"start_sec": 3, "end_sec": 6, "on_screen_text": "עוד טקסט", "media": "video"},
                    {"start_sec": 6, "end_sec": 8, "on_screen_text": "הלינק בביו", "media": "video"}]
    opening = reaction.opening(spoken, reaction.reaction_settings({"reaction": {"enabled": True, "clip": str(WAIT)}}), tmp_path / "av")
    info: dict = {}
    out = render_reel(draft, tmp_path / "reel.mp4", FONT, voice=voice, voice_seconds=6.0, words=spoken,
                      video_ranges=[(0.0, 12.0)], video_file=video, manifest=info, **opening)
    kinds = {layer["kind"] for layer in info["layers"]}
    assert kinds == {"caption", "price"}, "בלי hook ובלי קופסאות טקסט כשיש כתוביות"
    chin = max(f[3] for f in info["intro_faces"])
    assert all(layer["box"][1] > chin for layer in info["layers"] if layer["start"] < info["intro"][1])
    assert reel_qa.auto_check(info) == []
    result = reel_qa.check(out, info, reel_qa.QA_DEFAULTS, tmp_path / "qa")
    assert result.ok and abs(result.frames[1][0] - 0.5) < 1e-9


def test_captions_stop_when_price_card_starts(tmp_path):
    spoken = words(("זה", 0.0, 0.5), ("מעולה", 0.6, 1.0), ("הלינק", 3.0, 3.5), ("בביו", 3.6, 4.0))
    entries: list = []
    listing = build_captions(spoken, FONT, tmp_path / "c", total=5.0, until=2.5, entries_out=entries)
    assert entries and max(end for _, end, _ in entries) <= 2.5
    tail = listing.read_text(encoding="utf-8").strip().splitlines()
    assert tail[-1].endswith("blank.png'") and "duration 2.500" in tail[-2]


# ---------- רינדור חוזר ו-Claude vision ----------

def fake_render_flow(monkeypatch, tmp_path, results):
    renders = []

    def fake_render(draft, out, *a, layout=None, manifest=None, **kw):
        renders.append(layout)
        manifest.update({"duration": 4.0, "layers": []})
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"x")
        return out
    monkeypatch.setattr("src.content.video.render_reel", fake_render)
    monkeypatch.setattr("src.content.video.find_tool", lambda name: name)
    checks = iter(results)
    monkeypatch.setattr(reel_qa, "check", lambda *a, **k: next(checks))
    return renders


def test_auto_fail_rerenders_once_with_fix_then_passes(tmp_path, monkeypatch):
    bad = reel_qa.QAResult(ok=False, issues=[Issue("layers", 1.0, "שתי שכבות טקסט במקביל")])
    good = reel_qa.QAResult(ok=True, frames=[(0.0, tmp_path / "f.jpg")])
    renders = fake_render_flow(monkeypatch, tmp_path, [bad, good])
    monkeypatch.setattr(reel_qa, "vision_check", lambda *a, **k: {"pass": True, "reasons": []})
    draft = runner.write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    runner.visual_qa(draft, tmp_path / "r.mp4", {}, {}, {"ffmpeg": "ffmpeg", "font_file": str(FONT)}, tmp_path,
                     client=object())
    assert renders == [{"drop_text": True}]
    assert draft.visual_qa["ok"] and draft.visual_qa["retried"] and draft.visual_qa["vision"] == "pass"
    assert reel_qa.qa_line(draft.visual_qa) == "🎞️ בדיקה ויזואלית: ✅"


def test_still_failing_after_retry_reaches_me_with_reason(tmp_path, monkeypatch):
    bad = reel_qa.QAResult(ok=False, issues=[Issue("face", 0.5, "כתוביות על הפנים (0.5s)")])
    fake_render_flow(monkeypatch, tmp_path, [bad, bad])
    draft = runner.write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    runner.visual_qa(draft, tmp_path / "r.mp4", {}, {}, {"ffmpeg": "ffmpeg", "font_file": str(FONT)}, tmp_path)
    assert not draft.visual_qa["ok"] and draft.visual_qa["retried"]
    assert reel_qa.qa_line(draft.visual_qa) == "🎞️ בדיקה ויזואלית: ⚠️ כתוביות על הפנים (0.5s)"
    assert draft.to_dict()["visual_qa"] == draft.visual_qa


def test_vision_verdict_comes_from_checklist_not_model_flag():
    # המודל כתב "אין בעיה" אבל סימן fail: לפי הסעיפים - תקין
    assert reel_qa.vision_verdict({"readable": True, "text_on_face": False, "cluttered": False,
                                   "text_matches_image": True, "problems": []})["pass"] is True
    bad = reel_qa.vision_verdict({"readable": True, "text_on_face": True, "cluttered": False,
                                  "text_matches_image": True, "problems": []})
    assert (bad["pass"], bad["reasons"], bad["failed"]) == (False, ["טקסט על פנים"], ["text_on_face"])


def test_vision_check_sends_six_frames_to_cheap_model(tmp_path):
    frames = []
    for i in range(20):
        path = tmp_path / f"qa_{i:04d}.jpg"
        Image.new("RGB", (54, 96), (i * 10, 0, 0)).save(path)
        frames.append((i * 0.5, path))
    calls = []
    answer = {"readable": True, "text_on_face": False, "cluttered": True, "text_matches_image": True,
              "problems": ["פריים 3: שתי שכבות טקסט"]}

    def create(**kw):
        calls.append(kw)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(answer))])
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))
    result = reel_qa.vision_check(client, frames, reel_qa.QA_DEFAULTS, "רגע")
    assert (result["pass"], result["reasons"]) == (False, ["פריים 3: שתי שכבות טקסט"])
    images = [c for c in calls[0]["messages"][0]["content"] if c["type"] == "image"]
    assert len(images) == 6 and calls[0]["model"] == "claude-haiku-5-5"
    assert reel_qa.pick_frames(frames, 6)[0][0] == 0.0 and reel_qa.pick_frames(frames, 6)[-1][0] == 9.5


# ---------- טלגרם ----------

def test_qa_line_in_telegram_draft_and_approval_message():
    from src.delivery.approval_bot import pending_message
    from src.delivery.telegram import TelegramSender
    from tests.test_content import FakeTelegramSession
    draft = runner.write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    draft.visual_qa = {"ok": True, "reasons": []}
    session = FakeTelegramSession()
    TelegramSender("TOKEN", "123", session=session).send_draft(draft, 1, 1)
    assert "🎞️ בדיקה ויזואלית: ✅" in session.calls[0][1]["caption"]
    row = {"id": 7, "data": json.dumps({"visual_qa": {"ok": False, "reasons": ["כתוביות על הפנים"]}}),
           "short_name": "x", "title": "x", "product_id": "1"}
    text, _ = pending_message(row)
    assert "🎞️ בדיקה ויזואלית: ⚠️ כתוביות על הפנים" in text


# ---------- קופירייטר: בלי יום ובלי שעה ----------

@pytest.mark.parametrize("text, found", [
    ("שישי בבוקר עם קפה טרי", ["שישי"]),
    ("מה מבשלים הערב?", ["הערב"]),
    ("מחר זה כבר נגמר", ["מחר"]),
    ("ב-8 בערב כולם רעבים", ["ב-8 בערב"]),
    ("קפה כל בוקר, בלי מאמץ", []),
    ("לשבת על הספה אחרי יום ארוך", []),
    ("עד היום לא ידעתי", []),
    ("שני דברים שחשוב לדעת", []),
])
def test_time_mentions(text, found):
    assert find_time_mentions(text) == found


def test_validate_rejects_specific_day_in_draft():
    data = good_data()
    data["facebook_post"] = "שישי בבוקר והקפה מוכן! " + data["facebook_post"]
    problems = validate(data, 25, CFG)
    assert any("אזכור יום/שעה" in p and "facebook_post" in p for p in problems)
    assert not any("אזכור יום/שעה" in p for p in validate(good_data(), 25, CFG))


def test_vision_flags_frames_not_filling_screen_and_collages():
    ok = {"readable": True, "text_on_face": False, "cluttered": False, "text_matches_image": True,
          "fills_frame": True, "collage": False, "problems": []}
    assert reel_qa.vision_verdict(ok) == {"pass": True, "reasons": [], "failed": [], "bad": [], "minor": [],
                                          "blocking": []}
    strip = reel_qa.vision_verdict({**ok, "fills_frame": False})
    assert not strip["pass"] and strip["reasons"] == ["התמונה לא ממלאת את המסך"]
    assert not reel_qa.vision_verdict({**ok, "collage": True})["pass"]
    assert "fills_frame" in reel_qa.VISION_SCHEMA["required"] and "קולאז'" in reel_qa.VISION_SYSTEM


def test_vision_frames_skip_whip_transitions():
    frames = [(round(i * 0.5, 1), Path(f"f{i}.jpg")) for i in range(21)]      # 0-10 שניות
    picked = reel_qa.pick_frames(frames, 6, cuts=[2.0, 4.0, 6.0, 8.0])
    assert len(picked) == 6 and picked[0][0] == 0.0 and picked[-1][0] == 10.0
    assert all(abs(t - c) > reel_qa.CUT_GAP for t, _ in picked for c in (2.0, 4.0, 6.0, 8.0))
    assert reel_qa.pick_frames(frames, 6) == [frames[i] for i in (0, 4, 8, 12, 16, 20)]


def test_vision_severity_only_blocking_blocks():
    """רק בעיה blocking עוצרת; minor = הערה; ok = נבדק ותקין. סעיף שנכשל בלי הסבר = blocking."""
    ok = {name: good for name, good in reel_qa.CHECKLIST.items()}
    noise = reel_qa.vision_verdict({**ok, "fills_frame": False, "problems": [
        {"check": "fills_frame", "severity": "ok", "text": "פריים 3: רקע סטודיו - תקין"},
        {"check": "blurry", "severity": "ok", "text": "פריים 4: טשטוש מעבר - לא בעיה"},
        {"check": "readable", "severity": "minor", "text": "פריים 2: הכיתוב מכסה קצת את הצג"}],
        "bad_frames": [{"frame": 1, "issue": "blurry", "severity": "ok"}]}, [0.0, 2.0])
    assert noise["pass"] and noise["bad"] == [] and noise["failed"] == []      # ok לא נשאר בכלל
    assert noise["minor"] == [{"check": "readable", "text": "פריים 2: הכיתוב מכסה קצת את הצג"}]
    real = reel_qa.vision_verdict({**ok, "logo": True, "problems": [
        {"check": "logo", "severity": "blocking", "text": "פריים 5: לוגו בפינה"},
        {"check": "readable", "severity": "minor", "text": "פריים 2: קצת קטן"}]})
    assert not real["pass"] and real["reasons"] == ["פריים 5: לוגו בפינה"]
    unexplained = reel_qa.vision_verdict({**ok, "text_on_face": True, "problems": [
        {"check": "readable", "severity": "ok", "text": "קריא"}]})
    assert not unexplained["pass"] and unexplained["reasons"] == ["טקסט על פנים"]
    frame = reel_qa.vision_verdict({**ok, "problems": [], "bad_frames": [
        {"frame": 2, "issue": "logo", "severity": "blocking"}]}, [0.0, 3.0])
    assert not frame["pass"] and frame["bad"] == [{"time": 3.0, "issue": "logo"}]
    assert "severity" in reel_qa.VISION_SCHEMA["properties"]["problems"]["items"]["required"]


def test_blurry_and_collage_need_deterministic_agreement():
    """"מטושטשת" / "קולאז'" מה-vision נחשבים רק אם מדד החדות / זיהוי הקו מסכים (image_flags)."""
    ok = {name: good for name, good in reel_qa.CHECKLIST.items()}
    data = {**ok, "blurry": True, "problems": [{"check": "blurry", "severity": "blocking", "text": "פריים 2: מטושטש"}],
            "bad_frames": [{"frame": 2, "issue": "blurry", "severity": "blocking"},
                           {"frame": 1, "issue": "collage", "severity": "blocking"}]}
    manifest = {"image_spans": [{"start": 0, "end": 2, "image": "image_1"}, {"start": 2, "end": 5, "image": "image_4"}],
                "image_flags": {"image_1": {"blurry": False, "collage": False},
                                "image_4": {"blurry": False, "collage": False}}}
    verdict = reel_qa.vision_verdict(data, [1.0, 3.0])
    assert not verdict["pass"]
    confirmed = reel_qa.confirm_images(verdict, manifest)
    assert confirmed["pass"] and confirmed["bad"] == [] and confirmed["failed"] == [] and confirmed["ignored"]
    sharp_agrees = {**manifest, "image_flags": {**manifest["image_flags"], "image_4": {"blurry": True, "collage": False}}}
    real = reel_qa.confirm_images(verdict, sharp_agrees)
    assert not real["pass"] and real["bad"] == [{"time": 3.0, "issue": "blurry"}]
    # בעיה שאינה דטרמיניסטית (לוגו) - לא נוגעים
    logo = reel_qa.vision_verdict({**ok, "logo": True, "problems": [], "bad_frames": [
        {"frame": 1, "issue": "logo", "severity": "blocking"}]}, [1.0])
    assert reel_qa.confirm_images(logo, manifest) is logo


def test_text_graphic_frame_needs_ocr_flag():
    """פריים "text_graphic" מה-vision נשאר רק אם לתמונה שמוצגת בו יש טקסט לפי ה-OCR."""
    ok = {name: good for name, good in reel_qa.CHECKLIST.items()}
    vision = reel_qa.vision_verdict({**ok, "text_graphic": True, "problems": [
        {"check": "text_graphic", "severity": "blocking", "text": "שרטוט מידות"}],
        "bad_frames": [{"frame": 1, "issue": "text_graphic", "severity": "blocking"}]}, times=[3.0])
    manifest = {"image_spans": [{"start": 0.0, "end": 5.0, "image": "image_1"}],
                "image_flags": {"image_1": {"blurry": False, "collage": False, "text_graphic": False}}}
    confirmed = reel_qa.confirm_images(vision, manifest)
    assert confirmed["pass"] and not confirmed["bad"] and "text_graphic" in " ".join(confirmed["ignored"])
    manifest["image_flags"]["image_1"]["text_graphic"] = True
    kept = reel_qa.confirm_images(vision, manifest)
    assert not kept["pass"] and kept["bad"][0]["issue"] == "text_graphic"


def test_text_graphic_without_a_frame_is_ignored():
    """סעיף text_graphic בלי פריים (ה-vision סימן את כרטיס המחיר שלנו) - לא נחשב, גם כשלתמונה בריל יש טקסט."""
    ok = {name: good for name, good in reel_qa.CHECKLIST.items()}
    vision = reel_qa.vision_verdict({**ok, "text_graphic": True, "problems": [
        {"check": "text_graphic", "severity": "blocking", "text": "כרטיס המחיר ₪17 - שלנו, לא נחשב"}]}, times=[3.0])
    manifest = {"image_spans": [{"start": 0.0, "end": 5.0, "image": "image_1"}],
                "image_flags": {"image_1": {"blurry": False, "collage": False, "text_graphic": True}}}
    assert reel_qa.confirm_images(vision, manifest)["pass"]
