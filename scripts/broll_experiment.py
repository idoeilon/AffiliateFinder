"""ניסוי B-roll: קליפי Veo image-to-video מתמונת "בשימוש" של המוצר, ובדיקת vision מול התמונה.

    python scripts/broll_experiment.py --product 1005008248056658 --image image_2.png --cap 1.5

- התמונות: output/lab/broll/<product>/src/image_N.* (מורדות מ-AliExpress, באותו סדר כמו בריל).
- 2 קליפים (seed שונה ופעולה קצת שונה), 4s, בלי אודיו, 9:16. התקרה לפי חיוב בפועל (יתרת fal לפני/אחרי).
- בדיקת vision לכל קליפ: 6 פריימים מול תמונת המקור - אותו מוצר, בלי חלקים שהומצאו, ידיים מניחות
  ביצים, נראה אמיתי. עבר = נכנס ל-broll.json, שהווריאנט img_broll במעבדה קורא.
- קליפ שכבר קיים לא נוצר שוב (בלי עלות).
"""

from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

VEO_MODEL = "fal-ai/veo3.1/fast/image-to-video"
VEO_PER_SECOND = 0.10          # הערכה לפני מדידה (Veo 3.1 Fast בלי אודיו)
SECONDS = 4
CLIP_START, CLIP_SECONDS = 1.0, 2.0   # הקטע שנכנס לריל (ברירת מחדל; אפשר לשנות ב-results.json)

KEEP = ("The egg organizer stays exactly as in the image: the same clear plastic box, the same drawer fronts "
        "and curved handles, the same colors, the same number of tiers and drawers. Nothing is added to it. "
        "Realistic home video, natural refrigerator light, smooth natural motion, static camera.")
SHOTS = [
    (1, "Inside the refrigerator, a woman's hand gently pulls the lower drawer of the egg organizer out a "
        "little and places one brown egg into an empty slot in the drawer. " + KEEP),
    (2, "Inside the refrigerator, a woman's hand places two brown eggs, one after the other, into the open "
        "lower drawer of the egg organizer, then slides the drawer closed. " + KEEP),
]
NEGATIVE = ("new parts, extra drawers, extra tiers, different product, product changes shape, product changes "
            "color, logo, text, subtitles, watermark, distorted hands, extra fingers, morphing, melting, "
            "floating eggs, broken eggs, camera movement, zoom, cartoon, CGI look")

CHECK_SYSTEM = """אתה בודק קליפי B-roll לריל של מוצר. מקבלים את תמונת המקור (המוצר האמיתי מהחנות)
ו-6 פריימים מקליפ וידאו שנוצר ממנה ב-AI. בדוק בקפדנות:
1. same_product: המוצר בפריימים הוא בדיוק המוצר שבתמונה (צורה, צבעים, מספר קומות ומגירות, ידיות).
2. invented_parts: חלקים שאין במוצר שבתמונה (מגירה / קומה / ידית / מכסה / צבע חדש). ריק = אין.
3. product_changes: המוצר משתנה בין הפריימים (מתעוות, נמס, מחליף צורה). ריק = אין.
4. hands_placing_eggs: רואים יד שמניחה ביצה / ביצים במוצר.
5. realistic: נראה כמו צילום אמיתי (בלי ידיים מעוותות, אצבעות עודפות, ביצים מרחפות).
verdict = pass רק אם same_product, אין invented_parts, אין product_changes, ו-realistic.
problems = משפטים קצרים בעברית על כל בעיה שמצאת (ריק אם אין)."""

CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "same_product": {"type": "boolean"},
        "invented_parts": {"type": "array", "items": {"type": "string"}},
        "product_changes": {"type": "array", "items": {"type": "string"}},
        "hands_placing_eggs": {"type": "boolean"},
        "realistic": {"type": "boolean"},
        "problems": {"type": "array", "items": {"type": "string"}},
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
    },
    "required": ["same_product", "invented_parts", "product_changes", "hands_placing_eggs", "realistic",
                 "problems", "verdict"],
    "additionalProperties": False,
}


