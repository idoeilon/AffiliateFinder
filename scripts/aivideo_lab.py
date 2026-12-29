"""ניסוי מעבדה: וידאו AI של המוצר מתמונת סטודיו נקייה - השוואה בין מודלים ב-fal, עם שער נאמנות.

    python scripts/aivideo_lab.py --scan                       # בחירת מוצרים (בלי עלות)
    python scripts/aivideo_lab.py --products ID,ID,ID --cap 4  # הקליפים + הבדיקות + הגלריה

- מוצרים: מהריצות האחרונות של המעבדה (יש להם טיוטה וקריינות, כדי שהווריאנט img_aivideo ירוץ עם --reuse).
  תמונת המקור = תמונה עם רקע לבן אחיד (cutout), בלי טקסט, לא קולאז', חדה (image_prep).
- המודלים (שמות ומחירים נבדקו ב-API של fal ב-29.12.2026, ראו MODELS): Veo 3.1 Fast reference-to-video
  (התמונה כ-reference), Kling v4 image-to-video, PixVerse v7 image-to-video. 4 שניות, 720p, 9:16, בלי אודיו.
- תנועה עדינה בלבד: push-in / orbit איטי, מעבר אור, השתקפויות (ואדים רק למוצרים חמים, --steam). בלי ידיים,
  בלי שימוש, בלי אובייקטים חדשים. המוצר חייב להישאר זהה.
- שער הנאמנות, לכל קליפ:
  1. Claude vision: תמונת המקור + 4 פריימים - צורה, צבע, חלקים, לוגו / טקסט. כל שינוי = ❌.
  2. בדיקת פיקסלים על אזור המוצר (מסכה מול צבע הרקע): היסטוגרמת צבע, צבע ממוצע, יחס גובה-רוחב ושטח,
     יחסית לתמונת המקור (סובלני לתנועת מצלמה, לא לשינוי המוצר).
  ✅ רק כששניהם עברו. בדיקה שלא רצה = ❌.
- העלות: יתרת fal לפני / אחרי כל קליפ (Spend), התקרה נבדקת לפי ההערכה לפני כל קריאה.
  Claude: הערכה לפני כל קריאה מול --claude-cap, ובפועל לפי ה-usage.
- הפלט: output/lab/aivideo/index.html (גלריה), <מוצר>/results.json, ו-<מוצר>/aivideo.json - הקליפים
  שעברו, לווריאנט img_aivideo במעבדה (python main.py --lab --products ... --variants img_aivideo --reuse).
- קליפ / בדיקה שכבר קיימים לא נעשים שוב (בלי עלות).
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

OUT = ROOT / "output/lab/aivideo"
SECONDS = 4
CANVAS = (720, 1280)            # 9:16 - תמונת ההתחלה ל-image-to-video (המוצר על הרקע הלבן שלו)

# המחיר לשנייה (USD) ב-720p בלי אודיו, מה-API של fal (v1/models/pricing + דף המודל), 29.12.2026
MODELS = {
    # reference-to-video מקבל רק 8s (נבדק: 4s = HTTP 422, בלי חיוב)
    "veo31_ref": {"label": "Veo 3.1 Fast · reference-to-video", "endpoint": "fal-ai/veo3.1/fast/reference-to-video",
                  "per_second": 0.10, "seconds": 8},
    "kling_v4": {"label": "Kling v4 · image-to-video", "endpoint": "kling/v4/image-to-video", "per_second": 0.157},
    "pixverse_v7": {"label": "PixVerse v7 · image-to-video", "endpoint": "pixverse/v7/image-to-video",
                    "per_second": 0.07104},
}
ORDER = ["pixverse_v7", "kling_v4", "veo31_ref"]      # מהזול ליקר: תקרה שנגמרת עוצרת את היקר

PROMPT = ("Premium studio product video of the product exactly as in the image, on the same seamless white "
          "studio background. Subtle motion only: a slow, smooth camera push-in with a slight orbit around the "
          "product. A soft highlight of light sweeps slowly across its surface; gentle, realistic reflections.{steam} "
          "The product stays perfectly identical the whole time: the same shape, proportions, colors, materials, "
          "parts, buttons, logos and printed text. Nothing is added, removed or changed. No hands, no people, no "
          "use scene, no other objects, no props, no on-screen text, no watermark. Photorealistic, sharp focus.")
STEAM = " A faint, gentle wisp of steam rises above it."

CHECK_SYSTEM = """אתה שומר נאמנות למוצר בסרטוני AI של מוצרים. מקבלים את תמונת המקור (המוצר האמיתי מהחנות)
ו-4 פריימים מקליפ שנוצר ב-AI. המטרה: המוצר בקליפ זהה לגמרי למוצר שבתמונה. תנועת מצלמה (התקרבות, סיבוב קל),
מעבר אור, השתקפויות ואדים עדינים מותרים. כל שינוי במוצר עצמו אסור. בדוק בקפדנות, בכל פריים:
1. shape_same: אותה צורה ואותם פרופורציות (לא מתעוות, לא נמס, לא משנה צורה).
2. color_same: אותם צבעים וחומרים (לא צבע חדש, לא גוון אחר באופן ברור - מעבר אור מותר).
3. parts_same: אותם חלקים (לא חלק / כפתור / ידית / מכסה שנוסף, נעלם או זז).
4. logos_text_same: לוגו וטקסט מודפס זהים (לא נעלמו, לא נוספו, לא השתבשו). אין לוגו / טקסט בשניהם = true.
5. new_objects: אובייקטים שאין בתמונה (אביזרים, מזון, צמחים, רקע חדש). ריק = אין.
6. hands_or_people: יד / אדם מופיעים.
changes = משפטים קצרים בעברית על כל שינוי שמצאת, עם מספר הפריים (ריק אם אין).
verdict = pass רק אם כל ה-*_same הם true, new_objects ריק, hands_or_people false ו-changes ריק."""

CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "shape_same": {"type": "boolean"},
        "color_same": {"type": "boolean"},
        "parts_same": {"type": "boolean"},
        "logos_text_same": {"type": "boolean"},
        "new_objects": {"type": "array", "items": {"type": "string"}},
        "hands_or_people": {"type": "boolean"},
        "changes": {"type": "array", "items": {"type": "string"}},
        "verdict": {"type": "string", "enum": ["pass", "fail"]},
    },
    "required": ["shape_same", "color_same", "parts_same", "logos_text_same", "new_objects", "hands_or_people",
                 "changes", "verdict"],
    "additionalProperties": False,
}

# בדיקת הפיקסלים (אזור המוצר מול תמונת המקור)
PIXEL = {"hist_min": 0.80, "color_max": 28.0, "aspect_band": (0.82, 1.22), "area_band": (0.55, 2.6)}
VISION_MODEL = "claude-opus-5-5"   # שער קפדני: Opus (בדיקת ה-QA הרגילה היא Haiku)
CLAUDE_ESTIMATE = 0.06          # לבדיקה אחת (5 תמונות קטנות + תשובה קצרה), לפני הקריאה


# ---------- בחירת מוצרים ----------

def lab_products(limit: int = 20) -> list[tuple[str, Path]]:
    """(מוצר, תיקייה עם draft.json + voice.mp3) מהריצות האחרונות של המעבדה, מהחדשה לישנה."""
    seen: dict[str, Path] = {}
    for run in sorted((ROOT / "output/lab").glob("2026*"), reverse=True):
        for d in sorted(run.glob("*/draft.json")):
            if d.parent.name not in seen and (d.parent / "voice.mp3").exists():
                seen[d.parent.name] = d.parent
    return list(seen.items())[:limit]


def studio_photo(state: dict, folder: Path) -> tuple[Path | None, str]:
    """תמונת הסטודיו הנקייה של המוצר (המקורית, לא מעובדת). (None, סיבה) = אין."""
    from src.content import image_prep
    from src.content.video import collect_media
    from src.lab.runner import draft_from_state
    (folder / "media").mkdir(parents=True, exist_ok=True)
    media = collect_media(draft_from_state(state), folder / "media", None, use_video=False)
    images = {k: v for k, v in media.items() if k.startswith("image_") and v.name != "background.jpg"}
    if not images:
        return None, "אין תמונות"
    ocr = image_prep.make_ocr_boxes("eng+chi_sim", "auto")
    infos = image_prep.prepare_images(images, folder / "prep", ocr, None)
    clean = [i for i in infos if i.white_bg and i.usable and not i.collage and not i.big_text
             and not i.text_graphic and not i.blurry and i.scene != "in_use"]
    if not clean:
        return None, f"אין תמונת סטודיו נקייה ({len(infos)} תמונות)"
    best = clean[0]
    return images[best.key], f"{best.key} (רקע {best.bg_color})"


def canvas_916(src: Path, out: Path) -> Path:
    """המוצר במרכז קנבס 9:16 על צבע הרקע של התמונה עצמה (לבן) - כך לא חותכים אותו ולא ממציאים רקע."""
    from PIL import Image, ImageStat
    img = Image.open(src).convert("RGB")
    w, h = img.size
    border = [img.crop(b) for b in ((0, 0, w, 4), (0, h - 4, w, h), (0, 0, 4, h), (w - 4, 0, w, h))]
    bg = tuple(round(sum(ImageStat.Stat(b).median[c] for b in border) / 4) for c in range(3))
    cw, ch = CANVAS
    scale = min(cw / w, ch / h) * 0.92
    img = img.resize((round(w * scale), round(h * scale)), Image.LANCZOS)
    canvas = Image.new("RGB", CANVAS, bg)
    canvas.paste(img, ((cw - img.width) // 2, (ch - img.height) // 2))
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "PNG")
    return out


# ---------- ההפקה ----------

def seconds_for(name: str) -> int:
    return int(MODELS[name].get("seconds", SECONDS))


def payload(name: str, prompt: str, start_url: str, ref_url: str) -> dict:
    if name == "veo31_ref":
        return {"prompt": prompt, "image_urls": [ref_url], "aspect_ratio": "9:16", "resolution": "720p",
                "generate_audio": False, "duration": f"{seconds_for(name)}s"}
    if name == "kling_v4":
        return {"prompt": prompt, "start_image_url": start_url, "duration": SECONDS, "resolution": "720p"}
    if name == "pixverse_v7":
        return {"prompt": prompt, "image_url": start_url, "duration": SECONDS, "resolution": "720p",
                "generate_audio_switch": False}
    raise KeyError(name)


def frames(video: Path, folder: Path, count: int = 4) -> list[tuple[float, Path]]:
    """count פריימים לאורך הקליפ (מההתחלה עד הסוף - שם השינויים מצטברים)."""
    from src.avatar.identity import probe_seconds
    seconds = probe_seconds(video) or SECONDS
    folder.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(count):
        t = round(0.2 + i * (seconds - 0.5) / (count - 1), 2)
        f = folder / f"{video.stem}_{i}.png"
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale={CANVAS[0]}:{CANVAS[1]}:force_original_aspect_ratio=increase,"
                               f"crop={CANVAS[0]}:{CANVAS[1]}", str(f)], check=True)
        out.append((t, f))
    return out


# ---------- שער הנאמנות ----------

def _b64(path: Path, size: int = 768) -> dict:
    from io import BytesIO

    from PIL import Image
    im = Image.open(path).convert("RGB")
    im.thumbnail((size, size))
    buf = BytesIO()
    im.save(buf, "JPEG", quality=88)
    return {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode()}


def claude_cost(usage, model: str) -> float:
    from src.finance.ledger import PRICE_DEFAULTS
    price = PRICE_DEFAULTS["claude"][model]
    return round((usage.input_tokens * price["input"] + usage.output_tokens * price["output"]) / 1e6, 4)


def vision(client, model: str, source: Path, shots: list[tuple[float, Path]]) -> tuple[dict, float]:
    """(התוצאה, עלות). כשל בקריאה = fail עם הסיבה - לא עובר בשקט. ה-verdict מחושב גם כאן מהשדות."""
    content: list[dict] = [{"type": "text", "text": "תמונת המקור (המוצר האמיתי):"},
                           {"type": "image", "source": _b64(source)}]
    for n, (t, f) in enumerate(shots, 1):
        content += [{"type": "text", "text": f"פריים {n} ({t:.1f}s):"}, {"type": "image", "source": _b64(f)}]
    content.append({"type": "text", "text": "השווה את המוצר בכל פריים לתמונת המקור."})
    try:
        r = client.messages.create(model=model, max_tokens=1500, system=CHECK_SYSTEM,
                                   messages=[{"role": "user", "content": content}],
                                   output_config={"effort": "medium",
                                                  "format": {"type": "json_schema", "schema": CHECK_SCHEMA}})
        cost = claude_cost(r.usage, model)
        if r.stop_reason in ("refusal", "max_tokens"):
            return {"verdict": "fail", "changes": [f"בדיקת ה-vision לא הסתיימה ({r.stop_reason})"]}, cost
        c = json.loads(next(b.text for b in r.content if b.type == "text"))
    except Exception as exc:                      # בלי פרטי הבקשה
        return {"verdict": "fail", "changes": [f"בדיקת ה-vision נכשלה: {type(exc).__name__}"]}, 0.0
    ok = (all(c.get(k) for k in ("shape_same", "color_same", "parts_same", "logos_text_same"))
          and not c.get("new_objects") and not c.get("hands_or_people") and not c.get("changes"))
    if not ok:
        c["verdict"] = "fail"
    return c, cost


def product_region(path: Path):
    """(מסכת המוצר, צבע הרקע): פיקסלים רחוקים מצבע הרקע (חציון השוליים)."""
    import numpy as np
    from PIL import Image
    a = np.asarray(Image.open(path).convert("RGB").resize(CANVAS), dtype=np.float32)
    border = np.concatenate([a[:6].reshape(-1, 3), a[-6:].reshape(-1, 3), a[:, :6].reshape(-1, 3),
                             a[:, -6:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    mask = np.linalg.norm(a - bg, axis=2) > 32
    return a, mask, bg


def region_stats(path: Path) -> dict | None:
    import numpy as np
    a, mask, bg = product_region(path)
    if mask.sum() < 500:
        return None
    ys, xs = np.nonzero(mask)
    px = a[mask]
    hist, _ = np.histogramdd(px, bins=(8, 8, 8), range=((0, 256),) * 3)
    return {"area": float(mask.mean()), "aspect": float((ys.max() - ys.min() + 1) / (xs.max() - xs.min() + 1)),
            "mean": px.mean(axis=0), "hist": hist.ravel() / hist.sum(), "bg": bg}


def pixel_check(source: Path, shots: list[tuple[float, Path]]) -> dict:
    """אזור המוצר בכל פריים מול תמונת המקור: היסטוגרמת צבע (Bhattacharyya), צבע ממוצע, יחס גובה-רוחב ושטח."""
    import numpy as np
    ref = region_stats(source)
    if ref is None:
        return {"ok": False, "problems": ["לא נמצא אזור מוצר בתמונת המקור"], "frames": []}
    lo_a, hi_a = PIXEL["aspect_band"]
    lo_s, hi_s = PIXEL["area_band"]
    rows, problems = [], []
    for t, f in shots:
        s = region_stats(f)
        if s is None:
            problems.append(f"{t:.1f}s: המוצר לא נמצא בפריים")
            rows.append({"t": t})
            continue
        row = {"t": t, "hist": round(float(np.sqrt(ref["hist"] * s["hist"]).sum()), 3),
               "color": round(float(np.linalg.norm(ref["mean"] - s["mean"])), 1),
               "aspect": round(s["aspect"] / ref["aspect"], 3), "area": round(s["area"] / ref["area"], 3),
               "bg": round(float(np.linalg.norm(ref["bg"] - s["bg"])), 1)}
        rows.append(row)
        if row["hist"] < PIXEL["hist_min"]:
            problems.append(f"{t:.1f}s: צבעי המוצר שונים (היסטוגרמה {row['hist']:.2f})")
        if row["color"] > PIXEL["color_max"]:
            problems.append(f"{t:.1f}s: הצבע הממוצע זז ב-{row['color']:.0f}")
        if not lo_a <= row["aspect"] <= hi_a:
            problems.append(f"{t:.1f}s: יחס גובה-רוחב x{row['aspect']:.2f}")
        if not lo_s <= row["area"] <= hi_s:
            problems.append(f"{t:.1f}s: שטח המוצר x{row['area']:.2f}")
        if row["bg"] > 40:
            problems.append(f"{t:.1f}s: הרקע השתנה ({row['bg']:.0f})")
    return {"ok": not problems, "problems": problems, "frames": rows}


# ---------- הגלריה ----------

def gallery(products: dict, spend_lines: list[str], totals: dict) -> Path:
    def e(s):
        return html.escape(str(s))
    rows = []
    for pid, p in products.items():
        cells = [f'<td class="src"><img src="{e(pid)}/{e(p["source_file"])}"><p><b>{e(p.get("name", pid))}</b>'
                 f'<br>{e(pid)} · {e(p.get("source_note", ""))}</p></td>']
        for name in ORDER:
            r = (p.get("clips") or {}).get(name) or {}
            label = MODELS[name]["label"]
            if not r.get("file"):
                cells.append(f'<td><h3>{e(label)}</h3><p class="bad">❌ {e(r.get("error") or "לא נוצר")}</p></td>')
                continue
            ok = r.get("fidelity") == "pass"
            vis, pix = r.get("vision") or {}, r.get("pixel") or {}
            reasons = (vis.get("changes") or []) + [f"אובייקט חדש: {o}" for o in vis.get("new_objects") or []]
            if vis.get("hands_or_people"):
                reasons.append("ידיים / אנשים")
            reasons += [f"פיקסלים: {x}" for x in pix.get("problems") or []]
            frames_html = "".join(f'<img class="fr" src="{e(pid)}/{e(f)}">' for _, f in r.get("frames") or [])
            pix_line = " · ".join(f'{x["t"]:.1f}s h{x.get("hist", "-")} c{x.get("color", "-")} '
                                  f'a{x.get("aspect", "-")} s{x.get("area", "-")}' for x in pix.get("frames") or [])
            cells.append(
                f'<td><h3>{e(label)}</h3><video src="{e(pid)}/{e(r["file"])}" controls loop muted playsinline></video>'
                f'<p class="{"ok" if ok else "bad"}">{"✅ נאמן למקור" if ok else "❌ לא נאמן"}</p>'
                f'<p>vision: {e(vis.get("verdict", "-"))} · פיקסלים: {"עבר" if pix.get("ok") else "נכשל"}</p>'
                + (f'<ul>{"".join(f"<li>{e(x)}</li>" for x in reasons)}</ul>' if reasons else "")
                + f'<p class="cost">fal ${r.get("cost", 0):.3f}{"" if r.get("measured") else " (הערכה)"}'
                  f' · Claude ${r.get("claude", 0):.3f}</p><div class="frames">{frames_html}</div>'
                  f'<p class="px">{e(pix_line)}</p></td>')
        rows.append("<tr>" + "".join(cells) + "</tr>")
    head = "".join(f"<th>{e(MODELS[n]['label'])}<br><small>${MODELS[n]['per_second']:.3f}/s · "
                   f"{e(MODELS[n]['endpoint'])}</small></th>" for n in ORDER)
    page = f"""<!DOCTYPE html><html lang="he" dir="rtl"><head><meta charset="utf-8">
