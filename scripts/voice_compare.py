"""השוואת קולות לנועה (לא חלק מהפייפליין).

tts:  קולות נשיים צעירים בעברית מה-Voice Library של ElevenLabs (דנית + מועמדים), כל אחד מקריא את הקריינות
      המלאה של משקל המטבח עם אותו מודל ואותן הגדרות כמו הפרופיל noa_he (eleven_v4_turbo, speed 1.1).
      מחיר: תווים של ElevenLabs בלבד. דף שמיעה: output/lab/voices/index.html.
sync: lip-sync של ה-hook ("העוגה שוב יצאה יבשה?") של כל קול נבחר על הקליפ problem_i2v_3 (קליפ ה-raw;
      החלון נבחר מחדש לפי אורך ה-hook של אותו קול, באותם כללי עיניים/זהות). דורש --cap (תקרת fal).

python scripts/voice_compare.py tts
python scripts/voice_compare.py sync --voices danit,maya,zina,dalit --cap 0.6
"""

from __future__ import annotations

import argparse
import html
import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from src.avatar import landmarks  # noqa: E402
from src.avatar.landmarks import LandmarkError  # noqa: E402

OUT = ROOT / "output/lab/voices"
DRAFT = ROOT / "output/lab/20261219-122334/1005008248127286/draft.json"
CLIP = ROOT / "output/lab/talk_library_v2/problem_i2v_3_raw.mp4"
CANONICAL = ROOT / "assets/avatar/noa_canonical.png"
SYNC_MODEL = "fal-ai/sync-lipsync/v2/pro"
SYNC_PER_SECOND = 0.0833      # $5 לדקה; fal מעגל לשנייה שלמה

# (מפתח, voice_id) - הפרטים (שם, מבטא, תיאור) נשלפים מה-Voice Library בזמן הריצה
VOICES = [("danit", "s0T0DT6EAPeX57MQpn3I"), ("dalit", "MEuFCMd6dNJqQaLoEa8r"), ("zina", "Tbj9UQjXon5RB9MPEyc2"),
          ("ronit", "MaM4vxmqWxP0xmLoyjXl"), ("maya", "DwEX1bYIaaaG9Hn19vOi"), ("tamar", "PhPWomYAknMwwIN7FAh0")]


def credentials() -> dict:
    from src.core.settings import get_content_credentials, load_dotenv
    load_dotenv(ROOT / ".env")     # קריאה בלבד
    return get_content_credentials()


def library_info(key: str) -> dict:
    """פרטי הקולות מה-Voice Library המשותפת (שם, מבטא, גיל, תיאור, פופולריות)."""
    import requests
    r = requests.get("https://api.elevenlabs.io/v1/shared-voices", headers={"xi-api-key": key},
                     params={"language": "he", "gender": "female", "page_size": 100}, timeout=30)
    if not r.ok:
        return {}
    return {v["voice_id"]: v for v in r.json().get("voices", [])}


def profile() -> dict:
    import yaml
    cfg = yaml.safe_load((ROOT / "settings.yaml").read_text(encoding="utf-8"))
    prof = cfg["voice"]["profiles"]["noa_he"]
    if prof.get("identity"):          # הקול של נועה נעול ב-noa_identity.yaml
        from src.core import noa_identity
        prof = noa_identity.voice_profile()
    return prof


def pace(words) -> dict:
    """מדדי קצב מהתזמונים: אורך, מילים לשנייה, הפסקות ארוכות (>0.35s) והפסקה הכי ארוכה."""
    gaps = [b.start - a.end for a, b in zip(words, words[1:])]
    total = words[-1].end if words else 0.0
    return {"seconds": round(total, 2), "wps": round(len(words) / total, 2) if total else 0.0,
            "long_pauses": sum(g > 0.35 for g in gaps), "max_pause": round(max(gaps), 2) if gaps else 0.0}


