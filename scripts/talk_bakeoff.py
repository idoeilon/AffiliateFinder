"""ניסוי השוואה ל"נועה מדברת" (לא חלק מהפייפליין): אותו hook, אותו קול, כמה דרכים לייצר את הקליפ.

A.  Veo 3.1 Fast מ-noa_canonical.png (הרגש מהפרומפט) + sync lipsync v2 pro
B.  OmniHuman 1.5 (audio-driven: כל הראש המדבר מהתמונה הקנונית + האודיו, שלב אחד)
B2. Kling AI Avatar v2 Pro (audio-driven, אותו רעיון, זול יותר)
C.  אותו קליפ Veo כמו A + LatentSync (lip-sync אחר)

לכל גרסה: דמיון זהות SFace מול noa_canonical.png (חציון ומינימום על 8 פריימים), העלות לפי
מחירון fal, ושורה ב-compare.jpg (התמונה הקנונית + 4 פריימים, חיתוך פנים בגודל זהה).
הפלט: output/lab/talk_bakeoff/ (index.html עם כל הסרטונים זה ליד זה, compare.jpg, costs.txt).

python scripts/talk_bakeoff.py [--product 1005008248127286] [--run 20261219-122334] [--cap 4] [--only A,B,B2,C]
"""

from __future__ import annotations

import argparse
import html
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.avatar.fal import AvatarError, FalAvatar, _duration, cut_audio, opening_line  # noqa: E402
from src.avatar.identity import FaceMatcher, extract_frames, frame_times, probe_seconds  # noqa: E402
from src.avatar.talk import VEO_NEGATIVE, VEO_PROMPT  # noqa: E402

CANONICAL = ROOT / "assets/avatar/noa_canonical.png"
OUT = ROOT / "output/lab/talk_bakeoff"
THRESHOLD = 0.80                      # הסף החדש לקליפ מדבר מול הקנונית
PRICES = {"veo": 0.10, "sync": 0.0833, "omnihuman": 0.16, "kling": 0.115, "latentsync": 0.20}
VEO_MODEL = "fal-ai/veo3.1/fast/image-to-video"
SYNC_MODEL = "fal-ai/sync-lipsync/v2/pro"
OMNI_MODEL = "fal-ai/bytedance/omnihuman/v1.5"
KLING_MODEL = "fal-ai/kling-video/ai-avatar/v2/pro"
LATENT_MODEL = "fal-ai/latentsync"
# הרגש מגיע מהפרומפט: hook מסוג problem ("העוגה שוב יצאה יבשה?")
EMOTION = ("She starts with a faint smile that fades into a mildly frustrated, disappointed expression, "
           "as if complaining about a cake that came out dry again.")
LABELS = {"A": "A · Veo מהקנונית + sync v2 pro", "B": "B · OmniHuman 1.5 (ראש מדבר בשלב אחד)",
          "B2": "B2 · Kling AI Avatar v2 Pro", "C": "C · Veo מהקנונית + LatentSync"}


class Spend:
    def __init__(self, cap: float):
        self.cap, self.total, self.lines = cap, 0.0, []

    def need(self, estimate: float, what: str) -> None:
        if self.total + estimate > self.cap:
            raise SystemExit(f"תקרה ${self.cap:g}: הוצאו ${self.total:.2f}, {what} עוד ~${estimate:.2f} - עוצרים")

    def add(self, usd: float, what: str) -> None:
        self.total += usd
        self.lines.append(f"{what:<44} ${usd:.3f}")
        print(f"  {what}: ${usd:.3f} (סה\"כ ${self.total:.2f})")