<title>וידאו AI של המוצר - השוואת מודלים</title><style>
body{{font-family:system-ui,Arial;background:#111;color:#eee;margin:20px}} table{{border-collapse:collapse}}
td,th{{border:1px solid #333;padding:8px;vertical-align:top;width:270px}} video,.src img{{width:250px;border-radius:6px}}
.ok{{color:#5d5;font-weight:bold}} .bad{{color:#f66;font-weight:bold}} .cost{{color:#fc6}}
.frames img{{width:60px;margin:1px}} .px{{font-size:11px;color:#999;direction:ltr;text-align:left}} li{{font-size:13px}}
</style></head><body><h1>וידאו AI של המוצר מתמונת סטודיו</h1>
<p>{SECONDS}s (Veo: 8s - המינימום שלו) · 720p · 9:16 · בלי אודיו. ✅ = Claude vision (צורה, צבע, חלקים, לוגו / טקסט) וגם בדיקת הפיקסלים
על אזור המוצר עברו. כל שינוי = ❌. בדיקה שלא רצה = ❌.</p>
<p class="cost">fal: ${totals["fal"]:.2f} (תקרה ${totals["cap"]:g}) · Claude: ${totals["claude"]:.3f} ·
יתרת fal: ${totals.get("start_balance") or 0:.2f} → ${totals.get("end_balance") or 0:.2f}</p>
<table><tr><th>תמונת המקור</th>{head}</tr>{"".join(rows)}</table>
<pre>{e(chr(10).join(spend_lines))}</pre></body></html>"""
    out = OUT / "index.html"
    out.write_text(page, encoding="utf-8")
    return out


# ---------- הריצה ----------

def scan() -> int:
    for pid, folder in lab_products():
        state = json.loads((folder / "draft.json").read_text(encoding="utf-8"))
        photo, note = studio_photo(state, OUT / pid / "scan")
        print(f"{pid} · {state.get('short_name', '')} · {'✅ ' if photo else '- '}{note}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scan", action="store_true", help="רק בחירת מוצרים עם תמונת סטודיו (בלי עלות)")
    ap.add_argument("--products", default="", help="מזהים מופרדים בפסיק")
    ap.add_argument("--steam", default="", help="מוצרים חמים (תרמוס / קפה): אדים עדינים בפרומפט")
    ap.add_argument("--models", default=",".join(ORDER))
    ap.add_argument("--cap", type=float, default=4.0, help="תקרת fal לכל הניסוי")
    ap.add_argument("--claude-cap", type=float, default=0.75)
    args = ap.parse_args()
    if args.scan:
        return scan()

    from src.avatar.fal import AvatarError, FalAvatar
    from src.content.writer import make_client
    from src.core.settings import get_content_credentials, load_dotenv
    from talk_library_v2 import Spend
    load_dotenv(ROOT / ".env")                    # קריאה בלבד
    creds = get_content_credentials()
    if not creds.get("fal_key") or not creds.get("anthropic_api_key"):
        print("חסר FAL_KEY או NOA_ANTHROPIC_KEY")
        return 1
    ids = [i.strip() for i in args.products.split(",") if i.strip()]
    folders = dict(lab_products(100))
    missing = [i for i in ids if i not in folders]
    if not ids or missing:
        print(f"מוצרים חסרים / לא ידועים: {', '.join(missing) or '(אין --products)'}")
        return 1
    steam = {i.strip() for i in args.steam.split(",") if i.strip()}
    models = [m for m in ORDER if m in args.models.split(",")]

    state_path = OUT / "results.json"
    data = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"products": {}}

    def save():
        state_path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    spend = Spend(args.cap, creds["fal_key"])
    start_balance = spend.balance()
    print(f"יתרת fal בהתחלה: ${start_balance or 0:.2f} · תקרה ${args.cap:g}")
    claude_spent = 0.0
    client = make_client(creds["anthropic_api_key"])
    vmodel = VISION_MODEL

    for pid in ids:
        folder = OUT / pid
        draft_state = json.loads((folders[pid] / "draft.json").read_text(encoding="utf-8"))
        p = data["products"].setdefault(pid, {"name": draft_state.get("short_name", pid), "clips": {}})
        source = folder / "source.png"
        if not source.exists():
            photo, note = studio_photo(draft_state, folder / "scan")
            if not photo:
                print(f"{pid}: {note} - דולג")
                p["error"] = note
                save()
                continue
            from PIL import Image
            Image.open(photo).convert("RGB").save(source, "PNG")
            p["source_note"] = note
        start = canvas_916(source, folder / "start_916.png")
        p["source_file"] = source.name
        prompt = PROMPT.format(steam=STEAM if pid in steam else "")
        print(f"\n{pid} · {p['name']} · {p.get('source_note', '')}")
        fal = FalAvatar(creds["fal_key"], {"image_path": str(source), "timeout_seconds": 1200, "poll_seconds": 6},
                        folder / "work")
        urls: dict = {}
        for name in models:
            r = p["clips"].setdefault(name, {})
            raw = folder / f"{name}.mp4"
            if not raw.exists() and (r.get("error") or "").startswith("fal נכשל") and "422" in r["error"]:
                r["error"] = ""          # ניסיון חוזר אחרי תיקון הפרמטרים (422 = נדחה בלי חיוב)
            if not raw.exists():
                estimate = seconds_for(name) * MODELS[name]["per_second"]
                if not spend.can(estimate):
                    r["error"] = f"דולג - תקרה ${args.cap:g} (הוצאו ${spend.total:.2f}, הערכה ${estimate:.2f})"
                    print(f"  {name}: {r['error']}")
                    save()
                    continue
                try:
                    if not urls:
                        urls = {"start": fal.upload(start), "ref": fal.upload(source)}
                    before = spend.balance()
                    print(f"  {name}: {MODELS[name]['endpoint']} (הערכה ${estimate:.2f})")
                    result = fal.run(MODELS[name]["endpoint"], payload(name, prompt, urls["start"], urls["ref"]))
                    cost, measured = spend.charged(before, estimate)
                    spend.add(cost, f"{pid} {name}", measured)
                    fal.save_video(result, raw)
                    r.update({"cost": cost, "measured": measured, "prompt": prompt, "error": ""})
                except AvatarError as exc:
                    r["error"] = f"fal נכשל: {str(exc)[:200]}"
                    print(f"  {name}: {r['error']}")
                    save()
                    continue
                save()
            r["file"] = raw.name
            shots = frames(raw, folder / "frames")
            r["frames"] = [[t, str(f.relative_to(folder)).replace("\\", "/")] for t, f in shots]
            r["pixel"] = pixel_check(start, shots)
            if not r.get("vision"):
                if claude_spent + CLAUDE_ESTIMATE > args.claude_cap:
                    r["vision"] = {"verdict": "fail", "changes": [f"בדיקת ה-vision לא רצה: תקרת Claude ${args.claude_cap:g}"]}
                else:
                    r["vision"], r["claude"] = vision(client, vmodel, source, shots)
                    claude_spent += r["claude"]
            r["fidelity"] = "pass" if r["vision"].get("verdict") == "pass" and r["pixel"]["ok"] else "fail"
            print(f"  {name}: {'✅' if r['fidelity'] == 'pass' else '❌'} vision {r['vision'].get('verdict')} · "
                  f"פיקסלים {'עבר' if r['pixel']['ok'] else 'נכשל'}"
                  + "".join(f"\n      - {x}" for x in (r["vision"].get("changes") or []) + r["pixel"]["problems"]))
            save()
        # לווריאנט img_aivideo: רק קליפים שעברו את השער, הטוב לפי סדר המודלים (Veo, Kling, PixVerse)
        passing = [n for n in reversed(ORDER) if (p["clips"].get(n) or {}).get("fidelity") == "pass"]
        (folder / "aivideo.json").write_text(json.dumps({
            "source": source.name,
            "clips": [{"file": f"{n}.mp4", "name": n, "approved": True, "start": 0.3, "seconds": 2.5}
                      for n in passing[:1]]}, ensure_ascii=False, indent=2), encoding="utf-8")

    end_balance = spend.balance()
    claude_total = sum((c.get("claude") or 0) for p in data["products"].values() for c in p.get("clips", {}).values())
    fal_total = sum((c.get("cost") or 0) for p in data["products"].values() for c in p.get("clips", {}).values())
    data["totals"] = {"fal": round(fal_total, 4), "claude": round(claude_total, 4), "cap": args.cap,
                      "start_balance": start_balance, "end_balance": end_balance}
    save()
    shown = {pid: data["products"][pid] for pid in ids if data["products"][pid].get("source_file")}
    page = gallery(shown, spend.lines, data["totals"])
    print(f"\nגלריה: {page}")
    print(f"fal בריצה הזו: ${spend.total:.2f} · Claude: ${claude_spent:.3f} · "
          f"יתרה ${start_balance or 0:.2f} -> ${end_balance or 0:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
