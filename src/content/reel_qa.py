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
    "2. טקסט על פנים: שום כיתוב שלנו (כתוביות / כרטיס) לא מכסה פנים של אדם אמיתי שמופיע בפריים.\n"
    "   בלי פנים של אדם בפריים - תקין. כותרת או טקסט שהם חלק מתמונת המוצר - לא כאן, ראו סעיף 10\n"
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
    "10. טקסט שיווקי: אין פריים שתמונת המוצר בו היא גרפיקה שיווקית - כותרת גדולה (\"3-IN-1\"),\n"
    "    אינפוגרפיקה (אייקונים עם כיתובים) או שרטוט מידות (\"5cm\" עם חיצים). הכתוביות שלנו וכרטיס\n"
    "    המחיר - לא נחשבים. ספרות על הצג של המוצר עצמו - חלק מהמוצר, תקין\n"
    "bad_frames: לכל פריים עם בעיה בסעיפים 6-10 - מספר הפריים, הסוג (collage / logo / not_product /\n"
    "blurry / text_graphic) וחומרה. בלי בעיות כאלה - רשימה ריקה.\n"
    "לכל סעיף תשובת כן/לא. problems: לכל סעיף שסימנת כבעיה (ולכל הערה אחרת) - check (שם הסעיף,\n"
    "או other), text (בעברית, קצר, עם מספר הפריים) ו-severity:\n"
    "- blocking: צופה היה שם לב והריל לא ראוי לפרסום (טקסט לא קריא, טקסט על פנים, מוצר אחר,\n"
    "  לוגו, קולאז', פס לבן / שחור אמיתי, מוצר מטושטש באמת, כותרת שיווקית / שרטוט מידות מהמקור)\n"
    "- minor: פגם קטן שלא מונע פרסום (כיתוב שמכסה קצת מהמוצר, צפיפות קלה)\n"
    "- ok: בדקת ומצאת שזה תקין או מכוון (טשטוש של מעבר, רקע סטודיו, גוון דהוי בשלב הבעיה).\n"
    "  עדיף לא לרשום, ואם רשמת - ok, והסעיף עצמו מסומן תקין.\n"
    "פריים בלי טקסט הוא תקין.\n"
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
    "text_graphic": False,     # כותרת שיווקית / אינפוגרפיקה / שרטוט מידות מתמונת המקור
}
# בעיות של תמונה מסוימת: התמונה יוצאת מהריל ומרנדרים מחדש (visual_qa ב-src/content/runner.py)
IMAGE_ISSUES = ("collage", "logo", "not_product", "blurry", "text_graphic")
ISSUE_NAMES = {"collage": "קולאז'", "logo": "לוגו", "not_product": "לא המוצר", "blurry": "מטושטשת",
               "text_graphic": "טקסט שיווקי / שרטוט"}
CHECK_NAMES = {"readable": "טקסט לא קריא", "text_on_face": "טקסט על פנים", "cluttered": "עומס טקסט",
               "text_matches_image": "הטקסט לא מתאים לתמונה", "fills_frame": "התמונה לא ממלאת את המסך",
               "collage": "קולאז' בריל", "logo": "לוגו של מותג / מוכר", "wrong_product": "תמונה שאינה המוצר",
               "blurry": "המוצר מטושטש", "text_graphic": "כותרת שיווקית / אינפוגרפיקה / שרטוט מידות"}

# חומרה לכל בעיה: רק blocking עוצר את "מוכן"; minor נשמר כהערה; ok = נבדק ותקין (למשל טשטוש מעבר)
SEVERITIES = ("blocking", "minor", "ok")