def frames(video: Path, folder: Path, count: int = 6, seconds: float = SECONDS) -> list[tuple[float, Path]]:
    """count פריימים לאורך הקליפ (JPEG קטן לבדיקה)."""
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(count):
        t = round(0.3 + i * (seconds - 0.6) / (count - 1), 2)
        f = folder / f"{video.stem}_{i}.jpg"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", "scale=-2:640", "-q:v", "3", str(f)], check=True)
        out.append((t, f))
    return out


def _b64(path: Path) -> dict:
    from io import BytesIO

    from PIL import Image
    buf = BytesIO()
    Image.open(path).convert("RGB").save(buf, "JPEG", quality=88)
    return {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}


def vision(client, model: str, source: Path, shots: list[tuple[float, Path]]) -> dict:
    """בדיקת הקליפ מול תמונת המקור. כשל בקריאה = verdict fail עם הסיבה (לא עובר בשקט)."""
    from src.content.writer import _create
    content: list[dict] = [{"type": "text", "text": "תמונת המקור (המוצר האמיתי):"},
                           {"type": "image", "source": _b64(source)}]
    for n, (t, f) in enumerate(shots, 1):
        content += [{"type": "text", "text": f"פריים {n} ({t:.1f}s):"}, {"type": "image", "source": _b64(f)}]
    content.append({"type": "text", "text": "בדוק את הקליפ מול תמונת המקור."})
    try:
        r = _create(client, model=model, max_tokens=1500, system=CHECK_SYSTEM,
                    messages=[{"role": "user", "content": content}],
                    output_config={"effort": "medium", "format": {"type": "json_schema", "schema": CHECK_SCHEMA}})
        if r.stop_reason in ("refusal", "max_tokens"):
            raise ValueError(r.stop_reason)
        return json.loads(next(b.text for b in r.content if b.type == "text"))
    except Exception as exc:                      # בלי פרטי הבקשה
        return {"verdict": "fail", "problems": [f"בדיקת ה-vision נכשלה: {type(exc).__name__}"]}


