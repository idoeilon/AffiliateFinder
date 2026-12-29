"""מחשב פעם אחת (במחשב הפיתוח, MODNet) את ה-alpha של נועה לקליפ מהספרייה, לייצור ב-Pi.

ב-Pi אין onnxruntime / numpy, ולכן החיתוך בייצור לא מריץ MODNet: lip-sync (sync_mode cut_off) לא מזיז
את הזמן ולא את הגוף - רק את הפה, שבתוך הצללית - כך שה-alpha של קליפ הנהיגה מתאים לפריים באותו
אינדקס בקליפ המסונכרן (נמדד: IoU 0.99+ ב-3 מוצרים). הייצור (src/content/greenscreen_ab.py) מחבר את
ה-alpha הזה לקליפ המסונכרן עם ffmpeg בלבד (alphamerge).

הפלט: assets/greenscreen/<clip>_alpha.mp4 = פעם אחת קדימה ופעם אחת אחורה (כמו pingpong של קליפ
הנהיגה), חתוך ל-NOA_W x NOA_H, + <clip>_alpha.json עם ה-sha256 של הקליפ, מספר הפריימים והחיתוך.
קליפ שהשתנה (sha256 אחר) = הייצור מסרב ל-greenscreen עד שמריצים את זה שוב.

python scripts/greenscreen_matte.py [--clip problem_1]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OUT_DIR = ROOT / "assets/greenscreen"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clip", default="problem_1")
    args = ap.parse_args()
    import numpy as np

    from src.avatar.talk import load_library
    from src.content import greenscreen_ab as gs
    from src.core import noa_identity
    from src.lab import greenscreen as g
    from src.lab.matting import Matter, ensure_model
    ensure_model()
    clip = next(c for c in load_library(noa_identity.talk_library()) if c.name == args.clip)
    y0 = g.crop_top(clip.face[1])
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip.path), "-vf", gs.noa_filter(clip.face[1]),
                          "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    size = g.NOA_W * g.NOA_H * 3
    frames = [np.frombuffer(raw[i:i + size], np.uint8).reshape(g.NOA_H, g.NOA_W, 3)
              for i in range(0, len(raw) - size + 1, size)]
    matter = Matter()
    alphas = []
    for rgb in frames:
        a = matter.alpha(rgb)
        # הקצה התחתון (החזה) אטום: הגוף נחתך בתחתית המסך, לא "מרחף"
        a[-40:] = np.maximum(a[-40:], np.linspace(0, 1, 40)[:, None] * (a[-41:-40] > 0.5))
        alphas.append((a * 255).astype(np.uint8))
    once = alphas + alphas[::-1]           # כמו pingpong: קדימה ואז אחורה
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"{clip.name}_alpha.mp4"
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "gray",
                            "-s", f"{g.NOA_W}x{g.NOA_H}", "-r", str(g.FPS), "-i", "-",
                            "-c:v", "libx264", "-crf", "8", "-pix_fmt", "yuv420p", str(out)], stdin=subprocess.PIPE)
    for a in once:
        enc.stdin.write(a.tobytes())
    enc.stdin.close()
    if enc.wait():
        print("הקידוד נכשל")
        return 1
    meta = {"clip": clip.name, "clip_sha256": hashlib.sha256(Path(clip.path).read_bytes()).hexdigest(),
            "frames": len(once), "forward_frames": len(frames), "fps": g.FPS, "size": [g.NOA_W, g.NOA_H],
            "crop_top": y0, "model": "MODNet (Xenova/modnet fa2fa54, Apache-2.0)"}
    (OUT_DIR / f"{clip.name}_alpha.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(f"{out} · {len(once)} פריימים ({len(frames)} קדימה)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