def page(rows: list[dict], text: str, synced: list[dict]) -> str:
    css = ("body{font-family:system-ui,Heebo,Arial;background:#111;color:#eee;padding:24px;max-width:1300px}"
           ".v{background:#1c1c1c;border-radius:10px;padding:12px 16px;margin-bottom:12px}.v b{font-size:17px}"
           ".dim{color:#aaa;font-size:13px}audio{width:100%;margin-top:8px}.row{display:flex;gap:14px;flex-wrap:wrap}"
           "figure{margin:0;background:#1c1c1c;border-radius:10px;padding:8px;width:280px}video{width:280px;"
           "height:498px;background:#000;border-radius:6px}figcaption{font-size:13px;line-height:1.6;margin-top:6px}"
           ".ok{color:#7d7}.bad{color:#fb5}a{color:#9cf}")
    items = []
    for r in rows:
        if r.get("error"):
            items.append(f"<div class=v><b>{html.escape(r['title'])}</b><br><span class=bad>"
                         f"{html.escape(r['error'])}</span></div>")
            continue
        p = r["pace"]
        items.append(f"<div class=v><b>{html.escape(r['title'])}</b> · מבטא: {html.escape(r['accent'])} · גיל: "
                     f"{html.escape(r['age'])}<div class=dim>{html.escape(r['description'])}</div>"
                     f"<div class=dim>{p['seconds']:.1f}s · {p['wps']:.2f} מילים לשנייה · הפסקות ארוכות: "
                     f"{p['long_pauses']} (הכי ארוכה {p['max_pause']:.2f}s) · שוכפל {r['clones']:,} פעמים</div>"
                     f"<audio controls preload=none src=\"{r['file']}\"></audio></div>")
    videos = ""
    if synced:
        figs = []
        for s in synced:
            ok = s["identity"]["median"] >= 0.75
            figs.append(f"<figure><video src=\"{s['file']}\" controls playsinline preload=metadata></video>"
                        f"<figcaption><b>{html.escape(s['title'])}</b><br>hook {s['hook_seconds']:.2f}s · חלון "
                        f"{s['window']['start']:.2f}s<br><span class={'ok' if ok else 'bad'}>זהות "
                        f"{s['identity']['median']:.2f} / {s['identity']['min']:.2f}</span> · עיניים עצומות "
                        f"{s['closed']:.0%}<br>עלות ${s['cost']:.2f}</figcaption></figure>")
        videos = (f"<h2>lip-sync של ה-hook על problem_i2v_3</h2><div class=row>{''.join(figs)}</div>")
    return (f"<!DOCTYPE html><html lang=he dir=rtl><head><meta charset=utf-8><title>קולות לנועה</title>"
            f"<style>{css}</style></head><body><h1>קולות לנועה · משקל מטבח</h1>"
            f"<p class=dim>eleven_v4_turbo · speed 1.1 · אותן הגדרות כמו noa_he<br>\"{html.escape(text)}\"</p>"
            f"{''.join(items)}{videos}</body></html>")


