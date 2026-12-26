"""ניסוי (מעבדה בלבד, לא בפייפליין): LatentSync מול sync-lipsync v2 pro על אותו hook ואותו קליפ.

הקליפ: talk_problem_1 מספריית "נועה מדברת" (כמו בייצור). ה-hook: משפט הפתיחה מהקריינות של המוצר,
חתוך כמו ב-src/avatar/talk.py (הכי ארוך שנכנס באורך הקליפ פחות 0.2s).
לכל גרסה: זהות SFace מול noa_canonical (חציון / מינימום), עיניים עצומות (Face Mesh V2), מדד סנכרון
פה-קול (מידע בלבד - ההחלטה בעיניים של הבעלים), עלות לפי ירידת יתרת fal.
פלט: output/lab/lipsync_compare/<מוצר>/ (index.html עם הסרטונים זה ליד זה, results.json, costs.txt).
בדיקה שלא יכולה לרוץ (Face Mesh / SFace) = עוצרים לפני קריאה בתשלום, אף פעם לא "עבר".

python scripts/lipsync_compare.py [--product 1005008248056658] [--run 20261220-230000] [--cap 0.6]
"""

from __future__ import annotations

import argparse
import html
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.talk_library_v2 import Spend, identity  # noqa: E402
from src.avatar import eyes, landmarks  # noqa: E402
from src.avatar.fal import AvatarError, FalAvatar, _duration, cut_audio, opening_line  # noqa: E402
from src.avatar.identity import FaceMatcher, probe_seconds  # noqa: E402
from src.avatar.landmarks import LandmarkError  # noqa: E402
from src.avatar.talk import load_library  # noqa: E402
from src.core import noa_identity  # noqa: E402

