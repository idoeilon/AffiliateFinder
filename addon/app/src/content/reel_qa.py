"""בדיקה ויזואלית (QA) לכל ריל, אחרי הרינדור ולפני השליחה לאישור.

א. אוטומטית: פריים כל 0.5 שניות (ffmpeg). לכל רגע נבדקות שכבות הטקסט שהרינדור הציג
   (manifest של render_reel: סוג, זמנים ומלבן מדויק מה-PNG) מול הפנים בפריים:
   - טקסט שחופף לפנים (פני נועה מה-YAML של קליפ התגובה; ועם OpenCV גם זיהוי YuNet בכל פריים)
   - יותר משכבת טקסט אחת באותו רגע
   - טקסט מחוץ ל-safe zone, כולל אזור הכפתורים בצד ימין ותחתית המסך של Reels
   - טקסט חתוך (נוגע בקצה הפריים)
ב. Claude vision (מודל זול): 6 פריימים מייצגים וצ'קליסט - קריאוּת, טקסט על פנים, עומס,
   התאמה בין הטקסט לתמונה. מחזיר pass/fail וסיבות.

כשל באוטומטי -> רינדור מחדש אחד עם תיקון פריסה (layout_fix); אם עדיין נכשל - הטיוטה
מגיעה לאישור עם ⚠️ והסיבה. התוצאה נשמרת בטיוטה (visual_qa) ומוצגת בהודעה בטלגרם.
"""

from __future__ import annotations

import base64
import json
import logging
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from src.content import faces as face_mod
from src.content.video import H, SAFE_BOTTOM, SAFE_TOP, SAFE_X, W

log = logging.getLogger(__name__)

QA_DEFAULTS = {
    "enabled": True,
    "interval": 0.5,                  # פריים כל חצי שנייה
    "retry": True,                    # רינדור מחדש אחד עם תיקון פריסה
    "vision": True,                   # בדיקת Claude vision
    "vision_model": "claude-haiku-5-5",
    "vision_frames": 6,
    "vision_effort": "low",
    "image_fixes": 2,                 # תמונה שה-vision סימן יוצאת ומרנדרים מחדש - עד כמה פעמים
    "vet_images": True,               # לפני הרינדור: כל תמונות המקור ל-Claude (לוגו / לא המוצר / ...)
}

SAFE_ZONE = (SAFE_X, SAFE_TOP, W - SAFE_X, SAFE_BOTTOM)
# אזורים שהממשק של Reels מכסה (מעבר ל-safe zone הכללי)
REELS_BUTTONS = (round(W * 0.86), round(H * 0.45), W, round(H * 0.92))   # לייק / תגובה / שיתוף
REELS_BOTTOM = (0, round(H * 0.80), W, H)                                # שם, כיתוב, מוזיקה
EDGE = 2            # טקסט במרחק כזה מקצה הפריים = חתוך
FRAME_SCALE = 2     # הפריימים נשלפים ב-540x960 (חצי), המלבנים בפיקסלים של 1080x1920

KIND_NAMES = {"caption": "כתוביות", "price": "כרטיס המחיר", "hook": "hook", "text": "טקסט"}


@dataclass
class Issue:
    kind: str           # face / layers / safe_zone / cut
    time: float
    text: str


@dataclass
class QAResult:
    ok: bool
    issues: list[Issue] = field(default_factory=list)
    frames: list[tuple[float, Path]] = field(default_factory=list)
    faces: dict = field(default_factory=dict)       # זמן -> מלבני פנים שזוהו בפריים
    vision: dict = field(default_factory=dict)      # {"pass": bool, "reasons": [...]}
    cuts: list[float] = field(default_factory=list)  # זמני החיתוכים בין shots (מעברי whip מטושטשים)

    def reasons(self) -> list[str]:
        out = [i.text for i in self.issues]
        if self.vision and not self.vision.get("pass", True):
            out += [f"Claude: {r}" for r in self.vision.get("reasons") or []] or ["Claude: נכשל"]
        return out


