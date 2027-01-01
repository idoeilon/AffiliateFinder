"""ריל אוטומטי: ffmpeg מרכיב סרטון 1080x1920 מחומרי המוצר, עם טקסט עברי על המסך.

- רקע לכל סצנה: קטע מסרטון המוצר, או תמונה עם zoom עדין. המוצר במרכז,
  ומאחוריו אותו חומר מוגדל ומטושטש (כדי למלא מסך אנכי בלי לחתוך את המוצר).
- הטקסט מצויר כ-PNG שקוף עם Pillow ו-python-bidi (עברית RTL, גם עם מספרים),
  על רקע חצי שקוף, ומונח מעל הסרטון. לא תלוי ב-fribidi של ffmpeg.
- סצנה ראשונה (hook): טקסט גדול למעלה, בסגנון הבולט של המחיר. סצנה אחרונה: מחיר גדול.
- safe zone: כל הטקסטים בין 15% ל-70% מגובה הפריים, ו-12% מכל צד
  (מימין יושבים כפתורי הפלטפורמה; משמאל אותו מרווח כדי שהטקסט יישאר ממורכז).
- אודיו: מוזיקת רקע, וקריינות של נועה (אם יש) - המוזיקה יורדת מתחת לקול (ducking).
- עם קריינות ותזמון מילים: כתוביות מילה-מילה (המילה המוקראת בצהוב, src/content/captions.py)
  בפס בתחתית ה-safe zone, והחיתוכים בין הסצנות נופלים בהפסקות של הקריינות.
- תמונות: zoom עדין + pan איטי לצד (כיוון מתחלף בין סצנות).
- פתיחה עם נועה (אופציונלי, src/avatar): קליפ talking-head בתחילת הריל, crossfade לסצנות.
- שכבת טקסט אחת בכל רגע: עם כתוביות אין קופסאות טקסט בסצנות (גם לא hook על הפתיחה - הוא כיסה
  את הפנים של נועה), והכתוביות נעצרות כשכרטיס המחיר עולה. הכתוביות בפס התחתון, מתחת לסנטר
  (מיקום הפנים מה-YAML של קליפ התגובה). manifest = מה הוצג, איפה ומתי (לבדיקה הוויזואלית).
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import requests

from src.content.text import clean_screen_text  # noqa: F401 (גם לשימוש חיצוני)
from src.content.writer import Draft

log = logging.getLogger(__name__)

W, H, FPS = 1080, 1920, 30
ZOOM = 0.08               # zoom עדין: עד 8% לאורך סצנה
# safe zone: מחוץ לו הרשתות מציגות שם משתמש, כיתוב וכפתורים
SAFE_TOP = round(H * 0.15)       # 288
SAFE_BOTTOM = round(H * 0.70)    # 1344
SAFE_X = round(W * 0.12)         # 130 מכל צד
MAX_BOX_WIDTH = W - 2 * SAFE_X   # 820
BLOCK_GAP = 40                   # מרווח בין בלוק המחיר לבלוק הטקסט

TEXT_SIZE = 84
HOOK_SIZE = round(TEXT_SIZE * 1.5)  # 126
PRICE_SIZE = 230
HIGHLIGHT = (255, 214, 74)          # צהוב: המחיר וה-hook
HIGHLIGHT_BOX = (0, 0, 0, 170)
MAX_VIDEO_BYTES = 80 * 1024 * 1024
MAX_IMAGE_BYTES = 15 * 1024 * 1024


class VideoError(RuntimeError):
    pass




def find_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise VideoError(f"{name} לא מותקן (או לא ב-PATH)")
    return path


# ---------- הורדת חומרים ----------

def _download(url: str, dest: Path, limit: int, session=None) -> Path | None:
    session = session or requests
    try:
        with session.get(url, timeout=30, stream=True) as resp:
            resp.raise_for_status()
            size = 0
            with open(dest, "wb") as f:
                for chunk in resp.iter_content(64 * 1024):
                    size += len(chunk)
                    if size > limit:
                        raise VideoError(f"קובץ גדול מדי: {url}")
                    f.write(chunk)
        return dest
    except Exception as exc:
        log.warning("הורדה נכשלה (%s): %s", url, exc)
        dest.unlink(missing_ok=True)
        return None


def _normalize_image(path: Path) -> Path | None:
    """פותח עם Pillow (גם בודק שזו באמת תמונה) ושומר כ-JPEG רגיל ל-ffmpeg."""
    from PIL import Image
    try:
        with Image.open(path) as img:
            out = path.with_suffix(".norm.jpg")
            img.convert("RGB").save(out, "JPEG", quality=92)
            return out
    except Exception as exc:
        log.warning("תמונה לא תקינה (%s): %s", path.name, exc)
        return None


def _gradient_background(path: Path) -> Path:
    """רקע גיבוי כשאין שום חומר: מעבר צבעים חם."""
    from PIL import Image
    top, bottom = (58, 38, 32), (196, 120, 70)
    img = Image.new("RGB", (W, H))
    for y in range(H):
        r = y / (H - 1)
        color = tuple(round(a + (b - a) * r) for a, b in zip(top, bottom))
        img.paste(color, (0, y, W, y + 1))
    img.save(path, "JPEG", quality=92)
    return path


def collect_media(draft: Draft, folder: Path, session=None, video_file: Path | None = None,
                  use_video: bool = True) -> dict[str, Path]:
    """מוריד את חומרי המוצר. מחזיר {"video": ..., "image_1": ..., ...} רק למה שהצליח.

    video_file = הסרטון כבר הורד (בבדיקת הווידאו); use_video=False = תבנית התמונות, בלי הסרטון."""
    product = draft.product
    media: dict[str, Path] = {}
    if use_video and video_file and Path(video_file).exists():
        media["video"] = Path(video_file)
    elif use_video and product.video_url:
        from src.content import seller_video   # internalPullVideo לא נגיש: המקור הציבורי קודם
        video = seller_video.download(product.video_url, folder / "video.mp4", MAX_VIDEO_BYTES, session)
        if video:
            media["video"] = video
    for i, url in enumerate(product.media_images(), start=1):
        raw = _download(url, folder / f"image_{i}.img", MAX_IMAGE_BYTES, session)
        image = _normalize_image(raw) if raw else None
        if image:
            media[f"image_{i}"] = image
    if not media:
        log.warning("אין חומרים זמינים ל-%s, משתמשים ברקע גיבוי", product.id)
        media["image_1"] = _gradient_background(folder / "background.jpg")
    return media


def resolve_media(scenes: list[dict], media: dict[str, Path]) -> list[str]:
    """לכל סצנה: החומר שהמודל ביקש אם קיים, אחרת סרטון, אחרת תמונות לפי הסבב."""
    images = [k for k in media if k.startswith("image_")]
    resolved = []
    for i, scene in enumerate(scenes):
        wanted = scene.get("media", "")
        if wanted in media:
            resolved.append(wanted)
        elif "video" in media:
            resolved.append("video")
        else:
            resolved.append(images[i % len(images)])
    return resolved


# ---------- טקסט ----------

def _font(font_path: Path, size: int, weight: str = "Bold"):
    from PIL import ImageFont
    # BASIC: בלי raqm, אחרת סדר האותיות יתהפך פעמיים (python-bidi כבר הפך)
    font = ImageFont.truetype(str(font_path), size, layout_engine=ImageFont.Layout.BASIC)
    try:
        font.set_variation_by_name(weight)
    except Exception:
        pass  # פונט לא משתנה
    return font


def _visual(text: str) -> str:
    """סדר תצוגה של טקסט עברי (RTL) כולל מספרים ואנגלית."""
    try:
        from bidi import get_display
    except ImportError:  # גרסאות ישנות
        from bidi.algorithm import get_display
    return get_display(text, base_dir="R")


def wrap_text(text: str, font, max_width: int) -> list[str]:
    """שבירת שורות לוגית (לפני היפוך ה-RTL), לפי רוחב בפיקסלים."""
    lines: list[str] = []
    current = ""
    for word in text.split():
        candidate = f"{current} {word}".strip()
        if current and font.getlength(candidate) > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


class _Block:
    """בלוק טקסט מדוד: שורות (בסדר תצוגה), פונט, צבעים ומידות כולל הריפוד."""

    def __init__(self, lines: list[str], font, color=(255, 255, 255), box=(0, 0, 0, 150),
                 pad_x: int = 44, pad_y: int = 30, gap: int = 14):
        self.lines = [_visual(line) for line in lines]
        self.font, self.color, self.box = font, color, box
        self.pad_x, self.pad_y, self.gap = pad_x, pad_y, gap
        ascent, descent = font.getmetrics()
        self.line_h = ascent + descent
        self.text_w = max(font.getlength(v) for v in self.lines)
        self.width = int(self.text_w) + 2 * pad_x
        self.height = self.line_h * len(self.lines) + gap * (len(self.lines) - 1) + 2 * pad_y

    def draw(self, draw, top: int) -> None:
        cx = W // 2
        # קואורדינטות הסיום של Pillow כוללות את הפיקסל האחרון, לכן 1-
        draw.rounded_rectangle((cx - self.width // 2, top, cx + self.width // 2 - 1,
                                top + self.height - 1), radius=36, fill=self.box)
        for i, line in enumerate(self.lines):
            y = top + self.pad_y + i * (self.line_h + self.gap)
            draw.text((cx, y), line, font=self.font, fill=self.color, anchor="ma",
                      stroke_width=2, stroke_fill=(0, 0, 0, 200))


def _fit(text: str, font_path: Path, size: int, min_size: int, weight: str = "Bold",
         max_lines: int = 3, **style) -> _Block:
    """הפונט הכי גדול (עד size) שבו הטקסט נכנס לרוחב ה-safe zone בלי יותר מ-max_lines שורות."""
    pad_x = style.get("pad_x", 44)
    while True:
        font = _font(font_path, size, weight)
        lines = wrap_text(text, font, MAX_BOX_WIDTH - 2 * pad_x)
        fits = len(lines) <= max_lines and all(
            font.getlength(line) <= MAX_BOX_WIDTH - 2 * pad_x for line in lines)
        if fits or size <= min_size:
            return _Block(lines, font, **style)
        size -= 6


def render_overlay(text: str, font_path: Path, out: Path, price: str | None = None,
                   hook: bool = False, caption_band: int = 0) -> Path:
    """PNG שקוף בגודל המסך, כל הטקסט בתוך ה-safe zone.

    רגיל: בלוק הטקסט צמוד לתחתית ה-safe zone (מתחת למוצר).
    hook: טקסט גדול פי 1.5 בצהוב, צמוד לראש ה-safe zone.
    price: מחיר גדול באמצע המקום שנשאר מעל בלוק הטקסט.
    caption_band: גובה שמור לכתוביות בתחתית ה-safe zone. אז הטקסט הרגיל עולה לראש האזור.
    """
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    text = clean_screen_text(text)
    bottom_limit = SAFE_BOTTOM - caption_band
    space_top, space_bottom = SAFE_TOP, bottom_limit  # המקום שנשאר למחיר

    if text and hook:
        block = _fit(text, font_path, HOOK_SIZE, 72, "Black", color=HIGHLIGHT, box=HIGHLIGHT_BOX,
                     pad_x=48, pad_y=24)
        block.draw(draw, SAFE_TOP)
        space_top = SAFE_TOP + block.height + BLOCK_GAP
    elif text and caption_band:
        block = _fit(text, font_path, TEXT_SIZE, 56)
        block.draw(draw, SAFE_TOP)
        space_top = SAFE_TOP + block.height + BLOCK_GAP
    elif text:
        block = _fit(text, font_path, TEXT_SIZE, 56)
        top = SAFE_BOTTOM - block.height
        block.draw(draw, top)
        space_bottom = top - BLOCK_GAP

    if price:
        size = PRICE_SIZE
        block = _fit(price, font_path, size, 90, "Black", max_lines=1, color=HIGHLIGHT,
                     box=HIGHLIGHT_BOX, pad_x=60, pad_y=10)
        while block.height > space_bottom - space_top and size > 90:  # לא נכנס: מקטינים
            size -= 20
            block = _fit(price, font_path, size, 90, "Black", max_lines=1, color=HIGHLIGHT,
                         box=HIGHLIGHT_BOX, pad_x=60, pad_y=10)
        top = space_top + max(0, (space_bottom - space_top - block.height) // 2)
        block.draw(draw, top)
    img.save(out)
    return out


# ---------- ffmpeg ----------

def _run(cmd: list[str]) -> None:
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise VideoError(f"ffmpeg נכשל: {result.stderr[-1500:]}")


def _probe_duration(ffprobe: str | None, path: Path) -> float:
    if not ffprobe:
        return 0.0
    result = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                             "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0


# טווח צבע סטנדרטי (limited/tv, bt709): תמונות JPEG נכנסות בטווח "מלא" (yuvj420p),
# שחלק מהנגנים והטלפונים לא מציגים (שומעים אודיו בלי תמונה)
TO_TV = "scale=out_range=tv:out_color_matrix=bt709,format=yuv420p"
COLOR_FLAGS = ["-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709",
               "-color_trc", "bt709"]


def scene_filter(is_image: bool, duration: float, full_frame: bool = False, pan: int = 0,
                 fill: bool = False, pad: bool = False, focus: float = 0.5) -> str:
    """המדיה ממלאת את כל ה-9:16 (crop סביב המוקד, בלי רקע מטושטש) + zoom ו-pan לתמונות + שכבת הטקסט.

    full_frame = רקע הגיבוי (כבר בגודל המסך).
    pan: 0 = zoom למרכז, 1 = נע לאט ימינה, -1 = שמאלה (עד הקצה של ה-zoom, 8% מהרוחב).
    fill = סרטון אנכי ("וידאו קודם"): ממלא את המסך (crop), בלי zoom.
    pad = קטע הווידאו קצר מהסצנה: הפריים האחרון קופא עד הסוף (ולא נכנס קטע פסול).
    focus = מרכז המוצר לרוחב (0-1): חלון ה-crop של מדיה רחבה מתמרכז סביבו.
    """
    frames = max(1, round(duration * FPS))
    head = f"[0:v]tpad=stop_mode=clone:stop_duration={duration:.3f}," if pad else "[0:v]"
    text = f"[1:v]format=rgba,fade=in:st=0:d=0.3:alpha=1[txt];[base][txt]overlay=0:0,{TO_TV}[out]"
    if fill:
        return (f"{head}fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},setsar=1[base];"
                + text)
    crop_x = f"(iw-ow)*(0.5+{0.5 * pan:g}*n/{frames})" if pan else "(iw-ow)/2"
    zoom = (f",scale=w='trunc({W}*(1+{ZOOM}*n/{frames})/2)*2':h=-2:eval=frame,"
            f"crop={W}:{H}:x='{crop_x}':y='(ih-oh)/2'"
            if is_image else "")
    if full_frame:
        return f"{head}fps={FPS},scale={W}:{H},setsar=1{zoom}[base];" + text
    # מדיה ביחס אחר (תמונה ריבועית, סרטון רוחבי): מגדילים עד שהיא מכסה את המסך וחותכים
    # חלון 9:16 סביב המוקד - בלי פסים ובלי רקע מטושטש
    fx = min(1.0, max(0.0, focus))
    return (f"{head}fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,"
            f"crop={W}:{H}:x='(iw-ow)*{fx:.3f}':y='(ih-oh)/2',setsar=1{zoom}[base];" + text)


def pick_music(folder: Path, count: int, day) -> list[Path]:
    """שיר שונה לכל ריל ביום (כל עוד יש מספיק שירים), ונקודת ההתחלה זזה מיום ליום.

    תיקייה חסרה או ריקה = בלי מוזיקה.
    """
    tracks = sorted(Path(folder).glob("*.mp3")) if folder and Path(folder).is_dir() else []
    if not tracks:
        return []
    start = (day.toordinal() * count) % len(tracks)
    return [tracks[(start + i) % len(tracks)] for i in range(count)]


def music_filter(offset: float, total: float) -> str:
    """קטע מהשיר באורך הריל: fade קצר בהתחלה ובסוף, ועוצמה אחידה (loudnorm)."""
    fade_out = max(0.0, total - 1.5)
    return (f"[1:a]atrim=start={offset:.2f},asetpts=PTS-STARTPTS,"
            f"afade=t=in:d=0.5,afade=t=out:st={fade_out:.2f}:d=1.5,"
            f"loudnorm=I=-16:TP=-1.5:LRA=11,aresample=44100[a]")


MUSIC_VOLUME = 0.55   # עוצמת המוזיקה מתחת לקריינות (לפני ה-sidechain)


def voice_mix_filter(music_offset: float, total: float, has_music: bool, voice_delay: float = 0.0) -> str:
    """קריינות (קלט 2) + מוזיקה (קלט 1, אם יש) שיורדת מתחת לקול.

    הקול מנורמל ל-14- LUFS; המוזיקה שקטה יותר ונדחסת עוד כשנועה מדברת (sidechain).
    voice_delay = שניות שקט לפני הקול (מיושר למחוות של נועה בפתיחה).
    """
    voice = "[2:a]loudnorm=I=-14:TP=-1.5:LRA=7,aresample=44100"
    if voice_delay > 0:
        voice += f",adelay={round(voice_delay * 1000)}:all=1"
    if not has_music:   # whole_dur: אורך סופי, כך ש-ffmpeg תמיד נגמר (גם אם הווידאו קצר מהצפוי)
        return f"{voice},apad=whole_dur={total:.3f}[a]"
    fade_out = max(0.0, total - 1.0)
    return (f"[1:a]atrim=start={music_offset:.2f},asetpts=PTS-STARTPTS,afade=t=in:d=0.3,"
            f"afade=t=out:st={fade_out:.2f}:d=1,loudnorm=I=-18,volume={MUSIC_VOLUME:g},aresample=44100[m];"
            f"{voice},asplit=2[vo][sc];"
            f"[m][sc]sidechaincompress=threshold=0.03:ratio=6:attack=15:release=350[md];"
            f"[md][vo]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.95[a]")


def scene_durations(scenes: list[dict], voice_seconds: float = 0.0) -> list[int]:
    """שניות לכל סצנה. קריינות ארוכה מהסצנות מאריכה את האחרונה (חצי שנייה אחרי הקול)."""
    durations = [max(1, int(s["end_sec"]) - int(s["start_sec"])) for s in scenes]
    missing = voice_seconds + 0.5 - sum(durations)
    if missing > 0:
        durations[-1] += int(missing) + (missing % 1 > 0)
    return durations


def alpha_box(path: Path) -> tuple[int, int, int, int] | None:
    """המלבן של החלק הלא-שקוף ב-PNG (x0, y0, x1, y1), או None לתמונה ריקה."""
    from PIL import Image
    with Image.open(path) as img:
        return img.getchannel("A").getbbox() if img.mode == "RGBA" else img.getbbox()


def final_video_graph(captions_input: int | None, intro_input: int | None = None,
                      hook_input: int | None = None, intro_seconds: float = 0.0,
                      crossfade: float = 0.4) -> str:
    """שכבות הווידאו בשלב האחרון: פתיחה עם נועה (crossfade) ואז כתוביות. הפלט: [v].

    הפתיחה לא מאריכה את הריל: הסצנות ממשיכות מאותה נקודת זמן אחרי ה-crossfade,
    כך שהקריינות, הכתוביות והחיתוכים נשארים מסונכרנים. טקסט ה-hook מונח גם על הפתיחה.
    """
    parts, base = [], "[0:v]"
    if intro_input is not None and intro_seconds > crossfade:
        start = intro_seconds - crossfade
        norm = f"fps={FPS},settb=AVTB,{TO_TV}"
        parts.append(f"[{intro_input}:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                     f"setsar=1,trim=duration={intro_seconds:.3f},setpts=PTS-STARTPTS[iv0]")
        if hook_input is not None:
            parts.append(f"[{hook_input}:v]format=rgba[hk];[iv0][hk]overlay=0:0:shortest=1[iv1]")
        else:
            parts.append("[iv0]null[iv1]")
        parts.append(f"[iv1]{norm}[iv]")
        parts.append(f"[0:v]trim=start={start:.3f},setpts=PTS-STARTPTS,{norm}[sv]")
        parts.append(f"[iv][sv]xfade=transition=fade:duration={crossfade:.3f}:offset={start:.3f}[x]")
        base = "[x]"
    if captions_input is not None:
        parts.append(f"[{captions_input}:v]format=rgba[cap];{base}[cap]overlay=0:0:eof_action=repeat,{TO_TV}[v]")
    else:
        parts.append(f"{base}{TO_TV}[v]")
    return ";".join(parts)


MIN_SCENE = 1.0     # סצנה לא קצרה משנייה
VOICE_TAIL = 0.5    # כמה זמן אחרי המילה האחרונה הריל ממשיך


def _frames(seconds: float) -> float:
    """עיגול לפריים שלם, כדי שסכום הסצנות יתאים לאורך הסרטון."""
    return round(seconds * FPS) / FPS


def paced_durations(scenes: list[dict], words: list, voice_offset: float = 0.0) -> list[float]:
    """אורכי סצנות בקצב הקריינות: כל חיתוך נופל בהפסקה בין מילים.

    היעד לכל חיתוך = החלק היחסי של הסצנות לפי התסריט, מתוך אורך הדיבור;
    משם הוא נצמד להפסקה הקרובה בין שתי מילים. הסצנה האחרונה נמשכת עד סוף הקול
    (+VOICE_TAIL), ולא קצרה מאורך התסריט. voice_offset = הקול מתחיל מאוחר יותר (פתיחה).
    """
    base = [max(1, int(s["end_sec"]) - int(s["start_sec"])) for s in scenes]
    if not words:
        return [float(d) for d in base]
    speech_end = voice_offset + words[-1].end
    total = max(float(sum(base)), speech_end + VOICE_TAIL, MIN_SCENE * len(scenes))
    gaps = [voice_offset + (a.end + b.start) / 2 for a, b in zip(words, words[1:])]
    cuts: list[float] = []
    elapsed = 0
    for i, length in enumerate(base[:-1]):
        elapsed += length
        target = speech_end * elapsed / sum(base)
        low = (cuts[-1] if cuts else 0.0) + MIN_SCENE
        high = total - MIN_SCENE * (len(base) - 1 - i)
        options = [g for g in gaps if low <= g <= high]
        cut = min(options, key=lambda g: abs(g - target)) if options else min(max(target, low), high)
        cuts.append(_frames(cut))
    edges = [0.0, *cuts, _frames(total)]
    return [round(b - a, 3) for a, b in zip(edges, edges[1:])]


CARD_MAX = 2.5      # כרטיס המחיר בסוף "וידאו קודם": לא יותר מזה


def card_durations(durations: list[float], card_max: float | None = None) -> list[float]:
    """הסצנה האחרונה (כרטיס המחיר) לכל היותר card_max (ברירת מחדל: CARD_MAX); העודף עובר לסצנה שלפניה."""
    card_max = CARD_MAX if card_max is None else card_max
    if len(durations) < 2 or durations[-1] <= card_max:
        return list(durations)
    extra = durations[-1] - card_max
    return [*durations[:-2], round(durations[-2] + extra, 3), card_max]


def plan_clips(ranges: list[tuple[float, float]], durations: list[float]) -> list[tuple[float, bool]]:
    """מאיפה בסרטון לקחת כל סצנה: (התחלה, האם הקטע קצר מהסצנה).

    עוברים על הקטעים השמישים לפי הסדר; סצנה שלא נכנסת בשארית הקטע עוברת לקטע הבא
    שהיא נכנסת בו. אין קטע מספיק ארוך - הארוך ביותר, והפריים האחרון קופא (pad)."""
    if not ranges:
        return [(0.0, False) for _ in durations]
    plan, i, pos = [], 0, ranges[0][0]
    longest = max(range(len(ranges)), key=lambda k: ranges[k][1] - ranges[k][0])
    for d in durations:
        if ranges[i][1] - pos < d:
            fits = [k for k in list(range(i + 1, len(ranges))) + list(range(0, i + 1))
                    if ranges[k][1] - ranges[k][0] >= d]
            i = fits[0] if fits else longest
            pos = ranges[i][0]
        plan.append((round(pos, 3), ranges[i][1] - pos < d))
        pos += d
    return plan


def plan_clips_unique(ranges: list[tuple[float, float]],
                      durations: list[float]) -> list[tuple[float, bool] | None]:
    """כמו plan_clips, בלי לחזור על אותו קטע: כל סצנה לוקחת חומר שעוד לא הוצג.
    None = נגמר הסרטון השמיש לסצנה הזו (תושלם בסצנות מתבנית התמונות של אותו מוצר)."""
    free = [[float(a), float(b)] for a, b in ranges]
    plan: list[tuple[float, bool] | None] = []
    i = 0
    for d in durations:
        order = list(range(i, len(free))) + list(range(0, i))
        fits = [k for k in order if free[k][1] - free[k][0] >= d]
        if not fits:
            plan.append(None)
            continue
        i = fits[0]
        plan.append((round(free[i][0], 3), False))
        free[i][0] += d
    return plan


def _probe_size(ffprobe: str | None, path: Path) -> tuple[int, int]:
    if not ffprobe:
        return 0, 0
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
                              "stream=width,height", "-of", "csv=p=0", str(path)],
                             capture_output=True, text=True, timeout=60).stdout.strip()
        w, h = out.split(",")[:2]
        return int(w), int(h)
    except (ValueError, OSError, subprocess.SubprocessError):
        return 0, 0


def _image_segments(draft: Draft, scenes: list[dict], shots: list, infos: dict, font_path: Path,
                    folder: Path, ffmpeg_bin: str, preset: str, encode: list, band: int,
                    single_layer: bool, plates: dict) -> tuple[list[Path], list[dict]]:
    """הקטעים של תבנית התמונות, ושכבות הטקסט שלהם (ל-manifest).

    כללי הפריסה כמו בסצנות הרגילות: טקסט הסצנה בתסריט על כל ה-shots שלה (hook בסצנה הראשונה),
    כרטיס המחיר בסוף, ועם כתוביות (שכבה אחת) - רק כרטיס המחיר."""
    from src.content import image_template
    segments: list[Path] = []
    layers: list[dict] = []
    overlays: dict = {}
    previous = None
    for n, shot in enumerate(shots):
        card = shot.kind == "card"
        text = "" if shot.kind == "hidden" else scenes[shot.scene].get("on_screen_text", "")
        if single_layer and not (card and len(scenes) == 1):
            text = ""
        key = (text, card, shot.scene == 0)
        if key not in overlays:
            png = render_overlay(text, font_path, folder / f"text_shot_{len(overlays)}.png",
                                 price=f"₪{draft.price_ils}" if card else None,
                                 hook=shot.scene == 0, caption_band=band)
            overlays[key] = (png, alpha_box(png))
        png, box = overlays[key]
        if box:
            kind = "price" if card else ("hook" if shot.scene == 0 else "text")
            if layers and previous == key and abs(layers[-1]["end"] - shot.start) < 0.01:
                layers[-1]["end"] = shot.end   # אותה שכבה ממשיכה על ה-shot הבא
            else:
                layers.append({"kind": kind, "start": shot.start, "end": shot.end, "box": list(box)})
        segments.append(image_template.render_shot(
            shot, infos.get(shot.image), png, folder / f"seg_shot_{n}.mp4", ffmpeg_bin, folder, preset, encode,
            text_fade=key != previous, cache=plates))
        previous = key
    return segments, layers


def render_reel(draft: Draft, out_path: Path, font_path: Path, ffmpeg: str = "ffmpeg",
                session=None, preset: str = "veryfast", music: Path | None = None,
                music_offset: float = 0.0, voice: Path | None = None,
                voice_seconds: float = 0.0, words: list | None = None,
                captions: bool = True, intro: Path | None = None, intro_seconds: float = 0.0,
                crossfade: float = 0.4, threads: int = 0, timings: dict | None = None,
                voice_offset: float = 0.0, video_ranges: list | None = None,
                video_file: Path | None = None, use_video: bool = True,
                intro_faces: list | None = None, layout: dict | None = None,
                manifest: dict | None = None, image_variant: str = "", ocr=None,
                exclude_images: list[str] | None = None, image_hints: dict | None = None,
                broll: list[dict] | None = None, beats: list[float] | None = None) -> Path:
    """מרנדר את הריל של טיוטה אחת. זורק VideoError אם אין ffmpeg או שהרינדור נכשל.

    music = קובץ שיר לרקע (או None); music_offset = מאיזו שנייה בשיר להתחיל.
    voice = קובץ הקריינות (או None); voice_seconds = אורך הדיבור.
    words = תזמון לכל מילה בקריינות: חיתוכים בקצב הקול, וכתוביות מילה-מילה (אם captions).
    intro = קליפ פתיחה של נועה (talking-head) באורך intro_seconds, שמתחיל יחד עם הקריינות
    ועובר לסצנות ב-crossfade. רק כשיש קריינות (הקליפ מדבר את משפט הפתיחה שלה).
    preset / threads = הגדרות libx264 (threads 0 = ברירת המחדל של ffmpeg, בלי הדגל).
    timings = מילון שמתמלא בזמן (שניות) של כל שלב: media, scenes, final, total.
    voice_offset = הקול מתחיל אחרי X שניות (מיושר למחוות של נועה בקליפ התגובה).
    video_ranges = הקטעים השמישים בסרטון המוכר (בדיקת הווידאו) = תבנית "וידאו קודם":
    כל הסצנות מהסרטון (בקצב הקריינות, בלי טקסט על המסך - הכתוביות מספרות), וכרטיס מחיר
    בסוף (עד CARD_MAX שניות). video_file = הסרטון כבר הורד; use_video=False = רק תמונות.
    intro_faces = מלבני הפנים של נועה בפתיחה (x0, y0, x1, y1 בפיקסלים של 1080x1920).
    layout = תיקון פריסה אחרי בדיקה ויזואלית שנכשלה: caption_position ("bottom" / "middle" / "top"),
    caption_scale (הקטנה), drop_text (בלי טקסט בסצנות, גם בלי כתוביות).
    manifest = מתמלא בשכבות הטקסט (סוג, זמנים, מלבן), הפנים ואורך הריל - לבדיקה הוויזואלית.
    image_variant = תבנית התמונות (src/content/image_template.py, למשל img_problem): ריל בקצב
    של יוצרת תוכן - shot כל 1-1.5 שניות, parallax / zoom חכם, תקריבים, מעברי whip / punch.
    ריק = הסצנות הרגילות (סצנה = תמונה אחת עם zoom עדין). גם ב"וידאו קודם": כשהסרטון נגמר
    לפני הקריינות, ההשלמה היא shots מהתבנית ולא חזרה על קטעים.
    ocr = פונקציה שמחזירה מלבני טקסט בתמונה (image_prep.tesseract_boxes), לסינון תמונות עם טקסט.
    exclude_images = תמונות (image_N) שלא נכנסות לריל - אחרי שה-vision סימן אותן (לא המוצר, לוגו,
    מטושטשת, קולאז'). ב-manifest: image_spans = איזו תמונה מוצגת בכל רגע.
    image_hints = מבדיקת ה-vision של תמונות המקור (reel_qa.vet_images): לוגו קטן בשוליים לחיתוך,
    scene (in_use קודם) ופרט לתקריב.
    broll = קליפי וידאו (B-roll) אחרי הפתיחה, בתבנית התמונות: [{"file", "start", "seconds"}].
    """
    excluded = set(exclude_images or [])
    spans: list[dict] = []
    layout = dict(layout or {})
    manifest = manifest if manifest is not None else {}
    timings = timings if timings is not None else {}
    encode = ["-threads", str(int(threads))] if int(threads or 0) > 0 else []
    ffmpeg_bin = find_tool(ffmpeg)
    ffprobe_bin = shutil.which("ffprobe") or shutil.which(str(Path(ffmpeg_bin).with_name("ffprobe")))
    scenes = draft.scenes
    if not scenes:
        raise VideoError("אין סצנות לריל")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    with tempfile.TemporaryDirectory(prefix="reel_") as tmp:
        folder = Path(tmp)
        extra = {"video_file": video_file} if video_file else {}
        if not use_video:
            extra["use_video"] = False
        media = collect_media(draft, folder, session, **extra)
        timings["media"] = round(time.monotonic() - started, 1)
        video_first = bool(video_ranges) and "video" in media and len(scenes) >= 2
        chosen = resolve_media(scenes, media)
        video_len = _probe_duration(ffprobe_bin, media["video"]) if "video" in media else 0.0
        video_uses = 0
        segments: list[Path] = []
        words = list(words or []) if voice else []
        offset_voice = voice_offset if voice else 0.0
        if words:
            durations = paced_durations(scenes, words, offset_voice)
        else:
            durations = [float(d) for d in scene_durations(scenes, (voice_seconds + offset_voice) if voice else 0.0)]
        fill = clips = None
        if video_first:
            durations = card_durations(durations)
            clips = plan_clips_unique([tuple(r) for r in video_ranges], durations[:-1])
            images = [k for k in media if k.startswith("image_") and k not in excluded]
            chosen = ["video"] * (len(scenes) - 1) + [images[0] if images else "video"]
            vw, vh = _probe_size(ffprobe_bin, media["video"])
            fill = bool(vw and vh and vw / vh <= 0.8)   # סרטון אנכי ממלא את המסך
        from src.content.captions import CAPTION_BAND, build_captions
        band = CAPTION_BAND if words and captions else 0
        # שכבת טקסט אחת: עם כתוביות אין קופסאות טקסט בסצנות (רק כרטיס המחיר בסוף)
        single_layer = bool(band) or bool(layout.get("drop_text"))
        layers: list[dict] = []
        starts = [sum(durations[:i]) for i in range(len(durations))]

        from src.content import image_template
        infos: list = []
        by_key: dict = {}
        plates: dict = {}
        filled: list = []

        def prepare() -> list:
            from src.content.image_prep import prepare_images
            images = {k: v for k, v in media.items()
                      if k.startswith("image_") and v.name != "background.jpg" and k not in excluded}
            found = prepare_images(images, folder / "prep", ocr, image_hints) if images else []
            by_key.update({i.key: i for i in found})
            return found

        card_source, card_focus, card_key = None, 0.5, ""
        if video_first:
            infos = prepare()
            if clips and any(c is None for c in clips) and not infos:
                # אין תמונות להשלמה: כמו קודם (חזרה על קטעים)
                clips = plan_clips([tuple(r) for r in video_ranges], durations[:-1])
            if infos:
                # כרטיס המחיר: התמונה הכי טובה (לא קולאז', בלי פסים), חתוכה סביב המוצר
                card_source, (card_focus, _), _ = image_template.hero_plate(infos[0], folder / "card_plate.jpg")
                card_key = infos[0].key
        elif image_variant and not video_first:
            infos = prepare()
            if not infos and excluded:
                # כל התמונות נפסלו (לוגו / לא המוצר / ...): לא חוזרים אליהן בסצנות הרגילות
                raise VideoError(f"אין תמונות נקיות למוצר: הוצאו {', '.join(sorted(excluded))}")
        if infos and image_variant and not video_first:
            hidden = (intro_seconds - crossfade) if (voice and intro and Path(intro).exists()
                                                     and intro_seconds > crossfade) else 0.0
            shots = image_template.plan_shots(image_variant, infos, float(sum(durations)), starts,
                                              words, offset_voice, hidden, broll=broll, beats=beats)
            segments, layers = _image_segments(draft, scenes, shots, by_key, font_path, folder, ffmpeg_bin,
                                               preset, encode, band, single_layer, plates)
            durations = [s.duration for s in shots]
            starts = [s.start for s in shots]
            manifest["template_variant"] = image_variant
            manifest["shots"] = image_template.describe(shots)
            spans += [{"start": s.start, "end": s.end, "image": s.image} for s in shots if s.image]
        else:
            for i, (scene, key, duration) in enumerate(zip(scenes, chosen, durations)):
                last = i == len(scenes) - 1
                # "וידאו קודם": hook אחד (בסצנה הראשונה) וכרטיס המחיר; באמצע רק הכתוביות
                text = scene.get("on_screen_text", "") if not video_first or i == 0 or last else ""
                if single_layer and not (last and len(scenes) == 1):
                    text = ""
                overlay = render_overlay(text, font_path,
                                         folder / f"text_{i}.png",
                                         price=f"₪{draft.price_ils}" if last else None,
                                         hook=i == 0, caption_band=band)
                box = alpha_box(overlay)
                if box:
                    layers.append({"kind": "price" if last else ("hook" if i == 0 else "text"),
                                   "start": round(starts[i], 3), "end": round(starts[i] + duration, 3),
                                   "box": list(box)})
                source = media[key]
                focus = 0.5
                if last and card_source and key != "video":
                    source, focus = card_source, card_focus
                if key != "video":
                    spans.append({"start": round(starts[i], 3), "end": round(starts[i] + duration, 3),
                                  "image": card_key if (last and card_source) else key})
                pad = False
                if video_first and key == "video" and not last and clips[i] is None:
                    # הסרטון נגמר: shots מתבנית התמונות של אותו מוצר, במקום לחזור על קטעים
                    fill_shots = image_template.shots_between(starts[i], starts[i] + duration, infos, words,
                                                              offset_voice, direction=1 if i % 2 else -1)
                    for j, shot in enumerate(fill_shots):
                        if shot.image:
                            spans.append({"start": shot.start, "end": shot.end, "image": shot.image})
                        segments.append(image_template.render_shot(
                            shot, by_key[shot.image], overlay, folder / f"seg_{i}_{j}.mp4", ffmpeg_bin, folder,
                            preset, encode, text_fade=False, cache=plates))
                    filled.append([round(starts[i], 3), round(starts[i] + duration, 3)])
                    continue
                if video_first and key == "video" and not last:
                    start, pad = clips[i]
                    inputs = ["-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", str(source)]
                elif key == "video":
                    # כל סצנה מקטע אחר של הסרטון; סרטון קצר מסתובב בלולאה
                    offset = (video_uses * 3.0) % max(1.0, video_len - duration) if video_len > duration else 0
                    video_uses += 1
                    inputs = ["-stream_loop", "-1", "-ss", f"{offset:.2f}", "-t", f"{duration:.3f}",
                              "-i", str(source)]
                else:
                    inputs = ["-loop", "1", "-framerate", str(FPS), "-t", f"{duration:.3f}", "-i", str(source)]
                segment = folder / f"seg_{i}.mp4"
                _run([ffmpeg_bin, "-y", "-v", "error", *inputs,
                      "-loop", "1", "-framerate", str(FPS), "-t", f"{duration:.3f}", "-i", str(overlay),
                      "-filter_complex",
                      scene_filter(key != "video", duration, full_frame=source.name == "background.jpg",
                                   pan=1 if i % 2 else -1, fill=bool(fill and key == "video"), pad=pad,
                                   focus=focus),
                      "-map", "[out]",
                      "-t", f"{duration:.3f}", "-r", str(FPS), "-an",
                      "-c:v", "libx264", "-preset", preset, *encode, "-crf", "22", "-pix_fmt", "yuv420p",
                      *COLOR_FLAGS, str(segment)])
                segments.append(segment)
        timings["scenes"] = round(time.monotonic() - started - timings["media"], 1)
        final_started = time.monotonic()

        listing = folder / "segments.txt"
        listing.write_text("".join(f"file '{s.as_posix()}'\n" for s in segments), encoding="utf-8")
        # reinit_filter 0: סצנת תמונה וסצנת וידאו שונות במטא-דאטה (chroma location) - בלי זה ffmpeg
        # מאתחל את הפילטרים באמצע, ה-trim של הפתיחה מתאפס והסצנה האחרונה (כרטיס המחיר) נעלמת
        concat = [ffmpeg_bin, "-y", "-v", "error", "-reinit_filter", "0", "-f", "concat", "-safe", "0",
                  "-i", str(listing)]
        total = float(sum(durations))
        if voice:
            # קלט 1 = מוזיקה (או שקט, כדי שהקול יישאר קלט 2); קלט 3 = כתוביות (אם יש)
            music_input = (["-i", str(music)] if music
                           else ["-f", "lavfi", "-t", "1", "-i", "anullsrc=r=44100:cl=stereo"])
            use_intro = bool(intro and Path(intro).exists() and intro_seconds > crossfade)
            listing_caps = None
            if band and not layout.get("drop_text"):
                from src.content.captions import tallest_caption
                scale = float(layout.get("caption_scale") or 1.0)
                # הגובה של הכתובית הגבוהה ביותר (שתי שורות), לא שורה אחת - אחרת למעלה יוצא מה-safe zone
                cap_h = tallest_caption(words, font_path, scale)
                cap_bottom = SAFE_BOTTOM
                if layout.get("caption_position") == "top":
                    cap_bottom = SAFE_TOP + cap_h
                elif layout.get("caption_position") == "middle":
                    cap_bottom = H // 2 + cap_h // 2
                if use_intro and intro_faces:
                    chin = max(int(f[3]) for f in intro_faces)
                    if cap_bottom - cap_h < chin:
                        log.warning("הכתוביות עלולות לגעת בפנים של נועה בפתיחה (סנטר ב-%d)", chin)
                entries: list = []
                # הכתוביות נעצרות כשכרטיס המחיר עולה (שכבת טקסט אחת)
                until = starts[-1] if len(scenes) > 1 else None
                listing_caps = build_captions(words, font_path, folder / "captions", total, offset_voice,
                                              until=until, bottom=cap_bottom, scale=scale,
                                              entries_out=entries)
                boxes: dict = {}
                for start, end, png in entries:
                    if png not in boxes:
                        boxes[png] = alpha_box(png)
                    if boxes[png]:
                        layers.append({"kind": "caption", "start": round(start, 3), "end": round(end, 3),
                                       "box": list(boxes[png])})
            if listing_caps or use_intro:
                video_in, next_input = [], 3
                caps_idx = intro_idx = hook_idx = None
                if listing_caps:
                    video_in += ["-f", "concat", "-safe", "0", "-i", str(listing_caps)]
                    caps_idx, next_input = next_input, next_input + 1
                if use_intro:
                    # בלי קופסת hook על הפתיחה: היא כיסתה את הפנים, והכתוביות כבר מספרות את ה-hook
                    video_in += ["-i", str(intro)]
                    intro_idx = next_input
                video_map = ["-map", "[v]", "-c:v", "libx264", "-preset", preset, *encode, "-crf", "22",
                             "-pix_fmt", "yuv420p", *COLOR_FLAGS]
                graph = (voice_mix_filter(music_offset, total, bool(music), offset_voice) + ";"
                         + final_video_graph(caps_idx, intro_idx, hook_idx, intro_seconds, crossfade))
            else:
                video_in, video_map = [], ["-map", "0:v", "-c:v", "copy"]
                graph = voice_mix_filter(music_offset, total, bool(music), offset_voice)
            if use_intro:
                manifest["intro"] = [0.0, round(intro_seconds, 3)]
                manifest["intro_faces"] = [list(f) for f in (intro_faces or [])]
            _run([*concat, *music_input, "-i", str(voice), *video_in,
                  "-filter_complex", graph,
                  *video_map, "-map", "[a]",
                  "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                  "-t", f"{total:.3f}", "-movflags", "+faststart", str(out_path)])
        elif music:
            _run([*concat, "-i", str(music),
                  "-filter_complex", music_filter(music_offset, total),
                  "-map", "0:v", "-map", "[a]", "-c:v", "copy",
                  "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                  "-t", f"{total:.3f}", "-movflags", "+faststart", str(out_path)])
        else:
            _run([*concat, "-c", "copy", "-movflags", "+faststart", str(out_path)])

        manifest["layers"] = sorted(layers, key=lambda layer: layer["start"])
        manifest["duration"] = round(float(sum(durations)), 3)
        manifest["layout"] = layout
        if filled:
            manifest["image_fill"] = filled
        manifest["image_spans"] = sorted(spans, key=lambda x: x["start"])
        if by_key:   # לאישור "מטושטשת" / "קולאז'" / "טקסט שיווקי" של ה-vision (reel_qa.confirm_images)
            # בלי OCR אין מדידת טקסט - סומכים על ה-vision
            manifest["image_flags"] = {k: {"blurry": i.blurry, "collage": i.collage,
                                           "text_graphic": i.text_graphic if ocr else True}
                                       for k, i in by_key.items()}

    timings["final"] = round(time.monotonic() - final_started, 1)
    timings["total"] = round(time.monotonic() - started, 1)
    log.info("ריל נוצר: %s (%.0f שניות רינדור)", out_path, timings["total"])
    return out_path


def cleanup_videos(folder: Path, keep_days: int, now: float | None = None,
                   pattern: str = "*.mp4") -> int:
    """מוחק קבצים ישנים (ריל, קריינות), כדי שהדיסק של ה-Pi לא יתמלא. מחזיר כמה נמחקו."""
    if not folder.exists() or keep_days <= 0:
        return 0
    cutoff = (now or time.time()) - keep_days * 86400
    removed = 0
    for path in folder.glob(pattern):
        if path.stat().st_mtime < cutoff:
            path.unlink()
            removed += 1
    return removed
