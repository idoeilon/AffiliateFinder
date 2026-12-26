"""ארון הבגדים של נועה (lab בלבד): 4 לוקים, תמונה + קליפ מדבר לכל אחד. שום דבר לא נכנס ל-assets.

הפנים נעולות (noa_canonical.png + בדיקות זהות); רק הבגדים והשיער משתנים:
- casual: הקנונית כמו שהיא (טישירט לבן, שיער פזור), והקליפ המאושר talk_problem_1 מהספרייה.
- winter / home / summer: עריכת תמונה מהקנונית (Nano Banana edit ב-fal) - רק בגדים + שיער, אותו מטבח.
  זהות SFace מול הקנונית >= 0.80, אחרת מנסים שוב (עד 3). לוק שלא עבר - בלי Veo (לא משלמים על תמונה שנפסלה).

לכל לוק חדש: 2 מועמדי Veo 3.1 Fast (seed 3, 4) עם הפרומפט וה-negative של problem_1 (נשמרו ב-results.json של
talk_library_v2), כשהבגדים והשיער מוחלפים בשל הלוק. חלון באורך ה-hook לפי כללי העיניים (src/avatar/eyes.py,
Face Mesh V2 ב-ONNX) והזהות, ו-lip-sync למועמד הטוב עם "העוגה שוב יצאה יבשה?" מהקלטת הייחוס (הקול של נועה).
בדיקת העיניים חייבת לרוץ: אם לא - עוצרים לפני כל תשלום.

תקרה (--cap): לפי חיוב בפועל ביתרת fal, לפני כל קריאה. הפלט: output/lab/wardrobe/ (index.html, results.json,
costs.txt). ממשיך מאיפה שעצר (מה ששולם כבר לא נקנה שוב).

    python scripts/wardrobe_lab.py --cap 6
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
sys.path.insert(0, str(ROOT / "scripts"))

from src.avatar import eyes, landmarks  # noqa: E402
from src.avatar.fal import AvatarError, FalAvatar, _duration, cut_audio, opening_line  # noqa: E402
from src.avatar.identity import FaceMatcher  # noqa: E402
from src.avatar.landmarks import LandmarkError  # noqa: E402
from talk_library_v2 import SYNC_MODEL, SYNC_PER_SECOND, VEO_MODEL, VEO_PER_SECOND, Spend, identity, trim  # noqa: E402

CANONICAL = ROOT / "assets/avatar/noa_canonical.png"
LIBRARY_CLIP = ROOT / "assets/avatar/talk_library/talk_problem_1.mp4"
VOICE = ROOT / "assets/avatar/voice_reference.mp3"
OUT = ROOT / "output/lab/wardrobe"
EDIT_MODEL = "fal-ai/nano-banana/edit"
EDIT_COST = 0.04
MIN_IMAGE_IDENTITY = 0.80
MAX_TRIES = 3
SEEDS = (3, 4)                       # problem_1 = seed 3

LOOKS = {
    "casual": {"title": "casual · טישירט לבן, שיער פזור (הקנונית)", "outfit": "plain white t-shirt",
               "hair": "loose shoulder-length wavy hair"},
    "winter": {"title": "winter · סוודר סרוג, שיער פזור", "outfit": "cozy chunky knit sweater in a soft oatmeal color",
               "hair": "loose shoulder-length wavy hair, worn down"},
    "home": {"title": "home · קרדיגן רך, קוקו נמוך ורפוי",
             "outfit": "soft light-grey knit cardigan over a plain white t-shirt",
             "hair": "shoulder-length wavy hair gathered into a loose low ponytail, a few soft strands framing her face",
             "tied": True},
    "summer": {"title": "summer · גופיית כתפיות, חצי אסוף",
               "outfit": "simple light spaghetti-strap top",
               "hair": "shoulder-length wavy hair in a half-up style: the top section tied back, the rest loose",
               "tied": True},
}

# problem_1 (talk_library_v2/results.json, i2v_3) - בדיוק, רק הבגדים והשיער לפי הלוק
PROMPT = ("Keep the woman exactly as in the image: the same face, the same {hair}, the same {outfit}, the same kitchen "
          "and lighting. Do not change her identity, hairstyle or clothes. Subtle, relatable expression: a slight "
          "knowing half-smile with one eyebrow raised, like asking a friend 'you know this?'. Calm, warm, natural. "
          "Eyes open looking into the camera. Minimal head movement. Static camera.")
NEGATIVE = ("closed eyes, eye roll, sigh, squinting, looking away, exaggerated expression, different person, face change, "
            "identity change, different hairstyle, tied hair, ponytail, bun, different clothes, big grin, over-acting, "
            "laughing, camera movement, zoom, text, subtitles, watermark, distorted face, wide eyes, fear, grimace, "
            "distorted mouth, wink, head turn, exaggerated emotion")
# סבב ב' (26.12.2026): בסבב א' התמונות ירשו את החיוך הרחב והעיניים המצומצמות של הקנונית, ו-Veo "יצא" ממנו
# אל חצי החיוך של problem_1 - הזהות ירדה והצמצום נספר כעיניים עצומות. הבעלים אישר להחליף גם את ההבעה.
SOFT = ("Change only her clothes, hairstyle and expression: she now wears a {outfit}, her hair is {hair}, and her "
        "expression is a soft, closed-mouth half-smile, lips gently together, no teeth showing, relaxed eyes fully "
        "open looking into the camera, not squinting, like a calm, friendly 'you know this?'.")
EDIT_PROMPT = ("Keep the woman exactly as in the image: the same face, facial features, skin, makeup and expression, the "
               "same kitchen background, lighting, camera angle and framing. Change only her clothes and hairstyle: she "
               "now wears a {outfit}, and her hair is {hair}. Photorealistic, natural phone photo, same person.")


def negative_for(look: dict) -> str:
    """בלוק עם שיער אסוף - בלי 'tied hair, ponytail, bun' (זה הלוק עצמו). 'different hairstyle' נשאר (מול התמונה)."""
    return NEGATIVE.replace("tied hair, ponytail, bun, ", "") if look.get("tied") else NEGATIVE


def veo_prompt(look: dict) -> str:
    return PROMPT.format(hair=look["hair"], outfit=look["outfit"])


def card(r: dict, media: str, lines: list[str], ok: bool | None) -> str:
    cls = "pick" if ok else ("" if ok is None else "bad")
    return f"<figure class='{cls}'>{media}<figcaption>{'<br>'.join(lines)}</figcaption></figure>"


def gallery(results: dict, hook: str, spend: Spend) -> str:
    css = ("body{font-family:system-ui,Heebo,Arial;background:#111;color:#eee;padding:24px}"
           "h2{margin:28px 0 8px}.row{display:flex;gap:14px;flex-wrap:wrap;align-items:flex-start}"
           "figure{margin:0;background:#1c1c1c;border-radius:10px;padding:8px;width:260px;border:2px solid transparent}"
           "figure.pick{border-color:#5c5}figure.bad{border-color:#a44}"
           "video,figure img{width:260px;height:462px;object-fit:cover;background:#000;border-radius:6px}"
           "figcaption{font-size:13px;line-height:1.6;margin-top:6px}.ok{color:#7d7}.bad{color:#fb5}.dim{color:#999}"
           "a{color:#9cf}")
    rules = (f"תמונה: זהות SFace ≥{MIN_IMAGE_IDENTITY} מול הקנונית (עד {MAX_TRIES} ניסיונות). קליפ: עיניים עצומות לא "
             f"יותר מ-{eyes.MAX_CLOSED_RUN}s ברצף ו-{eyes.MAX_CLOSED_SHARE:.0%} מהפריימים, זהות בחלון ≥{eyes.MIN_IDENTITY}")
    body = []
    for name, look in LOOKS.items():
        r = results.get(name) or {}
        img = r.get("image") or {}
        figs = []
        if img.get("file"):
            figs.append(card(r, f"<img src='{img['file']}'>",
                             [f"<b>תמונה</b> · זהות {img.get('identity', 0):.3f} "
                              f"({'עברה' if img.get('ok') else 'נכשלה'}, ניסיונות: {img.get('tries', 0)})",
                              *([f"<span class=dim>כל הניסיונות: {', '.join(f'{s:.3f}' for s in img['scores'])}</span>"]
                                if img.get("scores") else [])], img.get("ok")))
        talk = r.get("talk") or {}
        if talk.get("file"):
            si = talk.get("identity") or {}
            figs.append(card(r, f"<video src='{talk['file']}' controls playsinline preload=metadata></video>",
                             [f"<b>קליפ מדבר</b> ({html.escape(talk.get('from', ''))})",
                              f"זהות אחרי lip-sync: חציון {si.get('median', 0):.2f} · מינימום {si.get('min', 0):.2f}",
                              f"עיניים עצומות אחרי lip-sync: {talk.get('closed', 0):.0%}",
                              f"סנכרון פה-קול: {talk['sync']:.2f}" if talk.get("sync") is not None else
                              "<span class=dim>סנכרון פה-קול: לא נמדד</span>"], talk.get("ok")))
        for key, c in sorted((r.get("candidates") or {}).items()):
            w = c.get("window") or {}
            status = ("<b class=ok>✅ עבר</b>" if c.get("passed") else
                      f"<b class=bad>❌ {html.escape('; '.join(w.get('reasons') or [c.get('error', 'לא נבדק')]))}</b>")
            lines = [f"מועמד Veo seed {key}", status]
            if w.get("end"):
                lines.append(f"חלון {w['start']:.2f}–{w['end']:.2f}s · עצומות {w['closed_share']:.0%} "
                             f"(רצף {w['closed_run']:.2f}s) · זהות {w['identity']:.2f}/{w['identity_min']:.2f}")
            if c.get("raw"):
                figs.append(card(c, f"<video src='{c['raw']}' controls playsinline preload=metadata muted></video>",
                                 lines, c.get("passed")))
        note = f"<p class=bad>{html.escape(r['stopped'])}</p>" if r.get("stopped") else ""
        body.append(f"<h2>{html.escape(look['title'])} · ${r.get('cost', 0):.2f}</h2>{note}<div class=row>{''.join(figs)}</div>")
    return (f"<!DOCTYPE html><html lang=he dir=rtl><head><meta charset=utf-8><title>ארון הבגדים של נועה</title>"
            f"<style>{css}</style></head><body><h1>ארון הבגדים של נועה · lab בלבד</h1>"
            f"<p>hook: \"{html.escape(hook)}\" · {rules}. שום דבר לא נכנס ל-assets עד אישור.</p>"
            f"<p>עלות בפועל ${spend.total:.2f} מתוך ${spend.cap:g} · <a href=costs.txt>costs.txt</a></p>"
            f"{''.join(body)}</body></html>")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cap", type=float, required=True)
    ap.add_argument("--looks", default=",".join(LOOKS))
    ap.add_argument("--soft", action="store_true", help="סבב ב': גם הבעה - חצי חיוך עדין עם פה סגור")
    args = ap.parse_args()
    import cv2
    import requests

    from src.core.settings import get_content_credentials, load_dotenv
    from src.voice.base import load_words
    load_dotenv(ROOT / ".env")     # קריאה בלבד
    key = get_content_credentials().get("fal_key", "")
    if not key:
        print("חסר FAL_KEY")
        return 1
    try:                           # לפני כל קריאה בתשלום
        mesh = landmarks.load()
    except LandmarkError as exc:
        print(landmarks.STOP.format(reason=exc))
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    work = OUT / "work"
    work.mkdir(exist_ok=True)
    hook, seconds = opening_line(load_words(VOICE), 3.8)
    audio = cut_audio(VOICE, seconds, work / "hook.mp3")
    print(f"hook: \"{hook}\" ({seconds:.2f}s)")
    fal = FalAvatar(key, {"image_path": str(CANONICAL), "timeout_seconds": 900, "poll_seconds": 5}, work)
    matcher = FaceMatcher(CANONICAL)
    spend = Spend(args.cap, key)
    print(f"יתרת fal בהתחלה: ${spend.balance() or 0:.2f}")
    state = OUT / "results.json"
    results: dict = json.loads(state.read_text(encoding="utf-8")) if state.exists() else {}
    save = lambda: state.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")  # noqa: E731
    stopped = ""
    audio_url = ""

    def paid(model: str, payload: dict, estimate: float, what: str):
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

    def lipsync(name: str, r: dict, window: Path, source: str) -> None:
        nonlocal audio_url
        if (r.get("talk") or {}).get("file"):
            return
        audio_url = audio_url or fal.upload(audio)
        rate = spend.rate.get(SYNC_MODEL, SYNC_PER_SECOND)
        print(f"{name}: lip-sync ({source})")
        done = paid(SYNC_MODEL, {"video_url": fal.upload(window), "audio_url": audio_url, "sync_mode": "cut_off"},
                    seconds * rate + 0.02, f"sync {name}")
        if done is None:
            return
        out, cost = done
        synced = OUT / f"{name}_talk.mp4"
        fal.save_video(out, synced)
        spend.rate[SYNC_MODEL] = round(cost / (_duration(out) or seconds), 4)
        r["cost"] = round(r.get("cost", 0) + cost, 4)
        sframes, _ = eyes.measure(synced, mesh)
        closed = round(sum(f.closed for f in sframes) / max(len(sframes), 1), 3)
        si = identity(synced, matcher, work / f"id_{name}")
        from src.avatar.mouth import sync_score
        score = sync_score(synced, audio, shutil.which("ffmpeg") or "ffmpeg")
        r["talk"] = {"file": synced.name, "from": source, "identity": si, "closed": closed, "sync": score,
                     "ok": si["median"] >= eyes.MIN_IDENTITY and closed <= eyes.MAX_CLOSED_SHARE + 1e-6}
        print(f"  זהות {si['median']:.2f}/{si['min']:.2f} · עצומות {closed:.0%} · סנכרון {score}")
        save()

    for name in [n.strip() for n in args.looks.split(",") if n.strip()]:
        if stopped:
            break
        look = LOOKS[name]
        r = results.setdefault(name, {"cost": 0.0})
        try:
            # 1. התמונה
            img = r.setdefault("image", {"tries": 0, "scores": []})
            if name == "casual":
                shutil.copyfile(CANONICAL, OUT / "casual.png")
                img.update(file="casual.png", identity=1.0, ok=True, reused="noa_canonical.png")
            while not img.get("ok") and img["tries"] < MAX_TRIES and not stopped:
                n = img["tries"] + 1
                print(f"{name}: עריכת תמונה (ניסיון {n})")
                prompt = EDIT_PROMPT.format(**look)
                if args.soft:
                    prompt = prompt.replace("Change only her clothes and hairstyle: she now wears a {outfit}, and her "
                                            "hair is {hair}.".format(**look), SOFT.format(**look))
                    prompt = prompt.replace("skin, makeup and expression", "skin and makeup")
                    assert "half-smile" in prompt and "expression," not in prompt
                img["prompt"] = prompt
                done = paid(EDIT_MODEL, {"prompt": prompt, "image_urls": [fal.upload(CANONICAL)],
                                         "num_images": 1, "output_format": "png"}, EDIT_COST, f"תמונה {name} ({n})")
                if done is None:
                    break
                out, cost = done
                r["cost"] = round(r["cost"] + cost, 4)
                img["tries"] = n
                url = ((out.get("images") or [{}])[0] or {}).get("url", "")
                if not url.startswith("https://"):
                    print("  אין תמונה בתשובה")
                    img["scores"].append(0.0)
                    save()
                    continue
                path = OUT / f"{name}_try{n}.png"
                path.write_bytes(requests.get(url, timeout=120).content)
                score = matcher.score(cv2.imread(str(path))) or 0.0
                img["scores"].append(round(score, 3))
                print(f"  זהות {score:.3f}")
                if score > img.get("identity", -1):
                    img.update(identity=round(score, 3), file=path.name)
                img["ok"] = img["identity"] >= MIN_IMAGE_IDENTITY
                save()
            if not img.get("ok"):
                r["stopped"] = r.get("stopped") or f"התמונה לא עברה זהות ≥{MIN_IMAGE_IDENTITY} - בלי Veo ללוק הזה"
                save()
                continue

            # 2. הקליפ המדבר. casual: החלון המאושר מהספרייה (talk_problem_1) - בלי Veo
            if name == "casual":
                window = trim(LIBRARY_CLIP, 0.0, seconds, work / "casual_window.mp4")
                lipsync(name, r, window, "talk_problem_1 מהספרייה")
                continue
            cands = r.setdefault("candidates", {})
            image_url = ""
            for seed in SEEDS:
                c = cands.setdefault(str(seed), {})
                raw = OUT / f"{name}_seed{seed}_raw.mp4"
                if not raw.exists():
                    image_url = image_url or fal.upload(OUT / img["file"])
                    rate = spend.rate.get(VEO_MODEL, VEO_PER_SECOND)
                    print(f"{name}: Veo seed {seed}")
                    done = paid(VEO_MODEL, {"prompt": veo_prompt(look), "image_url": image_url, "aspect_ratio": "9:16",
                                            "duration": "4s", "resolution": "720p", "generate_audio": False,
                                            "negative_prompt": negative_for(look), "seed": seed},
                                4 * rate, f"Veo {name} seed {seed}")
                    if done is None:
                        break
                    out, cost = done
                    fal.save_video(out, raw)
                    r["cost"] = round(r["cost"] + cost, 4)
                    spend.rate[VEO_MODEL] = round(cost / (_duration(out) or 4), 4)
                c["raw"] = raw.name
                frames, fps = eyes.measure(raw, mesh, matcher)
                w = eyes.best_window(frames, fps, seconds, len(frames) / fps)
                c["window"] = w.__dict__ if w else {"reasons": ["הקליפ קצר מה-hook"]}
                c["passed"] = bool(w and w.ok)
                print(f"  seed {seed}: " + (f"חלון {w.start:.2f}s · עצומות {w.closed_share:.0%} רצף {w.closed_run:.2f}s "
                                            f"זהות {w.identity:.2f} → {'עבר' if w.ok else '; '.join(w.reasons)}"
                                            if w else "אין חלון"))
                save()
            passed = sorted((k for k, c in cands.items() if c.get("passed")),
                            key=lambda k: (cands[k]["window"]["mouth_motion"], cands[k]["window"]["closed_share"],
                                           -cands[k]["window"]["identity"]))
            if not passed:
                r["stopped"] = "אף מועמד Veo לא עבר את כללי העיניים / הזהות - בלי lip-sync (לא מעבירים מועמד שנפסל)"
                save()
                continue
            best = cands[passed[0]]
            window = trim(OUT / best["raw"], best["window"]["start"], seconds, work / f"{name}_window.mp4")
            lipsync(name, r, window, f"Veo seed {passed[0]}, חלון {best['window']['start']:.2f}s")
        except (AvatarError, OSError) as exc:
            r["error"] = str(exc)[:300]
            print(f"  נכשל: {exc}")
            save()
        if stopped:
            r["stopped"] = stopped
            save()

    (OUT / "costs.txt").write_text("\n".join(spend.lines) + f"\nסה\"כ בריצה ${spend.total:.3f}\n", encoding="utf-8")
    (OUT / "index.html").write_text(gallery(results, hook, spend), encoding="utf-8")
    print(f"יתרת fal בסוף: ${spend.balance() or 0:.2f}")
    if stopped:
        print("⛔ " + stopped)
    print(f"עלות בריצה ${spend.total:.2f} · {OUT / 'index.html'}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except LandmarkError as exc:          # גם באמצע ריצה: עוצרים, לא מעבירים מועמד בלי מדידה
        print(landmarks.STOP.format(reason=exc))
        raise SystemExit(2)