CANONICAL = ROOT / "assets/avatar/noa_canonical.png"
CLIP_NAME = "problem_1"
# (שם, מודל, הערכת מחיר לפני הקריאה, payload נוסף)
MODELS = [
    ("sync_v2_pro", "fal-ai/sync-lipsync/v2/pro", lambda s: 0.0855 * (int(s) + 1), {"sync_mode": "cut_off"}),
    ("latentsync", "fal-ai/latentsync", lambda s: 0.20, {}),   # $0.20 לסרטון עד 40s
]
LABELS = {"sync_v2_pro": "sync-lipsync v2 pro (הייצור)", "latentsync": "LatentSync"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", default="1005008248056658")
    ap.add_argument("--run", default="20261220-230000")
    ap.add_argument("--cap", type=float, default=0.6)
    args = ap.parse_args()

    from src.core.settings import get_content_credentials, load_dotenv
    from src.voice.base import load_words
    load_dotenv(ROOT / ".env")     # קריאה בלבד
    key = get_content_credentials().get("fal_key", "")
    if not key:
        print("חסר FAL_KEY")
        return 1
    try:                           # כל הבדיקות חייבות לרוץ - לפני כל קריאה בתשלום
        mesh = landmarks.load()
        matcher = FaceMatcher(CANONICAL)
    except (LandmarkError, Exception) as exc:   # noqa: BLE001
        print(f"בדיקה לא יכולה לרוץ ({type(exc).__name__}: {str(exc)[:150]}) - עוצרים")
        return 2
    from src.avatar.mouth import available, sync_score
    if not available():
        print("מדד הסנכרון לא זמין - עוצרים")
        return 2

    clip = next(c for c in load_library(noa_identity.talk_library()) if c.name == CLIP_NAME)
    voice = ROOT / "output/lab" / args.run / args.product / "voice.mp3"
    out = ROOT / "output/lab/lipsync_compare" / args.product
    work = out / "work"
    work.mkdir(parents=True, exist_ok=True)
    hook, seconds = opening_line(load_words(voice), (clip.seconds or 4.0) - 0.2)
    audio = cut_audio(voice, seconds, work / "hook.mp3")
    shutil.copyfile(clip.path, out / "source_problem_1.mp4")
    print(f"hook: \"{hook}\" ({seconds:.2f}s) · קליפ {clip.name} ({clip.seconds}s)")

    fal = FalAvatar(key, {"image_path": str(CANONICAL), "timeout_seconds": 900, "poll_seconds": 5}, work)
    spend = Spend(args.cap, key)
    start_balance = spend.balance()
    print(f"יתרת fal בהתחלה: ${start_balance or 0:.2f}")
    state = out / "results.json"
    results: dict = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    results["_hook"] = {"text": hook, "seconds": round(seconds, 3), "clip": clip.name, "product": args.product}

    def measure(video: Path, name: str) -> dict:
        frames, fps = eyes.measure(video, mesh)
        closed = sum(f.closed for f in frames) / max(len(frames), 1)
        return {"identity": identity(video, matcher, work / f"id_{name}"), "closed": round(closed, 3),
                "sync": sync_score(video, audio), "seconds": round(probe_seconds(video), 3)}

    if "source" not in results:
        results["source"] = measure(clip.path, "source")
    urls = None
    for name, model, estimate, extra in MODELS:
        target = out / f"{name}.mp4"
        if target.exists() and results.get(name, {}).get("file"):
            print(f"{name}: כבר קיים, מדלגים (בלי הוצאה)")
            continue
        est = estimate(seconds)
        if not spend.can(est):
            results[name] = {"error": f"דולג - תקרה ${args.cap:g} (הוצאו ${spend.total:.2f}, צריך ~${est:.2f})"}
            print(results[name]["error"])
            continue
        try:
            urls = urls or {"video_url": fal.upload(clip.path), "audio_url": fal.upload(audio)}
            before = spend.balance()
            print(f"{name}: {model} (הערכה ${est:.2f})")
            result = fal.run(model, {**urls, **extra})
            fal.save_video(result, target)
            cost, measured = spend.charged(before, est)
            spend.add(cost, f"{name} ({model})", measured)
            results[name] = {"model": model, "file": target.name, "cost": cost, "measured": measured,
                             "billed_seconds": _duration(result), **measure(target, name)}
        except AvatarError as exc:
            results[name] = {"model": model, "error": str(exc)[:300]}
            print(f"  נכשל: {exc}")
        state.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    state.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    end_balance = spend.balance()
    (out / "costs.txt").write_text(
        "\n".join([f"hook: {hook} ({seconds:.2f}s)", *spend.lines, f"סה\"כ ${spend.total:.3f} (תקרה ${args.cap:g})",
                   f"יתרה: ${start_balance or 0:.2f} -> ${end_balance or 0:.2f}"]) + "\n", encoding="utf-8")
    (out / "index.html").write_text(gallery(results), encoding="utf-8")
    print(f"גלריה: {out / 'index.html'} · סה\"כ ${spend.total:.3f}")
    return 0


def gallery(results: dict) -> str:
    """זה ליד זה. ❌ כשמשהו חוסם (שגיאה, זהות / עיניים מתחת לסף), אחרת ⚪ = מחכה לעיניים של הבעלים."""
    esc = html.escape
    hook = results.get("_hook", {})
    cells = []
    for name in ("source", *[m[0] for m in MODELS]):
        r = results.get(name) or {}
        label = "המקור (talk_problem_1, בלי lip-sync)" if name == "source" else LABELS[name]
        if r.get("error"):
            cells.append(f'<div class="c"><h2>❌ {esc(label)}</h2><p>{esc(r["error"])}</p></div>')
            continue
        idn = r.get("identity") or {}
        blocks = []
        if idn.get("median", 0) < eyes.MIN_IDENTITY:
            blocks.append(f"זהות {idn.get('median', 0):.2f} &lt; {eyes.MIN_IDENTITY}")
        if r.get("closed", 1) > eyes.MAX_CLOSED_SHARE:
            blocks.append(f"עיניים עצומות {r.get('closed', 0):.0%}")
        mark = "❌" if blocks else "⚪"
        src = "source_problem_1.mp4" if name == "source" else r.get("file", "")
        sync = "לא נמדד" if r.get("sync") is None else f"{r['sync']:.2f}"
        cost = "" if name == "source" else f" · ${r.get('cost', 0):.3f}{'' if r.get('measured') else ' (הערכה)'}"
        cells.append(
            f'<div class="c"><h2>{mark} {esc(label)}</h2><video src="{esc(src)}" controls loop playsinline></video>'
            f'<p>זהות {idn.get("median", 0):.2f} / מינ׳ {idn.get("min", 0):.2f} · עצומות {r.get("closed", 0):.0%}'
            f' · סנכרון {sync} (מידע בלבד){cost}</p>'
            + (f'<p class="b">{esc(" · ".join(blocks))}</p>' if blocks else "") + "</div>")
    return f"""<!DOCTYPE html><html lang="he" dir="rtl"><head><meta charset="utf-8">
<title>LatentSync מול sync v2 pro</title><style>
body{{font-family:system-ui,sans-serif;background:#111;color:#eee;margin:20px}}
.g{{display:flex;gap:16px;flex-wrap:wrap}}.c{{background:#1d1d1d;padding:12px;border-radius:10px;width:340px}}
video{{width:100%;border-radius:8px}}.b{{color:#ff8a80}}h2{{font-size:16px}}</style></head><body>
<h1>LatentSync מול sync-lipsync v2 pro</h1>
<p>מוצר {esc(hook.get('product', ''))} · קליפ {esc(hook.get('clip', ''))} · hook: "{esc(hook.get('text', ''))}"
({hook.get('seconds', 0)}s). ⚪ = הבדיקות עברו, ההחלטה בעיניים שלך. ❌ = משהו חוסם. מדד הסנכרון הוא מידע בלבד.</p>
<div class="g">{''.join(cells)}</div></body></html>"""


if __name__ == "__main__":
    sys.exit(main())
