"""ניסוי greenscreen (מעבדה בלבד, feature/greenscreen - לא נכנס לייצור ולא ל-main).

לכל מוצר:
1. קליפ הנהיגה: talk_problem_1 (החלון מספריית "נועה מדברת") ב-ping-pong (קדימה-אחורה) עד אורך הקריינות.
2. lip-sync לכל הקריינות: sync-lipsync v2 pro (המודל של הייצור), sync_mode cut_off. התקרה נבדקת
   לפי יתרת fal לפני כל קריאה; לא נכנס בתקרה = LatentSync ($0.20) או דילוג.
3. בדיקות: זהות SFace מול noa_canonical, עיניים עצומות (Face Mesh V2), מדד סנכרון (מידע בלבד).
   בדיקה שלא יכולה לרוץ = עוצרים לפני קריאה בתשלום.
4. חיתוך של נועה מהרקע (MODNet, src/lab/matting.py) ב-~45% התחתונים של המסך.
5. הקומפוזיציה והבדיקות (src/lab/greenscreen.py), באותם חוקים כמו שאר התבניות: בדיקת תמונות המקור (כותרת
   שיווקית / אינפוגרפיקה / שרטוט מידות בחוץ, לוגו בשוליים נחתך), אותה תמונה לכל היותר 3 פעמים, רקע שממלא
   את המסך, visual_qa + Claude vision על הריל הסופי, וכל החוקים של approved.md. הכול עבר = ✅ בגלריה.
   קריאות ה-vision נספרות באותה תקרה (--cap), לפי הערכה לפני ועלות בפועל אחרי; לא נכנס בתקרה = ❌.
פלט: output/lab/greenscreen/<מוצר>/greenscreen.mp4 + frames.jpg, results.json, costs.txt.

python scripts/greenscreen_lab.py --run <ריצת lab עם img_beat> --source-run 20261220-225951 [--cap 4.5]
"""

from __future__ import annotations

import argparse
import json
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
FPS = 30
VISION_CALLS = 6                # תמונות המקור (+ שאלה חוזרת על לוגו) ועד 3 בדיקות של הריל (2 רינדורים חוזרים)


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


def percent(value: float | None) -> str:
    return "לא נמדד" if value is None else f"{value:.0%}"


def rule_failures(rules: list[dict] | None) -> list[str]:
    """החוקים שנכשלו, לתצוגה. ריק = הכול עבר; לא נבדק / חוק שחסר ברשימה = גם כישלון."""
    from src.lab.approved import RULES, SHORT
    if not rules:
        return ["החוקים לא נבדקו"]
    fails = [f"{SHORT.get(x['id'], x['id'])}: {x['reason']}" for x in rules if not x.get("ok")]
    missing = [SHORT[i] for i, _ in RULES if i not in {x["id"] for x in rules}]
    return fails + ([f"לא נבדק: {', '.join(missing)}"] if missing else [])


