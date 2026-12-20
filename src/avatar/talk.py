"""פתיחת "נועה מדברת" לכל ריל: קליפ מספריית Veo מוכנה + lip-sync על ה-hook.

הספרייה (assets/avatar/talk_library/talk_library.yaml, v2) נוצרת פעם אחת
(scripts/talk_library_v2.py): קליפים של Veo ישר מ-noa_canonical.png, בלי אודיו, לפי רגש
(problem / curious / fact / excited), בחלון עם עיניים פקוחות ופה שקט (src/avatar/eyes.py). כל קליפ
עבר בדיקת זהות (SFace מול noa_canonical.png) לפני שנשמר. בכל ריל:
1. הרגש לפי סוג ה-hook (EMOTION_FOR), וקליפ אקראי מהרגש הזה - לא אותו קליפ פעמיים ברצף
   (הקודם נשמר ב-talk_last.json ב-cache). אין קליפ לרגש = מכל הספרייה.
2. lip-sync (sync-lipsync v2 pro ב-fal) עם משפט הפתיחה מהקריינות - בערך 0.17$ (לפי שנייה שהתחילה).
   שער סנכרון פה-קול (src/avatar/mouth.py): מתחת ל-0.25 - ניסיון נוסף אחד, והטוב מהשניים נשאר.
3. בדיקת זהות על התוצאה: SFace מול תמונת הבסיס כשיש OpenCV (במחשב הפיתוח), ובכל מקרה
   השוואה לקליפ המקורי מהספרייה (Pillow בלבד, עובד גם ב-Pi).
4. נכשל (fal, בדיקת זהות) = ריל בלי פנים של נועה (קליפ התגובה כבוי: פה סגור בזמן הקריינות).

cache לפי טקסט ה-hook: אותו hook (למשל רינדור חוזר של אותה טיוטה) = אותו קובץ, בלי עלות.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
from dataclasses import dataclass
from pathlib import Path

import yaml

from src.avatar.fal import HOOK_TAIL, AvatarError, FalAvatar, _duration, cut_audio, opening_line
from src.avatar.identity import IdentityError, IdentityResult
from src.core import noa_identity

log = logging.getLogger(__name__)

MODES = ("talk", "reactions")
EMOTIONS = ("problem", "curious", "fact", "excited")
# סוג ה-hook (src/content/writer.py HOOK_TYPES) -> הרגש של הקליפ
EMOTION_FOR = {"problem": "problem", "pov": "problem", "question": "curious", "curiosity": "curious",
               "number": "fact", "price": "excited"}

# הפרומפט וה-negative של Veo (הסגנון העדין) - מקובץ הזהות של נועה (assets/avatar/noa_identity.yaml).
# VEO_PROMPT בלי רגש; לקליפ לפי רגש: noa_identity.veo_prompt(emotion). משותף גם למעבדה (src/lab/style.py).
VEO_PROMPT = noa_identity.veo_prompt()
VEO_NEGATIVE = noa_identity.veo_negative()


def emotion_for(hook_type: str) -> str:
    return EMOTION_FOR.get(str(hook_type or "").strip(), "fact")

TALK_DEFAULTS = {
    "library": noa_identity.talk_library(),     # נעול בקובץ הזהות, בלי דריסה מ-settings
    "lipsync_model": "fal-ai/sync-lipsync/v2/pro",
    "lipsync_per_second": 0.0833,  # sync v2 pro ($5 לדקה); fal מעגל לשנייה שלמה (נמדד 19.12.2026)
    "sync_mode": "cut_off",
    "crossfade": 0.3,
    "timeout_seconds": 600,
    "poll_seconds": 5,
    # בדיקת זהות: SFace מול תמונת הבסיס (כיול: אותה דמות 0.67-0.88, אחרות 0.30-0.55),
    # והשוואה לקליפ המקורי (החלק העליון של הפנים כמעט זהה אחרי lip-sync). כיול על lip-sync אמיתי:
    # מול הקליפ המקורי 0.96-0.97, מול קליפים אחרים של נועה מהספרייה 0.73-0.85
    "identity": {"threshold": 0.60, "frames": 8, "consistency": 0.92},
    # שער סנכרון פה-קול (src/avatar/mouth.py): מתחת ל-min - lip-sync נוסף אחד (~$0.17), ונשאר הטוב
    # מהשניים. בלי mediapipe (ה-Pi) - לא נמדד ולא חוסם
    "sync_gate": {"min": 0.25, "retries": 1},
}


class TalkError(RuntimeError):
    pass


def talk_settings(avatar_cfg: dict) -> dict:
    """avatar.talk ב-settings.yaml מעל ברירות המחדל. הספרייה תמיד מקובץ הזהות של נועה."""
    cfg = {**TALK_DEFAULTS, **(avatar_cfg.get("talk") or {})}
    if cfg["library"] != noa_identity.talk_library():
        log.warning("avatar.talk.library (%s) לא בשימוש: הספרייה נעולה ב-noa_identity.yaml", cfg["library"])
        cfg["library"] = noa_identity.talk_library()
    cfg["identity"] = {**TALK_DEFAULTS["identity"], **((avatar_cfg.get("talk") or {}).get("identity") or {})}
    return cfg


def avatar_mode(avatar_cfg: dict) -> str:
    mode = str(avatar_cfg.get("mode") or "talk").strip().lower()
    if mode not in MODES:
        log.warning("avatar.mode לא מוכר (%s) - talk", mode)
        mode = "talk"
    return mode


@dataclass
class LibraryClip:
    path: Path
    name: str
    description: str
    identity: float
    seconds: float
    face: list[float]      # [x0, y0, x1, y1] כשבר מהפריים (איחוד הפנים בכל הקליפ)
    emotion: str = ""      # problem / curious / fact / excited

    def face_box(self, w: int = 1080, h: int = 1920) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = self.face
        return (round(x0 * w), round(y0 * h), round(x1 * w), round(y1 * h))


def load_library(path: str | Path) -> list[LibraryClip]:
    """הקליפים בספרייה (רק מה שקיים בדיסק)."""
    path = Path(path)
    if not path.is_file():
        return []
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    clips = []
    for row in data.get("clips") or []:
        clip = path.parent / str(row.get("file", ""))
        if row.get("file") and clip.is_file():
            clips.append(LibraryClip(clip, str(row.get("name") or clip.stem), str(row.get("description") or ""),
                                     float(row.get("identity") or 0), float(row.get("seconds") or 0),
                                     [float(v) for v in (row.get("face") or [0.25, 0.15, 0.75, 0.5])],
                                     str(row.get("emotion") or "")))
    return clips


def pick(clips: list[LibraryClip], last: str = "", rng=random, emotion: str = "") -> LibraryClip:
    """קליפ אקראי מהרגש (אין קליפ לרגש = מכולם), לא אותו קליפ פעמיים ברצף (אם יש יותר מאחד)."""
    if emotion:
        clips = [c for c in clips if c.emotion == emotion] or clips
    options = [c for c in clips if c.name != last] or clips
    return rng.choice(options)


def _digest(*parts) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(str(part).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()[:16]


def _file_hash(path: Path | None) -> str:
    """sha256 קצר של קובץ ("" = אין קובץ)."""
    if not path or not Path(path).exists():
        return ""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]


def _clip_seconds(path: Path, ffmpeg: str = "ffmpeg") -> float:
    """אורך הקליפ אחרי lip-sync (ffprobe). 0 = לא ידוע."""
    import shutil
    import subprocess
    probe = shutil.which("ffprobe") or shutil.which(str(Path(shutil.which(ffmpeg) or ffmpeg).with_name("ffprobe")))
    if not probe:
        return 0.0
    try:
        out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                              str(path)], capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip())
    except (ValueError, OSError, subprocess.SubprocessError):
        return 0.0


def intro_window(words: list, text: str, seconds: float, clip_seconds: float = 0.0) -> tuple[float, float, float]:
    """כמה זמן הפנים של נועה על המסך: עד סוף משפט הפתיחה + HOOK_TAIL, אבל לא אחרי שהקליפ המדבר
    נגמר ולא אחרי שהקריינית ממשיכה לדבר - אסור פנים עם פה סגור בזמן הקריינות.
    מחזיר (אורך הפתיחה, סוף ה-hook בקול, תחילת המילה הבאה או 0 אם אין)."""
    count = len(text.split())
    hook_end = float(words[count - 1].end) if 0 < count <= len(words) else seconds
    next_start = float(words[count].start) if count < len(words) else 0.0
    # sync_mode cut_off: הקליפ באורך האודיו של ה-hook (seconds), כשאי אפשר למדוד אותו
    end = min(hook_end + HOOK_TAIL, clip_seconds if clip_seconds > 0 else seconds)
    if next_start:
        end = min(end, next_start)
    return round(end, 3), round(hook_end, 3), round(next_start, 3)


class TalkOpening:
    """פתיחת "נועה מדברת" לריל: בחירה מהספרייה, lip-sync, בדיקת זהות, cache."""

    def __init__(self, fal: FalAvatar, cfg: dict, clips: list[LibraryClip], reference: Path, cache_dir: Path,
                 ffmpeg: str = "ffmpeg", rng=random, sface=None, consistency=None, sync=None):
        """sface(path) / consistency(path, clip) -> IdentityResult, sync(video, audio) -> float | None:
        לבדיקות (ברירת מחדל: האמיתיות)."""
        if not clips:
            raise TalkError("ספריית נועה מדברת ריקה")
        self.fal = fal
        self.cfg = cfg
        self.clips = clips
        self.reference = Path(reference)
        self.cache_dir = Path(cache_dir)
        self.ffmpeg = ffmpeg
        self.rng = rng
        self._sface = sface
        self._consistency = consistency
        self._sync = sync

    # ----- cache ו"לא פעמיים ברצף" -----

    def _hook_key(self, text: str, voice: Path | None = None) -> str:
        """המפתח של ה-cache: הטקסט, מודל ה-lip-sync, ו-sha256 של הקריינות. אותו טקסט בקריינות חדשה
        (קול / הגייה אחרים) = lip-sync חדש - הפה מסונכרן לאודיו, לא לטקסט."""
        return _digest(" ".join(text.split()), self.cfg["lipsync_model"], self.cfg["sync_mode"], _file_hash(voice))

    def cached(self, text: str, voice: Path | None = None, clip_name: str = "") -> tuple[Path, LibraryClip] | None:
        """קליפ שכבר נוצר לאותו hook ולאותה קריינות (מכל קליפ בספרייה, או רק clip_name).
        רק אם הוא חדש מקליפ הספרייה: קליפ שהוחלף באותו שם (למשל problem_1 מהספרייה הקודמת) לא יחזור מה-cache."""
        by_name = {c.name: c for c in self.clips if not clip_name or c.name == clip_name}
        for path in sorted(self.cache_dir.glob(f"talk_{self._hook_key(text, voice)}_*.mp4")):
            name = path.stem.split("_", 2)[-1]
            clip = by_name.get(name)
            if clip and path.stat().st_size > 0 and path.stat().st_mtime >= clip.path.stat().st_mtime:
                return path, clip
        return None

    def _last_file(self) -> Path:
        return self.cache_dir / "talk_last.json"

    def last(self) -> str:
        try:
            return str(json.loads(self._last_file().read_text(encoding="utf-8")).get("clip", ""))
        except (OSError, ValueError):
            return ""

    def _remember(self, clip: LibraryClip) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._last_file().write_text(json.dumps({"clip": clip.name}), encoding="utf-8")

    # ----- בדיקת זהות -----

    def verify(self, video: Path, clip: LibraryClip) -> str:
        """SFace (אם יש OpenCV) + השוואה לקליפ המקורי. נכשל = TalkError. מחזיר טקסט לדיווח."""
        from src.avatar import identity
        icfg = self.cfg["identity"]
        checks: list[IdentityResult] = []
        sface = self._sface
        if sface is None and identity.sface_available():
            try:
                matcher = identity.FaceMatcher(self.reference)
                sface = lambda path: identity.check_clip(path, matcher, float(icfg["threshold"]),  # noqa: E731
                                                         int(icfg["frames"]), self.ffmpeg)
            except IdentityError as exc:
                log.info("SFace לא זמין (%s) - רק השוואה לקליפ המקורי", exc)
        if sface:
            checks.append(sface(video))
        consistency = self._consistency or (
            lambda path, c: identity.check_against_source(path, c.path, c.face, float(icfg["consistency"]),
                                                          int(icfg["frames"]), self.ffmpeg))
        checks.append(consistency(video, clip))
        text = " · ".join(r.text() for r in checks)
        log.info("נועה מדברת: %s", text)
        if not all(r.ok for r in checks):
            raise TalkError(text)
        return text

    # ----- הפקה -----

    def candidates(self, clip_name: str = "") -> list[LibraryClip]:
        """הקליפים לבחירה: כולם, או רק clip_name (בחירה ידנית). שם שלא בספרייה = TalkError."""
        if not clip_name:
            return self.clips
        chosen = [c for c in self.clips if c.name == clip_name]
        if not chosen:
            raise TalkError(f"אין קליפ {clip_name} בספרייה (קיימים: {', '.join(c.name for c in self.clips)})")
        return chosen

    def hook(self, words: list, clip_name: str = "") -> tuple[str, float]:
        """משפט הפתיחה: הכי ארוך שנכנס בקליפ הכי ארוך מבין המועמדים (פחות מרווח קטן)."""
        longest = max(c.seconds or 4.0 for c in self.candidates(clip_name))
        return opening_line(words, longest - 0.2)

    def opening(self, words: list, voice: Path, workdir: Path, hook_type: str = "", clip_name: str = "") -> dict:
        """פרמטרי הפתיחה ל-render_reel. {} = אין משפט פתיחה. TalkError = נכשל (fallback לתגובה).
        hook_type = סוג ה-hook של הטיוטה: קובע את הרגש של הקליפ. clip_name = קליפ מסוים מהספרייה
        (במקום בחירה לפי רגש); משפט הפתיחה מותאם לאורך שלו."""
        clips = self.candidates(clip_name)
        text, seconds = self.hook(words, clip_name)
        if not text or seconds < 0.8:
            return {}
        found = self.cached(text, voice, clip_name)
        cost = 0.0
        identity_text = ""
        tries: list = []
        if found:
            out, clip = found
            log.info("נועה מדברת מה-cache: \"%s\" (%s)", text, clip.name)
            try:   # מדד הסנכרון לדיווח בלבד (חינם, מקומי) - בלי lip-sync נוסף
                score = self.sync_score(out, cut_audio(voice, seconds, workdir / "talk_hook.mp3", self.ffmpeg))
            except (AvatarError, OSError):
                score = None
        else:
            fitting = [c for c in clips if (c.seconds or 4.0) - 0.2 >= seconds] or clips
            clip = fitting[0] if clip_name else pick(fitting, self.last(), self.rng, emotion_for(hook_type))
            out, cost, identity_text, score, tries = self._make(clip, text, seconds, voice, workdir)
        self._remember(clip)
        clip_seconds = _clip_seconds(out, self.ffmpeg)
        intro_seconds, hook_end, next_start = intro_window(words, text, seconds, clip_seconds)
        return {"intro": out, "intro_seconds": intro_seconds,
                "crossfade": float(self.cfg["crossfade"]), "intro_faces": [clip.face_box()],
                "talk": {"clip": clip.name, "emotion": clip.emotion, "text": text, "cost_usd": cost,
                         "identity": identity_text, "hook_end": hook_end, "next_start": next_start,
                         "clip_seconds": round(clip_seconds, 3), "sync": score, "sync_tries": tries}}

    def sync_score(self, video: Path, audio: Path) -> float | None:
        if self._sync is not None:
            return self._sync(video, audio)
        from src.avatar.mouth import sync_score
        return sync_score(video, audio, self.ffmpeg)

    def _make(self, clip: LibraryClip, text: str, seconds: float, voice: Path,
              workdir: Path) -> tuple[Path, float, str, float | None, list]:
        """lip-sync + בדיקת זהות + שער הסנכרון. מחזיר (קליפ, עלות, זהות, מדד סנכרון, המדדים של כל ניסיון)."""
        c = self.cfg
        gate = {**TALK_DEFAULTS["sync_gate"], **(c.get("sync_gate") or {})}
        workdir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        out = self.cache_dir / f"talk_{self._hook_key(text, voice)}_{clip.name}.mp4"
        try:
            audio = cut_audio(voice, seconds, workdir / "talk_hook.mp3", self.ffmpeg)
            # sync-lipsync מקבל רק כתובות https ציבוריות: שני הקבצים מועלים לאחסון של fal
            payload = {"video_url": self.fal.upload(clip.path), "audio_url": self.fal.upload(audio),
                       "sync_mode": c["sync_mode"]}
        except AvatarError as exc:
            raise TalkError(str(exc)) from None
        cost, best, tries = 0.0, None, []
        for attempt in range(1 + max(0, int(gate["retries"]))):
            tmp = out.with_name(f"{out.stem}.try{attempt}.mp4")
            try:
                log.info("נועה מדברת: lip-sync (%s, %s) - \"%s\"%s", c["lipsync_model"], clip.name, text,
                         f" - ניסיון {attempt + 1}" if attempt else "")
                result = self.fal.run(c["lipsync_model"], payload)
                self.fal.save_video(result, tmp)
            except AvatarError as exc:
                tmp.unlink(missing_ok=True)
                if best:
                    break          # הניסיון החוזר נכשל - נשארים עם הראשון
                raise TalkError(str(exc)) from None
            from src.finance.ledger import lipsync_cost, track_fal_usd
            # sync-lipsync מחויב לפי כל שנייה שהתחילה (1.6s = 2 שניות)
            billed, price = lipsync_cost(_duration(result) or seconds, c["lipsync_per_second"])
            cost += price
            track_fal_usd(billed, "seconds", price, f"{c['lipsync_model']} (נועה מדברת)")
            try:
                identity_text = self.verify(tmp, clip)
            except (TalkError, IdentityError, OSError) as exc:
                tmp.replace(out.with_name(out.stem + ".rejected.mp4"))   # לא נשאר ב-cache
                if best:
                    break
                raise TalkError(f"בדיקת הזהות נכשלה: {exc}") from None
            score = self.sync_score(tmp, audio)
            tries.append(score)
            if best is None or (score is not None and (best[2] is None or score > best[2])):
                if best:
                    best[0].unlink(missing_ok=True)
                best = (tmp, identity_text, score)
            else:
                tmp.unlink(missing_ok=True)
            if score is None or score >= float(gate["min"]):
                break
            log.info("נועה מדברת: סנכרון פה-קול %.2f מתחת ל-%.2f", score, float(gate["min"]))
        tmp, identity_text, score = best
        tmp.replace(out)
        log.info("נועה מדברת: סנכרון פה-קול %s (ניסיונות: %s)", "לא נמדד" if score is None else f"{score:.2f}",
                 ", ".join("-" if t is None else f"{t:.2f}" for t in tries))
        return out, round(cost, 4), identity_text, score, tries


def build_talk(config: dict, credentials: dict, cache_dir: Path, options: dict | None = None,
               ffmpeg: str = "ffmpeg") -> TalkOpening | None:
    """TalkOpening כש-avatar.mode הוא talk ויש FAL_KEY וספרייה; אחרת None (= ריל בלי פתיחה של נועה)."""
    from src.avatar.fal import avatar_settings
    acfg = avatar_settings(config, options)
    if avatar_mode(acfg) != "talk":
        return None
    cfg = talk_settings(acfg)
    clips = load_library(cfg["library"])
    if not clips:
        log.warning("נועה מדברת: הספרייה ריקה או חסרה (%s) - ריל בלי פתיחה של נועה", cfg["library"])
        return None
    key = credentials.get("fal_key", "")
    if not key:
        log.info("נועה מדברת: אין FAL_KEY - ריל בלי פתיחה של נועה")
        return None
    try:
        fal = FalAvatar(key, {**acfg, "timeout_seconds": cfg["timeout_seconds"], "poll_seconds": cfg["poll_seconds"]},
                        cache_dir)
    except AvatarError as exc:
        log.warning("נועה מדברת כבויה: %s", exc)
        return None
    return TalkOpening(fal, cfg, clips, Path(acfg["image_path"]), cache_dir, ffmpeg)
