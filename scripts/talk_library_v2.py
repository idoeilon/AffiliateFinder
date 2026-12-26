"""ספריית "נועה מדברת" v2 (לא חלק מהפייפליין): מועמדים לכל רגש, ישר מ-noa_canonical.png.

לכל רגש (problem / curious / fact / excited) כמה מועמדים של Veo 3.1 Fast (4s, 9:16, בלי אודיו, seed שונה),
עם פרומפט "עיניים פקוחות מול המצלמה כל הזמן" והרגש מההתחלה (בלי מעבר מחיוך). מכל קליפ נבחר אוטומטית
החלון באורך ה-hook עם הכי מעט פריימים של עיניים עצומות (src/avatar/eyes.py: EAR עם Face Mesh V2
ב-ONNX, src/avatar/landmarks.py; נפסל אם עיניים עצומות >0.15s ברצף, >10% מהפריימים, או זהות <0.75; תמיד מדלגים על 0.5s).
החלון עובר lip-sync (sync v2 pro) עם ה-hook "העוגה שוב יצאה יבשה?" כדי לראות איך זה נראה בפועל.

הפלט: output/lab/talk_library_v2/ (index.html, results.json, costs.txt). שום דבר לא נכנס ל-assets:
הבעלים בוחר את הסופיים. בלי noa_neutral.

סבב קטן (problem בלבד): 2 מועמדים image-to-video מהקנונית + מועמד אחד Veo 3.1 Fast reference-to-video
(רפרנסים: noa_canonical + noa9_4 + noa9_smile_3_try3; המודל מייצר רק 8s). lip-sync רק למי שעובר את כללי
החלון; אם אף אחד לא עובר - למועמד הכי טוב מכל שיטה בכל זאת (עד 2).

העלות נמדדת בפועל: יתרת fal לפני ואחרי כל קריאה בתשלום (GET /billing/user_balance, קריאה בלבד). אחרי הקליפ
הראשון ידוע המחיר האמיתי לשנייה, ולפני כל קריאה בודקים שהיא לא תעבור את התקרה - אם כן, עוצרים ומדווחים.

python scripts/talk_library_v2.py [--cap 2] [--i2v 2] [--r2v 1] [--max-sync 2]

סבב ב' (הבעה עדינה יותר, ליד i2v_2 להשוואה):
python scripts/talk_library_v2.py --round b --cap 1.2 --seeds 3,4 --r2v 0 --compare i2v_2
"""

from __future__ import annotations

import argparse
import html
import json
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.avatar import eyes, landmarks  # noqa: E402
from src.avatar.landmarks import LandmarkError  # noqa: E402
from src.avatar.fal import AvatarError, FalAvatar, _duration, cut_audio, opening_line  # noqa: E402
from src.avatar.identity import FaceMatcher, extract_frames, frame_times, probe_seconds  # noqa: E402

CANONICAL = ROOT / "assets/avatar/noa_canonical.png"
OUT = ROOT / "output/lab/talk_library_v2"
VEO_MODEL = "fal-ai/veo3.1/fast/image-to-video"
R2V_MODEL = "fal-ai/veo3.1/fast/reference-to-video"
REFERENCES = [CANONICAL, ROOT / "output/stage4e_demo/noa9_4.png", ROOT / "output/stage4e_demo/noa9_smile_3_try3.png"]
BALANCE_URL = "https://rest.alpha.fal.ai/billing/user_balance"
SYNC_MODEL = "fal-ai/sync-lipsync/v2/pro"
VEO_PER_SECOND = 0.10         # הערכה לפני מדידה (מחירון: Veo 3.1 Fast בלי אודיו)
SYNC_PER_SECOND = 0.0833      # $5 לדקה; fal מעגל לשנייה שלמה
EMOTIONS = ("problem", "curious", "fact", "excited")

