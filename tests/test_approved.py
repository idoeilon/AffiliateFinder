"""החוקים המאושרים של המעבדה (src/lab/approved.py), חלון הפנים של "נועה מדברת" וה-vision שמוציא תמונות."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from src.avatar.talk import intro_window
from src.content import reel_qa
from src.lab import approved
from src.voice.base import Word

ROOT = Path(__file__).resolve().parent.parent
FONT = ROOT / "assets" / "fonts" / "Heebo.ttf"
WORDS = [Word("ספוג", 0.0, 0.4), Word("רטוב?", 0.45, 1.0), Word("יותר", 1.4, 1.6), Word("מעשר", 1.65, 1.9),
         Word("אלף", 1.95, 2.2), Word("הזמנות", 2.25, 2.6), Word("בחודש,", 2.65, 3.0), Word("ורק", 3.3, 3.5),
         Word("עשרים", 3.55, 3.9), Word("ותשעה", 3.95, 4.3), Word("שקלים.", 4.35, 4.8)]
TALK = {"ok": True, "text": "ספוג רטוב?", "emotion": "problem (problem_1)", "hook_end": 1.0, "next_start": 1.4,
        "clip_seconds": 1.15}
MANIFEST = {"intro": [0.0, 1.15], "shots": [{"start": 0, "end": 1.2, "exit": "whip"},
                                            {"start": 1.2, "end": 2.4, "enter": "whip"}]}
QA_PASS = {"ok": True, "vision": "pass", "reasons": [], "vision_failed": [], "vision_bad": []}


def by_id(rules):
    return {r["id"]: r for r in rules}


def test_all_rules_pass_for_good_video():
    rules = approved.check_video(MANIFEST, QA_PASS, TALK, WORDS, FONT)
    assert [r["id"] for r in rules] == [rid for rid, _ in approved.RULES]
    assert approved.all_ok(rules), rules


def test_talk_failed_or_off_is_red_and_no_face_is_fine():
    failed = by_id(approved.check_video({"shots": []}, QA_PASS, {"ok": False, "error": "בדיקת הזהות נכשלה"},
                                        WORDS, FONT))
    assert not failed["talk_opening"]["ok"] and "בדיקת הזהות" in failed["talk_opening"]["reason"]
    assert failed["no_silent_face"]["ok"]                  # בלי פנים בכלל - תקין
    off = by_id(approved.check_video({"shots": []}, QA_PASS, None, WORDS, FONT, talk_on=False))
    assert not off["talk_opening"]["ok"] and "--no-talk" in off["talk_opening"]["reason"]


def test_face_while_narrator_continues_or_reaction_clip_is_red():
    late = by_id(approved.check_video({**MANIFEST, "intro": [0.0, 1.8]}, QA_PASS, TALK, WORDS, FONT))
    assert not late["no_silent_face"]["ok"] and "1.40" in late["no_silent_face"]["reason"]
    reaction = by_id(approved.check_video(MANIFEST, QA_PASS, TALK, WORDS, FONT, reaction_on=True))
    assert not reaction["no_silent_face"]["ok"] and "wait.mp4" in reaction["no_silent_face"]["reason"]
    face_no_talk = by_id(approved.check_video(MANIFEST, QA_PASS, {"ok": False}, WORDS, FONT))
    assert not face_no_talk["no_silent_face"]["ok"]


def test_vision_rules_and_unchecked_is_red():
    qa = {**QA_PASS, "vision": "fail", "vision_failed": ["logo"],
          "vision_bad": [{"time": 4.0, "issue": "not_product"}],
          "removed_images": [{"image": "image_3", "issue": "not_product"}]}
    rules = by_id(approved.check_video(MANIFEST, qa, TALK, WORDS, FONT))
    assert rules["full_frame"]["ok"] and not rules["clean_images"]["ok"]
    assert "לוגו" in rules["clean_images"]["reason"] and "image_3" in rules["clean_images"]["reason"]
    skipped = by_id(approved.check_video(MANIFEST, {"ok": True, "vision": "skipped"}, TALK, WORDS, FONT))
    assert not skipped["full_frame"]["ok"] and "לא נבדק" in skipped["full_frame"]["reason"]


def test_whip_rule_and_approved_md(tmp_path):
    long_blur = {**MANIFEST, "shots": MANIFEST["shots"]}
    import src.content.image_template as it
    original = it.WHIP_BLUR
    try:
        it.WHIP_BLUR = 0.15
        assert not by_id(approved.check_video(long_blur, QA_PASS, TALK, WORDS, FONT))["whip"]["ok"]
    finally:
        it.WHIP_BLUR = original
    path = approved.ensure_approved(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert all(rid in text for rid, _ in approved.RULES) and "wait.mp4" in text
    path.write_text("שלי", encoding="utf-8")
    assert approved.ensure_approved(tmp_path).read_text(encoding="utf-8") == "שלי"   # לא דורס


def test_intro_window_never_shows_face_after_speech_moves_on():
    words = [Word("ספוג", 0, 0.4), Word("רטוב?", 0.45, 1.0), Word("מצאתי", 1.1, 1.5)]
    end, hook_end, nxt = intro_window(words, "ספוג רטוב?", 1.15, clip_seconds=1.15)
    assert (end, hook_end, nxt) == (1.08, 1.0, 1.1)         # סוף המילה + 0.08, לפני שהקריינית ממשיכה
    tight = [Word("ספוג", 0, 0.4), Word("רטוב?", 0.45, 1.0), Word("מצאתי", 1.05, 1.5)]
    assert intro_window(tight, "ספוג רטוב?", 1.08, 1.08)[0] == 1.05                # הפנים יורדות כשהיא ממשיכה
    assert intro_window(words[:2], "ספוג רטוב?", 1.08, 1.04) == (1.04, 1.0, 0.0)   # עד סוף הקליפ
    assert intro_window(words[:2], "ספוג רטוב?", 1.08, 0.0)[0] == 1.08             # בלי ffprobe: אורך האודיו


def test_vision_bad_frames_map_to_images():
    verdict = reel_qa.vision_verdict({**{k: v for k, v in reel_qa.CHECKLIST.items()}, "problems": [],
                                      "bad_frames": [{"frame": 2, "issue": "logo"}, {"frame": 9, "issue": "logo"}]},
                                     [0.0, 3.0, 6.0])
    assert not verdict["pass"] and verdict["bad"] == [{"time": 3.0, "issue": "logo"}]
    manifest = {"intro": [0, 1.2], "image_spans": [{"start": 0, "end": 2.5, "image": "image_1"},
                                                   {"start": 2.5, "end": 4.0, "image": "image_3"}]}
    assert reel_qa.image_at(manifest, 3.0) == "image_3" and reel_qa.image_at(manifest, 0.5) == ""


def test_visual_qa_removes_flagged_image_and_rerenders(tmp_path, monkeypatch):
    from src.content import runner
    renders, visions = [], []

    def fake_render(draft, out, font, ffmpeg, manifest=None, **kw):
        renders.append(sorted(kw.get("exclude_images") or []))
        manifest.update({"image_spans": [{"start": 0, "end": 5, "image": "image_2"}]
                         if "image_2" not in (kw.get("exclude_images") or []) else
                         [{"start": 0, "end": 5, "image": "image_1"}]})
        return out

    answers = [{"pass": False, "reasons": ["לא המוצר (2.0s)"], "failed": ["wrong_product"],
                "bad": [{"time": 2.0, "issue": "not_product"}]},
               {"pass": True, "reasons": [], "failed": [], "bad": []}]
    monkeypatch.setattr("src.content.video.render_reel", fake_render)
    monkeypatch.setattr(reel_qa, "check", lambda *a, **k: reel_qa.QAResult(ok=True))
    monkeypatch.setattr(reel_qa, "vision_check", lambda *a, **k: visions.append(a) or answers[len(visions) - 1])
    draft = SimpleNamespace(product=SimpleNamespace(id="p1", title="x"), short_name="מתקן", voiceover="",
                            visual_qa={})
    manifest = {"image_spans": [{"start": 0, "end": 5, "image": "image_2"}]}
    runner.visual_qa(draft, tmp_path / "r.mp4", manifest, {}, {"ffmpeg": "ffmpeg", "font_file": str(FONT)},
                     tmp_path, client=object())
    assert renders == [["image_2"]] and len(visions) == 2
    assert draft.visual_qa["ok"] and draft.visual_qa["removed_images"] == [{"image": "image_2", "issue": "not_product"}]
    assert manifest["image_spans"][0]["image"] == "image_1"    # המעבדה רואה את ה-manifest של הרינדור האחרון


def test_visual_qa_gives_up_after_two_fixes(tmp_path, monkeypatch):
    from src.content import runner
    renders = []

    def fake_render(draft, out, font, ffmpeg, manifest=None, **kw):
        renders.append(sorted(kw.get("exclude_images") or []))
        manifest.update({"image_spans": [{"start": 0, "end": 5, "image": f"image_{len(renders) + 1}"}]})
        return out

    always_bad = {"pass": False, "reasons": ["לוגו"], "failed": ["logo"], "bad": [{"time": 1.0, "issue": "logo"}]}
    monkeypatch.setattr("src.content.video.render_reel", fake_render)
    monkeypatch.setattr(reel_qa, "check", lambda *a, **k: reel_qa.QAResult(ok=True))
    monkeypatch.setattr(reel_qa, "vision_check", lambda *a, **k: always_bad)
    draft = SimpleNamespace(product=SimpleNamespace(id="p1", title="x"), short_name="", voiceover="", visual_qa={})
    runner.visual_qa(draft, tmp_path / "r.mp4", {"image_spans": [{"start": 0, "end": 5, "image": "image_1"}]}, {},
                     {"ffmpeg": "ffmpeg", "font_file": str(FONT)}, tmp_path, client=object())
    assert len(renders) == 2 and not draft.visual_qa["ok"]
    assert any("גם אחרי הוצאת" in r for r in draft.visual_qa["reasons"])


def test_vet_images_flags_but_never_all(tmp_path):
    import json

    from PIL import Image
    images = {}
    for k in ("image_1", "image_2", "image_3"):
        images[k] = tmp_path / f"{k}.jpg"
        Image.new("RGB", (64, 64), (200, 200, 200)).save(images[k])

    def client_for(rows):
        def create(**kw):
            answer = ({"has_logo": True, "logo_box": []} if kw.get("system") == reel_qa.LOGO_SYSTEM
                      else {"images": rows})
            return SimpleNamespace(stop_reason="end_turn",
                                   content=[SimpleNamespace(type="text", text=json.dumps(answer))])
        return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))

    rows = [{"image": "image_1", "issue": "ok"}, {"image": "image_2", "issue": "logo"},
            {"image": "image_9", "issue": "logo"}]
    assert reel_qa.vet_images(client_for(rows), images, "משקל", reel_qa.QA_DEFAULTS) == {"image_2": "logo"}
    every = [{"image": k, "issue": "logo"} for k in images]
    assert reel_qa.vet_images(client_for(every), images, "משקל", reel_qa.QA_DEFAULTS) == {}
    assert reel_qa.vet_images(None, images, "משקל", reel_qa.QA_DEFAULTS) == {}


def test_small_corner_logo_is_cropped_not_rejected(tmp_path):
    """לוגו קטן בפינה = חותכים את הפס שלו; לוגו גדול או במרכז = פוסלים."""
    import json

    from PIL import Image
    images = {}
    for k in ("image_1", "image_2", "image_3", "image_4"):
        images[k] = tmp_path / f"{k}.jpg"
        _busy().save(images[k])
    rows = [
        {"image": "image_1", "issue": "logo", "logo_box": [0.02, 0.02, 0.2, 0.08], "scene": "in_use",
         "detail_box": [0.4, 0.7, 0.7, 0.85]},
        {"image": "image_2", "issue": "logo", "logo_box": [0.1, 0.1, 0.7, 0.5], "scene": "product", "detail_box": []},
        {"image": "image_3", "issue": "logo", "logo_box": [0.4, 0.45, 0.6, 0.55], "scene": "product",
         "detail_box": []},
        {"image": "image_4", "issue": "ok", "logo_box": [], "scene": "product", "detail_box": []},
    ]

    hints: dict = {}
    # לוגו במרכז נשאל שוב; "יש לוגו בלי מלבן" = המלבן המקורי נשאר, ועל שטח לא חלק - פוסלים
    flagged = reel_qa.vet_images(_vet_client(rows, []), images, "משקל", reel_qa.QA_DEFAULTS, hints)
    assert flagged == {"image_2": "logo", "image_3": "logo"}        # גדול / במרכז
    assert hints["image_1"]["logo"] == (0.02, 0.02, 0.2, 0.08) and hints["image_1"]["scene"] == "in_use"
    assert hints["image_1"]["detail"] == (0.4, 0.7, 0.7, 0.85)
    assert "logo" not in hints["image_4"]


def test_croppable_logo_rules():
    assert reel_qa.croppable_logo([0.8, 0.9, 0.98, 0.98])          # פינה ימנית למטה
    assert reel_qa.croppable_logo([0.4, 0.0, 0.6, 0.06])           # פס עליון, באמצע הרוחב
    assert not reel_qa.croppable_logo([0.3, 0.3, 0.5, 0.4])        # במרכז
    assert not reel_qa.croppable_logo([0.0, 0.0, 0.5, 0.2])        # גדול (10%)
    assert not reel_qa.croppable_logo([])


def _busy(size=(200, 200)):
    """תמונה עם הרבה קצוות וניגוד בכל מקום (כמו טקסט) - מלבן לוגו בה לא "חלק"."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", size, (235, 235, 235))
    draw = ImageDraw.Draw(img)
    for y in range(0, size[1], 8):
        for x in range(0, size[0], 8):
            if (x // 8 + y // 8) % 2:
                draw.rectangle((x, y, x + 4, y + 5), fill=(20, 20, 20))
    return img


def _vet_client(rows, calls, logo_answer=None):
    import json

    def create(**kw):
        calls.append(kw)
        answer = ((logo_answer or {"has_logo": True, "logo_box": []}) if kw.get("system") == reel_qa.LOGO_SYSTEM
                  else {"images": rows})
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps(answer))])
    return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=create)))