def identity(video: Path, matcher: FaceMatcher, workdir: Path, count: int = 8) -> dict:
    import cv2
    times = frame_times(probe_seconds(video), count)
    folder = workdir / f"id_{video.stem}"
    folder.mkdir(parents=True, exist_ok=True)
    frames = extract_frames(video, times, folder)
    scores = [matcher.score(cv2.imread(str(f))) if f else None for f in frames]
    found = [s for s in scores if s is not None]
    return {"median": round(statistics.median(found), 3) if found else 0.0,
            "min": round(min(found), 3) if found else 0.0, "faces": len(found), "frames": len(frames),
            "scores": [None if s is None else round(s, 3) for s in scores]}


def face_crop(image_bgr, matcher: FaceMatcher, size: int = 260):
    """ריבוע סביב הפנים (פי 1.7 מהמלבן), בגודל זהה לכל התמונות. בלי פנים - מרכז התמונה."""
    from PIL import Image
    h, w = image_bgr.shape[:2]
    matcher.detector.setInputSize((w, h))
    _, faces = matcher.detector.detect(image_bgr)
    if faces is not None and len(faces):
        x, y, fw, fh = (float(v) for v in max(faces, key=lambda f: float(f[2]) * float(f[3]))[:4])
        cx, cy, side = x + fw / 2, y + fh / 2, max(fw, fh) * 1.7
    else:
        cx, cy, side = w / 2, h / 3, min(w, h) * 0.6
    box = (int(cx - side / 2), int(cy - side / 2), int(cx + side / 2), int(cy + side / 2))
    rgb = Image.fromarray(image_bgr[:, :, ::-1])
    return rgb.crop(box).resize((size, size))