R2V_PROMPT = ("The woman from the reference images, with exactly her face, in a bright home kitchen, wearing a "
              "plain white t-shirt, loose shoulder-length wavy hair, framed from the chest up in a vertical phone "
              "video. Eyes open, looking directly into the camera the whole time, natural blinking only, lips "
              "gently closed, listening, slight smile. Subtle, natural expression and small natural head "
              "movements, like a real person listening in front of a phone camera. Static camera. No closed eyes, no sigh, no squinting, no looking "
              "away, no exaggerated expression. ")
PROMPT = ("Keep the woman exactly as in the image: the same face, the same loose shoulder-length wavy hair, "
          "the same plain white t-shirt, the same kitchen and lighting. Do not change her identity, hairstyle "
          "or clothes. Eyes open, looking directly into the camera the whole time, natural blinking only, "
          "lips gently closed, listening, slight smile. Subtle, natural expression and small natural head "
          "movements, like a real person listening in front of a phone camera. Static camera. ")
FEELING = {
    "problem": "From the very first frame she has a mildly frustrated, disappointed expression, eyebrows drawn "
               "together a little, as if complaining about an everyday kitchen annoyance. No smiling.",
    "curious": "From the very first frame she looks curious and intrigued, as if saying 'wait, look at this': "
               "eyebrows slightly raised, a direct gaze into the camera.",
    "fact": "From the very first frame she calmly shares a useful fact: a neutral, warm, relaxed expression, "
            "steady eye contact, at most a gentle half smile.",
    "excited": "From the very first frame she is mildly excited about a good find: a small natural smile with "
               "relaxed, fully open eyes, a bit more energy in her head movement.",
}
# סבב ב': i2v_2 יצא מוגזם (עיניים פעורות, פה מעוות, קריצה) - הבעה עדינה, "את מכירה את זה?"
IDENTITY = ("Keep the woman exactly as in the image: the same face, the same loose shoulder-length wavy hair, "
            "the same plain white t-shirt, the same kitchen and lighting. Do not change her identity, hairstyle "
            "or clothes. ")
PROMPT_B = (IDENTITY + "Subtle, relatable expression: a slight knowing half-smile with one eyebrow raised, like "
            "asking a friend 'you know this?'. Calm, warm, natural. Lips gently closed, listening, slight smile. "
            "Eyes open looking into the camera. Minimal head movement. Static camera.")
NEGATIVE_B_EXTRA = ", wide eyes, fear, grimace, distorted mouth, wink, head turn, exaggerated emotion"
# פה שזז בעצמו בקליפ הבסיס נלחם ב-lip-sync (src/avatar/mouth.py) - שפתיים סגורות, מקשיבה
NEGATIVE = ("talking, speaking, lip movement, open mouth, closed eyes, eye roll, sigh, squinting, looking away, exaggerated expression, different person, "
            "face change, identity change, different hairstyle, tied hair, ponytail, bun, different clothes, "
            "big grin, over-acting, laughing, camera movement, zoom, text, subtitles, watermark, distorted face")


class Spend:
    """תקרה לפי חיוב בפועל: יתרת fal לפני ואחרי כל קריאה. בלי יתרה - לפי ההערכה."""

    def __init__(self, cap: float, key: str):
        self.cap, self.key, self.total, self.lines = cap, key, 0.0, []
        self.rate: dict[str, float] = {}       # מחיר שנמדד לשנייה, לפי מודל

    def balance(self) -> float | None:
        import requests
        try:
            r = requests.get(BALANCE_URL, headers={"Authorization": f"Key {self.key}"}, timeout=30)
            r.raise_for_status()
            return float(r.json())
        except Exception:                      # בלי פרטים: שלא יודפס שום דבר מהבקשה
            return None

    def can(self, estimate: float) -> bool:
        return self.total + estimate <= self.cap + 1e-9

    def charged(self, before: float | None, estimate: float) -> tuple[float, bool]:
        """כמה ירד מהיתרה (מחכים עד ~60s שהחיוב ייקלט). (סכום, נמדד?)"""
        import time
        if before is None:
            return estimate, False
        for _ in range(12):
            after = self.balance()
            if after is not None and before - after > 1e-4:
                return round(before - after, 4), True
            time.sleep(5)
        return estimate, False

    def add(self, usd: float, what: str, measured: bool) -> None:
        self.total += usd
        tag = "נמדד" if measured else "הערכה"
        self.lines.append(f"{what:<34} ${usd:.3f} ({tag})")
        print(f"  {what}: ${usd:.3f} ({tag}, סה\"כ ${self.total:.2f})")