def _three_images(tmp_path):
    from PIL import Image
    images = {}
    for n, k in enumerate(("image_1", "image_2", "image_3")):
        images[k] = tmp_path / f"{k}.jpg"
        Image.new("RGB", (64, 64), (50 * n, 100, 200)).save(images[k])
    return images


def test_vet_verdict_is_cached_by_image_hash(tmp_path):
    """אותה תמונה מוחלטת פעם אחת: הקריאה השנייה לא שואלת את ה-vision ומחזירה אותה החלטה."""
    images = _three_images(tmp_path)
    db = tmp_path / "lab.db"
    rows = [{"image": "image_1", "issue": "logo", "logo_box": [0.02, 0.02, 0.2, 0.08], "scene": "in_use",
             "detail_box": [], "product_box": []},
            {"image": "image_2", "issue": "logo", "logo_box": [0.3, 0.3, 0.6, 0.6], "scene": "product",
             "detail_box": [], "product_box": []},
            {"image": "image_3", "issue": "ok", "logo_box": [], "scene": "product", "detail_box": [],
             "product_box": []}]
    _busy().save(images["image_2"])
    calls: list = []
    hints1: dict = {}
    first = reel_qa.vet_images(_vet_client(rows, calls), images, "משקל", reel_qa.QA_DEFAULTS, hints1, db)
    assert len(calls) == 2                                              # בדיקה + שאלה חוזרת על הלוגו במרכז
    flipped = [dict(r, issue="ok", logo_box=[]) for r in rows]          # ה-vision "מתחרט" - לא משנה
    hints2: dict = {}
    second = reel_qa.vet_images(_vet_client(flipped, calls), images, "משקל", reel_qa.QA_DEFAULTS, hints2, db)
    assert first == second == {"image_2": "logo"} and hints1 == hints2 and len(calls) == 2
    # תמונה חדשה: רק היא נשלחת
    from PIL import Image
    images["image_4"] = tmp_path / "image_4.jpg"
    Image.new("RGB", (64, 64), (9, 9, 9)).save(images["image_4"])
    new_row = [{"image": "image_4", "issue": "ok", "logo_box": [], "scene": "product", "detail_box": [],
                "product_box": []}]
    reel_qa.vet_images(_vet_client(new_row, calls), images, "משקל", reel_qa.QA_DEFAULTS, {}, db)
    sent = [c for c in calls[-1]["messages"][0]["content"] if c["type"] == "image"]
    assert len(calls) == 3 and len(sent) == 1


