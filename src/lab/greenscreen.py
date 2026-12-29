"""מעבדה בלבד (feature/greenscreen): הקומפוזיציה של greenscreen - נועה חתוכה מהרקע ומדברת לאורך כל
הקריינות, ומאחוריה תמונות המוצר - באותם חוקים כמו שאר התבניות:

- תמונות המקור עוברות vet_product_images (כותרת שיווקית / אינפוגרפיקה / שרטוט מידות / לא המוצר - בחוץ) ו-
  prepare_images (לוגו קטן בשוליים נחתך, רק האזור הנקי מטקסט מוצג).
- אותה תמונה לכל היותר image_template.MAX_PER_VIDEO פעמים; נגמרו - משפטים סמוכים מתאחדים.
- הרקע ממלא את כל המסך (בלי פס מטושטש), והמוצר בחלק העליון, מעל הראש של נועה.
- הקומפוזיציה הסופית עוברת את visual_qa של הייצור (פריימים, תיקון פריסה, Claude vision, הוצאת תמונה ורינדור
  חוזר) ואת כל החוקים של approved.md. בדיקה שלא רצה = ❌, כמו בכל תבנית.

החיתוך של נועה (matting) ו-lip-sync נעשים לפני כן (scripts/greenscreen_lab.py); כאן אין קריאות ל-fal.
"""

from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from src.content.image_template import MAX_PER_VIDEO
from src.content.video import FPS, H, SAFE_BOTTOM, SAFE_TOP, W, VideoError

NOA_H = 864                    # ~45% מהגובה
NOA_TOP = H - NOA_H
CROP_H = 1300                  # מהקליפ: מהראש עד המותניים, מוקטן לגובה NOA_H
NOA_W = round(W * NOA_H / CROP_H / 2) * 2
HEAD_ROOM = 90                 # פיקסלים בקליפ מעל הפנים
CAPTION_BOTTOM = 1110          # תחתית הכתוביות: מעל הראש של נועה
PRICE_SECONDS = 2.5
PRODUCT_TOP, PRODUCT_BOTTOM = 0.08, NOA_TOP / H    # האזור שבו המוצר נראה (חלק מגובה המסך)
STUDIO_FILL, STUDIO_CY = 0.42, 0.31                # מוצר על רקע לבן: גובה ומרכז, מעל נועה
MIN_WINDOW = 0.6               # עד כמה מותר להתקרב כדי שהמוצר ייצא מאחורי נועה
VISION_NOTE = ("פריסת greenscreen: נועה (האישה שמדברת) מופיעה חתוכה מהרקע בתחתית כל הפריימים, ומאחוריה תמונת "
               "המוצר - זו הפריסה המכוונת. שאר הסעיפים נבדקים כרגיל, גם על תמונת המוצר שמאחוריה.")


# ---------- תכנון ----------

def phrases(words: list, min_seconds: float = 1.0) -> list[float]:
    """זמני ההתחלה של המשפטים: אחרי פיסוק או הפסקה של 0.28s+. משפט קצר משנייה מתחבר לבא."""
    starts = [0.0]
    for a, b in zip(words, words[1:]):
        if re.search(r"[.,!?:;…]$", a.text.strip()) or b.start - a.end >= 0.28:
            if b.start - starts[-1] >= min_seconds:
                starts.append(round(b.start, 3))
    return starts


