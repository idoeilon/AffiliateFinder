"""יוצר פעם אחת את ספריית "נועה מדברת" ואת קליפ התגובה, מתמונת הבסיס הקנונית.

הרצה (במחשב הפיתוח, עם opencv-python ו-FAL_KEY ב-.env):
    python scripts/make_talk_library.py library [--cap 3]
    python scripts/make_talk_library.py reaction [--cap 0.5]
    python scripts/make_talk_library.py faces      (מיקום הפנים מחדש, בלי עלות)

library: 6 קליפים של Veo 3.1 Fast (בלי אודיו, 4 שניות, 9:16), כל אחד עם תנועה קצת אחרת ועם
הפרומפט וה-negative של נועה מדברת. כל קליפ עובר בדיקת זהות (SFace, סף 0.60); מה שנכשל לא נכנס
לספרייה (נשמר ב-output/talk_library_rejected לעיון). התוצאה: assets/avatar/talk_library/ עם
talk_library.yaml (קובץ, תיאור, ציון זהות, אורך, מיקום הפנים).
reaction: קליפ התגובה "רגע!" (assets/avatar/reactions/wait.mp4) מחדש, עם בדיקת זהות. את זמני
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

from src.avatar import identity  # noqa: E402
from src.avatar.fal import AvatarError, FalAvatar  # noqa: E402
from src.avatar.talk import VEO_NEGATIVE, VEO_PROMPT  # noqa: E402
from src.lab.talk import jpeg_data_uri  # noqa: E402

IMAGE = ROOT / "assets" / "avatar" / "noa_canonical.png"
LIBRARY = ROOT / "assets" / "avatar" / "talk_library"
REJECTED = ROOT / "output" / "talk_library_rejected"
COSTS = ROOT / "output" / "talk_library_costs.txt"
REACTION = ROOT / "assets" / "avatar" / "reactions" / "wait.mp4"

VEO_MODEL = "fal-ai/veo3.1/fast/image-to-video"
VEO_SECONDS = 4
VEO_PER_SECOND = 0.10     # מחירון fal, Veo 3.1 Fast בלי אודיו
THRESHOLD = 0.60

# (שם, תיאור, התנועה שמתווספת לפרומפט)
VARIANTS = [
    ("smile", "מבט ישר למצלמה וחיוך",
     "She keeps looking straight into the camera and gives a warm, soft smile while she talks."),
    ("eyebrows", "הרמת גבות",
     "While talking she briefly raises her eyebrows once, as if sharing a small surprise, then relaxes."),
    ("hand", "תנועת יד קטנה",
     "While talking she lifts one hand slightly into the frame for a small, calm explaining gesture, "
     "then lowers it."),
    ("tilt", "הטיית ראש",
     "While talking she tilts her head slightly to one side in a friendly way, then back to center."),
    ("nod", "הנהון",
     "While talking she gives a small, gentle nod of agreement."),
    ("glance", "מבט הצידה וחזרה למצלמה",
     "She glances briefly to the side as if thinking, then looks back into the camera and continues talking."),
]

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


def veo(fal: FalAvatar, prompt: str, negative: str, out: Path, budget: Budget, what: str) -> Path | None:
    cost = VEO_SECONDS * VEO_PER_SECOND
    if not budget.allow(cost, what):
        return None
    payload = {"prompt": prompt, "image_url": jpeg_data_uri(IMAGE, 1920), "aspect_ratio": "9:16",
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


def make_library(cap: float) -> int:
    fal = fal_client()
    matcher = identity.FaceMatcher(IMAGE)
    budget = Budget(cap)
    LIBRARY.mkdir(parents=True, exist_ok=True)
    REJECTED.mkdir(parents=True, exist_ok=True)
    index = LIBRARY / "talk_library.yaml"
    rows = (yaml.safe_load(index.read_text(encoding="utf-8")) or {}).get("clips", []) if index.exists() else []
    done = {r["name"] for r in rows}
    todo = [v for v in VARIANTS if v[0] not in done]
    stopped = False
    for attempt in (1, 2):   # מה שנכשל בזהות - ניסיון אחד נוסף, אם התקרה מאפשרת
        failed = []
        for name, description, motion in todo:
            out = LIBRARY / f"talk_{name}.mp4"
            try:
                clip = veo(fal, f"{VEO_PROMPT} {motion}", VEO_NEGATIVE, out, budget, f"{name} (ניסיון {attempt})")
            except AvatarError as exc:
                print(f"  {name}: fal נכשל - {exc}")
                failed.append((name, description, motion))
                continue
            if clip is None:
                stopped = True
                break
            result = identity.check_clip(clip, matcher, THRESHOLD, 8)
            print(f"  {name}: {result.text()}")
            if not result.ok:
                clip.replace(REJECTED / f"{clip.stem}_{attempt}.mp4")
                failed.append((name, description, motion))
                continue
            rows.append({"file": clip.name, "name": name, "description": description,
                         "identity": result.median, "lowest": result.lowest,
                         "seconds": round(identity.probe_seconds(clip), 2), "face": face_box(clip)})
            write_index(index, rows)
        todo = failed
        if stopped or not todo:
            break
    print(f"\nבספרייה: {len(rows)} קליפים · עלות הריצה: ${budget.spent:.2f} (תקרה ${cap:.2f})")
    if todo:
        print("לא נכנסו: " + ", ".join(n for n, _, _ in todo))
    return 0 if rows else 1


def write_index(index: Path, rows: list[dict]) -> None:
    head = ("# ספריית \"נועה מדברת\" (scripts/make_talk_library.py): קליפי Veo מ-noa_canonical.png, בלי אודיו.\n"
            "# כל קליפ עבר בדיקת זהות (SFace מול תמונת הבסיס, סף 0.60). בכל ריל נבחר קליפ אקראי\n"
            "# (לא אותו קליפ פעמיים ברצף) ו-lip-sync רק על ה-hook (src/avatar/talk.py).\n"
            "# identity = דמיון חציוני, lowest = הפריים הכי רחוק; face = מיקום הפנים כשבר מהפריים [x0, y0, x1, y1]\n")
    index.write_text(head + yaml.safe_dump({"clips": rows}, allow_unicode=True, sort_keys=False, width=200),
                     encoding="utf-8")


def make_reaction(cap: float) -> int:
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
    if not result.ok:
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
    parser.add_argument("what", choices=["library", "reaction", "faces"])
    parser.add_argument("--cap", type=float, default=None, help="תקרת עלות בדולרים")
    args = parser.parse_args()
    if args.what == "faces":
        return refresh_faces()
    if args.what == "library":
        return make_library(3.0 if args.cap is None else args.cap)
    return make_reaction(0.5 if args.cap is None else args.cap)


if __name__ == "__main__":
    sys.exit(main())