def test_logo_without_box_fails_closed(tmp_path):
    images = _three_images(tmp_path)
    rows = [{"image": "image_1", "issue": "logo", "logo_box": [], "scene": "product", "detail_box": [],
             "product_box": []},
            {"image": "image_2", "issue": "ok", "logo_box": [0.85, 0.9, 0.98, 0.98], "scene": "product",
             "detail_box": [], "product_box": []},
            {"image": "image_3", "issue": "ok", "logo_box": [], "scene": "product", "detail_box": [],
             "product_box": []}]
    hints: dict = {}
    flagged = reel_qa.vet_images(_vet_client(rows, []), images, "משקל", reel_qa.QA_DEFAULTS, hints)
    assert flagged == {"image_1": "logo"}                       # לוגו בלי מלבן = פוסלים
    assert hints["image_2"]["logo"] == (0.85, 0.9, 0.98, 0.98)  # "ok" עם מלבן לוגו = חותכים


def test_ok_severity_never_reaches_gallery():
    """בעיה ok (נבדק ותקין) לא מופיעה בגלריה בכלל; minor - הערה בלי להכשיל; blocking - נכשל."""
    ok = {name: good for name, good in reel_qa.CHECKLIST.items()}
    verdict = reel_qa.vision_verdict({**ok, "fills_frame": False, "blurry": True, "problems": [
        {"check": "fills_frame", "severity": "ok", "text": "רקע סטודיו בז' - תקין"},
        {"check": "blurry", "severity": "ok", "text": "טשטוש מעבר - לא בעיה"},
        {"check": "logo", "severity": "minor", "text": "סימן קטן בפינה"}]})
    result = SimpleNamespace(vision=verdict, reasons=lambda: [], issues=[])
    qa = {**reel_qa.summary(result, vision_ran=True), "ok": True}
    rules = by_id(approved.check_video(MANIFEST, qa, TALK, WORDS, FONT))
    shown = rules["full_frame"]["reason"] + rules["clean_images"]["reason"]
    assert rules["full_frame"]["ok"] and rules["clean_images"]["ok"]
    assert "סטודיו" not in shown and "טשטוש" not in shown and "מטושטש" not in shown
    assert "הערה: סימן קטן בפינה" in rules["clean_images"]["reason"]
    blocking = reel_qa.vision_verdict({**ok, "fills_frame": False, "problems": [
        {"check": "fills_frame", "severity": "blocking", "text": "פס לבן למעלה"}]})
    qa2 = reel_qa.summary(SimpleNamespace(vision=blocking, reasons=lambda: ["x"], issues=[]), vision_ran=True)
    assert not by_id(approved.check_video(MANIFEST, qa2, TALK, WORDS, FONT))["full_frame"]["ok"]