def sheet(source: Path, rows: dict, out: Path) -> Path:
    """גיליון השוואה: תמונת המקור ושורת פריימים לכל קליפ."""
    from PIL import Image, ImageDraw
    h = 320
    src = Image.open(source).convert("RGB")
    src = src.resize((round(src.width * h / src.height), h))
    widths = []
    for r in rows.values():
        widths.append(sum(round(Image.open(f).width * h / Image.open(f).height) for _, f in r["frames"]))
    canvas = Image.new("RGB", (src.width + max(widths or [0]) + 20, h * max(len(rows), 1)), "white")
    canvas.paste(src, (0, 0))
    for row, (name, r) in enumerate(rows.items()):
        x = src.width + 20
        for _, f in r["frames"]:
            im = Image.open(f).convert("RGB")
            im = im.resize((round(im.width * h / im.height), h))
            canvas.paste(im, (x, row * h))
            x += im.width
        ImageDraw.Draw(canvas).text((src.width + 26, row * h + 6), f"{name}: {r['check'].get('verdict')}",
                                    fill="yellow")
    canvas.save(out, quality=88)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", default="1005008248056658")
    ap.add_argument("--image", default="image_2.png")
    ap.add_argument("--cap", type=float, default=1.5)
    args = ap.parse_args()

    from src.avatar.fal import FalAvatar
    from src.content.writer import make_client
    from src.core.settings import get_content_credentials, load_dotenv
    from talk_library_v2 import Spend
    load_dotenv(ROOT / ".env")                    # קריאה בלבד
    creds = get_content_credentials()
    if not creds.get("fal_key") or not creds.get("anthropic_api_key"):
        print("חסר FAL_KEY או NOA_ANTHROPIC_KEY")
        return 1
    folder = ROOT / "output/lab/broll" / args.product
    source = folder / "src" / args.image
    if not source.exists():
        print(f"אין תמונה: {source}")
        return 1
    work = folder / "work"
    work.mkdir(parents=True, exist_ok=True)
    state = folder / "results.json"
    results: dict = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}

    def save():
        state.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    fal = FalAvatar(creds["fal_key"], {"image_path": str(source), "timeout_seconds": 900, "poll_seconds": 5}, work)
    spend = Spend(args.cap, creds["fal_key"])
    print(f"יתרת fal בהתחלה: ${spend.balance() or 0:.2f}")
    image_url = ""
    for seed, prompt in SHOTS:
        name = f"broll_{seed}"
        raw = folder / f"{name}.mp4"
        r = results.setdefault(name, {"seed": seed, "prompt": prompt, "negative": NEGATIVE,
                                      "source": args.image, "cost": 0.0})
        if not raw.exists():
            estimate = SECONDS * VEO_PER_SECOND
            if not spend.can(estimate):
                print(f"התקרה ${args.cap:g} עוצרת לפני {name} (הוצאו ${spend.total:.2f})")
                break
            image_url = image_url or fal.upload(source)
            payload = {"prompt": prompt, "image_url": image_url, "aspect_ratio": "9:16", "duration": f"{SECONDS}s",
                       "resolution": "720p", "generate_audio": False, "negative_prompt": NEGATIVE, "seed": seed}
            print(f"{name}: Veo image-to-video (seed {seed})")
            before = spend.balance()
            out = fal.run(VEO_MODEL, payload)
            cost, measured = spend.charged(before, estimate)
            spend.add(cost, f"Veo {name} ({SECONDS}s)", measured)
            fal.save_video(out, raw)
            r["cost"] = round(r["cost"] + cost, 4)
            save()
        r["file"] = raw.name
        shots = frames(raw, work)
        r["frames"] = [[t, str(f.relative_to(folder))] for t, f in shots]
        save()

    from src.content.reel_qa import QA_DEFAULTS
    client = make_client(creds["anthropic_api_key"])
    model = QA_DEFAULTS["vision_model"]
    rows = {}
    for name, r in results.items():
        if not r.get("file"):
            continue
        shots = [(t, folder / f) for t, f in r["frames"]]
        if "check" not in r:
            r["check"] = vision(client, model, source, shots)
            save()
        rows[name] = {"frames": shots, "check": r["check"]}
        c = r["check"]
        print(f"{name}: {c.get('verdict')} · אותו מוצר {c.get('same_product')} · ידיים מניחות ביצים "
              f"{c.get('hands_placing_eggs')} · אמיתי {c.get('realistic')}"
              + (f" · הומצא: {c['invented_parts']}" if c.get("invented_parts") else "")
              + (f" · {'; '.join(c.get('problems') or [])}" if c.get("problems") else ""))
    approved = [name for name, r in results.items() if (r.get("check") or {}).get("verdict") == "pass"]
    # כל הקליפים, עם התוצאה: הווריאנט img_broll לוקח קודם את מה שעבר (ומה שנכשל רק לתצוגה, מסומן ❌).
    # start / seconds = הקטע בקליפ: אחרי השנייה הראשונה (שהיא עדיין התמונה עצמה)
    (folder / "broll.json").write_text(json.dumps({"source": args.image, "clips": [
        {"file": r["file"], "name": n, "approved": n in approved, "problems": (r.get("check") or {}).get("problems", []),
         "start": r.get("start", CLIP_START), "seconds": r.get("seconds", CLIP_SECONDS),
         "preview": r.get("preview", True)}
        for n, r in results.items() if r.get("file")]}, ensure_ascii=False, indent=2), encoding="utf-8")
    if rows:
        print(f"גיליון: {sheet(source, rows, folder / 'check_sheet.jpg')}")
    print(f"fal בניסוי: ${spend.total:.2f} · עברו: {', '.join(approved) or 'אף אחד'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
