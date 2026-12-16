"""Demo לתבנית התמונות: 3 ריל (אחד לכל תבנית משנה) מ-fixtures, בלי רשת ובלי מפתחות.

החומרים: tests/fixtures/image_template/ (תמונות מוצר: רקע לבן, תמונת "אווירה" עמוסה ותמונה עם
טקסט "HOT SALE" גדול) + products.json (קריינות, סצנות, מחיר). הקול מדומה (MockVoice) עם תזמון מילים,
כך שהחיתוכים, הכתוביות וכרטיס המחיר עובדים כמו בריל אמיתי. OCR: rapidocr או tesseract, אם מותקנים.
הרצה:  python scripts/demo_image_template.py  [--out output/demo_image_template] [--preset veryfast]
הפלט לכל מוצר: <id>_<variant>.mp4, <id>_frames.png (פריים מכל shot), ו-report.json / report.txt
(ה-shots, ניתוח התמונות, זמני רינדור והבדיקה הוויזואלית האוטומטית).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.demo_reel import LocalSession  # noqa: E402
from src.content import image_prep, reel_qa  # noqa: E402
from src.content.image_template import VARIANTS  # noqa: E402
from src.content.video import render_reel  # noqa: E402
from src.content.writer import Draft  # noqa: E402
from src.core.models import Product  # noqa: E402
from src.voice.mock import MockVoice  # noqa: E402

FIXTURES = ROOT / "tests" / "fixtures" / "image_template"
FONT = ROOT / "assets" / "fonts" / "Heebo.ttf"
MUSIC = ROOT / "assets" / "music"


def frames_sheet(video: Path, shots: list[dict], out: Path, limit: int = 10) -> None:
    """פריים מאמצע כל shot (עד limit), בשורה אחת."""
    from PIL import Image
    picks = shots if len(shots) <= limit else [shots[round(i * (len(shots) - 1) / (limit - 1))] for i in range(limit)]
    frames = []
    with tempfile.TemporaryDirectory() as tmp:
        for i, shot in enumerate(picks):
            frame = Path(tmp) / f"f{i}.png"
            t = (shot["start"] + shot["end"]) / 2
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                            "-vf", "scale=270:480", str(frame)], check=True)
            frames.append(Image.open(frame).convert("RGB"))
        sheet = Image.new("RGB", (270 * len(frames), 480), "white")
        for i, f in enumerate(frames):
            sheet.paste(f, (270 * i, 0))
        sheet.save(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "output" / "demo_image_template"))
    parser.add_argument("--preset", default="veryfast")
    args = parser.parse_args()
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    ocr = image_prep.make_ocr_boxes()
    print("OCR:", "rapidocr / tesseract" if ocr else "לא מותקן (בלי סינון טקסט)")
    music = sorted(MUSIC.glob("*.mp3"))
    report = []
    for n, item in enumerate(json.loads((FIXTURES / "products.json").read_text(encoding="utf-8"))):
        images = [FIXTURES / name for name in item["images"]]
        product = Product(source="demo", id=item["id"], title=item["title"], price=item["price"],
                          image_url=f"file://{images[0]}", image_urls=[f"file://{p}" for p in images[1:]])
        draft = Draft(product=product, price_ils=item["price_ils"], facebook_post="", instagram_caption="",
                      reel_script="", reel_caption="", short_name=item["short_name"], scenes=item["scenes"],
                      voiceover=item["voiceover"], template="images", template_variant=item["variant"])
        voice = MockVoice().synthesize(item["voiceover"], out_dir / f"{item['id']}_voice.mp3")
        voice.save_words()
        manifest, timings = {}, {}
        video = out_dir / f"{item['id']}_{item['variant']}.mp4"
        render_reel(draft, video, FONT, session=LocalSession(), preset=args.preset,
                    music=music[n % len(music)] if music else None, music_offset=4,
                    voice=voice.audio_path, voice_seconds=voice.duration, words=voice.words,
                    image_variant=item["variant"], ocr=ocr, manifest=manifest, timings=timings)
        frames_sheet(video, manifest["shots"], out_dir / f"{item['id']}_frames.png")
        with tempfile.TemporaryDirectory() as tmp:   # ניתוח התמונות (לדוח בלבד)
            infos = image_prep.prepare_images({f"image_{i}": p for i, p in enumerate(images, 1)}, Path(tmp), ocr)
            analysis = {i.key: {"file": images[int(i.key.split("_")[1]) - 1].name, "plain_bg": i.plain_bg,
                                "big_text": i.big_text, "clean_box": i.clean_box, "score": i.score}
                        for i in infos}
        qa = reel_qa.check(video, manifest, {**reel_qa.QA_DEFAULTS, "vision": False},
                           out_dir / f".qa_{item['id']}", shutil.which("ffmpeg") or "ffmpeg")
        shutil.rmtree(out_dir / f".qa_{item['id']}", ignore_errors=True)
        lengths = [round(s["end"] - s["start"], 2) for s in manifest["shots"]]
        report.append({"id": item["id"], "variant": item["variant"], "variant_name": VARIANTS[item["variant"]],
                       "video": video.name, "duration": manifest["duration"], "shots": manifest["shots"],
                       "shot_lengths": lengths, "images": analysis, "timings": timings,
                       "visual_qa": reel_qa.summary(qa)})
        print(f"{video.name}: {len(lengths)} shots, {manifest['duration']:.1f}s, רינדור {timings['total']}s, "
              f"QA {'✅' if qa.ok else '⚠️ ' + '; '.join(qa.reasons()[:2])}")
    (out_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    lines = []
    for r in report:
        lines.append(f"{r['video']} - {r['variant_name']} ({r['duration']:.1f} שניות, רינדור {r['timings']['total']}s)")
        lines.append("  תמונות: " + ", ".join(
            f"{a['file']}{' (רקע אחיד → parallax)' if a['plain_bg'] else ''}{' (טקסט גדול → רק crop נקי)' if a['big_text'] else ''}"
            for a in r["images"].values()))
        for s in r["shots"]:
            lines.append(f"  {s['start']:5.2f}-{s['end']:5.2f}  {s['kind']:<9} {s['image']:<8} "
                         f"כניסה: {s['enter'] or '-':<6} יציאה: {s['exit'] or '-'}")
        lines.append(f"  בדיקה ויזואלית: {reel_qa.qa_line(r['visual_qa'])}\n")
    (out_dir / "report.txt").write_text("\n".join(lines), encoding="utf-8")
    print(f"נוצר: {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