@pytest.mark.parametrize("answer,flagged,logo", [
    ({"has_logo": True, "logo_box": []}, {"image_1": "logo"}, None),                         # שוב בלי מלבן - פוסלים
    ({"has_logo": False, "logo_box": []}, {}, None),                                         # אין לוגו
    ({"has_logo": True, "logo_box": [0.85, 0.9, 0.98, 0.98]}, {}, (0.85, 0.9, 0.98, 0.98)),  # פינה - חותכים
])
def test_logo_without_box_is_asked_once_more(tmp_path, answer, flagged, logo):
    images = _three_images(tmp_path)
    rows = [{"image": k, "issue": "logo" if k == "image_1" else "ok", "logo_box": [0, 0, 0, 0] if k == "image_1" else [],
             "scene": "product", "detail_box": [], "product_box": []} for k in images]
    calls: list = []
    hints: dict = {}
    db = tmp_path / "lab.db"
    assert reel_qa.vet_images(_vet_client(rows, calls, answer), images, "משקל", reel_qa.QA_DEFAULTS, hints, db) == flagged
    logo_calls = [c for c in calls if c.get("system") == reel_qa.LOGO_SYSTEM]
    assert len(logo_calls) == 1 and len([c for c in logo_calls[0]["messages"][0]["content"] if c["type"] == "image"]) == 1
    # מקום לחשיבה של המודל: עם 300 הבדיקה נכשלה על max_tokens והתמונה נפסלה כ"לוגו" בטעות
    assert logo_calls[0]["max_tokens"] >= 1000
    assert hints["image_1"].get("logo") == logo
    # ההחלטה נשמרה: בפעם הבאה בלי שום קריאה
    again: list = []
    assert reel_qa.vet_images(_vet_client(rows, again), images, "משקל", reel_qa.QA_DEFAULTS, {}, db) == flagged
    assert again == []