def plan(starts: list[float], total: float, keys: list[str]) -> list[dict]:
    """תמונה לכל משפט: כל תמונה לכל היותר MAX_PER_VIDEO פעמים, ולא פעמיים ברצף כשיש אחרת.
    יותר משפטים ממה שהתמונות מכסות - הקטע הקצר ביותר מתאחד עם שכנו (פחות חיתוכים, לא יותר חזרות)."""
    if not keys:
        return []
    edges = [*starts, total]
    while len(edges) - 1 > MAX_PER_VIDEO * len(keys):
        i = min(range(len(edges) - 1), key=lambda n: edges[n + 1] - edges[n])
        del edges[i or 1]          # הקטע הראשון מתאחד עם הבא, כל השאר עם הקודם
    used = dict.fromkeys(keys, 0)
    shots: list[dict] = []
    for a, b in zip(edges, edges[1:]):
        prev = shots[-1]["image"] if shots else ""
        room = [k for k in keys if used[k] < MAX_PER_VIDEO]
        key = min(room, key=lambda k: (k == prev, used[k]))
        shots.append({"start": round(a, 3), "end": round(b, 3), "kind": "greenscreen", "image": key,
                      "use": used[key]})
        used[key] += 1
    return shots


# ---------- הרקע ----------

def product_window(region: tuple, product: tuple) -> tuple[int, int, int, int]:
    """חלון ביחס המסך בתוך האזור הנקי, שבו כמה שיותר מהמוצר נמצא מעל נועה. בין חלונות דומים - הרחב."""
    from src.content.image_prep import overlap
    rx0, ry0, rx1, ry1 = region
    top = min(ry1 - ry0, (rx1 - rx0) * H / W)
    area = max(1, (product[2] - product[0]) * (product[3] - product[1]))
    best, best_score = None, -1.0
    for step in range(9):
        scale = 1 - step * (1 - MIN_WINDOW) / 8
        h = top * scale
        w = h * W / H
        x0 = min(max(rx0, (product[0] + product[2] - w) / 2), rx1 - w)
        for iy in range(13):
            y0 = ry0 + (ry1 - ry0 - h) * iy / 12
            zone = (round(x0), round(y0 + PRODUCT_TOP * h), round(x0 + w), round(y0 + PRODUCT_BOTTOM * h))
            score = overlap(zone, product) / area + 0.3 * scale
            if score > best_score + 1e-9:
                best, best_score = (round(x0), round(y0), round(x0 + w), round(y0 + h)), score
    return best


def plate(info, out: Path) -> tuple[Path, tuple[float, float]]:
    """לוח 1080x1920 שהתמונה ממלאת, והמוקד (מרכז המוצר, 0-1). רקע לבן: המוצר חתוך על רקע מעוצב."""
    from PIL import Image
    from src.content.image_template import product_palette, studio_background, studio_product
    if info.white_bg:
        with Image.open(info.cutout) as raw:
            cut = raw.convert("RGBA")
        img = studio_background((W, H), product_palette(cut), STUDIO_CY).convert("RGBA")
        layer, _, _ = studio_product(cut, W, STUDIO_FILL)
        img.alpha_composite(layer, (round((W - layer.width) / 2), round(H * STUDIO_CY - layer.height / 2)))
        img.convert("RGB").save(out, "JPEG", quality=92)
        return out, (0.5, STUDIO_CY)
    with Image.open(info.path) as raw:
        img = raw.convert("RGB")
    window = product_window(info.clean_box or (0, 0, *img.size), info.bbox)
    img.crop(window).resize((W, H), Image.LANCZOS).save(out, "JPEG", quality=92)
    b = info.bbox
    focus = (((b[0] + b[2]) / 2 - window[0]) / (window[2] - window[0]),
             ((b[1] + b[3]) / 2 - window[1]) / (window[3] - window[1]))
    return out, tuple(min(1.0, max(0.0, v)) for v in focus)


