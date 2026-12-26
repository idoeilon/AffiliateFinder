"""ניסוי greenscreen (מעבדה בלבד, feature/greenscreen - לא נכנס לייצור ולא ל-main).

לכל מוצר:
1. קליפ הנהיגה: talk_problem_1 (החלון מספריית "נועה מדברת") ב-ping-pong (קדימה-אחורה) עד אורך הקריינות.
2. lip-sync לכל הקריינות: sync-lipsync v2 pro (המודל של הייצור), sync_mode cut_off. התקרה נבדקת
   לפי יתרת fal לפני כל קריאה; לא נכנס בתקרה = LatentSync ($0.20) או דילוג.
3. בדיקות: זהות SFace מול noa_canonical, עיניים עצומות (Face Mesh V2), מדד סנכרון (מידע בלבד).
   בדיקה שלא יכולה לרוץ = עוצרים לפני קריאה בתשלום.
4. חיתוך של נועה מהרקע (MODNet, src/lab/matting.py) ב-~45% התחתונים של המסך.
5. מאחוריה: תמונות המוצר (בלי מה שה-vision פסל בריצת ה-lab), תמונה חדשה בכל גבול משפט בקריינות,
   על רקע מטושטש של אותה תמונה; כתוביות מעל הראש שלה; כרטיס מחיר ב-2.5s האחרונות; קול + אותו שיר.
פלט: output/lab/greenscreen/<מוצר>/greenscreen.mp4 + frames.jpg, results.json, costs.txt.

python scripts/greenscreen_lab.py --run <ריצת lab עם img_beat> --source-run 20261220-225951 [--cap 4.5]
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.talk_library_v2 import Spend, identity  # noqa: E402

OUT = ROOT / "output/lab/greenscreen"
CLIP_NAME = "problem_1"
SYNC_MODEL, SYNC_PER_S = "fal-ai/sync-lipsync/v2/pro", 0.0833
LATENT_MODEL, LATENT_PRICE = "fal-ai/latentsync", 0.20
W, H, FPS = 1080, 1920, 30
NOA_H = 864                    # ~45% מהגובה
NOA_TOP = H - NOA_H
CROP_H = 1300                  # מהקליפ: מהראש עד המותניים, מוקטן לגובה NOA_H
NOA_W = round(W * NOA_H / CROP_H / 2) * 2
IMAGE_AREA = 980               # אזור התמונה למעלה (contain), מעליו ומסביבו רקע מטושטש
CAPTION_BOTTOM = 1110          # תחתית הכתוביות: מעל הראש של נועה
PRICE_SECONDS = 2.5


def run(cmd: list[str]) -> None:
    subprocess.run(cmd, check=True, capture_output=True)


def pingpong(src: Path, seconds: float, out: Path) -> Path:
    """קדימה-אחורה בלולאה עד seconds (בלי קפיצה בחיבור)."""
    once = out.with_name("pingpong_once.mp4")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-filter_complex",
         f"[0:v]fps={FPS},split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]", "-map", "[v]", "-an",
         "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(once)])
    run(["ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", str(once), "-t", f"{seconds:.3f}", "-an",
         "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(out)])
    return out


def phrases(words: list, min_seconds: float = 1.0) -> list[float]:
    """זמני ההתחלה של המשפטים: אחרי פיסוק או הפסקה של 0.28s+. משפט קצר משנייה מתחבר לבא."""
    starts = [0.0]
    for a, b in zip(words, words[1:]):
        if re.search(r"[.,!?:;…]$", a.text.strip()) or b.start - a.end >= 0.28:
            if b.start - starts[-1] >= min_seconds:
                starts.append(round(b.start, 3))
    return starts


def background(images: list[Path], starts: list[float], total: float, work: Path) -> Path:
    """קטע לכל משפט: התמונה (contain באזור העליון, zoom איטי) על רקע מטושטש שלה."""
    parts = []
    edges = [*starts, total]
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        img = images[i % len(images)]
        d = max(0.2, b - a)
        frames = round(d * FPS)
        seg = work / f"bg_{i}.mp4"
        graph = (f"[0:v]split[s1][s2];"
                 f"[s1]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=30:2,"
                 f"eq=brightness=-0.08[bg];"
                 f"[s2]scale={W * 2}:{IMAGE_AREA * 2}:force_original_aspect_ratio=decrease,"
                 f"zoompan=z='1+0.0009*on':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d={frames}:fps={FPS}:"
                 f"s={W}x{IMAGE_AREA}[fg];"
                 f"[bg][fg]overlay=0:20,format=yuv420p[v]")
        run(["ffmpeg", "-y", "-v", "error", "-loop", "1", "-framerate", str(FPS), "-t", f"{d:.3f}", "-i", str(img),
             "-filter_complex", graph, "-map", "[v]", "-frames:v", str(frames), "-r", str(FPS),
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(seg)])
        parts.append(seg)
    lst = work / "bg.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
    out = work / "background.mp4"
    run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(out)])
    return out


def cutout(synced: Path, face_top: float, out: Path) -> Path:
    """נועה בלי הרקע: מהראש עד המותניים (CROP_H), מוקטן ל-NOA_W x NOA_H, alpha מ-MODNet, qtrle עם שקיפות."""
    import numpy as np
    from src.lab.matting import Matter
    matter = Matter()
    y0 = max(0, min(H - CROP_H, round(face_top * H) - 90))
    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-i", str(synced), "-vf",
                            f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                            f"crop={W}:{CROP_H}:0:{y0},scale={NOA_W}:{NOA_H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                           stdout=subprocess.PIPE)
    enc = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{NOA_W}x{NOA_H}",
                            "-r", str(FPS), "-i", "-", "-c:v", "qtrle", str(out)], stdin=subprocess.PIPE)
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


def compose(bg: Path, noa: Path, voice: Path, music: Path | None, music_offset: float, words: list,
            price: int, total: float, font: Path, work: Path, out: Path) -> Path:
    from src.content.captions import build_captions
    from src.content.video import render_overlay, voice_mix_filter
    cap_list = build_captions(words, font, work / "captions", total, bottom=CAPTION_BOTTOM,
                              until=total - PRICE_SECONDS)
    price_png = render_overlay("", font, work / "price.png", price=f"₪{price}")
    inputs = ["-i", str(bg)]
    music_in = ["-i", str(music)] if music else ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anullsrc=r=44100:cl=stereo"]
    inputs += [*music_in, "-i", str(voice), "-i", str(noa), "-f", "concat", "-safe", "0", "-i", str(cap_list),
               "-loop", "1", "-i", str(price_png)]
    audio = voice_mix_filter(music_offset, total, bool(music))
    graph = (f"[0:v][3:v]overlay={(W - NOA_W) // 2}:{NOA_TOP}:shortest=0[v1];[4:v]format=rgba[cap];[v1][cap]overlay=0:0[v2];"
             f"[v2][5:v]overlay=0:0:enable='gte(t,{total - PRICE_SECONDS:.2f})',format=yuv420p[v];{audio}")
    run(["ffmpeg", "-y", "-v", "error", *inputs, "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
         "-t", f"{total:.3f}", "-r", str(FPS), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
         "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(out)])
    return out


def vet(path: Path, lab_db: Path) -> str:
    """ההחלטה של ה-vision מריצת ה-lab (cache לפי hash של התמונה): ok / סיבת פסילה / "" = לא נבדקה."""
    import sqlite3
    from src.content.reel_qa import _box01, croppable_logo, image_hash
    try:
        with sqlite3.connect(lab_db) as conn:
            row = conn.execute("SELECT row FROM image_vets WHERE image_hash = ?", (image_hash(path),)).fetchone()
    except sqlite3.Error:
        return ""
    if not row:
        return ""
    data = json.loads(row[0])
    issue = str(data.get("issue") or "")
    if issue == "ok" and _box01(data.get("logo_box")):
        issue = "logo"
    if issue == "logo" and croppable_logo(data.get("logo_box")):
        return "crop:" + json.dumps(_box01(data.get("logo_box")))   # כמו במעבדה: חותכים את הפס, לא פוסלים
    return issue


def product_images(draft: dict, lab_db: Path, work: Path) -> tuple[list[Path], dict[str, str]]:
    """התמונות שה-vision אישר (ok), מאותה הורדה כמו המעבדה (collect_media - אותו hash כמו ב-cache).
    מחזיר גם {תמונה: החלטה}; "לא נבדקה" = לא נכנסת (בדיקה שלא רצה = לא עובר)."""
    from src.content.video import collect_media
    from src.lab.runner import draft_from_state
    (work / "media").mkdir(parents=True, exist_ok=True)
    media = collect_media(draft_from_state(draft), work / "media", use_video=False)
    images = {k: v for k, v in media.items() if k.startswith("image_") and v.name != "background.jpg"}
    # אותה החלטה כמו במעבדה: reel_qa.vet_images על ה-cache (בלי client - בלי קריאה חדשה).
    # שם: לוגו חלק / בדיקה דטרמיניסטית שלא מסכימה = לא נפסל, ואם כל התמונות מסומנות - לא פוסלים אף אחת.
    from src.content import reel_qa
    from src.content.reel_qa import QA_DEFAULTS
    ordered = sorted(images.items(), key=lambda kv: int(kv[0].split("_")[1]))
    decisions = {key: ("" if vet(path, lab_db) else "לא נבדקה") for key, path in ordered}
    checked = {key: path for key, path in ordered if not decisions[key]}
    hints: dict = {}
    flagged = reel_qa.vet_images(None, checked, draft.get("short_name") or "", dict(QA_DEFAULTS), hints, lab_db)
    found = []
    for key, path in checked.items():
        if key in flagged:
            decisions[key] = flagged[key]
            continue
        decisions[key] = "ok"
        logo = (hints.get(key) or {}).get("logo")
        if logo:   # לוגו קטן בשוליים: חותכים את הפס, כמו במעבדה
            from PIL import Image
            from src.content.image_prep import logo_strip
            with Image.open(path) as img:
                cropped = img.convert("RGB").crop(logo_strip(img.size, tuple(logo)))
            path = work / f"{key}.nologo.jpg"
            cropped.save(path, "JPEG", quality=92)
            decisions[key] = "ok (לוגו בשוליים נחתך)"
        found.append(path)
    if checked and not flagged and any(vet(p, lab_db) not in ("ok", "") and not vet(p, lab_db).startswith("crop:")
                                       for p in checked.values()):
        decisions["_note"] = "ok: כל התמונות סומנו ב-vision, ולכן (כמו במעבדה) אף אחת לא נפסלה"
    return found, decisions


def lab_video(run_dir: Path, pid: str, variant: str) -> dict:
    """הרשומה של וריאנט מריצת ה-lab (<מוצר>/<וריאנט>.json): קובץ, חוקים, שיר ו-offset."""
    path = run_dir / pid / f"{variant}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def frames_sheet(video: Path, out: Path) -> Path | None:
    try:
        run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vf",
             "fps=1/2.5,scale=270:480,tile=6x1", "-frames:v", "1", str(out)])
        return out
    except subprocess.CalledProcessError:
        return None


def gallery(results: dict, lab_run: Path, fal_total: float, cap: float) -> str:
    """שורה לכל מוצר: img_parallax | img_beat | greenscreen. ❌ כשמשהו חוסם (חוק שנכשל, בדיקה שלא רצה,
    זהות / עיניים מתחת לסף); ⚪ = הבדיקות עברו, ההחלטה בעיניים של הבעלים. עלות fal לכל ריל."""
    import html
    from src.avatar import eyes
    from src.lab.approved import SHORT
    esc = html.escape
    rows = []
    for pid, r in results.items():
        cells = []
        for variant, label in (("img_parallax", "תמונות · parallax"), ("img_beat", "על הביט + callout + sfx")):
            v = lab_video(lab_run, pid, variant)
            if not v.get("file"):
                cells.append(f'<div class="c"><h3>❌ {label}</h3><p>{esc(v.get("error", "לא נמצא בריצה"))}</p></div>')
                continue
            target = OUT / pid / f"{variant}.mp4"
            shutil.copyfile(lab_run / v["file"], target)
            fails = [f"{SHORT.get(x['id'], x['id'])}: {x['reason']}" for x in v.get("rules") or [] if not x.get("ok")]
            if not v.get("rules"):
                fails = ["החוקים לא נבדקו"]
            notes = " · ".join(x for x in (v.get("beat"), v.get("sfx")) if x)
            cells.append(f'<div class="c"><h3>{"❌" if fails else "⚪"} {label}</h3>'
                         f'<video src="{pid}/{variant}.mp4" controls playsinline></video>'
                         f'<p>fal $0.000 · {v.get("seconds", 0):.1f}s</p>'
                         + (f'<p class="n">{esc(notes)}</p>' if notes else "")
                         + "".join(f'<p class="b">{esc(f)}</p>' for f in fails) + "</div>")
        if r.get("error") or not r.get("file"):
            cells.append(f'<div class="c"><h3>❌ greenscreen</h3><p>{esc(r.get("error", "לא נוצר"))}</p></div>')
        else:
            idn = r.get("identity") or {}
            fails = []
            if idn.get("median", 0) < eyes.MIN_IDENTITY:
                fails.append(f"זהות {idn.get('median', 0):.2f} מתחת ל-{eyes.MIN_IDENTITY}")
            if r.get("closed", 1) > eyes.MAX_CLOSED_SHARE:
                fails.append(f"עיניים עצומות ב-{r.get('closed', 0):.0%} מהפריימים")
            # החוקים של המעבדה (vision, כתוביות, פה סגור) לא רצים על הקומפוזיציה הזו - בדיקה שלא רצה = ❌
            fails.append("הבדיקה הוויזואלית והחוקים של approved.md לא רצו על greenscreen")
            skipped = {k: d for k, d in (r.get("images") or {}).items() if k != "_note" and not d.startswith("ok")}
            if (r.get("images") or {}).get("_note"):
                fails.append("כל התמונות סומנו ב-vision (לוגו) ולא נפסלו - כמו במעבדה; בלי בדיקה אחרי הרינדור")
            sheet = frames_sheet(OUT / r["file"], OUT / pid / "greenscreen_frames.jpg")
            sync = "לא נמדד" if r.get("sync") is None else f"{r['sync']:.2f}"
            cost = f"${r.get('cost', 0):.3f}{'' if r.get('measured') else ' (הערכה)'}"
            cells.append(f'<div class="c"><h3>❌ greenscreen</h3><video src="{r["file"]}" controls playsinline></video>'
                         f'<p>fal {cost} ({esc(r.get("model", ""))}) · {r.get("seconds", 0):.1f}s · '
                         f'{r.get("phrases", 0)} משפטים · שיר {esc(r.get("music") or "—")}</p>'
                         f'<p>זהות {idn.get("median", 0):.2f}/{idn.get("min", 0):.2f} · עצומות {r.get("closed", 0):.0%}'
                         f' · סנכרון {sync} (מידע בלבד)</p>'
                         + (f'<p class="n">תמונות שלא נכנסו: {esc(", ".join(f"{k} ({d})" for k, d in skipped.items()))}</p>'
                            if skipped else "")
                         + (f'<img src="{pid}/greenscreen_frames.jpg" alt="">' if sheet else "")
                         + "".join(f'<p class="b">{esc(f)}</p>' for f in fails) + "</div>")
        rows.append(f'<h2>{esc(r.get("name", pid))} · {pid}</h2><div class="g">{"".join(cells)}</div>')
    return f"""<!DOCTYPE html><html lang="he" dir="rtl"><head><meta charset="utf-8">