VISION_SCHEMA = {
    "type": "object",
    "properties": {
        **{name: {"type": "boolean"} for name in CHECKLIST},
        "problems": {"type": "array", "items": {
            "type": "object",
            "properties": {"check": {"type": "string", "enum": [*CHECKLIST, "other"]},
                           "severity": {"type": "string", "enum": list(SEVERITIES)},
                           "text": {"type": "string"}},
            "required": ["check", "severity", "text"], "additionalProperties": False}},
        "bad_frames": {"type": "array", "items": {
            "type": "object",
            "properties": {"frame": {"type": "integer"}, "issue": {"type": "string", "enum": list(IMAGE_ISSUES)},
                           "severity": {"type": "string", "enum": list(SEVERITIES)}},
            "required": ["frame", "issue", "severity"], "additionalProperties": False}},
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
                 cuts: list[float] | None = None, product: str = "", note: str = "") -> dict:
    """{"pass", "reasons", "failed", "bad"} מ-Claude. bad = [{"time", "issue"}] - פריימים עם תמונה
    שצריכה לצאת מהריל. product = שם המוצר (לבדיקה שהתמונה היא המוצר). note = פריסה
    מיוחדת שהמודל צריך להכיר (manifest["vision_note"]). כשל בקריאה = {}."""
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
                    + (f"{note}\n" if note else "")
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


def _problem(row, failed: list[str]) -> dict:
    """בעיה אחת כ-{check, severity, text}. תשובה ישנה (מחרוזת): blocking רק כשיש סעיף שנכשל."""
    if isinstance(row, dict):
        severity = row.get("severity") if row.get("severity") in SEVERITIES else "blocking"
        return {"check": str(row.get("check") or "other"), "severity": severity, "text": str(row.get("text") or "")}
    return {"check": "other", "severity": "blocking" if failed else "minor", "text": str(row)}


def vision_verdict(data: dict, times: list[float] | None = None) -> dict:
    """pass = אין בעיה blocking (ולא הדגל של המודל, שעלול לסתור את הנימוקים שלו).
    סעיף שנכשל בלי בעיה minor / ok שמסבירה אותו - blocking (בלי הסבר לא מוותרים).
    times = זמני הפריימים שנשלחו (מספר פריים n = times[n-1]), למיפוי bad_frames לתמונות.
    failed = רק הסעיפים שעוצרים; minor = הערות שלא עוצרות ({check, text}); ok לא מוחזר."""
    failed = [name for name, good in CHECKLIST.items() if bool(data.get(name, good)) != good]
    problems = [p for p in (_problem(r, failed) for r in data.get("problems") or []) if p["text"].strip()]
    excused = {p["check"] for p in problems if p["severity"] in ("minor", "ok")}
    blocking_checks = [name for name in failed
                       if name not in excused or any(p["check"] == name and p["severity"] == "blocking"
                                                     for p in problems)]
    blocking = [{"check": p["check"], "text": p["text"]} for p in problems if p["severity"] == "blocking"]
    bad = []
    for row in data.get("bad_frames") or []:
        n, issue = int(row.get("frame") or 0), str(row.get("issue") or "")
        severity = row.get("severity") if row.get("severity") in SEVERITIES else "blocking"
        if times and 1 <= n <= len(times) and issue in IMAGE_ISSUES and severity == "blocking":
            bad.append({"time": times[n - 1], "issue": issue})
    minor = [{"check": p["check"], "text": p["text"]} for p in problems if p["severity"] == "minor"][:5]
    return _verdict(blocking_checks, blocking, bad, minor)


def _verdict(failed: list[str], blocking: list[dict], bad: list[dict], minor: list[dict]) -> dict:
    """failed = רק סעיפים שבאמת עוצרים; blocking = הבעיות שעוצרות ({check, text});
    minor = הערות (עם הסעיף שלהן); ok - לא נשמר בכלל."""
    texts = [p["text"] for p in blocking]
    reasons = (texts or [CHECK_NAMES[name] for name in failed])[:5] if (texts or failed) else []
    return {"pass": not reasons and not bad,
            "reasons": reasons or [f"{ISSUE_NAMES[b['issue']]} ({b['time']:.1f}s)" for b in bad][:5],
            "failed": failed, "bad": bad, "minor": minor, "blocking": blocking}


# "מטושטשת" ו"קולאז'" של ה-vision נחשבים רק כשבדיקה דטרמיניסטית מסכימה (image_prep: מדד חדות,
# זיהוי קו הפרדה). אחרת - מתעלמים (ה-vision טועה בהם: התזה של מים, תנועת מעבר)
DETERMINISTIC = ("blurry", "collage", "text_graphic")   # "text_graphic" = שטח הטקסט ב-OCR
FRAME_ONLY = ("text_graphic",)   # נחשב רק עם פריים מאושר (התמונה שמוצגת בו מסומנת ב-OCR)


def confirm_images(vision: dict, manifest: dict) -> dict:
    """תוצאת ה-vision אחרי אישור דטרמיניסטי: bad frame / סעיף / בעיה מסוג DETERMINISTIC נשארים רק
    אם התמונה (או תמונה כלשהי בריל, לסעיף כללי) מסומנת כך ב-manifest["image_flags"]."""
    if not vision:
        return vision
    flags = manifest.get("image_flags") or {}

    def confirmed(issue: str, image: str = "") -> bool:
        if image:
            return bool((flags.get(image) or {}).get(issue))
        return any((f or {}).get(issue) for f in flags.values())

    bad = [b for b in vision.get("bad") or []
           if b["issue"] not in DETERMINISTIC or confirmed(b["issue"], image_at(manifest, b["time"]))]
    # "text_graphic" שייך לפריים מסוים: סעיף כללי בלי פריים מאושר - לא נחשב (ה-vision מסמן לפעמים את
    # כרטיס המחיר / הכתוביות שלנו ומסביר בעצמו שזה לא נחשב)
    framed = {b["issue"] for b in bad}

    def kept(name: str) -> bool:
        if name not in DETERMINISTIC:
            return True
        return name in framed if name in FRAME_ONLY else confirmed(name)
    failed = [n for n in vision.get("failed") or [] if kept(n)]
    blocking = [p for p in vision.get("blocking") or [] if kept(p["check"])]
    ignored = ([f"{b['issue']} ({b['time']:.1f}s)" for b in vision.get("bad") or [] if b not in bad]
               + [n for n in vision.get("failed") or [] if n not in failed])
    if not ignored and len(blocking) == len(vision.get("blocking") or []):
        return vision
    if ignored:
        log.info("vision: מתעלמים מ-%s - הבדיקה הדטרמיניסטית לא מסכימה", ", ".join(ignored))
    return {**_verdict(failed, blocking, bad, list(vision.get("minor") or [])), "ignored": ignored}


def image_at(manifest: dict, t: float) -> str:
    """איזו תמונה (image_N) מוצגת ברגע t ("" = וידאו / פתיחה / לא ידוע).
    image_behind_face (greenscreen) = הפנים לא מסתירות את התמונה, אז גם אז היא נחשבת."""
    intro = manifest.get("intro")
    if intro and intro[0] <= t < intro[1] and not manifest.get("image_behind_face"):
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
            "vision_bad": list(result.vision.get("bad") or []),
            "vision_minor": list(result.vision.get("minor") or []),
            "vision_blocking": list(result.vision.get("blocking") or []),
            "vision_reasons": list(result.vision.get("reasons") or [])[:5]}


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
    "- text_graphic: התמונה היא בעיקר גרפיקה שיווקית - כותרת גדולה (\"3-IN-1\", \"20 BAR\"),\n"
    "  אינפוגרפיקה (אייקונים עם כיתובים, רשימת יתרונות) או שרטוט מידות (\"21.5cm\" עם חיצים).\n"
    "  ספרות על הצג של המוצר או כיתוב קטן על הכפתורים - חלק מהמוצר, לא text_graphic\n"
    "- ok: אף אחד מאלה.\n"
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


