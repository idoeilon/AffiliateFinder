"""וריאנט ניסיוני "נועה מדברת" (--talk): Veo מ-fal ואז lip-sync עם הקריינות (הקול מ-voice.profiles).

1. Veo (image-to-video, בלי אודיו, 4 שניות, 9:16): נועה מתמונת הבסיס מדברת למצלמה בטבעיות.
   הקליפ הזה לא תלוי בטקסט, ולכן נשמר ב-cache לפי התמונה וה-prompt ומשמש כמה מוצרים.
2. lip-sync (ברירת מחדל sync lipsync-2-pro) על הקליפ, עם משפט הפתיחה מתוך הקריינות של
   המוצר (opening_line - המשפט הראשון, עד אורך הקליפ).
3. cache לפי טקסט ה-hook (+ התמונה והמודלים): אותו hook = אותו קובץ, בלי עלות.

המודלים והשדות נלקחו מהטיפוסים של @fal-ai/client 1.11.0 (sync-lipsync/v2: video_url,
audio_url, sync_mode) ומה-OpenAPI של fal-ai/veo3.1/fast/image-to-video (prompt, image_url,
aspect_ratio, duration "4s"/"6s"/"8s", resolution, generate_audio, negative_prompt).
העלות נרשמת ביומן העלויות לכל קליפ, לפי השניות ומחירון fal ב-lab.yaml.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from src.avatar.fal import AvatarError, FalAvatar, _duration, cut_audio, opening_line
from src.avatar.identity import IdentityError, IdentityResult

log = logging.getLogger(__name__)


class TalkError(RuntimeError):
    pass


@dataclass
class TalkClip:
    path: Path
    text: str            # מה שנועה אומרת בקליפ
    seconds: float       # אורך הפתיחה בריל
    cost_usd: float      # 0 = מה-cache
    veo_cached: bool = False
    identity: str = ""   # תוצאת בדיקת הזהות (טקסט לגלריה)
    emotion: str = ""    # הרגש של הקליפ מהספרייה (problem / curious / fact / excited)
    faces: list | None = None
    info: dict | None = None   # פרטי התזמון מהייצור: hook_end, next_start, clip_seconds

    def intro(self, crossfade: float) -> dict:
        """פרמטרי פתיחה ל-render_reel (הקול מתחיל יחד עם הקליפ)."""
        params = {"intro": self.path, "intro_seconds": self.seconds, "crossfade": crossfade}
        if self.faces:
            params["intro_faces"] = self.faces
        return params


def find_image(candidates: list[str], root: Path = Path(".")) -> Path:
    for name in candidates:
        path = Path(name) if Path(name).is_absolute() else root / name
        if path.is_file():
            return path
    raise TalkError("לא נמצאה תמונת בסיס של נועה (talk.images ב-lab.yaml): " + ", ".join(candidates))


def _digest(*parts) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(part if isinstance(part, bytes) else str(part).encode("utf-8"))
        h.update(b"|")
    return h.hexdigest()[:20]


def jpeg_data_uri(image: Path, max_side: int = 1344) -> str:
    """התמונה כ-JPEG (קטן בהרבה מ-PNG) ב-data URI."""
    import base64

    from PIL import Image
    with Image.open(image) as img:
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=92)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def probe_seconds(path: Path, ffmpeg: str = "ffmpeg") -> float:
    probe = shutil.which("ffprobe") or shutil.which(str(Path(shutil.which(ffmpeg) or ffmpeg).with_name("ffprobe")))
    if not probe:
        return 0.0
    out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


class TalkMaker:
    """קליפי "נועה מדברת" עם cache ומונה קליפים לריצה."""

    def __init__(self, fal_key: str, cfg: dict, cache_dir: Path, client: FalAvatar | None = None,
                 ffmpeg: str = "ffmpeg", identity=None):
        """identity(path) -> IdentityResult: בדיקת הזהות (לבדיקות; בלי - SFace מול תמונת הבסיס)."""
        self.cfg = cfg
        self._identity = identity
        self.image = find_image(list(cfg["images"]))
        self.cache_dir = Path(cache_dir)
        self.ffmpeg = ffmpeg
        self.made = 0   # קליפים חדשים בריצה הזו (לא מה-cache)
        try:
            self.fal = client or FalAvatar(fal_key, {"image_path": str(self.image), "timeout_seconds": 600,
                                                     "poll_seconds": 5}, self.cache_dir)
        except AvatarError as exc:
            raise TalkError(str(exc)) from None
        self._image_hash = hashlib.sha256(self.image.read_bytes()).hexdigest()

    # ----- מפתחות cache -----

    def veo_key(self) -> str:
        c = self.cfg
        return _digest(self._image_hash, c["veo_model"], c["prompt"], c["negative_prompt"], c["veo_seconds"],
                       c["resolution"])

    def clip_key(self, text: str) -> str:
        c = self.cfg
        return _digest(" ".join(text.split()), self.veo_key(), c["lipsync_model"], c["sync_mode"])

    def hook(self, words: list) -> tuple[str, float]:
        """משפט הפתיחה מהקריינות, עד אורך קליפ ה-Veo (פחות מרווח קטן)."""
        return opening_line(words, float(self.cfg["veo_seconds"]) - 0.2)

    def cached(self, words: list) -> Path | None:
        text, _ = self.hook(words)
        path = self.cache_dir / f"talk_{self.clip_key(text)}.mp4" if text else None
        return path if path and path.exists() and path.stat().st_size > 0 else None

    def estimate(self, words: list, voice: Path | None = None, clip_name: str = "") -> float:
        """כמה יעלה קליפ חדש למוצר (0 אם ה-hook כבר ב-cache)."""
        text, seconds = self.hook(words)
        if not text or self.cached(words):
            return 0.0
        veo = self.cache_dir / f"veo_{self.veo_key()}.mp4"
        cost = 0.0 if veo.exists() else float(self.cfg["veo_seconds"]) * float(self.cfg["veo_per_second"])
        from src.finance.ledger import lipsync_cost
        return round(cost + lipsync_cost(seconds, self.cfg["lipsync_per_second"])[1], 4)

    # ----- בדיקת זהות -----

    def check_identity(self, clip: Path) -> IdentityResult | None:
        """None = הבדיקה כבויה. IdentityError (אין OpenCV / מודל) = לא משתמשים בקליפ בלי בדיקה."""
        icfg = self.cfg.get("identity") or {}
        if not icfg.get("enabled", True):
            return None
        if self._identity is None:
            from src.avatar.identity import FaceMatcher, check_clip
            matcher = FaceMatcher(self.image)
            self._identity = lambda path: check_clip(path, matcher, float(icfg.get("threshold", 0.6)),
                                                     int(icfg.get("frames", 8)), self.ffmpeg)
        return self._identity(clip)

    def _verify(self, clip: Path, what: str) -> str:
        """בדיקת הזהות על קליפ; נכשלה = TalkError (הקליפ לא בשימוש). מחזיר טקסט לדיווח."""
        try:
            result = self.check_identity(clip)
        except IdentityError as exc:
            raise TalkError(f"בדיקת הזהות לא רצה ({exc}) - לא משתמשים בקליפ") from None
        if result is None:
            return ""
        log.info("נועה מדברת (%s): %s", what, result.text())
        if not result.ok:
            raise TalkError(f"{what}: {result.text()}")
        return result.text()

    # ----- הפקה -----

    def _veo(self) -> tuple[Path, str, float]:
        """קליפ הבסיס (Veo, בלי אודיו). מחזיר (קובץ, כתובת ב-fal או "", עלות)."""
        c = self.cfg
        out = self.cache_dir / f"veo_{self.veo_key()}.mp4"
        meta = out.with_suffix(".json")
        if out.exists() and out.stat().st_size > 0:
            url = json.loads(meta.read_text(encoding="utf-8")).get("url", "") if meta.exists() else ""
            return out, url, 0.0
        seconds = int(c["veo_seconds"])
        payload = {"prompt": c["prompt"], "image_url": jpeg_data_uri(self.image), "aspect_ratio": "9:16",
                   "duration": f"{seconds}s", "resolution": c["resolution"], "generate_audio": False,
                   "negative_prompt": c["negative_prompt"]}
        log.info("נועה מדברת: Veo (%s, %d שניות)", c["veo_model"], seconds)
        result = self.fal.run(c["veo_model"], payload)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.fal.save_video(result, out)
        url = (result.get("video") or {}).get("url", "") if isinstance(result.get("video"), dict) else ""
        cost = seconds * float(c["veo_per_second"])
        from src.finance.ledger import track_fal_usd
        track_fal_usd(seconds, "seconds", cost, f"{c['veo_model']} (lab talk)")
        try:
            # לפני שמשלמים על lip-sync: הפנים בקליפ הן של נועה?
            self._verify(out, "קליפ Veo")
        except TalkError:
            # לא נשאר ב-cache: הריצה הבאה תייצר קליפ חדש (Veo לא דטרמיניסטי)
            out.replace(out.with_name(out.stem + ".rejected.mp4"))
            raise
        meta.write_text(json.dumps({"url": url, "model": c["veo_model"]}), encoding="utf-8")
        return out, url, cost

    def clip(self, words: list, voice: Path, workdir: Path, hook_type: str = "", clip_name: str = "") -> TalkClip | None:
        """קליפ "נועה מדברת" למוצר (Veo לכל ריצה; hook_type לא משנה כאן). None = אין משפט פתיחה."""
        c = self.cfg
        text, seconds = self.hook(words)
        if not text or seconds < 0.8:
            return None
        cached = self.cached(words)
        if cached:
            log.info("נועה מדברת מה-cache: \"%s\"", text)
            return TalkClip(cached, text, self._intro_seconds(cached, seconds), 0.0, True)
        workdir.mkdir(parents=True, exist_ok=True)
        try:
            veo, url, veo_cost = self._veo()
            audio = cut_audio(voice, seconds, workdir / "talk_hook.mp3", self.ffmpeg)
            # sync-lipsync מקבל רק כתובות https ציבוריות (לא data URI): האודיו מועלה לאחסון של fal
            payload = {"video_url": url or self.fal.upload(veo), "audio_url": self.fal.upload(audio),
                       "sync_mode": c["sync_mode"]}
            log.info("נועה מדברת: lip-sync (%s) - \"%s\"", c["lipsync_model"], text)
            try:
                result = self.fal.run(c["lipsync_model"], payload)
            except AvatarError:
                if not url:
                    raise
                # הכתובת של Veo ב-fal פגה (קליפ ישן מה-cache): מעלים את הקובץ מחדש
                result = self.fal.run(c["lipsync_model"], {**payload, "video_url": self.fal.upload(veo)})
            out = self.cache_dir / f"talk_{self.clip_key(text)}.mp4"
            tmp = out.with_suffix(".part.mp4")
            self.fal.save_video(result, tmp)
        except AvatarError as exc:
            raise TalkError(str(exc)) from None
        from src.finance.ledger import lipsync_cost
        # sync-lipsync מחויב לפי כל שנייה שהתחילה (1.6s = 2 שניות)
        billed, sync_cost = lipsync_cost(_duration(result) or seconds, c["lipsync_per_second"])
        from src.finance.ledger import track_fal_usd
        track_fal_usd(billed, "seconds", sync_cost, f"{c['lipsync_model']} (lab talk)")
        self.made += 1
        try:   # גם אחרי ה-lip-sync (הפה והפנים משתנים)
            identity = self._verify(tmp, "אחרי lip-sync")
        except TalkError:
            tmp.replace(out.with_name(out.stem + ".rejected.mp4"))
            raise
        tmp.replace(out)
        return TalkClip(out, text, self._intro_seconds(out, seconds), round(veo_cost + sync_cost, 4),
                        veo_cost == 0, identity)

    def _intro_seconds(self, clip: Path, spoken: float) -> float:
        """אורך הפתיחה: עד סוף המשפט (+ רגע), ולא יותר מהקליפ עצמו."""
        actual = probe_seconds(clip, self.ffmpeg)
        target = spoken + 0.3
        return round(min(actual, target) if actual else spoken, 3)

class LibraryTalk:
    """--talk מהספרייה של הייצור (src/avatar/talk.py, talk.source: library): הרגש לפי סוג ה-hook,
    קליפ מהספרייה ו-lip-sync בלבד - בדיוק מה שירוץ בייצור. אותו ממשק כמו TalkMaker."""

    def __init__(self, fal_key: str, cfg: dict, cache_dir: Path, ffmpeg: str = "ffmpeg", opening=None):
        from src.avatar import talk as prod
        self.cfg = cfg
        self.made = 0
        if opening is None:
            clips = prod.load_library(cfg.get("library") or prod.TALK_DEFAULTS["library"])
            if not clips:
                raise TalkError("ספריית נועה מדברת ריקה (scripts/make_talk_library.py library)")
            image = find_image(list(cfg["images"]))
            try:
                fal = FalAvatar(fal_key, {"image_path": str(image), "timeout_seconds": 600, "poll_seconds": 5},
                                Path(cache_dir))
            except AvatarError as exc:
                raise TalkError(str(exc)) from None
            settings = {**prod.TALK_DEFAULTS, "lipsync_model": cfg["lipsync_model"],
                        "lipsync_per_second": cfg["lipsync_per_second"], "sync_mode": cfg["sync_mode"],
                        "crossfade": cfg["crossfade"]}
            opening = prod.TalkOpening(fal, settings, clips, image, Path(cache_dir), ffmpeg)
        self.opening = opening

    def estimate(self, words: list, voice: Path | None = None, clip_name: str = "") -> float:
        from src.avatar.talk import TalkError as ProdTalkError
        try:
            text, seconds = self.opening.hook(words, clip_name)
        except ProdTalkError as exc:
            raise TalkError(str(exc)) from None
        if not text or self.opening.cached(text, voice, clip_name):
            return 0.0
        from src.finance.ledger import lipsync_cost
        return lipsync_cost(seconds, self.cfg["lipsync_per_second"])[1]

    def clip(self, words: list, voice: Path, workdir: Path, hook_type: str = "", clip_name: str = "") -> TalkClip | None:
        from src.avatar.talk import TalkError as ProdTalkError
        try:
            params = self.opening.opening(words, voice, workdir, hook_type, clip_name)
        except ProdTalkError as exc:
            raise TalkError(str(exc)) from None
        if not params:
            return None
        info = params["talk"]
        if info["cost_usd"]:
            self.made += 1
        return TalkClip(params["intro"], info["text"], params["intro_seconds"], info["cost_usd"], True,
                        info["identity"], info["emotion"] + f" ({info['clip']})", params.get("intro_faces"), info)
