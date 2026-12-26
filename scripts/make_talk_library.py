"""יוצר פעם אחת את ספריית "נועה מדברת" (לפי רגש) ואת קליפ התגובה.

הרצה (במחשב הפיתוח, עם opencv-python ו-FAL_KEY ב-.env):
    python scripts/make_talk_library.py neutral [--cap 0.1]
    python scripts/make_talk_library.py library [--emotions problem,fact] [--cap 3]
    python scripts/make_talk_library.py reaction [--cap 0.5]
    python scripts/make_talk_library.py faces      (מיקום הפנים מחדש, בלי עלות)

neutral: תמונת בסיס ניטרלית (assets/avatar/noa_neutral.png) מ-noa_canonical.png עם image-edit
(Nano Banana ב-fal): אותה אישה בדיוק, הבעה ניטרלית ופה סגור, בלי חיוך. בדיקת זהות (SFace >= 0.60).
library: קליפים של Veo 3.1 Fast (בלי אודיו, 4 שניות, 9:16) מהתמונה הניטרלית, 2 לכל רגש
(problem / curious / fact / excited), עם הפרומפט וה-negative של נועה מדברת. כל קליפ עובר בדיקת זהות
(SFace מול noa_canonical.png, סף 0.60) ובדיקת עיניים על כל הקליפ (src/avatar/eyes.py: לא יותר מ-0.15s
עצומות ברצף ו-10% מהפריימים); מה שנכשל לא נכנס לספרייה (נשמר ב-output/talk_library_rejected
לעיון). התוצאה: assets/avatar/talk_library/ עם talk_library.yaml (קובץ, רגש, תיאור, ציון זהות, אורך,
מיקום הפנים).
reaction: קליפ התגובה "רגע!" (assets/avatar/reactions/wait.mp4) מחדש, עם בדיקת זהות ועיניים.
בדיקת העיניים חייבת לרוץ (Face Mesh V2 ב-ONNX): אם היא לא יכולה - עוצרים לפני כל קריאה בתשלום (קוד 2). את זמני
המחוות ב-wait.yaml מעדכנים אחרי בדיקת פריימים, ואת הפנים עם scripts/annotate_faces.py.

תקרת עלות (--cap): לפני כל קריאה ל-Veo בודקים שהיא לא תעבור את התקרה; אם כן - עוצרים ומדווחים.
העלות נכתבת ל-output/talk_library_costs.txt (לא ל-DB של הייצור).
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from src.avatar import eyes, identity, landmarks  # noqa: E402
from src.avatar.landmarks import LandmarkError  # noqa: E402
from src.avatar.fal import AvatarError, FalAvatar  # noqa: E402
from src.avatar.talk import EMOTIONS, VEO_NEGATIVE, VEO_PROMPT  # noqa: E402
from src.lab.talk import jpeg_data_uri  # noqa: E402

IMAGE = ROOT / "assets" / "avatar" / "noa_canonical.png"     # הזהות (בדיקת SFace מולה)
NEUTRAL = ROOT / "assets" / "avatar" / "noa_neutral.png"     # נקודת ההתחלה של כל קליפי הספרייה
LIBRARY = ROOT / "assets" / "avatar" / "talk_library"
REJECTED = ROOT / "output" / "talk_library_rejected"
COSTS = ROOT / "output" / "talk_library_costs.txt"
REACTION = ROOT / "assets" / "avatar" / "reactions" / "wait.mp4"

VEO_MODEL = "fal-ai/veo3.1/fast/image-to-video"
EDIT_MODEL = "fal-ai/nano-banana/edit"
EDIT_COST = 0.04          # מחירון fal, Nano Banana: ~$0.039 לתמונה
VEO_SECONDS = 4
VEO_PER_SECOND = 0.10     # מחירון fal, Veo 3.1 Fast בלי אודיו
THRESHOLD = 0.60

# (שם, רגש, תיאור, הרגש והתנועה שמתווספים לפרומפט)
VARIANTS = [
    ("problem_1", "problem", "בעיה מוכרת - גבות מתכווצות, \"אוף, מכירים?\"",
     "She talks about a familiar everyday annoyance: her eyebrows draw together slightly, an empathetic "
     "'ugh, you know this one?' look, with a small sympathetic head shake. No smiling."),
    ("problem_2", "problem", "בעיה מוכרת - אמפתיה, יד קטנה",
     "She describes a common frustrating problem with empathy: a slight frown, eyebrows drawn together a "
     "little, and one small open-hand gesture as if saying 'you know?'. No smiling."),
    ("curious_1", "curious", "סקרנות - \"רגע, תראו את זה\", גבות מורמות",
     "She looks straight into the camera with curiosity, as if saying 'wait, look at this': eyebrows "
     "raised slightly, direct gaze, leaning in a little."),
    ("curious_2", "curious", "סקרנות - מבט ישיר והטיית ראש",
     "She is intrigued and wants to show something: eyebrows lifted slightly, a direct gaze into the "
     "camera and a small curious head tilt."),
    ("fact_1", "fact", "עובדה ברוגע - ניטרלית-חמה",
     "She calmly shares a useful fact: a neutral, warm expression, relaxed face, steady eye contact, "
     "at most a gentle half smile."),
    ("fact_2", "fact", "עובדה ברוגע - הנהון קטן",
     "She calmly explains something practical: a neutral-warm expression, a small nod while making the "
     "point, at most a gentle half smile."),
    ("excited_1", "excited", "התלהבות מתונה - חיוך קטן",
     "She is mildly excited about a good find: a small, natural smile, eyes relaxed and open, not "
     "squinting, a bit more energy in her voice and head movement."),
    ("excited_2", "excited", "התלהבות מתונה - יד קטנה",
     "She shares a good find with moderate enthusiasm: a small natural smile, open relaxed eyes, and one "
     "small hand gesture."),
]

NEUTRAL_PROMPT = ("The exact same woman as in the image: the same face and facial features, the same loose "
                  "shoulder-length wavy hair, the same plain white t-shirt, the same kitchen background, "
                  "lighting and framing. Change only her expression: a neutral, relaxed expression with her "
                  "mouth closed, lips together, no smile, eyes open and looking at the camera.")

REACTION_PROMPT = ("Keep the woman exactly as in the image: the same face, the same loose shoulder-length "
                   "wavy hair, the same plain white t-shirt, the same kitchen and lighting. Do not change her "
                   "identity, hairstyle or clothes. She looks at the camera, calmly raises one index finger as "
                   "if saying 'wait', holds it for a moment, then lowers her hand and points down toward the "
                   "bottom of the frame. Subtle, gentle, natural expression with low intensity, a soft slight "
                   "smile, not exaggerated, no wide eyes. Mouth closed the whole time, she does not speak. "
                   "Static camera, casual home phone footage, natural movement.")
REACTION_NEGATIVE = ("talking, lip movement, open mouth, surprised face, exaggerated expression, " + VEO_NEGATIVE)


class Budget:
    def __init__(self, cap: float):
        self.cap = cap
        self.spent = 0.0

    def allow(self, cost: float, what: str) -> bool:
        if self.spent + cost > self.cap + 1e-9:
            print(f"עצירה: {what} יעלה ${cost:.2f} ויעבור את התקרה (${self.spent:.2f} מתוך ${self.cap:.2f}).")
            return False
        return True

    def add(self, cost: float, what: str) -> None:
        self.spent = round(self.spent + cost, 4)
        COSTS.parent.mkdir(parents=True, exist_ok=True)
        with open(COSTS, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M} {what}: ${cost:.2f}\n")


def fal_client() -> FalAvatar:
    from src.core.settings import get_content_credentials, load_dotenv
    load_dotenv(ROOT / ".env")
    key = get_content_credentials().get("fal_key", "")
    return FalAvatar(key, {"image_path": str(IMAGE), "timeout_seconds": 900, "poll_seconds": 5}, ROOT / "output")


def veo(fal: FalAvatar, prompt: str, negative: str, out: Path, budget: Budget, what: str,
        image: Path = IMAGE) -> Path | None:
    cost = VEO_SECONDS * VEO_PER_SECOND
    if not budget.allow(cost, what):
        return None
    payload = {"prompt": prompt, "image_url": jpeg_data_uri(image, 1920), "aspect_ratio": "9:16",
               "duration": f"{VEO_SECONDS}s", "resolution": "1080p", "generate_audio": False,
               "negative_prompt": negative}
    print(f"Veo: {what} ...", flush=True)
    result = fal.run(VEO_MODEL, payload)
    budget.add(cost, f"{VEO_MODEL} {what}")
    raw = out.with_suffix(".raw.mp4")
    fal.save_video(result, raw)
    # כיווץ קל (הקליפים נכנסים ל-git ול-add-on), בלי אודיו
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    done = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(raw), "-an", "-c:v", "libx264", "-preset", "slow",
                           "-crf", "21", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                          capture_output=True)
    if done.returncode != 0:
        raw.replace(out)
    else:
        raw.unlink(missing_ok=True)
    return out


def face_box(video: Path, frames: int = 8) -> list[float]:
    """איחוד הפנים (YuNet) בכל הקליפ, כשבר מהפריים, עם מרווח קטן."""
    import tempfile

    import cv2

    from src.content import faces
    times = identity.frame_times(identity.probe_seconds(video), frames)
    boxes, size = [], (1, 1)
    with tempfile.TemporaryDirectory() as tmp:
        for path in identity.extract_frames(video, times, Path(tmp)):
            image = cv2.imread(str(path)) if path else None
            if image is None:
                continue
            size = (image.shape[1], image.shape[0])
            found = faces.detect(image)
            if found:   # הפנים הגדולות בלבד (לא יד או השתקפות שזוהו כפנים)
                boxes.append(max(found, key=lambda b: (b[2] - b[0]) * (b[3] - b[1])))
    box = faces.union(boxes)
    if not box:
        return [0.25, 0.15, 0.75, 0.5]
    w, h = size
    mx, my = (box[2] - box[0]) * 0.06, (box[3] - box[1]) * 0.06
    return [round(max(0, box[0] - mx) / w, 4), round(max(0, box[1] - my) / h, 4),
            round(min(w, box[2] + mx) / w, 4), round(min(h, box[3] + my) / h, 4)]


def make_neutral(cap: float, attempts: int = 2) -> int:
    """noa_neutral.png: Nano Banana edit מהקנונית, עם בדיקת זהות. עד attempts ניסיונות בתוך התקרה."""
    import requests
    fal = fal_client()
    matcher = identity.FaceMatcher(IMAGE)
    budget = Budget(cap)
    REJECTED.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, attempts + 1):
        if not budget.allow(EDIT_COST, f"תמונה ניטרלית (ניסיון {attempt})"):
            return 1
        print(f"Nano Banana: תמונה ניטרלית (ניסיון {attempt}) ...", flush=True)
        result = fal.run(EDIT_MODEL, {"prompt": NEUTRAL_PROMPT, "image_urls": [fal.upload(IMAGE)],
                                      "num_images": 1, "output_format": "png"})
        budget.add(EDIT_COST, f"{EDIT_MODEL} neutral (ניסיון {attempt})")
        url = ((result.get("images") or [{}])[0] or {}).get("url", "")
        if not url.startswith("https://"):
            print("אין תמונה בתשובה")
            continue
        out = REJECTED / f"neutral_{attempt}.png"
        out.write_bytes(requests.get(url, timeout=120).content)
        image = matcher.cv2.imread(str(out))
        score = matcher.score(image) if image is not None else None
        print(f"  בדיקת זהות: {'אין פנים' if score is None else f'{score:.3f}'}")
        if score is not None and score >= THRESHOLD:
            shutil.copyfile(out, NEUTRAL)
            print(f"נשמר: {NEUTRAL} · עלות ${budget.spent:.2f}")
            return 0
    return 1


def make_library(cap: float, emotions: list[str] | None = None) -> int:
    if not NEUTRAL.exists():
        print("חסרה noa_neutral.png - קודם: make_talk_library.py neutral")
        return 1
    mesh = landmarks.load()               # לפני כל קריאה בתשלום; LandmarkError = עוצרים (ב-main)
    fal = fal_client()
    matcher = identity.FaceMatcher(IMAGE)
    budget = Budget(cap)
    LIBRARY.mkdir(parents=True, exist_ok=True)
    REJECTED.mkdir(parents=True, exist_ok=True)
    index = LIBRARY / "talk_library.yaml"
    rows = (yaml.safe_load(index.read_text(encoding="utf-8")) or {}).get("clips", []) if index.exists() else []
    done = {r["name"] for r in rows}
    todo = [v for v in VARIANTS if v[0] not in done and (not emotions or v[1] in emotions)]
    stopped = False
    for attempt in (1, 2):   # מה שנכשל בזהות - ניסיון אחד נוסף, אם התקרה מאפשרת
        failed = []
        for variant in todo:
            name, emotion, description, motion = variant
            out = LIBRARY / f"talk_{name}.mp4"
            try:
                clip = veo(fal, f"{VEO_PROMPT} {motion}", VEO_NEGATIVE, out, budget, f"{name} (ניסיון {attempt})",
                           NEUTRAL)
            except AvatarError as exc:
                print(f"  {name}: fal נכשל - {exc}")
                failed.append(variant)
                continue
            if clip is None:
                stopped = True
                break
            result = identity.check_clip(clip, matcher, THRESHOLD, 8)
            print(f"  {name}: {result.text()}")
            seen = eyes.check_clip(clip, mesh) if result.ok else None
            if seen is not None:
                print(f"  {name}: עיניים עצומות {seen.closed_share:.0%} (רצף {seen.closed_run:.2f}s)"
                      + (f" - {'; '.join(seen.reasons)}" if seen.reasons else ""))
            if not result.ok or not seen.ok:
                clip.replace(REJECTED / f"{clip.stem}_{attempt}.mp4")
                failed.append(variant)
                continue
            rows.append({"file": clip.name, "name": name, "emotion": emotion, "description": description,
                         "identity": result.median, "lowest": result.lowest,
                         "seconds": round(identity.probe_seconds(clip), 2), "face": face_box(clip)})
            write_index(index, rows)
        todo = failed
        if stopped or not todo:
            break
    print(f"\nבספרייה: {len(rows)} קליפים · עלות הריצה: ${budget.spent:.2f} (תקרה ${cap:.2f})")
    if todo:
        print("לא נכנסו: " + ", ".join(v[0] for v in todo))
    return 0 if rows else 1


def write_index(index: Path, rows: list[dict]) -> None:
    head = ("# ספריית \"נועה מדברת\" (scripts/make_talk_library.py): קליפי Veo מ-noa_neutral.png, בלי אודיו,\n"
            "# לפי רגש (problem / curious / fact / excited). כל קליפ עבר בדיקת זהות (SFace מול noa_canonical.png,\n"
            "# סף 0.60). בכל ריל: הרגש לפי סוג ה-hook, קליפ אקראי ממנו (לא אותו קליפ פעמיים ברצף) ו-lip-sync\n"
            "# רק על ה-hook (src/avatar/talk.py).\n"
            "# identity = דמיון חציוני, lowest = הפריים הכי רחוק; face = מיקום הפנים כשבר מהפריים [x0, y0, x1, y1]\n")
    index.write_text(head + yaml.safe_dump({"clips": rows}, allow_unicode=True, sort_keys=False, width=200),
                     encoding="utf-8")


def make_reaction(cap: float) -> int:
    mesh = landmarks.load()               # לפני כל קריאה בתשלום
    fal = fal_client()
    matcher = identity.FaceMatcher(IMAGE)
    budget = Budget(cap)
    REJECTED.mkdir(parents=True, exist_ok=True)
    out = REJECTED / "wait_new.mp4"
    try:
        clip = veo(fal, REACTION_PROMPT, REACTION_NEGATIVE, out, budget, "קליפ תגובה wait")
    except AvatarError as exc:
        print(f"fal נכשל: {exc}")
        return 1
    if clip is None:
        return 1
    result = identity.check_clip(clip, matcher, THRESHOLD, 8)
    print(result.text())
    seen = eyes.check_clip(clip, mesh)
    print(f"עיניים עצומות {seen.closed_share:.0%} (רצף {seen.closed_run:.2f}s)"
          + (f" - {'; '.join(seen.reasons)}" if seen.reasons else ""))
    if not result.ok or not seen.ok:
        print(f"הקליפ לא בשימוש ({clip})")
        return 1
    shutil.copyfile(clip, REACTION)
    print(f"נשמר: {REACTION} · עלות ${budget.spent:.2f}. עכשיו: זמני המחוות ב-wait.yaml + annotate_faces.py")
    return 0


def refresh_faces() -> int:
    """מחשב מחדש את מיקום הפנים לכל הקליפים בספרייה (בלי fal, בלי עלות)."""
    index = LIBRARY / "talk_library.yaml"
    rows = yaml.safe_load(index.read_text(encoding="utf-8"))["clips"]
    for row in rows:
        row["face"] = face_box(LIBRARY / row["file"])
        print(row["name"], row["face"])
    write_index(index, rows)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("what", choices=["neutral", "library", "reaction", "faces"])
    parser.add_argument("--emotions", default="", help="רק הרגשות האלה (למשל problem,fact)")
    parser.add_argument("--cap", type=float, default=None, help="תקרת עלות בדולרים")
    args = parser.parse_args()
    if args.what == "faces":
        return refresh_faces()
    if args.what == "neutral":
        return make_neutral(0.1 if args.cap is None else args.cap)
    if args.what == "library":
        emotions = [e.strip() for e in args.emotions.split(",") if e.strip()]
        unknown = set(emotions) - set(EMOTIONS)
        if unknown:
            parser.error(f"רגש לא מוכר: {', '.join(sorted(unknown))}")
        return make_library(3.0 if args.cap is None else args.cap, emotions)
    return make_reaction(0.5 if args.cap is None else args.cap)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except LandmarkError as exc:          # גם באמצע ריצה: עוצרים, לא מעבירים קליפ בלי מדידה
        print(landmarks.STOP.format(reason=exc))
        sys.exit(2)
