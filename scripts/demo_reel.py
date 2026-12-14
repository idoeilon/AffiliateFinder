"""Demo לריל: קריינות מדומה (mock) + כתוביות מילה-מילה + חיתוכים בקצב הקול + zoom/pan.

בלי רשת ובלי מפתחות: תמונות המוצר נוצרות מקומית, והקול הוא צלילים עם תזמון מילים.
הרצה:  python scripts/demo_reel.py  [--out output/demo_v010b]
הפלט: reel_demo.mp4, frames.png (פריימים לדוגמה), voice.words.json, durations.txt
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.content.video import paced_durations, render_reel  # noqa: E402
from src.content.writer import Draft  # noqa: E402
from src.core.models import Product  # noqa: E402
from src.voice.mock import MockVoice  # noqa: E402

VOICEOVER = ("מכירים את הספוג שנשאר רטוב בכיור כל ערב? יש מתקן קטן שמחזיק אותו "
             "יבש ומסודר. נצמד לכיור בשנייה, לא תופס מקום, ונראה טוב. "
             "ורק עשרים וחמישה שקלים. כל הפרטים בלינק.")
SCENES = [
    {"start_sec": 0, "end_sec": 2, "on_screen_text": "מכירים את זה?", "media": "image_1"},
    {"start_sec": 2, "end_sec": 7, "on_screen_text": "מתקן לספוג לכיור", "media": "image_2"},
    {"start_sec": 7, "end_sec": 12, "on_screen_text": "15,000+ הזמנות בחודש", "media": "image_3"},
    {"start_sec": 12, "end_sec": 17, "on_screen_text": "הלינק בביו", "media": "image_1"},
]
COLORS = [((236, 228, 214), (64, 140, 120)), ((250, 236, 220), (210, 120, 70)),
          ((228, 236, 244), (80, 110, 170))]


def make_images(folder: Path) -> list[Path]:
    """"תמונות מוצר" פשוטות (מתקן ירוק על משטח), כדי שה-demo ירוץ בלי רשת."""
    from PIL import Image, ImageDraw
    paths = []
    for i, (bg, fg) in enumerate(COLORS, start=1):
        img = Image.new("RGB", (900, 900), bg)
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((180, 360, 720, 700), radius=60, fill=fg)
        d.rounded_rectangle((250, 250, 650, 420), radius=40, fill=(255, 214, 74))
        for x in range(230, 700, 60):
            d.ellipse((x, 520, x + 30, 550), fill=bg)
        path = folder / f"product_{i}.jpg"
        img.save(path, "JPEG", quality=92)
        paths.append(path)
    return paths


class LocalSession:
    """session.get מזויף: מגיש קבצים מקומיים במקום הורדה."""

    class _Resp:
        def __init__(self, path):
            self.data = Path(path).read_bytes()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, size):
            for i in range(0, len(self.data), size):
                yield self.data[i:i + size]

    def get(self, url, timeout=None, stream=False):
        return self._Resp(url.replace("file://", ""))


def contact_sheet(video: Path, times: list[float], out: Path) -> None:
    from PIL import Image
    frames = []
    for i, t in enumerate(times):
        frame = out.parent / f"frame_{i}.png"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video),
                        "-frames:v", "1", "-vf", "scale=360:640", str(frame)], check=True)
        frames.append(Image.open(frame))
    sheet = Image.new("RGB", (360 * len(frames), 640), "white")
    for i, f in enumerate(frames):
        sheet.paste(f, (360 * i, 0))
        f.close()
    sheet.save(out)
    for i in range(len(times)):
        (out.parent / f"frame_{i}.png").unlink()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "output" / "demo_v010b"))
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    images = make_images(out_dir)
    product = Product(source="demo", id="demo1", title="Sponge holder", price=7.5,
                      image_url=f"file://{images[0]}", image_urls=[f"file://{p}" for p in images[1:]])
    draft = Draft(product=product, price_ils=25, facebook_post="", instagram_caption="",
                  reel_script="", reel_caption="", short_name="מתקן לספוג לכיור",
                  scenes=SCENES, voiceover=VOICEOVER)

    voice = MockVoice().synthesize(VOICEOVER, out_dir / "voice.mp3")
    voice.save_words()
    durations = paced_durations(SCENES, voice.words)
    reel = render_reel(draft, out_dir / "reel_demo.mp4", ROOT / "assets" / "fonts" / "Heebo.ttf",
                       session=LocalSession(), music=ROOT / "assets" / "music" / "freepd_funshine.mp3",
                       music_offset=5, voice=voice.audio_path, voice_seconds=voice.duration,
                       words=voice.words)
    lines = [f"סצנה {i + 1}: {d:.2f} שניות" for i, d in enumerate(durations)]
    lines.append(f"סה\"כ: {sum(durations):.2f} שניות (הקול נגמר ב-{voice.duration:.2f})")
    (out_dir / "durations.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    times = [w.start + 0.05 for w in voice.words[::7]][:6]
    contact_sheet(reel, times, out_dir / "frames.png")
    for p in images:
        p.unlink()
    print(f"נוצר: {reel}\n" + "\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