def edge_logo(box) -> bool:
    """כל המלבן בתוך פס LOGO_EDGE לאורך אחד השוליים (בלי קשר לגודל)."""
    box = _box01(box)
    if not box:
        return False
    x0, y0, x1, y1 = box
    return y1 <= LOGO_EDGE or y0 >= 1 - LOGO_EDGE or x1 <= LOGO_EDGE or x0 >= 1 - LOGO_EDGE


def croppable_logo(box) -> bool:
    """לוגו קטן שצמוד לאחד השוליים - אפשר לחתוך את הפס שלו במקום לפסול את התמונה."""
    box = _box01(box)
    return bool(box) and (box[2] - box[0]) * (box[3] - box[1]) <= LOGO_MAX_AREA and edge_logo(box)


def _needs_logo_recheck(row: dict) -> bool:
    """לוגו בלי מלבן, או מלבן רחוק מהשוליים (לוגו במרכז נדיר - לרוב טעות של ה-vision): שואלים שוב."""
    box = _box01(row.get("logo_box"))
    is_logo = row.get("issue") == "logo" or (row.get("issue") == "ok" and box)
    return bool(is_logo) and not edge_logo(box)


# ההחלטה על כל תמונה נשמרת לפי ה-hash שלה (טבלה ב-DB): אותה תמונה = אותה החלטה, בכל וריאנט ובכל
# ריצה (ה-vision לא עקבי - פעם "לוגו", פעם "ok"). שינוי בפרומפט / בכללים = VET_VERSION חדש
VET_VERSION = "5"     # 3: לוגו בלי מלבן נשאל שוב; 4: text_graphic (כותרת / אינפוגרפיקה / שרטוט מידות);
# 5: הבדיקה החוזרת של הלוגו נכשלה על max_tokens (החשיבה של המודל) - פסקי "לוגו" שגויים נזרקים
VET_TABLE = """
CREATE TABLE IF NOT EXISTS image_vets (
    image_hash TEXT PRIMARY KEY,   -- sha256 של קובץ התמונה + VET_VERSION
    row TEXT NOT NULL,             -- התשובה של ה-vision לתמונה (JSON)
    checked_at TEXT
);
"""