def identity(video: Path, matcher: FaceMatcher, folder: Path, count: int = 8) -> dict:
    import cv2
    folder.mkdir(parents=True, exist_ok=True)
    frames = extract_frames(video, frame_times(probe_seconds(video), count), folder)
    scores = [s for s in (matcher.score(cv2.imread(str(f))) if f else None for f in frames) if s is not None]
    return {"median": round(statistics.median(scores), 3) if scores else 0.0,
            "min": round(min(scores), 3) if scores else 0.0, "faces": len(scores), "frames": len(frames)}


def trim(src: Path, start: float, length: float, out: Path) -> Path:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{length:.3f}",
                    "-an", "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(out)],
                   check=True)
    return out


def card(key: str, r: dict) -> str:
    w = r.get("window") or {}
    status = ("<b class=ok>✅ עבר</b>" if r.get("passed") else
              f"<b class=bad>❌ {html.escape('; '.join(w.get('reasons') or [r.get('error', 'לא נבדק')]))}</b>")
    video = r.get("synced") or r.get("raw")
    media = f"<video src=\"{video}\" controls playsinline preload=metadata></video>" if video else ""
    lines = [f"<b>{html.escape(r.get('label', key))}</b>", status]
    if w.get("end"):
        lines.append(f"חלון {w['start']:.2f}–{w['end']:.2f}s · עיניים עצומות {w['closed_share']:.0%} "
                     f"(רצף {w['closed_run']:.2f}s)")
        lines.append(f"זהות בחלון (גולמי): חציון {w['identity']:.2f} · מינימום {w['identity_min']:.2f}")
    if r.get("clip_closed") is not None:
        lines.append(f"כל הקליפ הגולמי: עיניים עצומות {r['clip_closed']:.0%}")
    if r.get("synced_identity"):
        si = r["synced_identity"]
        lines.append(f"<b>אחרי lip-sync: זהות {si['median']:.2f} / {si['min']:.2f} · עיניים עצומות "
                     f"{r.get('synced_closed', 0):.0%}</b>")
    if r.get("synced"):
        lines.append(f"<a href=\"{r['raw']}\">הקליפ הגולמי</a>"
                     + (" · lip-sync למרות שנפסל (הכי טוב בשיטה)" if not r.get("passed") else ""))
    elif r.get("raw"):
        lines.append("<span class=dim>בלי lip-sync - מוצג הקליפ הגולמי</span>")
    lines.append(f"עלות ${r.get('cost', 0):.2f}")
    return (f"<figure class=\"{'pick' if r.get('passed') else ''}\">{media}<figcaption>"
            f"{'<br>'.join(lines)}</figcaption></figure>")