def compare_sheet(results: dict, matcher: FaceMatcher, workdir: Path, out: Path) -> None:
    import cv2
    from PIL import Image, ImageDraw

    from src.content.video import _font, _visual
    size, label_w = 260, 380
    font = _font(ROOT / "assets/fonts/Heebo.ttf", 24, "Bold")
    small = _font(ROOT / "assets/fonts/Heebo.ttf", 20, "Bold")
    canon = face_crop(cv2.imread(str(CANONICAL)), matcher, size)
    rows = [(k, r) for k, r in results.items() if r.get("file")]
    sheet = Image.new("RGB", (label_w + 5 * size, len(rows) * (size + 10) + 10), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    for n, (key, r) in enumerate(rows):
        y = 10 + n * (size + 10)
        video = OUT / r["file"]
        times = frame_times(probe_seconds(video), 4)
        (workdir / f"cmp_{key}").mkdir(parents=True, exist_ok=True)
        frames = extract_frames(video, times, workdir / f"cmp_{key}")
        sheet.paste(canon, (label_w + 4 * size, y))       # מימין: הקנונית
        for i, f in enumerate(frames):
            if f:
                sheet.paste(face_crop(cv2.imread(str(f)), matcher, size), (label_w + (3 - i) * size, y))
        idn = r["identity"]
        verdict = "עובר" if idn["median"] >= THRESHOLD and idn["min"] >= THRESHOLD else "לא עובר"
        lines = [LABELS[key], f"זהות: חציון {idn['median']:.2f} · מינימום {idn['min']:.2f}",
                 f"סף {THRESHOLD:.2f}: {verdict} · ${r['cost']:.2f}"]
        for j, text in enumerate(lines):
            draw.text((label_w - 12, y + 40 + j * 40), _visual(text), font=font if j == 0 else small,
                      fill=(255, 255, 255) if j == 0 else ((120, 220, 140) if verdict == "עובר" else (255, 190, 90)),
                      anchor="ra")
    draw.text((label_w + 4 * size + size - 8, 4), _visual("הקנונית"), font=small, fill=(255, 214, 74), anchor="ra")
    sheet.save(out, quality=90)


def gallery(results: dict, hook: str, spend: Spend) -> str:
    css = ("body{font-family:system-ui,Heebo,Arial;background:#111;color:#eee;padding:24px}"
           ".row{display:flex;gap:14px;flex-wrap:wrap}figure{margin:0;background:#1c1c1c;border-radius:10px;"
           "padding:8px;width:300px}video{width:300px;height:533px;background:#000;border-radius:6px}"
           "figcaption{font-size:13px;line-height:1.5;margin-top:6px}.ok{color:#7d7}.bad{color:#fb5}")
    figs = []
    for key, r in results.items():
        if not r.get("file"):
            figs.append(f"<figure><b>{html.escape(LABELS[key])}</b><br><span class=bad>"
                        f"{html.escape(r.get('error', 'לא רץ'))}</span></figure>")
            continue
        idn = r["identity"]
        ok = idn["median"] >= THRESHOLD and idn["min"] >= THRESHOLD
        figs.append(f"<figure><video src=\"{r['file']}\" controls playsinline preload=metadata></video>"
                    f"<figcaption><b>{html.escape(LABELS[key])}</b><br>"
                    f"<span class={'ok' if ok else 'bad'}>זהות: חציון {idn['median']:.2f} · מינימום "
                    f"{idn['min']:.2f} · פנים ב-{idn['faces']}/{idn['frames']}</span><br>"
                    f"עלות ${r['cost']:.2f} · {r.get('seconds', 0):.1f}s · {html.escape(r.get('model', ''))}"
                    f"</figcaption></figure>")
    return (f"<!DOCTYPE html><html lang=he dir=rtl><head><meta charset=utf-8><title>talk bake-off</title>"
            f"<style>{css}</style></head><body><h1>נועה מדברת · השוואה</h1>"
            f"<p>hook: \"{html.escape(hook)}\" · סף זהות מול noa_canonical: {THRESHOLD:.2f} · "
            f"עלות כוללת ${spend.total:.2f} · <a href=compare.jpg>compare.jpg</a> · <a href=costs.txt>costs.txt</a></p>"
            f"<div class=row>{''.join(figs)}</div><p><img src=compare.jpg style=\"max-width:100%\"></p></body></html>")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--product", default="1005008248127286")
    ap.add_argument("--run", default="20261219-122334")
    ap.add_argument("--cap", type=float, default=4.0)
    ap.add_argument("--only", default="A,B,B2,C")
    args = ap.parse_args()
    wanted = [k.strip() for k in args.only.split(",") if k.strip()]
    from src.core.settings import get_content_credentials, load_dotenv
    from src.voice.base import load_words
    load_dotenv(ROOT / ".env")     # קריאה בלבד, כמו main.py
    key = get_content_credentials().get("fal_key", "")
    if not key:
        print("חסר FAL_KEY")
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    work = OUT / "work"
    work.mkdir(exist_ok=True)
    voice = ROOT / "output/lab" / args.run / args.product / "voice.mp3"
    words = load_words(voice)
    hook, seconds = opening_line(words, 3.8)
    audio = cut_audio(voice, seconds, work / "hook.mp3")
    print(f"hook: \"{hook}\" ({seconds:.2f}s)")
    fal = FalAvatar(key, {"image_path": str(CANONICAL), "timeout_seconds": 900, "poll_seconds": 5}, work)
    matcher = FaceMatcher(CANONICAL)
    spend = Spend(args.cap)
    state_file = OUT / "results.json"
    results: dict = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    image_url, audio_url = fal.upload(CANONICAL), fal.upload(audio)

    def finish(name: str, result: dict, model: str, cost: float) -> None:
        out = OUT / f"{name}.mp4"
        fal.save_video(result, out)
        results[name] = {"file": out.name, "model": model, "cost": round(cost, 4),
                         "seconds": round(probe_seconds(out), 2), "identity": identity(out, matcher, work)}
        idn = results[name]["identity"]
        print(f"  {name}: זהות חציון {idn['median']:.2f} מינימום {idn['min']:.2f} ({idn['faces']}/{idn['frames']})")
        state_file.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    def attempt(name: str, fn) -> None:
        if name not in wanted or (results.get(name) or {}).get("file"):
            return
        print(f"{LABELS[name]}")
        try:
            fn()
        except AvatarError as exc:
            results[name] = {"error": str(exc)[:300]}
            print(f"  נכשל: {exc}")
            state_file.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    veo = work / "veo_canonical.mp4"
    veo_url = {"url": ""}

    def ensure_veo() -> str:
        if veo.exists() and veo_url["url"]:
            return veo_url["url"]
        if not veo.exists():
            spend.need(4 * PRICES["veo"], "Veo")
            result = fal.run(VEO_MODEL, {"prompt": VEO_PROMPT + " " + EMOTION, "image_url": image_url,
                                         "aspect_ratio": "9:16", "duration": "4s", "resolution": "720p",
                                         "generate_audio": False, "negative_prompt": VEO_NEGATIVE})
            fal.save_video(result, veo)
            spend.add(4 * PRICES["veo"], "Veo 3.1 Fast 4s מהקנונית")
            results["veo"] = {"identity": identity(veo, matcher, work)}
            print(f"  קליפ Veo לפני lip-sync: זהות {results['veo']['identity']}")
        veo_url["url"] = fal.upload(veo)
        return veo_url["url"]

    def run_a() -> None:
        url = ensure_veo()
        spend.need(seconds * PRICES["sync"] + 0.05, "sync v2 pro")
        result = fal.run(SYNC_MODEL, {"video_url": url, "audio_url": audio_url, "sync_mode": "cut_off"})
        cost = (_duration(result) or seconds) * PRICES["sync"]
        spend.add(cost, "sync lipsync v2 pro")
        finish("A", result, f"{VEO_MODEL} + {SYNC_MODEL}", 4 * PRICES["veo"] + cost)

    def run_b() -> None:
        spend.need(max(seconds, 3) * PRICES["omnihuman"], "OmniHuman")
        result = fal.run(OMNI_MODEL, {"image_url": image_url, "audio_url": audio_url, "resolution": "720p",
                                      "prompt": "A woman talking naturally to a phone camera. " + EMOTION})
        cost = (_duration(result) or seconds) * PRICES["omnihuman"]
        spend.add(cost, "OmniHuman 1.5")
        finish("B", result, OMNI_MODEL, cost)

    def run_b2() -> None:
        spend.need(max(seconds, 5) * PRICES["kling"], "Kling Avatar")
        result = fal.run(KLING_MODEL, {"image_url": image_url, "audio_url": audio_url,
                                       "prompt": "A woman talking naturally to a phone camera. " + EMOTION})
        cost = (_duration(result) or seconds) * PRICES["kling"]
        spend.add(cost, "Kling AI Avatar v2 Pro")
        finish("B2", result, KLING_MODEL, cost)

    def run_c() -> None:
        url = ensure_veo()
        spend.need(PRICES["latentsync"], "LatentSync")
        result = fal.run(LATENT_MODEL, {"video_url": url, "audio_url": audio_url})
        spend.add(PRICES["latentsync"], "LatentSync")
        finish("C", result, f"{VEO_MODEL} + {LATENT_MODEL}", 4 * PRICES["veo"] + PRICES["latentsync"])

    for name, fn in (("A", run_a), ("B", run_b), ("B2", run_b2), ("C", run_c)):
        attempt(name, fn)
    shown = {k: results[k] for k in ("A", "B", "B2", "C") if k in results}
    compare_sheet(shown, matcher, work, OUT / "compare.jpg")
    previous = (OUT / "costs.txt").read_text(encoding="utf-8") if (OUT / "costs.txt").exists() else ""
    (OUT / "costs.txt").write_text(previous + "\n".join(spend.lines) + f"\nסה\"כ בריצה ${spend.total:.3f}\n",
                                   encoding="utf-8")
    (OUT / "index.html").write_text(gallery(shown, hook, spend), encoding="utf-8")
    print(f"עלות ${spend.total:.2f} · {OUT / 'index.html'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