def image_hash(path: Path) -> str:
    import hashlib
    return hashlib.sha256(Path(path).read_bytes() + f"\nvet={VET_VERSION}".encode()).hexdigest()


def _vet_cache(db_path: Path | None, hashes: list[str]) -> dict[str, dict]:
    import sqlite3
    if not db_path or not hashes:
        return {}
    try:
        with sqlite3.connect(db_path, timeout=30) as conn:
            conn.executescript(VET_TABLE)
            marks = ",".join("?" * len(hashes))
            rows = conn.execute(f"SELECT image_hash, row FROM image_vets WHERE image_hash IN ({marks})", hashes)
            return {h: json.loads(r) for h, r in rows}
    except Exception as exc:   # cache שנכשל = שואלים את ה-vision שוב
        log.warning("cache בדיקת התמונות: %s", type(exc).__name__)
        return {}


def _vet_store(db_path: Path | None, found: dict[str, dict]) -> None:
    import sqlite3
    from datetime import datetime
    if not db_path or not found:
        return
    try:
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_path, timeout=30) as conn:
            conn.executescript(VET_TABLE)
            now = datetime.now().isoformat(timespec="seconds")
            conn.executemany("INSERT OR REPLACE INTO image_vets VALUES (?, ?, ?)",
                             [(h, json.dumps(r, ensure_ascii=False), now) for h, r in found.items()])
    except Exception as exc:
        log.warning("שמירת בדיקת התמונות: %s", type(exc).__name__)


def vet_images(client, images: dict[str, Path], product: str, cfg: dict,
               hints: dict | None = None, db_path: Path | None = None) -> dict[str, str]:
    """{image_N: issue} לתמונות מקור שלא נכנסות לריל (לוגו, לא המוצר, מטושטשת, קולאז').
    קריאה אחת לכל המוצר; כשל = {} (לא חוסם - בדיקת הפריימים אחרי הרינדור עדיין רצה).
    לא פוסלים את כל התמונות: אם כולן מסומנות - {} (והבדיקה אחרי הרינדור תכשיל עם הסיבה).
    לוגו קטן בשוליים לא נפסל: hints[image_N]["logo"] = המלבן לחיתוך.
    hints (מילון שמתמלא) = לכל תמונה: scene (in_use / product), logo (לחיתוך), detail (פרט לתקריב),
    product (מלבן המוצר - למרכז החיתוך בצילום עמוס).
    db_path = cache לפי hash של התמונה: נשלחות ל-vision רק תמונות שלא נבדקו."""
    from src.content.writer import _create
    if not images:
        return {}
    hashes = {key: image_hash(path) for key, path in images.items()}
    cached = _vet_cache(db_path, list(hashes.values()))
    by_key = {key: dict(cached[h], image=key) for key, h in hashes.items() if h in cached}
    todo = {key: path for key, path in images.items() if key not in by_key}
    if todo and client:
        fresh = _ask_vet(client, todo, product, cfg, _create)
        if fresh is None:
            return {}       # כשל בקריאה: לא חוסם (בדיקת הפריימים אחרי הרינדור עדיין רצה)
        for key, row in fresh.items():
            if _needs_logo_recheck(row):
                _recheck_logo(client, key, images[key], product, cfg, row, _create)
        _vet_store(db_path, {hashes[k]: {f: v for f, v in r.items() if f != "image"} for k, r in fresh.items()})
        by_key.update(fresh)
    elif todo and not by_key:
        return {}
    return _vet_decide(list(by_key.values()), images, hints)


LOGO_SYSTEM = (
    "בודקים אם יש בתמונה לוגו של מותג או של מוכר, סימן מים או שם חנות (גם קטן, בפינה).\n"
    "has_logo: כן / לא. logo_box: כשיש - המלבן [x0, y0, x1, y1] בשברים 0-1 מרוחב / גובה התמונה\n"
    "(0,0 = למעלה משמאל), כולל כל הלוגואים. בלי לוגו - רשימה ריקה."
)
LOGO_SCHEMA = {
    "type": "object",
    "properties": {"has_logo": {"type": "boolean"}, "logo_box": _BOX},
    "required": ["has_logo", "logo_box"],
    "additionalProperties": False,
}