def run_tts() -> int:
    from src.voice.base import VoiceError
    from src.voice.elevenlabs import ElevenLabsVoice
    key = credentials().get("elevenlabs_api_key", "")
    if not key:
        print("חסר ELEVENLABS_API_KEY")
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    text = json.loads(DRAFT.read_text(encoding="utf-8"))["voiceover"]
    prof = profile()
    info = library_info(key)
    rows, chars = [], 0
    for name, voice_id in VOICES:
        v = info.get(voice_id, {})
        row = {"key": name, "voice_id": voice_id, "title": v.get("name", name), "accent": v.get("accent") or "",
               "age": v.get("age") or "", "description": v.get("description") or "",
               "clones": v.get("cloned_by_count") or 0}
        out = OUT / f"{name}.mp3"
        try:
            voice = ElevenLabsVoice(key, voice_id, prof["model"], prof.get("language_code") or "he", prof,
                                    pronunciation=prof.get("pronunciation"))
            result = voice.synthesize(text, out)
            result.save_words()
            chars += result.characters
            row.update(file=out.name, pace=pace(result.words))
            print(f"{name}: {row['title']} · {row['pace']}")
        except VoiceError as exc:
            row["error"] = str(exc)[:200]
            print(f"{name}: נכשל - {row['error']}")
        rows.append(row)
    (OUT / "voices.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "index.html").write_text(page(rows, text, []), encoding="utf-8")
    print(f"{chars} תווים (~{chars * 0.5:.0f} קרדיטים ב-turbo) · {OUT / 'index.html'}")
    return 0


def run_sync(voices: list[str], cap: float) -> int:
    import cv2  # noqa: F401
    from src.avatar import eyes
    from src.avatar.fal import AvatarError, FalAvatar, _duration, cut_audio, opening_line
    from src.avatar.identity import FaceMatcher
    from src.voice.base import load_words
    from talk_bakeoff import identity
    from talk_library_v2 import Spend, trim
    key = credentials().get("fal_key", "")
    rows = json.loads((OUT / "voices.json").read_text(encoding="utf-8"))
    by_key = {r["key"]: r for r in rows if r.get("file")}
    work = OUT / "work"
    work.mkdir(parents=True, exist_ok=True)
    fal = FalAvatar(key, {"image_path": str(CANONICAL), "timeout_seconds": 900, "poll_seconds": 5}, work)
    matcher = FaceMatcher(CANONICAL)
    spend = Spend(cap, key)
    mesh = landmarks.load()               # LandmarkError = עוצרים (ב-__main__), לפני כל קריאה בתשלום
    frames, fps = eyes.measure(CLIP, mesh, matcher)
    state = OUT / "synced.json"
    synced = {s["key"]: s for s in json.loads(state.read_text(encoding="utf-8"))} if state.exists() else {}
    for name in voices:
        if name in synced or name not in by_key:
            print(f"{name}: {'כבר קיים' if name in synced else 'אין קריינות'}")
            continue
        voice = OUT / by_key[name]["file"]
        hook, seconds = opening_line(load_words(voice), 3.8)
        w = eyes.best_window(frames, fps, seconds, len(frames) / fps)
        if w is None:
            print(f"{name}: ה-hook ({seconds:.2f}s) ארוך מהקליפ")
            continue
        estimate = seconds * SYNC_PER_SECOND + 0.02
        if not spend.can(estimate):
            print(f"⛔ התקרה ${cap:g} עוצרת לפני {name}: הוצאו ${spend.total:.2f}, הבא ~${estimate:.2f}")
            break
        audio = cut_audio(voice, seconds, work / f"{name}_hook.mp3")
        window = trim(CLIP, w.start, seconds, work / f"{name}_window.mp4")
        print(f"{name}: \"{hook}\" {seconds:.2f}s, חלון {w.start:.2f}s ({'עבר' if w.ok else '; '.join(w.reasons)})")
        try:
            before = spend.balance()
            result = fal.run(SYNC_MODEL, {"video_url": fal.upload(window), "audio_url": fal.upload(audio),
                                          "sync_mode": "cut_off"})
            cost, measured = spend.charged(before, estimate)
            spend.add(cost, f"sync {name}", measured)
        except AvatarError as exc:
            print(f"  נכשל: {exc}")
            continue
        out = OUT / f"talk_{name}.mp4"
        fal.save_video(result, out)
        sframes, _ = eyes.measure(out, mesh)
        synced[name] = {"key": name, "title": by_key[name]["title"], "file": out.name, "hook_seconds": seconds,
                        "window": w.__dict__, "cost": cost, "identity": identity(out, matcher, work / f"id_{name}"),
                        "closed": round(sum(f.closed for f in sframes) / max(len(sframes), 1), 3),
                        "seconds": _duration(result)}
        state.write_text(json.dumps(list(synced.values()), ensure_ascii=False, indent=2), encoding="utf-8")
    text = json.loads(DRAFT.read_text(encoding="utf-8"))["voiceover"]
    order = [synced[v] for v in voices if v in synced]
    (OUT / "index.html").write_text(page(rows, text, order), encoding="utf-8")
    print(f"עלות fal בריצה ${spend.total:.2f} · {OUT / 'index.html'}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("tts", "sync"))
    ap.add_argument("--voices", default="")
    ap.add_argument("--cap", type=float, default=0.0)
    args = ap.parse_args()
    if args.step == "tts":
        return run_tts()
    if args.cap <= 0:
        print("sync דורש --cap (תקרת fal בדולרים)")
        return 1
    return run_sync([v.strip() for v in args.voices.split(",") if v.strip()], args.cap)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except LandmarkError as exc:          # גם באמצע ריצה: עוצרים, לא מעבירים מועמד בלי מדידה
        print(landmarks.STOP.format(reason=exc))
        raise SystemExit(2)