def qa_settings(content_cfg: dict) -> dict:
    return {**QA_DEFAULTS, **((content_cfg or {}).get("visual_qa") or {})}


# ---------- פריימים ופנים ----------

def sample_frames(video: Path, folder: Path, interval: float = 0.5, ffmpeg: str = "ffmpeg") -> list[tuple[float, Path]]:
    """פריים כל interval שניות (חצי רזולוציה). מחזיר (זמן, קובץ)."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob("qa_*.jpg"):
        old.unlink()
    result = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(video),
                             "-vf", f"fps=1/{interval:g},scale={W // FRAME_SCALE}:{H // FRAME_SCALE}",
                             "-q:v", "4", str(folder / "qa_%04d.jpg")], capture_output=True, timeout=300)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.decode("utf-8", "replace")[-300:])
    return [(round(i * interval, 3), path) for i, path in enumerate(sorted(folder.glob("qa_*.jpg")))]


def detect_faces(frames: list[tuple[float, Path]]) -> dict[float, list]:
    """פנים בכל פריים (OpenCV YuNet), בפיקסלים של 1080x1920. בלי OpenCV - מילון ריק."""
    if not face_mod.available():
        return {}
    found = {}
    for t, path in frames:
        boxes = [tuple(v * FRAME_SCALE for v in box) for box in face_mod.detect(path)]
        if boxes:
            found[t] = boxes
    return found


def faces_at(manifest: dict, t: float, detected: dict | None = None) -> list:
    boxes = []
    intro = manifest.get("intro")
    if intro and intro[0] <= t < intro[1]:
        boxes += [tuple(b) for b in manifest.get("intro_faces") or []]
    if detected:
        boxes += list(detected.get(t) or [])
    return boxes


# ---------- בדיקה אוטומטית ----------

def _inside(box, zone) -> bool:
    return box[0] >= zone[0] and box[1] >= zone[1] and box[2] <= zone[2] and box[3] <= zone[3]


def layer_issues(layer: dict, t: float, face_boxes: list) -> list[Issue]:
    box = tuple(layer["box"])
    name = KIND_NAMES.get(layer["kind"], layer["kind"])
    issues = []
    if any(face_mod.overlap(box, f) > 0 for f in face_boxes):
        issues.append(Issue("face", t, f"{name} על הפנים ({t:.1f}s)"))
    if box[0] <= EDGE or box[1] <= EDGE or box[2] >= W - EDGE or box[3] >= H - EDGE:
        issues.append(Issue("cut", t, f"{name} חתוך בקצה המסך ({t:.1f}s)"))
    elif not _inside(box, SAFE_ZONE):
        if face_mod.overlap(box, REELS_BUTTONS):
            where = "באזור הכפתורים של Reels"
        elif face_mod.overlap(box, REELS_BOTTOM):
            where = "בתחתית המסך של Reels"
        else:
            where = "מחוץ ל-safe zone"
        issues.append(Issue("safe_zone", t, f"{name} {where} ({t:.1f}s)"))
    return issues


def auto_check(manifest: dict, detected: dict | None = None, interval: float = 0.5) -> list[Issue]:
    """בודקת כל interval שניות את שכבות הטקסט מול הפנים וה-safe zone. בעיה מכל סוג - פעם אחת."""
    duration = float(manifest.get("duration") or 0)
    layers = manifest.get("layers") or []
    issues: list[Issue] = []
    seen: set[tuple[str, str]] = set()
    steps = int(duration / interval) + 1 if duration > 0 else 0
    for k in range(steps):
        t = round(k * interval, 3)
        active = [layer for layer in layers if layer["start"] <= t < layer["end"]]
        found = []
        if len(active) > 1:
            names = " + ".join(KIND_NAMES.get(a["kind"], a["kind"]) for a in active)
            found.append(Issue("layers", t, f"שתי שכבות טקסט במקביל: {names} ({t:.1f}s)"))
        face_boxes = faces_at(manifest, t, detected)
        for layer in active:
            found += layer_issues(layer, t, face_boxes)
        for issue in found:
            key = (issue.kind, issue.text.split(" (")[0])
            if key not in seen:
                seen.add(key)
                issues.append(issue)
    return issues


def check(video: Path, manifest: dict, cfg: dict, workdir: Path, ffmpeg: str = "ffmpeg") -> QAResult:
    """הבדיקה האוטומטית לריל מרונדר."""
    interval = float(cfg.get("interval") or 0.5)
    frames = sample_frames(video, workdir, interval, ffmpeg)
    detected = detect_faces(frames)
    issues = auto_check(manifest, detected, interval)
    cuts = [float(s["start"]) for s in (manifest.get("shots") or [])[1:] if "start" in s]
    return QAResult(ok=not issues, issues=issues, frames=frames, faces=detected, cuts=cuts)


def layout_fix(issues: list[Issue], manifest: dict, detected: dict | None = None) -> dict:
    """פריסה מתוקנת לרינדור החוזר, לפי סוגי הבעיות."""
    from src.content.captions import CAPTION_BAND
    kinds = {i.kind for i in issues}
    layout = dict(manifest.get("layout") or {})
    if "layers" in kinds:
        layout["drop_text"] = True
    if kinds & {"safe_zone", "cut"}:
        layout["caption_scale"] = round(float(layout.get("caption_scale") or 1.0) * 0.8, 2)
    if "face" in kinds:
        all_faces = [tuple(b) for b in manifest.get("intro_faces") or []]
        for boxes in (detected or {}).values():
            all_faces += list(boxes)
        bands = {"bottom": (0, SAFE_BOTTOM - CAPTION_BAND, W, SAFE_BOTTOM),
                 "top": (0, SAFE_TOP, W, SAFE_TOP + CAPTION_BAND)}
        free = [name for name, band in bands.items()
                if not any(face_mod.overlap(band, f) for f in all_faces)]
        if free:
            layout["caption_position"] = free[0]
        else:
            layout["drop_text"] = True     # אין מקום בלי פנים: בלי טקסט בכלל עדיף על טקסט על פנים
    return layout


# ---------- Claude vision ----------

VISION_SYSTEM = (
    "אתה בודק QA ויזואלי של ריל אנכי (Reels) לפני פרסום. תקבל פריימים מייצגים ואת טקסט הקריינות.\n"
    "צ'קליסט:\n"
    "1. קריאוּת: הטקסט על המסך קריא (גודל, ניגודיות, לא חתוך)\n"
    "2. טקסט על פנים: שום טקסט לא מכסה פנים של אדם\n"
    "3. עומס: לכל היותר שכבת טקסט אחת בכל פריים, המסך לא עמוס\n"
    "4. התאמה: הטקסט מתאים למה שרואים בתמונה (אותו מוצר, לא סותר)\n"
    "5. מסך מלא: התמונה ממלאת את כל הפריים - בלי פס מטושטש, פס לבן / צבע אחיד או פסים שחורים\n"
    "   (רקע סטודיו אחיד - לבן / אפור / בז' סביב המוצר, כחלק מהצילום - תקין ולא נחשב פס. בעיה = רק פס\n"
    "   שנחתך בקו ישר בקצה הפריים ושונה מהתמונה. גם גוון כהה ודהוי בשלב ה\"בעיה\" ותנועת מעבר - בכוונה)\n"
    "6. קולאז': אין פריים שמורכב מכמה צילומים (למשל \"לפני / אחרי\" או תמונות זו מעל זו)\n"
    "7. לוגו: אין לוגו של מותג או של מוכר, סימן מים או שם חנות על התמונה\n"
    "8. המוצר: כל פריים של מוצר מראה את המוצר שבשם המוצר - לא מוצר אחר (למשל מתקן צלחות כשהמוצר\n"
    "   הוא מתקן לספוג). פריים של האישה שמדברת בפתיחה (נועה) תקין\n"
    "9. חדות: המוצר לא מטושטש (טשטוש קצר של תנועת מעבר - בכוונה, לא בעיה)\n"
    "bad_frames: לכל פריים עם בעיה בסעיפים 6-9 - מספר הפריים והסוג (collage / logo / not_product /\n"
    "blurry). בלי בעיות כאלה - רשימה ריקה.\n"
    "לכל סעיף תשובת כן/לא. problems = רק בעיות אמיתיות וברורות שצופה היה שם לב אליהן, בעברית,\n"
    "קצרות, עם מספר הפריים. בלי בעיות - רשימה ריקה. פריים בלי טקסט הוא תקין.\n"
    "סימן השקל ₪ ליד המחיר הוא חלק מהעיצוב."
)

CHECKLIST = {   # שדה -> הערך התקין
    "readable": True,          # הטקסט קריא
    "text_on_face": False,     # טקסט מכסה פנים
    "cluttered": False,        # עומס / יותר משכבת טקסט אחת
    "text_matches_image": True,
    "fills_frame": True,       # התמונה על כל המסך
    "collage": False,          # כמה צילומים בפריים אחד
    "logo": False,             # לוגו של מותג / מוכר / סימן מים
    "wrong_product": False,    # פריים של מוצר אחר
    "blurry": False,           # המוצר מטושטש (לא מעבר)
}
# בעיות של תמונה מסוימת: התמונה יוצאת מהריל ומרנדרים מחדש (visual_qa ב-src/content/runner.py)
IMAGE_ISSUES = ("collage", "logo", "not_product", "blurry")
ISSUE_NAMES = {"collage": "קולאז'", "logo": "לוגו", "not_product": "לא המוצר", "blurry": "מטושטשת"}
CHECK_NAMES = {"readable": "טקסט לא קריא", "text_on_face": "טקסט על פנים", "cluttered": "עומס טקסט",
               "text_matches_image": "הטקסט לא מתאים לתמונה", "fills_frame": "התמונה לא ממלאת את המסך",
               "collage": "קולאז' בריל", "logo": "לוגו של מותג / מוכר", "wrong_product": "תמונה שאינה המוצר",
               "blurry": "המוצר מטושטש"}

VISION_SCHEMA = {
    "type": "object",
    "properties": {
        **{name: {"type": "boolean"} for name in CHECKLIST},
        "problems": {"type": "array", "items": {"type": "string"}},
        "bad_frames": {"type": "array", "items": {
            "type": "object",
            "properties": {"frame": {"type": "integer"}, "issue": {"type": "string", "enum": list(IMAGE_ISSUES)}},
            "required": ["frame", "issue"], "additionalProperties": False}},
    },
    "required": [*CHECKLIST, "problems", "bad_frames"],
    "additionalProperties": False,
}


CUT_GAP = 0.25    # פריים קרוב מזה לחיתוך = באמצע מעבר (whip מטושטש בכוונה) - לא נשלח ל-Claude


def pick_frames(frames: list[tuple[float, Path]], count: int = 6,
                cuts: list[float] | None = None) -> list[tuple[float, Path]]:
    """count פריימים במרווחים שווים, כולל הראשון (הפתיחה) והאחרון (כרטיס המחיר).
    פריים שנופל על מעבר בין shots מוחלף בפריים הקרוב אליו שלא על מעבר."""
    clear = [f for f in frames if all(abs(f[0] - c) > CUT_GAP for c in cuts or [])] or list(frames)
    if len(clear) <= count:
        return clear
    chosen: list[tuple[float, Path]] = []
    for i in range(count):
        target = frames[round(i * (len(frames) - 1) / (count - 1))][0]
        best = min((f for f in clear if f not in chosen), key=lambda f: abs(f[0] - target))
        chosen.append(best)
    return sorted(chosen, key=lambda f: f[0])


def vision_check(client, frames: list[tuple[float, Path]], cfg: dict, voiceover: str = "",
                 cuts: list[float] | None = None, product: str = "") -> dict:
    """{"pass", "reasons", "failed", "bad"} מ-Claude. bad = [{"time", "issue"}] - פריימים עם תמונה
    שצריכה לצאת מהריל. product = שם המוצר (לבדיקה שהתמונה היא המוצר). כשל בקריאה = {}."""
    from src.content.writer import _create
    chosen = pick_frames(frames, int(cfg.get("vision_frames") or 6), cuts)
    if not client or not chosen:
        return {}
    content: list[dict] = []
    for n, (t, path) in enumerate(chosen, start=1):
        content.append({"type": "text", "text": f"פריים {n} ({t:.1f}s):"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": base64.b64encode(path.read_bytes()).decode()}})
    content.append({"type": "text", "text": (f"המוצר: {product}\n" if product else "")
                    + f"טקסט הקריינות: {voiceover[:600]}\nבדוק לפי הצ'קליסט."})
    try:
        response = _create(client, model=cfg["vision_model"], max_tokens=2000, system=VISION_SYSTEM,
                           messages=[{"role": "user", "content": content}],
                           output_config={"effort": cfg.get("vision_effort", "low"),
                                          "format": {"type": "json_schema", "schema": VISION_SCHEMA}})
        if response.stop_reason in ("refusal", "max_tokens"):
            raise ValueError(response.stop_reason)
        text = next((b.text for b in response.content if b.type == "text"), "")
        data = json.loads(text)
        return vision_verdict(data, [t for t, _ in chosen])
    except Exception as exc:
        log.warning("בדיקת Claude vision נכשלה: %s", str(exc)[:200])
        return {}


def vision_verdict(data: dict, times: list[float] | None = None) -> dict:
    """pass נגזר מסעיפי הצ'קליסט (ולא מהמודל עצמו, שעלול לסתור את הנימוקים שלו).
    times = זמני הפריימים שנשלחו (מספר פריים n = times[n-1]), למיפוי bad_frames לתמונות."""
    failed = [name for name, good in CHECKLIST.items() if bool(data.get(name, good)) != good]
    problems = [str(p) for p in data.get("problems") or [] if str(p).strip()]
    reasons = (problems or [CHECK_NAMES[name] for name in failed])[:5] if failed else []
    bad = []
    for row in data.get("bad_frames") or []:
        n, issue = int(row.get("frame") or 0), str(row.get("issue") or "")
        if times and 1 <= n <= len(times) and issue in IMAGE_ISSUES:
            bad.append({"time": times[n - 1], "issue": issue})
    return {"pass": not failed and not bad, "reasons": reasons or [f"{ISSUE_NAMES[b['issue']]} ({b['time']:.1f}s)"
                                                                     for b in bad][:5],
            "failed": failed, "bad": bad}


def image_at(manifest: dict, t: float) -> str:
    """איזו תמונה (image_N) מוצגת ברגע t ("" = וידאו / פתיחה / לא ידוע)."""
    intro = manifest.get("intro")
    if intro and intro[0] <= t < intro[1]:
        return ""
    for span in manifest.get("image_spans") or []:
        if span["start"] <= t < span["end"]:
            return span["image"]
    return ""


# ---------- הצגה ----------

def summary(result: QAResult | None, retried: bool = False, vision_ran: bool = False) -> dict:
    """מה שנשמר בטיוטה (visual_qa) ומוצג בטלגרם."""
    if result is None:
        return {}
    reasons = result.reasons()
    return {"ok": not reasons, "reasons": reasons[:5], "retried": retried,
            "vision": ("pass" if result.vision.get("pass") else "fail") if result.vision
            else ("error" if vision_ran else "skipped"),
            "vision_failed": list(result.vision.get("failed") or []),
            "vision_bad": list(result.vision.get("bad") or [])}


def qa_line(visual_qa: dict | None) -> str:
    """"🎞️ בדיקה ויזואלית: ✅" או "🎞️ בדיקה ויזואלית: ⚠️ <סיבה>" (ריק אם לא נבדק)."""
    if not visual_qa:
        return ""
    if visual_qa.get("ok"):
        return "🎞️ בדיקה ויזואלית: ✅"
    reasons = visual_qa.get("reasons") or ["נכשלה"]
    return "🎞️ בדיקה ויזואלית: ⚠️ " + "; ".join(reasons[:3])


# ---------- בדיקת תמונות המקור (לפני הרינדור) ----------

VET_SYSTEM = (
    "אתה בודק את תמונות המקור של מוצר לפני שהן נכנסות לריל. לכל תמונה (לפי השם שלה) תחזיר:\n"
    "issue:\n"
    "- logo: יש עליה לוגו של מותג או של מוכר, סימן מים או שם חנות (גם קטן, בפינה)\n"
    "- not_product: המוצר העיקרי בתמונה הוא לא המוצר שבשם (מוצר אחר, אביזר אחר, מוצר של מותג אחר)\n"
    "- blurry: המוצר מטושטש או באיכות נמוכה מאוד\n"
    "- collage: התמונה מורכבת מכמה צילומים (לפני / אחרי, רשת, זה מעל זה)\n"
    "- ok: אף אחד מאלה. טקסט שיווקי על התמונה - לא הבעיה שלך כאן (מטופל בנפרד).\n"
    "סמן רק בעיה ברורה שצופה היה שם לב אליה.\n"
    "logo_box: כשיש לוגו - המלבן שלו [x0, y0, x1, y1] בשברים 0-1 מרוחב / גובה התמונה (0,0 = למעלה\n"
    "משמאל), כולל כל הלוגואים בתמונה. בלי לוגו - רשימה ריקה.\n"
    "scene: in_use = המוצר בשימוש בסצנה אמיתית (אוכל עליו, ידיים, מטבח, שולחן ערוך);\n"
    "product = המוצר לבד (רקע סטודיו / לבן / אחיד).\n"
    "detail_box: הפרט המעניין ביותר של המוצר בתמונה (צג, כפתורים, מרקם, מנגנון) - מלבן הדוק\n"
    "[x0, y0, x1, y1] בשברים 0-1. אין פרט כזה - רשימה ריקה.\n"
    "product_box: המלבן של המוצר עצמו בתמונה (רק המוצר שבשם, בלי אוכל / כלים / רקע סביבו)\n"
    "[x0, y0, x1, y1] בשברים 0-1."
)
_BOX = {"type": "array", "items": {"type": "number"}}
VET_ISSUES = ("ok", *IMAGE_ISSUES)
VET_SCHEMA = {
    "type": "object",
    "properties": {"images": {"type": "array", "items": {
        "type": "object",
        "properties": {"image": {"type": "string"}, "issue": {"type": "string", "enum": list(VET_ISSUES)},
                       "logo_box": _BOX, "scene": {"type": "string", "enum": ["in_use", "product"]},
                       "detail_box": _BOX, "product_box": _BOX},
        "required": ["image", "issue", "logo_box", "scene", "detail_box", "product_box"], "additionalProperties": False}}},
    "required": ["images"],
    "additionalProperties": False,
}


def _thumb_b64(path: Path, side: int = 768) -> str:
    import io

    from PIL import Image
    with Image.open(path) as img:
        img = img.convert("RGB")
        img.thumbnail((side, side))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


# לוגו קטן בשוליים (בדרך כלל שם המוכר בפינה): לא פוסלים את התמונה - חותכים את הפס שלו
# (image_prep.crop_logo). פוסלים רק לוגו גדול או לוגו שלא צמוד לשוליים (במרכז / על המוצר)
LOGO_MAX_AREA = 0.06    # חלק משטח התמונה
LOGO_EDGE = 0.22        # כל הלוגו בתוך פס כזה (חלק מהצלע) לאורך אחד השוליים


def _box01(value) -> tuple[float, float, float, float] | None:
    """מלבן תקין בשברים 0-1 (או None)."""
    try:
        x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in value)
    except (TypeError, ValueError):
        return None
    return (x0, y0, x1, y1) if x1 > x0 and y1 > y0 else None


def croppable_logo(box) -> bool:
    """לוגו קטן שצמוד לאחד השוליים - אפשר לחתוך את הפס שלו במקום לפסול את התמונה."""
    box = _box01(box)
    if not box:
        return False
    x0, y0, x1, y1 = box
    small = (x1 - x0) * (y1 - y0) <= LOGO_MAX_AREA
    return small and (y1 <= LOGO_EDGE or y0 >= 1 - LOGO_EDGE or x1 <= LOGO_EDGE or x0 >= 1 - LOGO_EDGE)


def vet_images(client, images: dict[str, Path], product: str, cfg: dict,
               hints: dict | None = None) -> dict[str, str]:
    """{image_N: issue} לתמונות מקור שלא נכנסות לריל (לוגו, לא המוצר, מטושטשת, קולאז').
    קריאה אחת לכל המוצר; כשל = {} (לא חוסם - בדיקת הפריימים אחרי הרינדור עדיין רצה).
    לא פוסלים את כל התמונות: אם כולן מסומנות - {} (והבדיקה אחרי הרינדור תכשיל עם הסיבה).
    לוגו קטן בשוליים לא נפסל: hints[image_N]["logo"] = המלבן לחיתוך.
    hints (מילון שמתמלא) = לכל תמונה: scene (in_use / product), logo (לחיתוך), detail (פרט לתקריב),
    product (מלבן המוצר - למרכז החיתוך בצילום עמוס)."""
    from src.content.writer import _create
    if not client or not images:
        return {}
    content: list[dict] = [{"type": "text", "text": f"המוצר: {product}"}]
    for key, path in images.items():
        content.append({"type": "text", "text": f"{key}:"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                    "data": _thumb_b64(path)}})
    try:
        response = _create(client, model=cfg["vision_model"], max_tokens=1500, system=VET_SYSTEM,
                           messages=[{"role": "user", "content": content}],
                           output_config={"effort": cfg.get("vision_effort", "low"),
                                          "format": {"type": "json_schema", "schema": VET_SCHEMA}})
        if response.stop_reason in ("refusal", "max_tokens"):
            raise ValueError(response.stop_reason)
        text = next((b.text for b in response.content if b.type == "text"), "")
        rows = json.loads(text).get("images") or []
    except Exception as exc:
        log.warning("בדיקת תמונות המקור נכשלה: %s", str(exc)[:200])
        return {}
    flagged: dict[str, str] = {}
    for r in rows:
        key = r.get("image")
        if key not in images:
            continue
        issue = r.get("issue")
        hint = {"scene": r.get("scene") if r.get("scene") in ("in_use", "product") else "product"}
        if _box01(r.get("detail_box")):
            hint["detail"] = _box01(r.get("detail_box"))
        if _box01(r.get("product_box")):
            hint["product"] = _box01(r.get("product_box"))
        if issue == "logo" and croppable_logo(r.get("logo_box")):
            hint["logo"] = _box01(r.get("logo_box"))    # לוגו קטן בשוליים: חותכים, לא פוסלים
        elif issue in IMAGE_ISSUES:
            flagged[str(key)] = str(issue)
        if hints is not None:
            hints[str(key)] = hint
    if len(flagged) >= len(images):
        log.warning("כל תמונות המוצר סומנו (%s) - לא מוציאים", flagged)
        return {}
    return flagged