<title>greenscreen מול img_beat מול img_parallax</title><style>
body{{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:20px}}
.g{{display:flex;gap:14px;flex-wrap:wrap}}.c{{background:#1d1d1d;padding:10px;border-radius:10px;width:300px}}
video,img{{width:100%;border-radius:8px}}.b{{color:#ff8a80;font-size:13px}}.n{{color:#9ecbff;font-size:13px}}
h3{{font-size:15px;margin:4px 0}}</style></head><body>
<h1>greenscreen מול img_beat מול img_parallax (מעבדה בלבד)</h1>
<p>ריצת lab: {esc(lab_run.name)} (--reuse --no-talk: אותה קריינות ותסריט). fal בניסוי: ${fal_total:.3f} (תקרה ${cap:g}).
❌ = משהו חוסם (כולל "בלי נועה מדברת" ב---no-talk ובדיקות שלא רצו); ⚪ = הבדיקות עברו. מדד הסנכרון הוא מידע בלבד.
אפקטי הסאונד: נוצרו ב-ffmpeg, CC0 (output/lab/sfx/LICENSE.txt).</p>
{''.join(rows)}</body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-run", default="20261220-225951", help="הריצה עם draft.json / voice.mp3")
    ap.add_argument("--products", default="1005009123478507,1005009981464219,1005012814760678")
    ap.add_argument("--lab-run", required=True, help="ריצת ה-lab עם img_parallax + img_beat לאותם מוצרים")
    ap.add_argument("--cap", type=float, default=4.5)
    args = ap.parse_args()

    from src.avatar import eyes, landmarks
    from src.avatar.fal import AvatarError, FalAvatar, _duration
    from src.avatar.identity import FaceMatcher, probe_seconds
    from src.avatar.mouth import available, sync_score
    from src.avatar.talk import load_library
    from src.core import noa_identity
    from src.core.settings import get_content_credentials, load_dotenv
    from src.lab.matting import MattingError, ensure_model
    from src.voice.base import load_words
    load_dotenv(ROOT / ".env")     # קריאה בלבד
    key = get_content_credentials().get("fal_key", "")
    if not key:
        print("חסר FAL_KEY")
        return 1
    canonical = ROOT / "assets/avatar/noa_canonical.png"
    try:                           # כל הבדיקות והחיתוך חייבים לעבוד - לפני כל קריאה בתשלום
        mesh = landmarks.load()
        matcher = FaceMatcher(canonical)
        ensure_model()
        if not available():
            raise RuntimeError("מדד הסנכרון לא זמין")
    except (landmarks.LandmarkError, MattingError, Exception) as exc:   # noqa: BLE001
        print(f"בדיקה לא יכולה לרוץ ({type(exc).__name__}: {str(exc)[:150]}) - עוצרים")
        return 2
    clip = next(c for c in load_library(noa_identity.talk_library()) if c.name == CLIP_NAME)
    font = ROOT / "assets/fonts/Heebo.ttf"      # כמו font_file ב-settings.yaml
    fal = FalAvatar(key, {"image_path": str(canonical), "timeout_seconds": 900, "poll_seconds": 5}, OUT / "work")
    spend = Spend(args.cap, key)
    start_balance = spend.balance()
    print(f"יתרת fal בהתחלה: ${start_balance or 0:.2f} · תקרה ${args.cap:g}")
    state = OUT / "results.json"
    OUT.mkdir(parents=True, exist_ok=True)
    results: dict = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}

    def save() -> None:
        state.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    for pid in [p.strip() for p in args.products.split(",") if p.strip()]:
        src = ROOT / "output/lab" / args.source_run / pid
        pdir = OUT / pid
        work = pdir / "work"
        work.mkdir(parents=True, exist_ok=True)
        r = results.setdefault(pid, {})
        draft = json.loads((src / "draft.json").read_text(encoding="utf-8"))
        voice = src / "voice.mp3"
        words = load_words(voice)
        total = round(float(draft.get("voice_seconds") or words[-1].end) + 1.2, 3)
        r.update({"name": draft.get("short_name", pid), "seconds": total})
        print(f"\n{pid} · {r['name']} · {total:.1f}s")
        synced = pdir / "noa_synced.mp4"
        if not synced.exists():
            drive = pingpong(clip.path, total, work / "drive.mp4")
            billed = int(total) + (0 if total == int(total) else 1)
            est = billed * SYNC_PER_S * 1.03
            model, extra = SYNC_MODEL, {"sync_mode": "cut_off"}
            if not spend.can(est):
                if spend.can(LATENT_PRICE):
                    model, extra, est = LATENT_MODEL, {}, LATENT_PRICE
                    r["note"] = "sync v2 pro לא נכנס בתקרה - LatentSync"
                else:
                    r["error"] = f"דולג - תקרה ${args.cap:g} (הוצאו ${spend.total:.2f})"
                    print(r["error"])
                    save()
                    continue
            try:
                before = spend.balance()
                print(f"  lip-sync: {model} (הערכה ${est:.2f})")
                result = fal.run(model, {"video_url": fal.upload(drive), "audio_url": fal.upload(voice), **extra})
                fal.save_video(result, synced)
                cost, measured = spend.charged(before, est)
                spend.add(cost, f"{pid} {model}", measured)
                r.update({"model": model, "cost": cost, "measured": measured, "billed": _duration(result)})
            except AvatarError as exc:
                r["error"] = f"lip-sync נכשל: {str(exc)[:200]}"
                print(f"  {r['error']}")
                save()
                continue
            save()
        else:
            print("  lip-sync: כבר קיים (בלי הוצאה)")
        if "identity" not in r:
            frames, _ = eyes.measure(synced, mesh)
            r["closed"] = round(sum(f.closed for f in frames) / max(len(frames), 1), 3)
            r["identity"] = identity(synced, matcher, work / "id")
            try:
                r["sync"] = sync_score(synced, voice)
            except Exception:   # noqa: BLE001
                r["sync"] = None
            print(f"  זהות {r['identity']['median']:.2f}/{r['identity']['min']:.2f} · עצומות {r['closed']:.0%} · "
                  f"סנכרון {r['sync']}")
            save()
        beat = lab_video(ROOT / "output/lab" / args.lab_run, pid, "img_beat")
        images, r["images"] = product_images(draft, ROOT / "output/lab/lab.db", work)
        if not images:
            r["error"] = "אין תמונות שה-vision אישר"
            save()
            continue
        starts = phrases(words)
        r["phrases"] = len(starts)
        noa = cutout(synced, clip.face[1], work / "noa.mov")
        bg = background(images, starts, total, work)
        music = Path(beat["music"]) if beat.get("music") else None     # אותו שיר ו-offset כמו img_beat
        r["music"], r["music_offset"] = (music.name if music else ""), float(beat.get("music_offset") or 0)
        out = compose(bg, noa, voice, music if music and music.exists() else None, r["music_offset"],
                      words, int(draft.get("price_ils") or 0), total, font, work, pdir / "greenscreen.mp4")
        r["file"] = f"{pid}/greenscreen.mp4"
        r["render_ok"] = True
        print(f"  ✔ {out}")
        save()

    (OUT / "index.html").write_text(gallery(results, ROOT / "output/lab" / args.lab_run, spend.total, args.cap),
                                    encoding="utf-8")
    print(f"גלריה: {OUT / 'index.html'}")
    end_balance = spend.balance()
    (OUT / "costs.txt").write_text("\n".join([*spend.lines, f"סה\"כ ${spend.total:.3f} (תקרה ${args.cap:g})",
                                              f"יתרה: ${start_balance or 0:.2f} -> ${end_balance or 0:.2f}"]) + "\n",
                                   encoding="utf-8")
    print(f"\nסה\"כ fal ${spend.total:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