def test_vet_blurry_or_collage_needs_deterministic_check(tmp_path):
    from PIL import Image, ImageDraw, ImageFilter
    images = _three_images(tmp_path)
    sharp = Image.new("RGB", (400, 400), (240, 240, 240))
    ImageDraw.Draw(sharp).rectangle((100, 100, 300, 300), fill=(20, 40, 160))
    sharp.save(images["image_1"])
    sharp.filter(ImageFilter.GaussianBlur(6)).save(images["image_2"])
    rows = [{"image": "image_1", "issue": "blurry", "logo_box": [], "scene": "product", "detail_box": [],
             "product_box": []},
            {"image": "image_2", "issue": "blurry", "logo_box": [], "scene": "product", "detail_box": [],
             "product_box": []},
            {"image": "image_3", "issue": "collage", "logo_box": [], "scene": "product", "detail_box": [],
             "product_box": []}]
    flagged = reel_qa.vet_images(_vet_client(rows, []), images, "משקל", reel_qa.QA_DEFAULTS, {})
    assert flagged == {"image_2": "blurry"}       # רק המטושטשת באמת; הקולאז' לא אושר


@pytest.mark.parametrize("answer,flagged,logo", [
    ({"has_logo": False, "logo_box": []}, {}, None),                                         # אין לוגו
    ({"has_logo": True, "logo_box": [0.85, 0.9, 0.98, 0.98]}, {}, (0.85, 0.9, 0.98, 0.98)),  # בעצם בפינה - חותכים
    ({"has_logo": True, "logo_box": [0.3, 0.45, 0.7, 0.6]}, {"image_1": "logo"}, None),      # שוב במרכז - פוסלים
])
def test_logo_away_from_edges_is_asked_once_more(tmp_path, answer, flagged, logo):
    """מלבן לוגו רחוק מהשוליים (גם כשה-issue "ok") = שאלה חוזרת אחת על הלוגו בלבד."""
    images = _three_images(tmp_path)
    _busy().save(images["image_1"])
    rows = [{"image": k, "issue": "logo" if k == "image_1" else "ok",
             "logo_box": [0.27, 0.5, 0.73, 0.6] if k == "image_1" else [],
             "scene": "product", "detail_box": [], "product_box": []} for k in images]
    calls: list = []
    hints: dict = {}
    assert reel_qa.vet_images(_vet_client(rows, calls, answer), images, "משקל", reel_qa.QA_DEFAULTS, hints) == flagged
    assert len([c for c in calls if c.get("system") == reel_qa.LOGO_SYSTEM]) == 1
    assert hints["image_1"].get("logo") == logo
    # "ok" עם מלבן במרכז - גם נשאל שוב; מלבן בשוליים - לא נשאל
    ok_central = [dict(rows[0], issue="ok")] + rows[1:]
    calls2: list = []
    reel_qa.vet_images(_vet_client(ok_central, calls2, answer), images, "משקל", reel_qa.QA_DEFAULTS, {})
    assert len([c for c in calls2 if c.get("system") == reel_qa.LOGO_SYSTEM]) == 1
    corner = [dict(rows[0], logo_box=[0.02, 0.02, 0.2, 0.08])] + rows[1:]
    calls3: list = []
    reel_qa.vet_images(_vet_client(corner, calls3, answer), images, "משקל", reel_qa.QA_DEFAULTS, {})
    assert not [c for c in calls3 if c.get("system") == reel_qa.LOGO_SYSTEM]


