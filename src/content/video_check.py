"""בדיקת וידאו המוכר לפני שמשתמשים בו בריל ("וידאו קודם").

לכל סרטון:
- רזולוציה מינימלית (הצלע הקצרה) - מתחת לה הסרטון לא שמיש בכלל.
- OCR (rapidocr / tesseract, אנגלית + סינית) על פריים כל sample_seconds: פריים עם טקסט = קטע פסול.
- overlay / לוגו / REC: פיקסלים חדים שנשארים במקום גם כשהתמונה כולה מתחלפת (בין סצנות שונות).
  פריים שה-overlay מופיע בו = קטע פסול.
הקטעים הפסולים נחתכים; נשאר פחות מ-min_usable_seconds = תבנית התמונות.
סרטון שנראה לקוח מפרסומת (overlay קבוע, טקסט ברוב הסרטון, או מילים של מודעה) - לא משתמשים
בו בכלל, ומסמנים בטלגרם.

התוצאה נשמרת בטבלת video_checks (לפי מוצר + כתובת הסרטון), כך שכל סרטון נבדק פעם אחת.
OCR: rapidocr-onnxruntime אם מותקן, אחרת tesseract. בלי אף אחד - הסרטון לא בשימוש (require_ocr).
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

CHECK_DEFAULTS = {
    "enabled": True,
    "min_short_side": 480,        # רזולוציה מינימלית (הצלע הקצרה, בפיקסלים)
    "min_usable_seconds": 6.0,    # פחות מזה = תבנית התמונות
    "sample_seconds": 1.0,        # פריים לבדיקה כל X שניות
    "max_frames": 40,             # תקרה (סרטון ארוך נדגם בפחות צפיפות)
    "margin": 0.5,                # כמה שניות לחתוך סביב פריים פסול
    "min_range": 1.0,             # קטע שמיש קצר מזה נזרק
    "ocr": True,
    "require_ocr": True,          # tesseract חסר = הסרטון לא בשימוש (טקסט צרוב מזוהה רק ב-OCR)
    "ocr_engine": "auto",         # auto = rapidocr אם מותקן, אחרת tesseract
    "ocr_langs": "eng+chi_sim",   # ל-tesseract (rapidocr מזהה סינית ואנגלית מראש)
    "ocr_min_conf": 50,           # נמוך בכוונה: חיתוך שנייה נקייה זול מטקסט שעובר
    "ad_text_share": 0.5,         # טקסט ביותר מחצי מהפריימים = נראה כמו מודעה
    "ad_overlay_share": 0.6,      # overlay ביותר מ-60% מהפריימים = נראה כמו מודעה
    "check_top": 10,              # בבחירת מוצרים: כמה מועמדים עם וידאו לבדוק
    "bonus": 1.3,                 # מכפיל ציון למוצר עם וידאו שמיש
}

# מילים שמסגירות מודעה (באותיות קטנות, אחרי OCR)
AD_WORDS = ("buy now", "shop now", "order now", "sale", "discount", "% off", "free shipping",
            "limited time", "click", "link in bio", "coupon", "promo", "立即购买", "包邮", "优惠", "折")

SCHEMA = """
CREATE TABLE IF NOT EXISTS video_checks (
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    video_url TEXT NOT NULL,
    usable_seconds REAL NOT NULL,
    ranges TEXT NOT NULL,          -- JSON: [[start, end], ...]
    ad_like INTEGER NOT NULL,
    reason TEXT,
    width INTEGER,
    height INTEGER,
    duration REAL,
    checked_at TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT 'default',
    PRIMARY KEY (source, product_id, video_url)
);
"""


@dataclass
class VideoCheck:
    usable_seconds: float = 0.0
    ranges: list[tuple[float, float]] = field(default_factory=list)  # קטעים שמישים
    ad_like: bool = False
    reason: str = ""
    width: int = 0
    height: int = 0
    duration: float = 0.0
    path: str = ""                 # הקובץ שנבדק (אם נשמר), כדי לא להוריד שוב ברינדור
    cache: bool = True             # False = תוצאה זמנית (למשל בלי OCR), לא נשמרת ב-DB

    def usable(self, min_seconds: float = CHECK_DEFAULTS["min_usable_seconds"]) -> bool:
        return not self.ad_like and self.usable_seconds >= min_seconds


def check_settings(config: dict) -> dict:
    return {**CHECK_DEFAULTS, **((config.get("content") or {}).get("video_check") or {})}


# ---------- OCR ----------

_CJK = re.compile(r"[一-鿿]")


def parse_tsv(tsv: str, min_conf: int) -> list[str]:
    """מילים אמינות מפלט TSV של tesseract: לטינית 3+ אותיות/ספרות, או 2+ תווים סיניים."""
    words = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (row.get("text") or "").strip()
        try:
            conf = float(row.get("conf") or -1)
        except ValueError:
            continue
        if not text or conf < min_conf:
            continue
        if _keep(text):
            words.append(text)
    return words


def _keep(text: str) -> bool:
    """מילה אמיתית: לטינית 3+ אותיות/ספרות, או 2+ תווים סיניים (לא רעש של OCR)."""
    return len(_CJK.findall(text)) >= 2 or len(re.sub(r"[^A-Za-z0-9]", "", text)) >= 3


def rapid_ocr(min_conf: int) -> Callable[[Path], list[str]] | None:
    """OCR עם rapidocr-onnxruntime (סינית + אנגלית, בלי התקנת מערכת), או None אם לא מותקן."""
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return None
    engine = RapidOCR()

    def ocr(image: Path) -> list[str]:
        result, _ = engine(str(image))
        return [text.strip() for _, text, score in (result or [])
                if float(score) * 100 >= min_conf and _keep(text.strip())]
    return ocr


def make_ocr(cfg: dict) -> Callable[[Path], list[str]] | None:
    """פונקציית ה-OCR לפי ocr_engine (auto / rapidocr / tesseract), או None אם אין."""
    engine, conf = cfg.get("ocr_engine", "auto"), int(cfg["ocr_min_conf"])
    ocr = rapid_ocr(conf) if engine in ("auto", "rapidocr") else None
    if ocr is None and engine in ("auto", "tesseract"):
        ocr = tesseract_ocr(cfg["ocr_langs"], conf)
    return ocr


def tesseract_ocr(langs: str, min_conf: int) -> Callable[[Path], list[str]] | None:
    """פונקציית OCR לפריים, או None אם tesseract לא מותקן."""
    binary = shutil.which("tesseract")
    if not binary:
        return None

    def ocr(image: Path) -> list[str]:
        result = subprocess.run([binary, str(image), "stdout", "-l", langs, "--psm", "11", "tsv"],
                                capture_output=True, timeout=60)
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode("utf-8", "replace")[-300:])
        return parse_tsv(result.stdout.decode("utf-8", "replace"), min_conf)
    return ocr


# ---------- overlay / לוגו ----------

SMALL_W = 240          # רוחב הפריים לבדיקת overlay
EDGE = 40              # סף לפיקסל "חד"
SAME = 12              # הפרש מקסימלי לפיקסל ש"לא זז"
SCENE_CHANGE = 18      # הפרש ממוצע: שתי תמונות שונות (סצנה אחרת)
BORDER = 0.25          # overlay אמיתי יושב בשוליים (פינות, למעלה/למטה)
MIN_PIXELS = 40


def _small(image):
    from PIL import Image
    gray = image.convert("L")
    return gray.resize((SMALL_W, max(1, round(gray.height * SMALL_W / gray.width))), Image.BILINEAR)


def _edges(gray):
    """פיקסלים חדים. מסגרת של 3 פיקסלים מאופסת: המסנן "רואה" קצה בגבול התמונה בכל פריים."""
    from PIL import ImageDraw, ImageFilter
    edges = gray.filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v > EDGE else 0)
    ImageDraw.Draw(edges).rectangle((0, 0, edges.width - 1, edges.height - 1), outline=0, width=3)
    return edges


def _drop_lines(mask):
    """מוחק שורות/עמודות שרובן מסומנות: גבול של פס שחור (letterbox), לא overlay."""
    w, h = mask.size
    px = mask.load()
    for y in range(h):
        if sum(1 for x in range(w) if px[x, y]) > w * 0.5:
            for x in range(w):
                px[x, y] = 0
    for x in range(w):
        if sum(1 for y in range(h) if px[x, y]) > h * 0.5:
            for y in range(h):
                px[x, y] = 0
    return mask


def overlay_mask(frames: list):
    """מסכת ה-overlay (תמונת L, 255 = overlay) מתוך פריימים, או None אם אין / אי אפשר לקבוע.

    זוג פריימים שונים בבירור (סצנה אחרת): פיקסל חד בשניהם עם אותו ערך = משהו שמונח מעל
    הווידאו. פיקסל כזה ברוב הזוגות = overlay. בלי שני פריימים שונים (צילום סטטי) - לא קובעים."""
    from PIL import ImageChops, ImageStat
    small = [_small(f) for f in frames]
    edges = [_edges(s) for s in small]
    pairs = [(i, j) for i in range(len(small)) for j in range(i + 1, len(small))
             if small[i].size == small[j].size
             and ImageStat.Stat(ImageChops.difference(small[i], small[j])).mean[0] > SCENE_CHANGE][:60]
    if len(pairs) < 2:
        return None
    acc = None
    for i, j in pairs:
        same = ImageChops.difference(small[i], small[j]).point(lambda v: 255 if v < SAME else 0)
        static = ImageChops.multiply(ImageChops.multiply(edges[i], edges[j]), same).point(
            lambda v: 1 if v else 0)
        acc = static if acc is None else ImageChops.add(acc, static)
    need = max(2, round(0.6 * len(pairs)))
    mask = _drop_lines(acc.point(lambda v: 255 if v >= need else 0))
    w, h = mask.size
    total = mask.histogram()[255]
    if total < MIN_PIXELS:
        return None
    inner = mask.crop((round(w * BORDER), round(h * BORDER), round(w * (1 - BORDER)), round(h * (1 - BORDER))))
    if inner.histogram()[255] > total * 0.3:   # פזור באמצע = רקע סטטי, לא לוגו
        return None
    return mask


def overlay_in_frame(frame, mask) -> bool:
    """האם ה-overlay נראה בפריים: רוב הפיקסלים של המסכה חדים גם בו."""
    from PIL import ImageChops
    edges = _edges(_small(frame))
    if edges.size != mask.size:
        return False
    hit = ImageChops.multiply(edges, mask).histogram()[255]
    return hit >= mask.histogram()[255] * 0.5


# ---------- החלטה ----------

def usable_ranges(duration: float, bad_times: list[float], step: float, margin: float,
                  min_range: float) -> list[tuple[float, float]]:
    """הקטעים השמישים: כל הסרטון פחות חלון סביב כל פריים פסול."""
    cuts = sorted((max(0.0, t - step / 2 - margin), min(duration, t + step / 2 + margin)) for t in bad_times)
    ranges, pos = [], 0.0
    for start, end in cuts:
        if start > pos:
            ranges.append((pos, start))
        pos = max(pos, end)
    if pos < duration:
        ranges.append((pos, duration))
    return [(round(a, 2), round(b, 2)) for a, b in ranges if b - a >= min_range]


def decide(duration: float, width: int, height: int, times: list[float], text: list[list[str]],
           overlay: list[bool], cfg: dict) -> VideoCheck:
    """מחבר את כל הבדיקות לתוצאה אחת."""
    result = VideoCheck(width=width, height=height, duration=round(duration, 2))
    if min(width, height) < int(cfg["min_short_side"]):
        result.reason = f"רזולוציה נמוכה ({width}x{height})"
        return result
    frames = max(1, len(times))
    text_frames = sum(1 for words in text if words)
    overlay_frames = sum(overlay)
    joined = " ".join(" ".join(w) for w in text).lower()
    ad_words = [w for w in AD_WORDS if w in joined]
    if ad_words:
        result.ad_like, result.reason = True, f"מילים של מודעה: {', '.join(ad_words[:3])}"
    elif overlay_frames > frames * float(cfg["ad_overlay_share"]):
        result.ad_like, result.reason = True, "לוגו / overlay קבוע על הסרטון"
    elif text_frames > frames * float(cfg["ad_text_share"]):
        result.ad_like, result.reason = True, "טקסט על רוב הסרטון"
    if result.ad_like:
        return result
    bad = [t for t, words, ov in zip(times, text, overlay) if words or ov]
    step = duration / frames if frames else 1.0
    result.ranges = usable_ranges(duration, bad, min(step, float(cfg["sample_seconds"])),
                                  float(cfg["margin"]), float(cfg["min_range"]))
    result.usable_seconds = round(sum(b - a for a, b in result.ranges), 2)
    notes = []
    if text_frames:
        notes.append(f"טקסט ב-{text_frames} פריימים")
    if overlay_frames:
        notes.append(f"overlay ב-{overlay_frames} פריימים")
    if result.usable_seconds < float(cfg["min_usable_seconds"]):
        notes.append(f"נשארו {result.usable_seconds:g} שניות שמישות")
    result.reason = ", ".join(notes)
    return result


# ---------- ffmpeg ----------

def probe(ffprobe: str, path: Path) -> tuple[int, int, float]:
    out = subprocess.run([ffprobe, "-v", "error", "-select_streams", "v:0",
                          "-show_entries", "stream=width,height:format=duration",
                          "-of", "default=nw=1", str(path)], capture_output=True, text=True, timeout=60).stdout
    values = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    try:
        return int(values.get("width", 0)), int(values.get("height", 0)), float(values.get("duration", 0))
    except ValueError:
        return 0, 0, 0.0


def extract_frames(ffmpeg: str, path: Path, folder: Path, step: float) -> list[tuple[float, Path]]:
    """פריים כל step שניות (באמצע כל חלון), ברוחב 720 - מספיק ל-OCR."""
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(path),
                    "-vf", f"fps=1/{step:.3f},scale=720:-2", "-q:v", "3", str(folder / "f_%04d.jpg")],
                   check=True, capture_output=True, timeout=300)
    frames = sorted(folder.glob("f_*.jpg"))
    return [(round(step * (i + 0.5), 2), p) for i, p in enumerate(frames)]


def analyze(path: Path, cfg: dict, ffmpeg: str = "ffmpeg", ocr: Callable | None | bool = True) -> VideoCheck:
    """בודק קובץ וידאו. ocr=True = tesseract אם מותקן; פונקציה = OCR מותאם (בדיקות); None = בלי."""
    from PIL import Image
    from src.content.video import find_tool
    ffmpeg_bin = find_tool(ffmpeg)
    ffprobe = shutil.which("ffprobe") or str(Path(ffmpeg_bin).with_name("ffprobe"))
    width, height, duration = probe(ffprobe, path)
    if duration <= 0:
        return VideoCheck(reason="הסרטון לא נקרא")
    if min(width, height) < int(cfg["min_short_side"]):
        return decide(duration, width, height, [], [], [], cfg)
    step = max(float(cfg["sample_seconds"]), duration / int(cfg["max_frames"]))
    if ocr is True:
        ocr = make_ocr(cfg) if cfg["ocr"] else None
        if ocr is None and cfg["ocr"]:
            if cfg["require_ocr"]:
                return VideoCheck(width=width, height=height, duration=round(duration, 2),
                                  reason="אין מנוע OCR מותקן, תבנית התמונות", cache=False)
            log.warning("אין מנוע OCR: בדיקת הווידאו בלי OCR")
    with tempfile.TemporaryDirectory(prefix="vcheck_") as tmp:
        sampled = extract_frames(ffmpeg_bin, path, Path(tmp), step)
        times = [t for t, _ in sampled]
        images = [Image.open(p).convert("RGB") for _, p in sampled]
        text = []
        for _, frame in sampled:
            try:
                text.append(ocr(frame) if ocr else [])
            except Exception as exc:  # OCR שנכשל בפריים אחד לא מפיל את הבדיקה
                log.warning("OCR נכשל: %s", exc)
                text.append([])
    mask = overlay_mask(images)
    overlay = [overlay_in_frame(img, mask) for img in images] if mask is not None else [False] * len(images)
    return decide(duration, width, height, times, text, overlay, cfg)


# ---------- cache ----------

def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def load_check(db_path: Path | None, source: str, product_id: str, url: str) -> VideoCheck | None:
    if not db_path or not Path(db_path).exists():
        return None
    with _connect(db_path) as conn:
        row = conn.execute("SELECT usable_seconds, ranges, ad_like, reason, width, height, duration"
                           " FROM video_checks WHERE source=? AND product_id=? AND video_url=?",
                           (source, product_id, url)).fetchone()
    if not row:
        return None
    return VideoCheck(usable_seconds=row[0], ranges=[tuple(r) for r in json.loads(row[1])], ad_like=bool(row[2]),
                      reason=row[3] or "", width=row[4] or 0, height=row[5] or 0, duration=row[6] or 0.0)


def save_check(db_path: Path | None, source: str, product_id: str, url: str, check: VideoCheck,
               now: datetime | None = None) -> None:
    if not db_path:
        return
    with _connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO video_checks (source, product_id, video_url, usable_seconds, ranges,"
                     " ad_like, reason, width, height, duration, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (source, product_id, url, check.usable_seconds, json.dumps(check.ranges), int(check.ad_like),
                      check.reason, check.width, check.height, check.duration,
                      (now or datetime.now()).isoformat(timespec="seconds")))


def check_product(product, db_path: Path | None, cfg: dict, cache_dir: Path, ffmpeg: str = "ffmpeg",
                  session=None, analyzer: Callable = analyze, stats=None) -> VideoCheck | None:
    """בדיקת הסרטון של מוצר (מה-cache אם נבדק). None = אין סרטון או שההורדה נכשלה.

    הקובץ נשמר ב-cache_dir כדי שהרינדור לא יוריד אותו שוב. ההורדה עם המקורות החלופיים
    (src/content/seller_video.py). stats = VideoStats של הריצה (או None)."""
    url = product.video_url
    if not url:
        return None
    if stats is not None:
        stats.checked += 1
    cached_file = cache_dir / f"{product.source}_{product.id}.mp4"
    found = load_check(db_path, product.source, product.id, url)
    if found is not None:
        found.path = str(cached_file) if cached_file.exists() else ""
        if stats is not None:
            stats.cached += 1
        return found
    from src.content import seller_video
    from src.content.video import MAX_VIDEO_BYTES, VideoError
    cache_dir.mkdir(parents=True, exist_ok=True)
    if not seller_video.download(url, cached_file, MAX_VIDEO_BYTES, session):
        if stats is not None:
            stats.failed += 1
        return None   # תקלה זמנית - לא נשמר, ננסה שוב בפעם הבאה
    if stats is not None:
        stats.downloaded += 1
    try:
        check = analyzer(cached_file, cfg, ffmpeg)
    except (VideoError, OSError, subprocess.SubprocessError) as exc:
        log.warning("בדיקת הווידאו נכשלה ל-%s: %s", product.id, exc)
        return None
    if check.cache:
        save_check(db_path, product.source, product.id, url, check)
    check.path = str(cached_file)
    log.info("וידאו %s: %.1f שניות שמישות%s%s", product.id, check.usable_seconds,
             " (נראה כמו מודעה)" if check.ad_like else "", f" - {check.reason}" if check.reason else "")
    return check


def to_dict(check: VideoCheck) -> dict:
    return asdict(check)
