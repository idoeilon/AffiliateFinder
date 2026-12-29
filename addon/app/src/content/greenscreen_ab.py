"""greenscreen בייצור, כזרוע A/B: ריל אחד ליומיים (feature "greenscreen").

נועה מדברת לאורך כל הקריינות (lip-sync של fal על קליפ מהספרייה ב-ping-pong), חתוכה מהרקע בתחתית
המסך, ומאחוריה תמונות המוצר - הקומפוזיציה והבדיקות של src/lab/greenscreen.py (render + visual_qa).

שונה מהמעבדה, כדי לרוץ על ה-Pi (Alpine, בלי numpy / onnxruntime / cv2):
- החיתוך: alpha שחושב מראש לקליפ (scripts/greenscreen_matte.py, MODNet במחשב הפיתוח) ומחובר לקליפ
  המסונכרן עם ffmpeg בלבד (alphamerge). lip-sync לא מזיז את הזמן ואת הגוף, רק את הפה (נמדד: IoU 0.99+).
  קליפ ששונה (sha256 אחר מה-json) = לא עושים greenscreen.
- בדיקת הזהות: כמו "נועה מדברת" בייצור - השוואה לקליפ הנהיגה (בלי OpenCV, עובד ב-Pi) ו-SFace כשזמין,
  עם הסף של greenscreen (min_identity 0.74, החלטת הבעלים 29.12.2026).

עלות: lip-sync על כל הקריינות (sync v2 pro, לפי כל שנייה שהתחילה). ההערכה נבדקת מול cap_usd לפני
הקריאה; מעל = ריל רגיל. ה-cache לפי הקריינות והקליפ: רינדור חוזר של אותה טיוטה לא משלם שוב.
התור "אחד ליומיים" נרשם ב-DB לפני ההוצאה (גם כשהריל נכשל - לא מנסים שוב באותו יום).
כל כשל = ריל רגיל (הקוד ב-runner.render_one ממשיך לתבנית הרגילה).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import math
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULTS = {
    "enabled": True,          # option greenscreen_enabled (/disable greenscreen)
    "every_days": 2,          # ריל greenscreen אחד לכל every_days ימים
    "cap_usd": 1.5,           # תקרת fal לריל (הערכה לפני הקריאה)
    "clip": "problem_1",      # הקליפ מהספרייה (חייב alpha ב-assets/greenscreen)
    "min_identity": 0.74,     # SFace מול התמונה הקנונית (כשזמין)
    "tail_seconds": 1.2,      # אחרי הקריינות (כרטיס המחיר)
}
STATE_KEY = "greenscreen:last"
MATTE_DIR = Path(__file__).resolve().parent.parent.parent / "assets" / "greenscreen"


class GreenscreenError(RuntimeError):
    pass


def settings(config: dict, options: dict | None = None) -> dict:
    cfg = {**DEFAULTS, **(((config or {}).get("content") or {}).get("greenscreen") or {})}
    if options and options.get("greenscreen_enabled") is not None:
        cfg["enabled"] = bool(options["greenscreen_enabled"])
    return cfg


# ---------- התור: אחד ליומיים ----------

def due(db_path: Path | None, now: datetime, cfg: dict) -> bool:
    """לפי תאריך (לא שעות): הריצה היומית באותה שעה לא מפספסת יום בגלל כמה שניות."""
    if not db_path:
        return False
    from src.core.events import get_state
    last = get_state(db_path, STATE_KEY)
    if not last:
        return True
    try:
        prev = datetime.fromisoformat(last)
    except ValueError:
        return True
    return (now.date() - prev.date()).days >= int(cfg["every_days"])


def mark(db_path: Path, now: datetime) -> None:
    from src.core.events import set_state
    set_state(db_path, STATE_KEY, now.isoformat())


# ---------- חיתוך בלי numpy ----------

def noa_filter(face_top: float) -> str:
    """מהקליפ (כל גודל) ל-NOA_W x NOA_H: מסך מלא, מהראש עד המותניים. אותו פילטר לקליפ ול-alpha."""
    from src.lab.greenscreen import CROP_H, NOA_H, NOA_W, crop_top
    from src.content.video import FPS, H, W
    return (f"fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
            f"crop={W}:{CROP_H}:0:{crop_top(face_top)},scale={NOA_W}:{NOA_H}")


def matte_for(clip) -> Path:
    """ה-alpha של הקליפ. אין / הקליפ השתנה מאז שחושב = GreenscreenError (לא ממציאים חיתוך)."""
    video, meta_path = MATTE_DIR / f"{clip.name}_alpha.mp4", MATTE_DIR / f"{clip.name}_alpha.json"
    if not video.exists() or not meta_path.exists():
        raise GreenscreenError(f"אין alpha לקליפ {clip.name} (scripts/greenscreen_matte.py)")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("clip_sha256") != hashlib.sha256(Path(clip.path).read_bytes()).hexdigest():
        raise GreenscreenError(f"הקליפ {clip.name} השתנה מאז שה-alpha חושב - להריץ שוב את greenscreen_matte.py")
    return video


def pingpong(src: Path, seconds: float, out: Path, ffmpeg: str = "ffmpeg") -> Path:
    """קדימה-אחורה בלולאה עד seconds - אותו סדר פריימים כמו ה-alpha (קדימה ואז אחורה)."""
    from src.content.video import FPS, _run
    once = out.with_name(out.stem + "_once.mp4")
    _run([ffmpeg, "-y", "-v", "error", "-i", str(src), "-filter_complex",
          f"[0:v]fps={FPS},split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]", "-map", "[v]", "-an",
          "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(once)])
    _run([ffmpeg, "-y", "-v", "error", "-stream_loop", "-1", "-i", str(once), "-t", f"{seconds:.3f}", "-an",
          "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", str(out)])
    return out


def cutout(synced: Path, matte: Path, face_top: float, out: Path, ffmpeg: str = "ffmpeg") -> Path:
    """נועה עם שקיפות (qtrle): הקליפ המסונכרן + ה-alpha באותו אינדקס פריים, ffmpeg בלבד."""
    from src.avatar.identity import probe_seconds
    from src.content.video import _run
    out.parent.mkdir(parents=True, exist_ok=True)
    seconds = probe_seconds(synced, ffmpeg)
    _run([ffmpeg, "-y", "-v", "error", "-i", str(synced), "-stream_loop", "-1", "-i", str(matte),
          "-filter_complex", f"[0:v]{noa_filter(face_top)}[rgb];[1:v]format=gray[a];"
          f"[rgb][a]alphamerge,format=argb[v]", "-map", "[v]", "-t", f"{seconds:.3f}", "-c:v", "qtrle", str(out)])
    return out


# ---------- lip-sync על כל הקריינות ----------

def estimate(seconds: float, per_second: float) -> tuple[int, float]:
    from src.finance.ledger import lipsync_cost
    return lipsync_cost(seconds, per_second)


def verify(talk, synced: Path, drive_clip, min_identity: float) -> str:
    """כמו TalkOpening.verify, עם הסף של greenscreen: SFace (אם יש OpenCV) + השוואה לקליפ הנהיגה."""
    from src.avatar import identity
    icfg = talk.cfg["identity"]
    checks = []
    if identity.sface_available():
        try:
            matcher = identity.FaceMatcher(talk.reference)
            checks.append(identity.check_clip(synced, matcher, max(float(icfg["threshold"]), float(min_identity)),
                                              int(icfg["frames"]), talk.ffmpeg))
        except identity.IdentityError as exc:
            log.info("greenscreen: SFace לא זמין (%s) - רק השוואה לקליפ הנהיגה", exc)
    checks.append(identity.check_against_source(synced, drive_clip.path, drive_clip.face,
                                                float(icfg["consistency"]), int(icfg["frames"]), talk.ffmpeg))
    text = " · ".join(r.text() for r in checks)
    if not all(r.ok for r in checks):
        raise GreenscreenError(f"בדיקת הזהות נכשלה: {text}")
    return text


def lipsync(talk, clip, voice: Path, seconds: float, workdir: Path, cfg: dict) -> tuple[Path, float, str]:
    """(הקליפ המסונכרן, עלות, טקסט הזהות). מעל התקרה = GreenscreenError לפני כל קריאה."""
    from src.avatar.fal import AvatarError, _duration
    from src.avatar.talk import _file_hash
    tcfg = talk.cfg
    billed, cost = estimate(seconds, float(tcfg["lipsync_per_second"]))
    if cost > float(cfg["cap_usd"]):
        raise GreenscreenError(f"הערכה ${cost:.2f} ({billed}s) מעל התקרה ${float(cfg['cap_usd']):g} לריל")
    workdir.mkdir(parents=True, exist_ok=True)
    talk.cache_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(f"{tcfg['lipsync_model']}|{tcfg['sync_mode']}|{_file_hash(voice)}|{clip.name}".encode()).hexdigest()[:16]
    out = talk.cache_dir / f"greenscreen_{key}.mp4"
    drive = pingpong(clip.path, seconds, workdir / "drive.mp4", talk.ffmpeg)
    drive_clip = dataclasses.replace(clip, path=drive)
    if out.exists():
        log.info("greenscreen: lip-sync מה-cache (%s)", out.name)
        return out, 0.0, verify(talk, out, drive_clip, cfg["min_identity"])
    tmp = out.with_name(out.stem + ".part.mp4")
    try:
        payload = {"video_url": talk.fal.upload(drive), "audio_url": talk.fal.upload(voice),
                   "sync_mode": tcfg["sync_mode"]}
        log.info("greenscreen: lip-sync לכל הקריינות (%s, %.1fs, הערכה $%.2f)", tcfg["lipsync_model"], seconds, cost)
        result = talk.fal.run(tcfg["lipsync_model"], payload)
        talk.fal.save_video(result, tmp)
    except AvatarError as exc:
        tmp.unlink(missing_ok=True)
        raise GreenscreenError(f"lip-sync נכשל: {exc}") from None
    from src.finance.ledger import track_fal_usd
    billed, cost = estimate(_duration(result) or seconds, float(tcfg["lipsync_per_second"]))
    track_fal_usd(billed, "seconds", cost, f"{tcfg['lipsync_model']} (greenscreen)")
    try:
        text = verify(talk, tmp, drive_clip, cfg["min_identity"])
    except GreenscreenError:
        tmp.replace(out.with_name(out.stem + ".rejected.mp4"))     # לא נשאר ב-cache
        raise
    tmp.replace(out)
    return out, round(cost, 4), text


# ---------- הריל ----------

def make_reel(draft, out: Path, cfg: dict, gcfg: dict, talk, words: list, voice: Path, music, music_offset: float,
              client, db_path: Path | None, output_dir: Path) -> dict:
    """lip-sync -> חיתוך -> render של greenscreen -> visual_qa (כמו כל תבנית). מחזיר פרטים לדיווח.
    GreenscreenError / VideoError / OSError = הקורא ממשיך לתבנית הרגילה."""
    from src.content import video_check
    from src.content.runner import image_params, vet_product_images, visual_qa
    from src.lab import greenscreen as g
    clip = next((c for c in talk.clips if c.name == gcfg["clip"]), None)
    if clip is None:
        raise GreenscreenError(f"אין קליפ {gcfg['clip']} בספרייה")
    matte = matte_for(clip)
    seconds = float(draft.voice_seconds or (words[-1].end if words else 0))
    if seconds <= 0:
        raise GreenscreenError("אין אורך קריינות")
    work = output_dir / "content" / "greenscreen" / out.stem
    synced, cost, identity_text = lipsync(talk, clip, voice, seconds, work, gcfg)
    noa = cutout(synced, matte, clip.face[1], work / "noa.mov", talk.ffmpeg)
    draft.template, draft.template_variant, draft.visual_qa = "greenscreen", "", {}
    hints: dict = {}
    excluded = vet_product_images(draft, cfg, client, hints, db_path)
    vcfg = {**video_check.CHECK_DEFAULTS, **(cfg.get("video_check") or {})}
    total = round(seconds + float(gcfg["tail_seconds"]), 3)
    kwargs = {"noa": noa, "face": clip.face, "voice": voice, "words": words, "total": total, "music": music,
              "music_offset": music_offset, "image_hints": hints, "exclude_images": sorted(excluded),
              **image_params(draft, cfg, db_path, vcfg)}
    manifest: dict = {}
    g.render(draft, out, Path(cfg["font_file"]), cfg["ffmpeg"], manifest=manifest, **kwargs)
    visual_qa(draft, out, manifest, kwargs, cfg, output_dir, client, render=g.render)
    if draft.visual_qa and not draft.visual_qa.get("ok"):
        # זרוע הניסוי לא יוצאת עם ❌: ריל רגיל במקומה (ה-lip-sync נשאר ב-cache)
        raise GreenscreenError("הבדיקה הוויזואלית נכשלה: " + "; ".join(draft.visual_qa.get("reasons") or [])[:200])
    draft.template, draft.template_variant, draft.noa_opening = "greenscreen", "greenscreen", "on"
    return {"cost_usd": cost, "identity": identity_text, "seconds": total, "clip": clip.name,
            "billed": math.ceil(seconds)}