def gallery(results: dict, lab_run: Path, fal_total: float, cap: float) -> str:
    """שורה לכל מוצר: img_parallax | img_beat | greenscreen. ❌ כשמשהו חוסם (חוק של approved.md שנכשל, בדיקה
    שלא רצה, זהות / עיניים מתחת לסף). greenscreen שעבר את כל החוקים = ✅; ⚪ = וריאנטים להשוואה שעברו."""
    import html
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
            fails = rule_failures(v.get("rules"))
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
            fails = rule_failures(r.get("rules"))
            skipped = r.get("images") or {}
            logos = r.get("logo_cropped") or []
            sheet = frames_sheet(OUT / r["file"], OUT / pid / "greenscreen_frames.jpg")
            sync = "לא נמדד" if r.get("sync") is None else f"{r['sync']:.2f}"
            cost = f"${r.get('cost', 0):.3f}{'' if r.get('measured') else ' (הערכה)'}"
            cells.append(f'<div class="c"><h3>{"❌" if fails else "✅"} greenscreen</h3><video src="{r["file"]}" controls playsinline></video>'
                         f'<p>fal {cost} ({esc(r.get("model", ""))}) · {r.get("seconds", 0):.1f}s · '
                         f'{r.get("phrases", 0)} משפטים · שיר {esc(r.get("music") or "—")}</p>'
                         f'<p>זהות {idn.get("median", 0):.3f}/{idn.get("min", 0):.3f} · עצומות {percent(r.get("closed"))}'
                         f' · סנכרון {sync} (מידע בלבד)</p>'
                         + (f'<p class="n">תמונות שלא נכנסו: {esc(", ".join(f"{k} ({d})" for k, d in skipped.items()))}</p>'
                            if skipped else "")
                         + (f'<p class="n">לוגו בשוליים נחתך: {esc(", ".join(logos))}</p>' if logos else "")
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
<p>ריצת lab: {esc(lab_run.name)} (--reuse --no-talk: אותה קריינות ותסריט). fal + Claude vision בניסוי: ${fal_total:.3f} (תקרה ${cap:g}).
❌ = משהו חוסם (כולל "בלי נועה מדברת" ב---no-talk ובדיקות שלא רצו); ✅ / ⚪ = כל החוקים עברו. מדד הסנכרון הוא מידע בלבד.
אפקטי הסאונד: נוצרו ב-ffmpeg, CC0 (output/lab/sfx/LICENSE.txt).</p>
{''.join(rows)}</body></html>"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source-run", default="20261220-225951", help="הריצה עם draft.json / voice.mp3")
    ap.add_argument("--products", default="1005009123478507,1005009981464219,1005012814760678")
    ap.add_argument("--lab-run", required=True, help="ריצת ה-lab עם img_parallax + img_beat לאותם מוצרים")
    ap.add_argument("--cap", type=float, default=4.5)
    ap.add_argument("--reel-cap", type=float, default=1.5, help="תקרת lip-sync לריל (כמו בייצור)")
    args = ap.parse_args()

    from src.avatar import eyes, landmarks
    from src.avatar.fal import AvatarError, FalAvatar, _duration
    from src.avatar.identity import FaceMatcher, probe_seconds
    from src.avatar.mouth import available, sync_score
    from src.avatar.talk import load_library
    from src.content.runner import CONTENT_DEFAULTS
    from src.content.video import VideoError
    from src.content.writer import make_client
    from src.core import noa_identity
    from src.core.settings import get_content_credentials, load_config, load_dotenv
    from src.finance.ledger import CostLedger, set_ledger
    from src.lab.greenscreen import cutout, make, phrases, talk_check
    from src.lab.matting import MattingError, ensure_model
    from src.lab.runner import draft_from_state
    from src.lab.style import load_lab
    from src.voice.base import load_words
    load_dotenv(ROOT / ".env")     # קריאה בלבד
    credentials = get_content_credentials()
    key = credentials.get("fal_key", "")
    if not key or not credentials.get("anthropic_api_key"):
        print("חסר FAL_KEY / NOA_ANTHROPIC_KEY (בלי Claude vision הריל לא יכול לעבור)")
        return 1
    config = load_config(ROOT / "settings.yaml")
    cfg = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
    cfg["font_file"] = str(ROOT / cfg["font_file"])
    lab_db = ROOT / "output/lab/lab.db"
    client = make_client(credentials["anthropic_api_key"])
    ledger = CostLedger(lab_db, (config.get("finance") or {}).get("prices"))
    set_ledger(ledger)             # עלות ה-vision בפועל, מה-usage
    vision_estimate = VISION_CALLS * float(load_lab(ROOT / "lab.yaml")["estimates"]["vision_per_video"])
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
            if est > args.reel_cap:
                r["error"] = f"דולג - הערכה ${est:.2f} מעל התקרה לריל ${args.reel_cap:g}"
                print(r["error"])
                save()
                continue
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
            r["closed"] = round(sum(f.closed for f in frames) / len(frames), 3) if frames else None   # None = לא נמדד
            r["identity"] = identity(synced, matcher, work / "id")
            try:
                r["sync"] = sync_score(synced, voice)
            except Exception:   # noqa: BLE001
                r["sync"] = None
            print(f"  זהות {r['identity']['median']:.3f}/{r['identity']['min']:.3f} · עצומות {percent(r['closed'])} · "
                  f"סנכרון {r['sync']}")
            save()
        beat = lab_video(ROOT / "output/lab" / args.lab_run, pid, "img_beat")
        for old in ("error", "file", "rules"):      # תוצאה של ריצה קודמת לא נשארת ליד בדיקה חדשה
            r.pop(old, None)
        if not spend.can(vision_estimate):
            r["error"] = f"דולג - בדיקת ה-vision (~${vision_estimate:.2f}) לא נכנסת בתקרה ${args.cap:g}"
            print(f"  {r['error']}")
            save()
            continue
        starts = phrases(words)
        r["phrases"] = len(starts)
        noa = cutout(synced, clip.face[1], work / "noa.mov")
        music = Path(beat["music"]) if beat.get("music") else None     # אותו שיר ו-offset כמו img_beat
        music = music if music and music.exists() else None
        r["music"], r["music_offset"] = (music.name if music else ""), float(beat.get("music_offset") or 0)
        opening = " ".join(w.text for w in words if len(starts) < 2 or w.start < starts[1])
        talk = talk_check(r["identity"].get("median"), r.get("closed"), probe_seconds(synced), words[-1].end,
                          text=opening, emotion=CLIP_NAME)
        out = pdir / "greenscreen.mp4"
        spent = sum(usd for _, usd in ledger.totals.values())
        try:
            made = make(draft_from_state(draft), out, cfg, talk, noa=noa, face=clip.face, voice=voice, words=words,
                        total=total, music=music, music_offset=r["music_offset"], client=client, db=lab_db, work=work)
        except (VideoError, OSError) as exc:
            r["error"] = f"הרינדור נכשל: {str(exc)[:200]}"
            print(f"  {r['error']}")
            continue
        finally:
            spend.add(sum(usd for _, usd in ledger.totals.values()) - spent, f"{pid} Claude vision", True)
            save()
        r.update({"file": f"{pid}/greenscreen.mp4", "rules": made["rules"], "images": made["excluded"],
                  "logo_cropped": made["logo_cropped"], "shots": made["shots"], "ok": made["ok"]})
        print("  " + ("✅ כל החוקים עברו" if made["ok"] else "❌ " + "; ".join(rule_failures(made["rules"]))))
        print(f"  {out}")
        save()

    (OUT / "index.html").write_text(gallery(results, ROOT / "output/lab" / args.lab_run, spend.total, args.cap),
                                    encoding="utf-8")
    print(f"גלריה: {OUT / 'index.html'}")
    end_balance = spend.balance()
    (OUT / "costs.txt").write_text("\n".join([*spend.lines, f"סה\"כ ${spend.total:.3f} (תקרה ${args.cap:g})",
                                              f"יתרה: ${start_balance or 0:.2f} -> ${end_balance or 0:.2f}"]) + "\n",
                                   encoding="utf-8")
    print(f"\nסה\"כ ${spend.total:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