def gallery(results: dict, hook: str, spend: "Spend", shown: list[str], title: str) -> str:
    css = ("body{font-family:system-ui,Heebo,Arial;background:#111;color:#eee;padding:24px}"
           ".row{display:flex;gap:14px;flex-wrap:wrap;margin-bottom:28px;align-items:flex-start}"
           "figure{margin:0;background:#1c1c1c;border-radius:10px;padding:8px;width:280px;"
           "border:2px solid transparent}figure.pick{border-color:#5c5}figure.canon{border-color:#fd4}"
           "video,figure img{width:280px;height:498px;object-fit:cover;background:#000;border-radius:6px}"
           "figcaption{font-size:13px;line-height:1.6;margin-top:6px}.ok{color:#7d7}.bad{color:#fb5}"
           ".dim{color:#999}a{color:#9cf}")
    canon = ("<figure class=canon><img src=canonical.png><figcaption><b>noa_canonical</b> (הזהות שמשווים אליה)"
             "</figcaption></figure>")
    cards = "".join(card(k, results[k]) for k in shown if k in results)
    rules = (f"עיניים עצומות (EAR&lt;{eyes.CLOSED_EAR}) לא יותר מ-{eyes.MAX_CLOSED_RUN}s ברצף ולא יותר מ-"
             f"{eyes.MAX_CLOSED_SHARE:.0%} מהפריימים, זהות (חציון) ≥{eyes.MIN_IDENTITY} מול noa_canonical, "
             f"מדלגים על {eyes.SKIP_START}s הראשונות")
    rates = " · ".join(f"{m.split('/')[-2] if m.count('/') > 2 else m}: ${v:.3f}/s" for m, v in spend.rate.items())
    return (f"<!DOCTYPE html><html lang=he dir=rtl><head><meta charset=utf-8><title>talk library v2</title>"
            f"<style>{css}</style></head><body><h1>נועה מדברת v2 · problem · {html.escape(title)}</h1>"
            f"<p>hook: \"{html.escape(hook)}\" · {rules}. מסגרת ירוקה = עבר (הבחירה הסופית שלך).</p>"
            f"<p>עלות בפועל ${spend.total:.2f} מתוך ${spend.cap:g}"
            f"{' · מחיר שנמדד: ' + rates if rates else ''} · <a href=costs.txt>costs.txt</a></p>"
            f"<div class=row>{canon}{cards}</div></body></html>")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cap", type=float, default=2.0)
    ap.add_argument("--i2v", type=int, default=2)
    ap.add_argument("--r2v", type=int, default=1)
    ap.add_argument("--max-sync", type=int, default=2)
    ap.add_argument("--round", choices=("a", "b"), default="a")
    ap.add_argument("--seeds", default="", help="seed-ים ל-image-to-video (ברירת מחדל: 1..--i2v)")
    ap.add_argument("--compare", default="", help="מועמדים מסבב קודם שיוצגו ליד, למשל i2v_2")
    ap.add_argument("--product", default="1005008248127286")
    ap.add_argument("--run", default="20261219-122334")
    args = ap.parse_args()
    import shutil

    from src.core.settings import get_content_credentials, load_dotenv
    from src.voice.base import load_words
    load_dotenv(ROOT / ".env")     # קריאה בלבד
    key = get_content_credentials().get("fal_key", "")
    if not key:
        print("חסר FAL_KEY")
        return 1
    if not all(p.exists() for p in REFERENCES):
        print("חסרה תמונת רפרנס")
        return 1
    try:                                  # לפני כל קריאה בתשלום
        mesh = landmarks.load()
    except LandmarkError as exc:
        print(landmarks.STOP.format(reason=exc))
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    work = OUT / "work"
    work.mkdir(exist_ok=True)
    shutil.copyfile(CANONICAL, OUT / "canonical.png")
    voice = ROOT / "output/lab" / args.run / args.product / "voice.mp3"
    hook, seconds = opening_line(load_words(voice), 3.8)
    audio = cut_audio(voice, seconds, work / "hook.mp3")
    print(f"hook: \"{hook}\" ({seconds:.2f}s)")
    fal = FalAvatar(key, {"image_path": str(CANONICAL), "timeout_seconds": 900, "poll_seconds": 5}, work)
    matcher = FaceMatcher(CANONICAL)
    spend = Spend(args.cap, key)
    print(f"יתרת fal בהתחלה: ${spend.balance() or 0:.2f}")
    state = OUT / "results.json"
    results: dict = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    save = lambda: state.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")  # noqa: E731
    stopped = ""

    def paid(model: str, payload: dict, estimate: float, what: str) -> tuple[dict, float] | None:
        """קריאה בתשלום עם בדיקת תקרה לפני ומדידת חיוב אחרי. None = התקרה עוצרת."""
        nonlocal stopped
        if not spend.can(estimate):
            stopped = stopped or (f"התקרה ${args.cap:g} עצרה לפני {what}: הוצאו ${spend.total:.2f}, "
                                  f"הצעד הבא ~${estimate:.2f}")
            return None
        before = spend.balance()
        out = fal.run(model, payload)
        cost, measured = spend.charged(before, estimate)
        spend.add(cost, what, measured)
        return out, cost

    def veo_estimate(model: str, secs: int) -> float:
        return secs * spend.rate.get(model, spend.rate.get(VEO_MODEL, VEO_PER_SECOND))

    # שלב 1: הקליפים. סדר: i2v_1 (מודד את המחיר), r2v_1, i2v_2 - כך שאם התקרה עוצרת, לכל שיטה יש משהו
    seeds = [int(x) for x in args.seeds.split(",") if x.strip()] or list(range(1, args.i2v + 1))
    plan = [(f"i2v_{seeds[0]}", "i2v", seeds[0])] + [(f"r2v_{n}", "r2v", n) for n in range(1, args.r2v + 1)] + \
           [(f"i2v_{n}", "i2v", n) for n in seeds[1:]]
    prompt = PROMPT_B if args.round == "b" else PROMPT + FEELING["problem"]
    negative = NEGATIVE + (NEGATIVE_B_EXTRA if args.round == "b" else "")
    image_url = fal.upload(CANONICAL)
    ref_urls: list[str] = []
    for name, method, n in plan:
        r = results.setdefault(name, {"method": method, "cost": 0.0})
        raw = OUT / f"problem_{name}_raw.mp4"
        try:
            if not raw.exists():
                if method == "i2v":
                    model, secs = VEO_MODEL, 4
                    payload = {"prompt": prompt, "image_url": image_url, "aspect_ratio": "9:16",
                               "duration": "4s", "resolution": "720p", "generate_audio": False,
                               "negative_prompt": negative, "seed": n}
                    r["label"] = (f"image-to-video מהקנונית · seed {n}"
                                  + (" · סבב ב' (חצי חיוך, גבה מורמת)" if args.round == "b" else ""))
                    r["prompt"], r["negative"] = prompt, negative
                else:
                    model, secs = R2V_MODEL, 8
                    ref_urls = ref_urls or [fal.upload(p) for p in REFERENCES]
                    payload = {"prompt": R2V_PROMPT + FEELING["problem"], "image_urls": ref_urls,
                               "aspect_ratio": "9:16", "duration": "8s", "resolution": "720p",
                               "generate_audio": False}
                    r["label"] = "reference-to-video · קנונית + noa9_4 + noa9_smile_3_try3"
                print(f"{name}: {r['label']}")
                done = paid(model, payload, veo_estimate(model, secs), f"Veo {name} ({secs}s)")
                if done is None:
                    if not r.get("raw"):
                        results.pop(name)
                    break                               # עוצרים ומדווחים, לא ממשיכים לשום קריאה בתשלום
                out, cost = done
                fal.save_video(out, raw)
                r["cost"] = round(r["cost"] + cost, 4)
                actual_secs = _duration(out) or secs
                spend.rate[model] = round(cost / actual_secs, 4)
                r["seconds"] = actual_secs
            r["raw"] = raw.name
            frames, fps = eyes.measure(raw, mesh, matcher)
            r["clip_closed"] = round(sum(f.closed for f in frames) / max(len(frames), 1), 3)
            w = eyes.best_window(frames, fps, seconds, len(frames) / fps)
            r["window"] = w.__dict__ if w else {"reasons": ["הקליפ קצר מה-hook"]}
            r["passed"] = bool(w and w.ok)
            print(f"  חלון {w.start:.2f}-{w.end:.2f}s עצומות {w.closed_share:.0%} רצף {w.closed_run:.2f}s "
                  f"זהות {w.identity:.2f}/{w.identity_min:.2f} → {'עבר' if w.ok else '; '.join(w.reasons)}"
                  if w else "  אין חלון")
            save()
        except (AvatarError, subprocess.CalledProcessError) as exc:
            r["error"] = str(exc)[:300]
            print(f"  נכשל: {exc}")
            save()

    # שלב 2: lip-sync. מי שעבר; אם אף אחד - הכי טוב מכל שיטה בכל זאת. עד max-sync
    def rank(k: str):
        w = results[k].get("window") or {}
        return (not results[k].get("passed"), w.get("closed_share", 1), -w.get("identity", 0))
    names = [name for name, _, _ in plan]
    ready = [k for k in names if k in results and (results[k].get("window") or {}).get("end")]
    chosen = sorted([k for k in ready if results[k].get("passed")], key=rank)
    if not chosen:
        for method in ("i2v", "r2v"):
            best = sorted([k for k in ready if results[k]["method"] == method], key=rank)
            chosen += best[:1]
    sync_rate = spend.rate.get(SYNC_MODEL, SYNC_PER_SECOND)
    audio_url = fal.upload(audio) if chosen and not stopped else ""
    for name in chosen[:args.max_sync]:
        r = results[name]
        if r.get("synced") or stopped:
            continue
        try:
            w = r["window"]
            window = trim(OUT / r["raw"], w["start"], seconds, work / f"{name}_window.mp4")
            print(f"{name}: lip-sync")
            done = paid(SYNC_MODEL, {"video_url": fal.upload(window), "audio_url": audio_url,
                                     "sync_mode": "cut_off"}, seconds * sync_rate + 0.02, f"sync {name}")
            if done is None:
                break
            out, cost = done
            synced = OUT / f"problem_{name}.mp4"
            fal.save_video(out, synced)
            spend.rate[SYNC_MODEL] = round(cost / (_duration(out) or seconds), 4)
            r["cost"] = round(r["cost"] + cost, 4)
            r["synced"] = synced.name
            r["synced_identity"] = identity(synced, matcher, work / f"id_{name}")
            sframes, _ = eyes.measure(synced, mesh)
            r["synced_closed"] = round(sum(f.closed for f in sframes) / max(len(sframes), 1), 3)
            print(f"  אחרי lip-sync: זהות {r['synced_identity']['median']:.2f}/{r['synced_identity']['min']:.2f} "
                  f"עצומות {r['synced_closed']:.0%}")
            save()
        except (AvatarError, subprocess.CalledProcessError) as exc:
            r["error"] = str(exc)[:300]
            print(f"  נכשל: {exc}")
            save()

    previous = (OUT / "costs.txt").read_text(encoding="utf-8") if (OUT / "costs.txt").exists() else ""
    rates = "".join(f"\nמחיר שנמדד {m}: ${v:.4f}/s" for m, v in spend.rate.items())
    (OUT / "costs.txt").write_text(previous + "\n".join(spend.lines) + f"\nסה\"כ בריצה ${spend.total:.3f}"
                                   + rates + "\n", encoding="utf-8")
    (OUT / "index.html").write_text(gallery(results, hook, spend, [k for k in args.compare.split(",") if k] + names,
                                                     "סבב ב' - הבעה עדינה" if args.round == "b" else "סבב קטן"), encoding="utf-8")
    print(f"יתרת fal בסוף: ${spend.balance() or 0:.2f}")
    if stopped:
        print("⛔ " + stopped)
    print(f"עלות בריצה ${spend.total:.2f} · מחירים שנמדדו {spend.rate} · {OUT / 'index.html'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except LandmarkError as exc:          # גם באמצע ריצה: עוצרים, לא מעבירים מועמד בלי מדידה
        print(landmarks.STOP.format(reason=exc))
        raise SystemExit(2)
