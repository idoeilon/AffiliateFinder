"""מזהה פעם אחת את הפנים בקליפ תגובה של נועה ושומר אותן ב-YAML של הקליפ (faces).

הרצה (במחשב הפיתוח, עם opencv-python בסביבה):
    python scripts/annotate_faces.py assets/avatar/reactions/wait.yaml

הפריים מוקטן/נחתך ל-1080x1920 כמו ברינדור (scale increase + crop), ולכל קטע של 0.5 שניות נשמר
מלבן אחד (איחוד הפנים בקטע, עם מרווח). הכתוביות בפתיחה לא נכנסות לאף אחד מהם.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.content import faces  # noqa: E402

W, H = 1080, 1920
STEP = 0.5        # אורך קטע
MARGIN = 0.06     # מרווח סביב הפנים (שיער, תנועה בין פריימים)


def _fit(frame, cv2):
    h, w = frame.shape[:2]
    s = max(W / w, H / h)
    frame = cv2.resize(frame, (round(w * s), round(h * s)))
    y0, x0 = (frame.shape[0] - H) // 2, (frame.shape[1] - W) // 2
    return frame[y0:y0 + H, x0:x0 + W]


def segments(video: Path) -> list[list[float]]:
    import cv2
    cap = cv2.VideoCapture(str(video))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    found: dict[int, list] = {}
    i = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        seg = int((i / fps) // STEP)
        found.setdefault(seg, []).extend(faces.detect(_fit(frame, cv2)))
        i += 1
    duration = i / fps
    rows = []
    for seg in sorted(found):
        box = faces.union(found[seg])
        if not box:
            continue
        mx, my = round((box[2] - box[0]) * MARGIN), round((box[3] - box[1]) * MARGIN)
        rows.append([round(seg * STEP, 2), round(min(duration, (seg + 1) * STEP), 2),
                     max(0, box[0] - mx), max(0, box[1] - my), min(W, box[2] + mx), min(H, box[3] + my)])
    return rows


def main(path: str) -> int:
    if not faces.available():
        print("אין OpenCV עם FaceDetectorYN או שהמודל חסר (assets/models)")
        return 1
    yaml_path = Path(path)
    text = yaml_path.read_text(encoding="utf-8")
    video = yaml_path.parent / re.search(r"^file:\s*(\S+)", text, re.M).group(1)
    rows = segments(video)
    block = ["faces:   # מיקום הפנים (scripts/annotate_faces.py, YuNet), פיקסלים של 1080x1920",
             "  detector: yunet_2023mar",
             "  boxes:   # [משנייה, עד שנייה, x0, y0, x1, y1]"]
    block += [f"    - {row}" for row in rows]
    text = re.sub(r"\nfaces:.*\Z", "", text, flags=re.S).rstrip("\n")
    yaml_path.write_text(text + "\n" + "\n".join(block) + "\n", encoding="utf-8")
    print(f"{yaml_path}: {len(rows)} קטעים עם פנים")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "assets/avatar/reactions/wait.yaml"))