def _steel(size=(400, 400)):
    """נירוסטה מוברשת: גרדיאנט עדין + רעש קל, בלי טקסט."""
    import random

    from PIL import Image, ImageFilter
    rnd = random.Random(7)
    img = Image.new("L", size)
    img.putdata([170 + x * 30 // size[0] + rnd.randint(-4, 4) for y in range(size[1]) for x in range(size[0])])
    return img.filter(ImageFilter.BoxBlur(1)).convert("RGB")


def test_flat_area_means_no_logo(tmp_path):
    from PIL import ImageDraw

    from src.content import image_prep
    plain, logo = tmp_path / "plain.jpg", tmp_path / "logo.jpg"
    _steel().save(plain)
    img = _steel()
    ImageDraw.Draw(img).text((120, 205), "HOMEFISH  HOMEFISH", fill=(20, 20, 20))
    img.save(logo)
    box = [0.27, 0.5, 0.73, 0.6]
    assert image_prep.flat_area(plain, box)
    assert not image_prep.flat_area(logo, box)
    assert not image_prep.flat_area(logo, [0.3, 0.47, 0.5, 0.49])   # מלבן קצת לא מדויק - המרווח תופס את הלוגו


@pytest.mark.parametrize("box", [[0.27, 0.5, 0.73, 0.6], [0.02, 0.02, 0.2, 0.08]])
def test_logo_box_on_flat_area_is_not_a_logo(tmp_path, box):
    """מלבן לוגו (במרכז או בפינה) על שטח חלק - אין לוגו: לא פוסלים ולא חותכים."""
    images = _three_images(tmp_path)
    _steel().save(images["image_1"])
    rows = [{"image": k, "issue": "logo" if k == "image_1" else "ok", "logo_box": box if k == "image_1" else [],
             "scene": "product", "detail_box": [], "product_box": []} for k in images]
    hints: dict = {}
    answer = {"has_logo": True, "logo_box": box}       # גם השאלה החוזרת "מתעקשת"
    assert reel_qa.vet_images(_vet_client(rows, [], answer), images, "משקל", reel_qa.QA_DEFAULTS, hints) == {}
    assert "logo" not in hints["image_1"]


def test_blocking_vision_fail_never_reports_ready():
    """vision נכשל על סעיף בלי חוק משלו (טקסט על פנים / עומס) - החוק "vision" נכשל, ואף פעם לא ✅."""
    ok = {name: good for name, good in reel_qa.CHECKLIST.items()}
    verdict = reel_qa.vision_verdict({**ok, "text_on_face": True, "problems": [
        {"check": "text_on_face", "severity": "blocking", "text": "כתובית על הפנים בפריים 1"}]})
    qa = reel_qa.summary(SimpleNamespace(vision=verdict, reasons=lambda: [], issues=[]), vision_ran=True)
    rules = by_id(approved.check_video(MANIFEST, qa, TALK, WORDS, FONT))
    assert not rules["vision"]["ok"] and "טקסט על פנים" in rules["vision"]["reason"]
    assert not approved.all_ok(list(rules.values()))
    # גם בלי סעיף מזוהה: vision "fail" לא יכול לצאת ✅
    bare = {"ok": False, "vision": "fail", "vision_failed": [], "vision_bad": [], "vision_reasons": ["משהו"]}
    assert not approved.all_ok(approved.check_video(MANIFEST, bare, TALK, WORDS, FONT))
    # minor בלבד - עובר
    minor = reel_qa.vision_verdict({**ok, "problems": [{"check": "cluttered", "severity": "minor", "text": "צפוף"}]})
    qa2 = reel_qa.summary(SimpleNamespace(vision=minor, reasons=lambda: [], issues=[]), vision_ran=True)
    assert by_id(approved.check_video(MANIFEST, qa2, TALK, WORDS, FONT))["vision"]["ok"]


def test_text_graphic_in_video_fails_clean_images():
    ok = {name: good for name, good in reel_qa.CHECKLIST.items()}
    verdict = reel_qa.vision_verdict({**ok, "text_graphic": True, "problems": [
        {"check": "text_graphic", "severity": "blocking", "text": "כותרת 3-IN-1 בפריים 2"}]})
    qa = reel_qa.summary(SimpleNamespace(vision=verdict, reasons=lambda: [], issues=[]), vision_ran=True)
    rules = by_id(approved.check_video(MANIFEST, qa, TALK, WORDS, FONT))
    assert not rules["clean_images"]["ok"] and "כותרת שיווקית" in rules["clean_images"]["reason"]
    assert rules["vision"]["ok"]                 # מכוסה ב-clean_images - לא נספר פעמיים


def test_vet_text_graphic_needs_ocr_text_area(tmp_path, monkeypatch):
    """text_graphic מה-vision פוסל רק כשה-OCR מוצא טקסט על לפחות 2% מהתמונה."""
    from src.content import image_prep
    images = _three_images(tmp_path)
    areas = {"image_1": 0.17, "image_2": 0.004, "image_3": 0.0}
    monkeypatch.setattr(image_prep, "raw_text_area", lambda path, ocr=None: areas[Path(path).stem])
    rows = [{"image": k, "issue": "text_graphic" if k != "image_3" else "ok", "logo_box": [], "scene": "product",
             "detail_box": [], "product_box": []} for k in images]
    flagged = reel_qa.vet_images(_vet_client(rows, []), images, "מכונת אספרסו", reel_qa.QA_DEFAULTS, {})
    assert flagged == {"image_1": "text_graphic"}
    # בלי OCR אין מדידה - סומכים על ה-vision
    monkeypatch.setattr(image_prep, "raw_text_area", lambda path, ocr=None: None)
    flagged = reel_qa.vet_images(_vet_client(rows, []), images, "מכונת אספרסו", reel_qa.QA_DEFAULTS, {})
    assert flagged == {"image_1": "text_graphic", "image_2": "text_graphic"}


def test_deterministic_text_graphic_uses_ocr_area(tmp_path):
    from PIL import Image

    from src.content import image_prep
    path = tmp_path / "a.jpg"
    Image.new("RGB", (1000, 1000), (240, 240, 240)).save(path)
    title = lambda p: [(200, 300, 800, 480)]           # "3-IN-1": 10.8% מהתמונה  # noqa: E731
    tiny = lambda p: [(900, 950, 990, 990)]            # כיתוב קטן: 0.36%  # noqa: E731
    assert image_prep.deterministic_issue(path, "text_graphic", title)
    assert not image_prep.deterministic_issue(path, "text_graphic", tiny)