def background(shots: list[dict], by_key: dict, folder: Path, ffmpeg: str) -> Path:
    """קטע לכל shot: הלוח עם zoom איטי אל המוצר. שימוש חוזר באותה תמונה - קרוב יותר ובכיוון הפוך."""
    from src.content.video import COLOR_FLAGS, _run
    plates: dict = {}
    parts = []
    for i, shot in enumerate(shots):
        key = shot["image"]
        if key not in plates:
            plates[key] = plate(by_key[key], folder / f"{key}.plate.jpg")
        path, (fx, fy) = plates[key]
        # גבולות הקטעים מעוגלים לפריים, כדי שהסטייה לא תצטבר לאורך הריל
        frames = max(1, round(shot["end"] * FPS) - round(shot["start"] * FPS))
        base, grow = 1 + 0.12 * shot["use"], 0.10
        progress = f"on/{frames}" if shot["use"] % 2 == 0 else f"(1-on/{frames})"
        seg = folder / f"bg_{i}.mp4"
        _run([ffmpeg, "-y", "-v", "error", "-i", str(path), "-vf",
              f"scale={W * 2}:{H * 2},zoompan=z='{base:.2f}+{grow}*{progress}':x='(iw-iw/zoom)*{fx:.4f}':"
              f"y='(ih-ih/zoom)*{fy:.4f}':d={frames}:fps={FPS}:s={W}x{H},setsar=1,"
              "scale=out_range=tv:out_color_matrix=bt709,format=yuv420p",
              "-frames:v", str(frames), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", *COLOR_FLAGS,
              str(seg)])
        parts.append(seg)
    listing = folder / "bg.txt"
    listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    out = folder / "background.mp4"
    _run([ffmpeg, "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(out)])
    return out


# ---------- נועה ----------

def crop_top(face_top: float) -> int:
    """מאיזה פיקסל בקליפ (1080x1920) מתחיל החיתוך: קצת מעל הפנים."""
    return max(0, min(H - CROP_H, round(face_top * H) - HEAD_ROOM))


def face_on_screen(face: list[float]) -> list[int]:
    """מלבן הפנים של נועה (שברים מהקליפ, כמו ב-LibraryClip.face) בפיקסלים של הריל."""
    scale, y0 = NOA_H / CROP_H, crop_top(face[1])
    left = (W - NOA_W) // 2
    return [round(left + face[0] * W * scale), round(NOA_TOP + (face[1] * H - y0) * scale),
            round(left + face[2] * W * scale), round(NOA_TOP + (face[3] * H - y0) * scale)]


# סף הזהות של greenscreen (החלטת הבעלים 29.12.2026): הקליפים יצאו 0.743-0.748 מול 0.75 של הפתיחה
MIN_IDENTITY = 0.74


def talk_check(identity: float | None, closed: float | None, clip_seconds: float, voice_end: float,
               text: str = "", emotion: str = "", error: str = "") -> dict:
    """הקלט של approved.check_video על נועה המדברת: ok רק כשהזהות והעיניים נמדדו ועברו את הסף."""
    from src.avatar import eyes
    problems = [error] if error else []
    if identity is None or closed is None:
        problems.append("הזהות / העיניים לא נמדדו")
    else:
        if identity < MIN_IDENTITY:
            problems.append(f"זהות {identity:.3f} מתחת ל-{MIN_IDENTITY}")
        if closed > eyes.MAX_CLOSED_SHARE:
            problems.append(f"עיניים עצומות ב-{closed:.0%} מהפריימים")
    return {"ok": not problems, "error": "; ".join(problems), "text": text, "emotion": emotion,
            "full": True, "clip_seconds": float(clip_seconds or 0), "voice_end": float(voice_end or 0)}


# ---------- הרינדור ----------

def render(draft, out: Path, font: Path, ffmpeg: str = "ffmpeg", manifest: dict | None = None, *, noa: Path,
           face: list[float], voice: Path, words: list, total: float, music: Path | None = None,
           music_offset: float = 0.0, ocr=None, exclude_images: list[str] | None = None,
           image_hints: dict | None = None, layout: dict | None = None, session=None) -> Path:
    """הריל המורכב. אותה חתימה ואותו manifest כמו video.render_reel, כדי ש-visual_qa יוכל לרנדר שוב
    (בלי תמונה שסומנה, או עם פריסה מתוקנת). noa = הקליפ החתוך עם שקיפות (NOA_W x NOA_H)."""
    from src.content.captions import build_captions, tallest_caption
    from src.content.image_prep import prepare_images
    from src.content.video import (
        COLOR_FLAGS, _run, alpha_box, collect_media, find_tool, render_overlay, voice_mix_filter,
    )
    manifest = manifest if manifest is not None else {}
    layout, excluded = dict(layout or {}), set(exclude_images or [])
    ffmpeg = find_tool(ffmpeg)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="greenscreen_") as tmp:
        folder = Path(tmp)
        media = collect_media(draft, folder, session, use_video=False)
        images = {k: v for k, v in media.items()
                  if k.startswith("image_") and v.name != "background.jpg" and k not in excluded}
        infos = prepare_images(images, folder / "prep", ocr, image_hints) if images else []
        if not infos:
            raise VideoError("אין תמונות נקיות למוצר" + (f": הוצאו {', '.join(sorted(excluded))}" if excluded else ""))
        by_key = {i.key: i for i in infos}
        shots = plan(phrases(words), total, list(by_key))
        bg = background(shots, by_key, folder, ffmpeg)

        price_at = max(0.0, total - PRICE_SECONDS)
        layers: list[dict] = []
        price = render_overlay("", font, folder / "price.png", price=f"₪{draft.price_ils}",
                               caption_band=SAFE_BOTTOM - CAPTION_BOTTOM)     # מעל הראש של נועה
        captions = None
        if not layout.get("drop_text"):
            scale = float(layout.get("caption_scale") or 1.0)
            bottom = (SAFE_TOP + tallest_caption(words, font, scale) if layout.get("caption_position") == "top"
                      else CAPTION_BOTTOM)
            entries: list = []
            captions = build_captions(words, font, folder / "captions", total, bottom=bottom, scale=scale,
                                      until=price_at, entries_out=entries)
            layers += [{"kind": "caption", "start": round(a, 3), "end": round(b, 3), "box": list(box)}
                       for a, b, png in entries if (box := alpha_box(png))]
        layers.append({"kind": "price", "start": round(price_at, 3), "end": round(total, 3),
                       "box": list(alpha_box(price))})

        inputs = ["-i", str(bg)]
        inputs += (["-i", str(music)] if music
                   else ["-f", "lavfi", "-t", "1", "-i", "anullsrc=r=44100:cl=stereo"])
        inputs += ["-i", str(voice), "-i", str(noa), "-loop", "1", "-framerate", str(FPS), "-i", str(price)]
        graph = f"[0:v][3:v]overlay={(W - NOA_W) // 2}:{NOA_TOP}[v1];"
        if captions:
            inputs += ["-f", "concat", "-safe", "0", "-i", str(captions)]
            graph += "[5:v]format=rgba[cap];[v1][cap]overlay=0:0[v2];"
        else:
            graph += "[v1]null[v2];"
        graph += (f"[v2][4:v]overlay=0:0:enable='gte(t,{price_at:.3f})',format=yuv420p[v];"
                  + voice_mix_filter(music_offset, total, bool(music)))
        _run([ffmpeg, "-y", "-v", "error", *inputs, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
              "-t", f"{total:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
              *COLOR_FLAGS, "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)])

        manifest.update({
            "template_variant": "greenscreen", "vision_note": VISION_NOTE,
            "duration": round(total, 3), "layout": layout,
            "layers": sorted(layers, key=lambda layer: layer["start"]),
            # נועה על המסך כל הזמן, והתמונה מאחוריה - גם היא נבדקת (reel_qa.image_at)
            "intro": [0.0, round(total, 3)], "intro_faces": [face_on_screen(face)], "image_behind_face": True,
            "shots": [{k: v for k, v in s.items() if k != "use"} for s in shots],
            "image_spans": [{k: s[k] for k in ("start", "end", "image")} for s in shots],
            "image_flags": {k: {"blurry": i.blurry, "collage": i.collage,
                                "text_graphic": i.text_graphic if ocr else True} for k, i in by_key.items()}})
    return out


# ---------- הרינדור + כל הבדיקות ----------

def make(draft, out: Path, cfg: dict, talk: dict, *, noa: Path, face: list[float], voice: Path, words: list,
         total: float, music: Path | None = None, music_offset: float = 0.0, client=None,
         db: Path | None = None, work: Path) -> dict:
    """בדיקת תמונות המקור -> רינדור -> visual_qa על הקומפוזיציה -> החוקים של approved.md.
    מחזיר {"ok", "rules", "qa", "excluded", "logo_cropped", "shots"}; ok = כל החוקים עברו."""
    from src.content import video_check
    from src.content.runner import image_params, vet_product_images, visual_qa
    from src.lab import approved
    draft.template, draft.template_variant, draft.visual_qa = "greenscreen", "", {}
    font = Path(cfg["font_file"])
    hints: dict = {}
    excluded = vet_product_images(draft, cfg, client, hints, db)
    vcfg = {**video_check.CHECK_DEFAULTS, **(cfg.get("video_check") or {})}
    kwargs = {"noa": noa, "face": face, "voice": voice, "words": words, "total": total, "music": music,
              "music_offset": music_offset, "image_hints": hints, "exclude_images": sorted(excluded),
              **image_params(draft, cfg, db, vcfg)}      # OCR (התבנית אינה "images": בלי הסבב של הייצור)
    manifest: dict = {}
    render(draft, out, font, cfg["ffmpeg"], manifest=manifest, **kwargs)
    visual_qa(draft, out, manifest, kwargs, cfg, work, client, render=render)
    for row in draft.visual_qa.get("removed_images") or []:
        excluded[row["image"]] = row["issue"]
    rules = approved.check_video(manifest, draft.visual_qa, talk, words, font)
    return {"ok": approved.all_ok(rules), "rules": rules, "qa": draft.visual_qa, "excluded": excluded,
            "logo_cropped": sorted(k for k, h in hints.items() if h.get("logo") and k not in excluded),
            "shots": manifest.get("shots") or []}


def cutout(synced: Path, face_top: float, out: Path) -> Path:
    """נועה בלי הרקע: מהראש עד המותניים (CROP_H), מוקטן ל-NOA_W x NOA_H, alpha מ-MODNet, qtrle עם שקיפות."""
    import subprocess

    import numpy as np

    from src.lab.matting import Matter
    matter = Matter()
    ffmpeg = shutil.which("ffmpeg") or "ffmpeg"
    dec = subprocess.Popen([ffmpeg, "-v", "error", "-i", str(synced), "-vf",
                            f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                            f"crop={W}:{CROP_H}:0:{crop_top(face_top)},scale={NOA_W}:{NOA_H}",
                            "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    enc = subprocess.Popen([ffmpeg, "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba",
                            "-s", f"{NOA_W}x{NOA_H}", "-r", str(FPS), "-i", "-", "-c:v", "qtrle", str(out)],
                           stdin=subprocess.PIPE)
    size = NOA_W * NOA_H * 3
    count = 0
    while True:
        raw = dec.stdout.read(size)
        if len(raw) < size:
            break
        rgb = np.frombuffer(raw, dtype=np.uint8).reshape(NOA_H, NOA_W, 3)
        a = matter.alpha(rgb)
        # הקצה התחתון (החזה) נשאר אטום: הגוף נחתך בתחתית המסך, לא "מרחף"
        a[-40:] = np.maximum(a[-40:], np.linspace(0, 1, 40)[:, None] * (a[-41:-40] > 0.5))
        enc.stdin.write(np.dstack([rgb, (a * 255).astype(np.uint8)]).tobytes())
        count += 1
    dec.wait()
    enc.stdin.close()
    enc.wait()
    if not count or enc.returncode:
        raise RuntimeError("החיתוך של נועה נכשל (אין פריימים)")
    return out