# כולל את החשיבה של המודל (adaptive כברירת מחדל): 300 נגמרו לפני התשובה, והתמונה נשארה "לוגו"
LOGO_MAX_TOKENS = 1500


def _recheck_logo(client, key: str, path: Path, product: str, cfg: dict, row: dict, _create) -> None:
    """לוגו בלי מלבן / רחוק מהשוליים: שואלים שוב פעם אחת, על התמונה הזו בלבד ורק על מלבן הלוגו. אין לוגו - ok;
    יש מלבן - הוא נכנס לתשובה (חיתוך / פסילה לפי הכללים); שוב בלי מלבן או כשל - נשאר לוגו (פוסלים)."""
    content = [{"type": "text", "text": f"המוצר: {product}"},
               {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _thumb_b64(path)}}]
    try:
        response = _create(client, model=cfg["vision_model"], max_tokens=LOGO_MAX_TOKENS, system=LOGO_SYSTEM,
                           messages=[{"role": "user", "content": content}],
                           output_config={"effort": cfg.get("vision_effort", "low"),
                                          "format": {"type": "json_schema", "schema": LOGO_SCHEMA}})
        if response.stop_reason in ("refusal", "max_tokens"):
            raise ValueError(response.stop_reason)
        answer = json.loads(next((b.text for b in response.content if b.type == "text"), ""))
    except Exception as exc:
        log.warning("בדיקת הלוגו החוזרת ל-%s נכשלה: %s", key, str(exc)[:200])
        row["logo_recheck"] = "error"
        return
    if not answer.get("has_logo"):
        row.update(issue="ok", logo_box=[], logo_recheck="no_logo")
    elif _box01(answer.get("logo_box")):
        row.update(logo_box=list(_box01(answer["logo_box"])), logo_recheck="box")
    else:
        row["logo_recheck"] = "no_box"
    log.info("לוגו בלי מלבן / במרכז ב-%s - בדיקה חוזרת: %s", key, row["logo_recheck"])


def _ask_vet(client, images: dict[str, Path], product: str, cfg: dict, _create) -> dict[str, dict] | None:
    """קריאה אחת ל-vision על התמונות שלא ב-cache. {image_N: row}, או None בכשל."""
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
        return None
    return {str(r["image"]): r for r in rows if r.get("image") in images}


def _deterministic(path: Path, issue: str) -> bool:
    from src.content.image_prep import deterministic_issue
    try:
        return deterministic_issue(path, issue)
    except Exception as exc:   # בדיקה שנכשלה - סומכים על ה-vision (fail closed)
        log.warning("בדיקה דטרמיניסטית (%s) נכשלה: %s", issue, type(exc).__name__)
        return True


def _flat_logo(path: Path, box) -> bool:
    from src.content.image_prep import flat_area
    try:
        return flat_area(path, _box01(box))
    except Exception as exc:   # בדיקה שנכשלה - סומכים על ה-vision (fail closed)
        log.warning("בדיקת שטח הלוגו נכשלה: %s", type(exc).__name__)
        return False


def _vet_decide(rows: list[dict], images: dict[str, Path], hints: dict | None) -> dict[str, str]:
    """ההחלטה לכל תמונה מתשובת ה-vision (או מה-cache). לוגו בלי מלבן = פוסלים (fail closed);
    מלבן לוגו גם כשה-issue לא "logo" = לוגו (המודל סתר את עצמו); מלבן לוגו על שטח חלק = אין לוגו."""
    flagged: dict[str, str] = {}
    for r in rows:
        key = r.get("image")
        if key not in images:
            continue
        issue = r.get("issue")
        if issue == "ok" and _box01(r.get("logo_box")):
            issue = "logo"
        if issue == "logo" and _box01(r.get("logo_box")) and _flat_logo(images[key], r["logo_box"]):
            log.info("%s: מלבן הלוגו חלק (בלי ניגוד / קצוות) - אין לוגו, לא פוסלים", key)
            issue = "ok"
        if issue in DETERMINISTIC and not _deterministic(images[key], issue):
            log.info("%s: ה-vision אמר %s, הבדיקה הדטרמיניסטית לא מסכימה - לא פוסלים", key, issue)
            issue = "ok"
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
