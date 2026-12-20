"""הכנת תמונות המוצר לתבנית התמונות: מה רואים בתמונה, ואיך מותר להשתמש בה.

הכל ב-Pillow בלבד (בלי מודלים כבדים), כדי שירוץ על ה-Pi ב-Alpine:
- רקע אחיד (לבן / צבע אחד בשוליים): הפרדת המוצר מהרקע (cutout עם שקיפות) ל-parallax.
  החורים בתוך המוצר (חלקים בצבע הרקע) מתמלאים: flood fill מהשוליים ברזולוציה נמוכה.
- רקע עמוס: אין cutout. מוצאים את מלבן המוצר לפי צפיפות הקצוות (edges), ל-zoom/pan חכם.
- טקסט: OCR (tesseract, כמו בבדיקת הווידאו) מחזיר מלבני מילים. תמונה עם טקסט גדול
  משמשת רק דרך crop של אזור נקי (clean_box); טקסט קטן רק נשמר מחוץ לתקריבים.
- דירוג: תמונה נקייה (בלי טקסט, רקע אחיד, רזולוציה טובה) קודם.
"""

from __future__ import annotations

import csv
import io
import logging
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

Box = tuple[int, int, int, int]          # x0, y0, x1, y1 (x1/y1 לא כלולים)
OcrBoxes = Callable[[Path], list[Box]]

SMALL = 256            # רזולוציית הניתוח (הצלע הארוכה)
BORDER = 0.05          # רצועת השוליים לזיהוי צבע הרקע
PLAIN_SHARE = 0.85     # חלק מפיקסלי השוליים שקרובים לצבע הרקע = רקע אחיד
BG_DISTANCE = 34       # מרחק צבע מהרקע (מקסימום על הערוצים) = "מוצר"
# רקע לבן (או כמעט לבן): המוצר מוצג חתוך על רקע מעוצב (image_template.studio_*), לא התמונה עצמה
WHITE_MIN = 228        # הערוץ הכהה ביותר של צבע הרקע לפחות כזה
WHITE_TINT = 20        # ובלי גוון (הפרש בין הערוצים) מעל זה
# דליפה: מוצר בהיר (נירוסטה, פלסטיק לבן) על רקע לבן - הקו שלו חלש מ-BG_DISTANCE, ה-flood fill
# נכנס פנימה והמוצר יוצא "חלול". ברקע נקי (כמעט כל השוליים קרובים מאוד לצבע הרקע) הגבול
# של ה-flood fill הוא בסף הנמוך
TIGHT_DISTANCE = 18
TIGHT_SHARE = 0.97
BIG_TEXT_HEIGHT = 0.055   # מילה בגובה כזה מגובה התמונה = טקסט גדול
BIG_TEXT_AREA = 0.03      # או טקסט שמכסה חלק כזה מהתמונה
MIN_CLEAN_AREA = 0.22     # אזור נקי קטן מזה = התמונה לא שמישה (כשהטקסט תופס 8% ומעלה)
TEXT_MARGIN = 0.07        # מרווח סביב כל מילה (מהצלע הקצרה) - גם הבאנר שמאחורי הטקסט
CROP_ASPECTS = (9 / 16, 4 / 5, 1.0)      # רוחב/גובה של אזור נקי
# טקסט קטן (מידות, חיצים): פחות מ-8% מהתמונה לא פוסל אותה - רק crop שמשאיר את המוצר
SMALL_TEXT_SHARE = 0.08
SMALL_TEXT_BOX = 0.015       # ובלי כותרת: אף תיבה לא מעל 1.5% מהתמונה (כותרת / באנר = אינפוגרפיקה)
SMALL_TEXT_MIN_AREA = 0.08   # ה-crop במקרה הזה יכול להיות קטן יותר מ-MIN_CLEAN_AREA
# נגד זיהוי שגוי של טקסט על חפצים (קווי מתקן, דוגמה על בד): ביטחון מינימלי, ותיבה בגובה
# סביר. תיבה נמוכה מאוד = כתב זעיר שלא קריא בריל; גבוהה מאוד = כמעט תמיד חפץ שזוהה כאותיות
OCR_MIN_CONF = 80
MIN_BOX_HEIGHT = 0.015       # חלק מגובה התמונה
MAX_BOX_HEIGHT = 0.25


# פסים אחידים בשולי תמונה (פס לבן מתחת לצילום): נחתכים, כדי שלא ייכנסו לריל
FLAT_ROW = 0.97         # שורה שכמעט כל הפיקסלים בה באותו גוון = "שטוחה"
FLAT_TONE = 12          # מרחק גוון (0-255) מהחציון של השורה
EDGE_BAND = 0.03        # פס בשוליים מעובי כזה (חלק מהצלע) ומעלה נחתך
# קולאז' (כמה צילומים בתמונה אחת, למשל "לפני / אחרי"): קו הפרדה דק ושטוח באמצע התמונה,
# עם קצה חד לאורכו ותוכן משני הצדדים. פס רחב (קיר לבן, רקע סטודיו) הוא לא קו הפרדה
GUTTER_MAX = 0.035      # עובי מקסימלי של קו ההפרדה (חלק מהצלע)
GUTTER_SIDE = 0.15      # התוכן משני צדי הקו - לפחות כזה (חלק מהצלע)
SEAM_EDGE = 0.45        # חלק מהשורה שבו יש קפיצת בהירות חדה, בגבול הקו
SEAM_JUMP = 35


@dataclass
class ImageInfo:
    key: str                              # image_1 ...
    path: Path
    size: tuple[int, int]
    bbox: Box                             # מלבן המוצר
    plain_bg: bool = False
    bg_color: tuple[int, int, int] = (255, 255, 255)
    cutout: Path | None = None            # PNG שקוף של המוצר בלבד (רק ברקע אחיד)
    text_boxes: list[Box] = field(default_factory=list)
    big_text: bool = False
    clean_box: Box | None = None          # האזור שמותר להציג (כל התמונה כשאין טקסט גדול)
    text_area: float = 0.0                # חלק התמונה שהטקסט מכסה
    score: float = 0.0
    collage: bool = False                 # כמה צילומים בתמונה אחת - לא שמישה
    trimmed: Box | None = None            # הפסים שנחתכו מהשוליים (מלבן החלק שנשאר במקור)
    cutout_box: Box | None = None         # איפה ה-cutout יושב בתמונה (בשביל תקריבים על רקע מעוצב)
    scene: str = "product"                # in_use (המוצר בשימוש) / product (המוצר לבד) - מה-vision
    sharpness: int = 255                  # עוצמת הקצוות (אחוזון 99) - ראו sharpness()
    focus: Box | None = None              # הפרט המעניין (צג, כפתורים) - לתקריב, מה-vision
    raw_text_area: float = 0.0            # שטח הטקסט לפני הפטור של הפרט (לאישור "text_graphic")
    raw_text_boxes: list[Box] = field(default_factory=list)   # מלבני הטקסט לפני הפטור

    @property
    def blurry(self) -> bool:
        return self.sharpness < BLUR_EDGE

    @property
    def text_graphic(self) -> bool:
        """טקסט (לפי ה-OCR, לפני הפטור של הפרט) באזור שמוצג בריל - לפחות TEXT_GRAPHIC_AREA ממנו.
        תמונה עם כותרת שהריל מציג רק את החלק הנקי שלה - לא נחשבת."""
        if not self.clean_box:
            return False
        x0, y0, x1, y1 = self.clean_box
        shown = sum(max(0, min(b[2], x1) - max(b[0], x0)) * max(0, min(b[3], y1) - max(b[1], y0))
                    for b in self.raw_text_boxes)
        return shown >= TEXT_GRAPHIC_AREA * max(1, (x1 - x0) * (y1 - y0))

    @property
    def white_bg(self) -> bool:
        """רקע לבן אחיד עם cutout: מציגים את המוצר חתוך על רקע מעוצב."""
        return bool(self.plain_bg and self.cutout) and is_white(self.bg_color)

    @property
    def usable(self) -> bool:
        return self.clean_box is not None and not self.collage

    @property
    def full_frame_ok(self) -> bool:
        """אפשר להציג את כל התמונה (ולא רק crop של אזור נקי)."""
        return self.usable and not self.big_text


# ---------- OCR ----------

def parse_boxes(tsv: str, min_conf: int = 60) -> list[Box]:
    """מלבני מילים אמינות מפלט TSV של tesseract (אותו סינון מילים כמו בבדיקת הווידאו)."""
    from src.content.video_check import _keep
    boxes = []
    for row in csv.DictReader(io.StringIO(tsv), delimiter="\t", quoting=csv.QUOTE_NONE):
        text = (row.get("text") or "").strip()
        try:
            conf = float(row.get("conf") or -1)
            x, y = int(row["left"]), int(row["top"])
            w, h = int(row["width"]), int(row["height"])
        except (TypeError, ValueError, KeyError):
            continue
        if text and conf >= min_conf and _keep(text) and w > 0 and h > 0:
            boxes.append((x, y, x + w, y + h))
    return boxes


OCR_SIDE = 1600       # התמונה מוגדלת לפני ה-OCR (טקסט באנר בתמונות של 800 פיקסלים)


def tesseract_boxes(langs: str = "eng+chi_sim", min_conf: int = OCR_MIN_CONF) -> OcrBoxes | None:
    """פונקציה שמחזירה מלבני טקסט בתמונה, או None כש-tesseract לא מותקן (אז אין סינון טקסט).

    לפני ה-OCR: גווני אפור, מתיחת ניגודיות והגדלה; ופילוח עמוד אוטומטי (psm 3). psm 11 ("טקסט
    מפוזר", כמו בבדיקת הווידאו) מפספס באנרים של טקסט לבן על צבע. שפה שלא מותקנת (למשל chi_sim
    במחשב הפיתוח) - נופלים לאנגלית."""
    binary = shutil.which("tesseract")
    if not binary:
        return None

    def run(path: Path, lang: str):
        return subprocess.run([binary, str(path), "stdout", "-l", lang, "--psm", "3", "tsv"],
                              capture_output=True, timeout=90)

    def ocr(path: Path) -> list[Box]:
        import tempfile
        from PIL import Image, ImageOps
        with Image.open(path) as raw:
            gray = ImageOps.autocontrast(raw.convert("L"))
        scale = max(1.0, OCR_SIDE / max(gray.size))
        if scale > 1:
            gray = gray.resize((round(gray.width * scale), round(gray.height * scale)), Image.BICUBIC)
        with tempfile.TemporaryDirectory(prefix="ocr_") as tmp:
            prepared = Path(tmp) / "ocr.png"
            gray.save(prepared)
            result = run(prepared, langs)
            if result.returncode != 0 and langs != "eng":
                result = run(prepared, "eng")
        if result.returncode != 0:
            raise RuntimeError(result.stderr.decode("utf-8", "replace")[-300:])
        boxes = parse_boxes(result.stdout.decode("utf-8", "replace"), min_conf)
        return [tuple(round(v / scale) for v in box) for box in boxes]
    return ocr


def rapidocr_boxes(min_conf: int = OCR_MIN_CONF) -> OcrBoxes | None:
    """כמו tesseract_boxes, עם rapidocr-onnxruntime (pip בלבד, סינית + אנגלית). None אם לא מותקן.
    rapidocr מחזיר מרובע לכל שורת טקסט - הופכים למלבן חוסם."""
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError:
        return None
    from src.content.video_check import _keep
    engine = RapidOCR()

    def ocr(path: Path) -> list[Box]:
        result, _ = engine(str(path))
        boxes = []
        for quad, text, score in result or []:
            if float(score) * 100 < min_conf or not _keep(str(text).strip()):
                continue
            xs, ys = [p[0] for p in quad], [p[1] for p in quad]
            box = (int(min(xs)), int(min(ys)), int(round(max(xs))), int(round(max(ys))))
            if box[2] > box[0] and box[3] > box[1]:
                boxes.append(box)
        return boxes
    return ocr


def make_ocr_boxes(langs: str = "eng+chi_sim", engine: str = "auto",
                   min_conf: int = OCR_MIN_CONF) -> OcrBoxes | None:
    """פונקציית ה-OCR לתבנית התמונות, כמו בבדיקת הווידאו: auto = rapidocr אם מותקן, אחרת tesseract."""
    ocr = rapidocr_boxes(min_conf) if engine in ("auto", "rapidocr") else None
    if ocr is None and engine in ("auto", "tesseract"):
        ocr = tesseract_boxes(langs, min_conf)
    return ocr


# ---------- רקע ומוצר ----------

def _small(img):
    from PIL import Image
    scale = SMALL / max(img.size)
    if scale >= 1:
        return img.copy(), 1.0
    size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
    return img.resize(size, Image.BILINEAR), scale


def border_color(img, distance: int = BG_DISTANCE) -> tuple[tuple[int, int, int], float]:
    """צבע הרקע (חציון פיקסלי השוליים) וכמה מהשוליים קרובים אליו (0-1, במרחק distance)."""
    w, h = img.size
    bw, bh = max(1, round(w * BORDER)), max(1, round(h * BORDER))
    px = img.load()
    pixels = [px[x, y] for y in range(h) for x in range(w)
              if x < bw or x >= w - bw or y < bh or y >= h - bh]
    color = tuple(sorted(p[c] for p in pixels)[len(pixels) // 2] for c in range(3))
    close = sum(1 for p in pixels if max(abs(p[c] - color[c]) for c in range(3)) <= distance)
    return color, close / len(pixels)


def is_white(color: tuple[int, int, int]) -> bool:
    return min(color) >= WHITE_MIN and max(color) - min(color) <= WHITE_TINT


def _diff_mask(img, color, distance: int = BG_DISTANCE):
    """255 = שונה מצבע הרקע (מוצר), 0 = רקע."""
    from PIL import Image, ImageChops
    diff = ImageChops.difference(img, Image.new("RGB", img.size, color))
    r, g, b = diff.split()
    return ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v > distance else 0)


def _fill_from_border(mask):
    """מסמן את הרקע שמחובר לשוליים (128); מה שלא מחובר (גם חורים בתוך המוצר) = מוצר."""
    from PIL import ImageDraw
    filled = mask.copy()
    w, h = filled.size
    px = filled.load()
    seeds = [(x, y) for x in range(0, w, 4) for y in (0, h - 1)] + \
            [(x, y) for y in range(0, h, 4) for x in (0, w - 1)]
    for seed in seeds:
        if px[seed] == 0:
            ImageDraw.floodfill(filled, seed, 128)
    return filled.point(lambda v: 0 if v == 128 else 255)


def product_mask(img):
    """(מסכה ברזולוציה מלאה, bbox, צבע רקע) לתמונה עם רקע אחיד, או None.

    בפנים: מילוי מהשוליים ברזולוציה נמוכה (סוגר חורים). בקצוות: ההפרש ברזולוציה מלאה."""
    from PIL import Image, ImageChops, ImageFilter
    small, _ = _small(img)
    color, share = border_color(small)
    if share < PLAIN_SHARE:
        return None
    # רקע נקי: גבול ה-flood fill בסף הנמוך, כדי שלא ידלוף לתוך מוצר בהיר
    barrier = TIGHT_DISTANCE if border_color(small, TIGHT_DISTANCE)[1] >= TIGHT_SHARE else BG_DISTANCE
    region = _fill_from_border(_diff_mask(small, color, barrier).filter(ImageFilter.MedianFilter(3)))
    box = region.getbbox()
    if not box:
        return None
    coverage = 1 - region.histogram()[0] / (small.width * small.height)
    if coverage < 0.03 or coverage > 0.92:
        return None    # כמעט ריק / כמעט הכל: ההפרדה לא אמינה
    big = region.resize(img.size, Image.BILINEAR)
    inner = big.filter(ImageFilter.MinFilter(9)).point(lambda v: 255 if v > 200 else 0)
    outer = big.filter(ImageFilter.MaxFilter(9)).point(lambda v: 255 if v > 20 else 0)
    edges = ImageChops.multiply(_diff_mask(img, color).filter(ImageFilter.MedianFilter(3)), outer)
    mask = ImageChops.lighter(inner, edges).filter(ImageFilter.GaussianBlur(1.2))
    return mask, mask.getbbox() or (0, 0, *img.size), color


def edge_bbox(img) -> Box:
    """מלבן המוצר בתמונה עם רקע עמוס: האזור עם הכי הרבה קצוות, עם העדפה למרכז."""
    from PIL import ImageFilter
    small, scale = _small(img.convert("L"))
    edges = small.filter(ImageFilter.FIND_EDGES).point(lambda v: 255 if v > 40 else 0)
    w, h = edges.size
    cols, rows = [0] * w, [0] * h
    px = edges.load()
    for y in range(h):
        for x in range(w):
            if px[x, y]:
                cols[x] += 1
                rows[y] += 1

    def span(counts: list[int]) -> tuple[int, int]:
        total = sum(counts)
        if not total:
            return 0, len(counts)
        acc, lo, hi = 0, 0, len(counts)
        for i, c in enumerate(counts):   # 10% מהקצוות בכל צד נחתכים
            acc += c
            if acc >= total * 0.10:
                lo = i
                break
        acc = 0
        for i in range(len(counts) - 1, -1, -1):
            acc += counts[i]
            if acc >= total * 0.10:
                hi = i + 1
                break
        return lo, max(hi, lo + 1)

    x0, x1 = span(cols)
    y0, y1 = span(rows)
    inv = 1 / scale
    return (round(x0 * inv), round(y0 * inv), min(img.width, round(x1 * inv)), min(img.height, round(y1 * inv)))


def cutout_box(size: tuple[int, int], bbox: Box) -> Box:
    """מלבן ה-cutout בתמונה: מלבן המוצר + שוליים קטנים."""
    pad = round(max(size) * 0.02)
    x0, y0, x1, y1 = bbox
    return max(0, x0 - pad), max(0, y0 - pad), min(size[0], x1 + pad), min(size[1], y1 + pad)


def save_cutout(img, mask, bbox: Box, out: Path) -> Path:
    """PNG שקוף של המוצר (חתוך למלבן שלו + שוליים קטנים)."""
    rgba = img.convert("RGBA")
    rgba.putalpha(mask)
    rgba.crop(cutout_box(img.size, bbox)).save(out)
    return out


# ---------- פסים בשוליים וקולאז'ים ----------

def _line_stats(gray) -> tuple[list[float], list[float]]:
    """לכל שורה: כמה ממנה "שטוח" (קרוב לחציון), וכמה ממנה קופץ בחדות מהשורה שמעליה."""
    w, h = gray.size
    px = gray.load()
    flat, jump = [], []
    for y in range(h):
        row = [px[x, y] for x in range(w)]
        median = sorted(row)[w // 2]
        flat.append(sum(1 for v in row if abs(v - median) <= FLAT_TONE) / w)
        jump.append(sum(1 for x in range(w) if abs(px[x, y] - px[x, y - 1]) > SEAM_JUMP) / w if y else 0.0)
    return flat, jump


def _band(flat: list[float]) -> int:
    """כמה שורות שטוחות ברצף מהקצה."""
    count = 0
    for share in flat:
        if share < FLAT_ROW:
            break
        count += 1
    return count


def _has_gutter(flat: list[float], jump: list[float]) -> bool:
    """קו הפרדה של קולאז': רצף דק של שורות שטוחות באמצע, עם תוכן לא-שטוח משני הצדדים
    וקצה חד לאורך הגבול שלו."""
    n = len(flat)
    y = 0
    while y < n:
        if flat[y] < FLAT_ROW:
            y += 1
            continue
        start = y
        while y < n and flat[y] >= FLAT_ROW:
            y += 1
        end = y                    # [start, end) = רצף שטוח
        thin = end - start <= max(1, round(n * GUTTER_MAX))
        inside = start >= n * GUTTER_SIDE and end <= n * (1 - GUTTER_SIDE)
        # הקצה החד יכול לשבת שורה לפני / אחרי הקו (מעבר רך בהקטנה)
        seam = max(jump[max(0, start - 1):min(n, start + 2)] + jump[end:min(n, end + 2)]) >= SEAM_EDGE
        if thin and inside and seam:
            return True
    return False


def frame_layout(img) -> tuple[Box, bool]:
    """(המלבן שנשאר אחרי חיתוך פסים אחידים בשוליים, האם זה קולאז'). ברזולוציה נמוכה."""
    from PIL import Image
    small = img.convert("L").resize((SMALL, SMALL), Image.BILINEAR)
    rows, row_jump = _line_stats(small)
    cols, col_jump = _line_stats(small.transpose(Image.Transpose.TRANSPOSE))
    top, bottom = _band(rows), _band(rows[::-1])
    left, right = _band(cols), _band(cols[::-1])
    cut = [v if v >= SMALL * EDGE_BAND else 0 for v in (left, top, right, bottom)]
    if cut[0] + cut[2] >= SMALL * 0.8 or cut[1] + cut[3] >= SMALL * 0.8:
        cut = [0, 0, 0, 0]          # כמעט הכל שטוח - אין מה לחתוך
    w, h = img.size
    box = (round(cut[0] * w / SMALL), round(cut[1] * h / SMALL),
           w - round(cut[2] * w / SMALL), h - round(cut[3] * h / SMALL))
    collage = _has_gutter(rows, row_jump) or _has_gutter(cols, col_jump)
    return box, collage


# ---------- אזור נקי ----------

def _expand(box: Box, margin: int, size: tuple[int, int]) -> Box:
    return (max(0, box[0] - margin), max(0, box[1] - margin),
            min(size[0], box[2] + margin), min(size[1], box[3] + margin))


def intersects(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def overlap(a: Box, b: Box) -> int:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    return max(0, w) * max(0, h)


def clean_region(size: tuple[int, int], text_boxes: list[Box], product: Box,
                 min_area: float = MIN_CLEAN_AREA) -> Box | None:
    """המלבן הגדול ביותר (ביחסי רוחב/גובה של CROP_ASPECTS) שלא נוגע בטקסט.
    בין מלבנים קרובים בגודל - זה שמכסה יותר מהמוצר. None = אין אזור נקי מספיק גדול."""
    w, h = size
    if not text_boxes:
        return (0, 0, w, h)
    margin = round(min(w, h) * TEXT_MARGIN)
    blocked = [_expand(b, margin, size) for b in text_boxes]
    best, best_score = None, 0.0
    steps = 16
    for aspect in CROP_ASPECTS:
        for scale in [1 - i * 0.05 for i in range(15)]:       # 100% עד 30%
            ch = min(h, w / aspect) * scale
            cw = ch * aspect
            if cw * ch < min_area * w * h:
                break
            for iy in range(steps + 1):
                for ix in range(steps + 1):
                    x0 = round((w - cw) * ix / steps)
                    y0 = round((h - ch) * iy / steps)
                    box = (x0, y0, round(x0 + cw), round(y0 + ch))
                    if any(intersects(box, b) for b in blocked):
                        continue
                    score = cw * ch + 0.5 * overlap(box, product)
                    if score > best_score:
                        best, best_score = box, score
    return best


def filter_boxes(size: tuple[int, int], boxes: list[Box], min_height: float = MIN_BOX_HEIGHT,
                 max_height: float = MAX_BOX_HEIGHT) -> list[Box]:
    """רק תיבות טקסט בגובה סביר (חלק מגובה התמונה) - נגד זיהוי שגוי על חפצים."""
    h = size[1] or 1
    return [b for b in boxes if min_height <= (b[3] - b[1]) / h <= max_height]


def small_text(size: tuple[int, int], boxes: list[Box]) -> bool:
    """טקסט קטן (מידות, חיצים): פחות מ-SMALL_TEXT_SHARE מהתמונה, ובלי כותרת (תיבה גדולה)."""
    w, h = size
    areas = [(b[2] - b[0]) * (b[3] - b[1]) / float(w * h) for b in boxes]
    return sum(areas) < SMALL_TEXT_SHARE and max(areas, default=0.0) < SMALL_TEXT_BOX


def product_crop(size: tuple[int, int], text_boxes: list[Box], product: Box) -> Box | None:
    """לתמונה עם טקסט קטן: crop בלי טקסט, קטן יותר מהרגיל (עד SMALL_TEXT_MIN_AREA), שמכסה לפחות
    חצי ממלבן המוצר. None = אין crop כזה (התמונה לא שמישה)."""
    found = clean_region(size, text_boxes, product, min_area=SMALL_TEXT_MIN_AREA)
    product_area = max(1, (product[2] - product[0]) * (product[3] - product[1]))
    if found and overlap(found, product) >= 0.5 * min(product_area, (found[2] - found[0]) * (found[3] - found[1])):
        return found
    return None


def text_stats(size: tuple[int, int], boxes: list[Box]) -> tuple[bool, float]:
    """(האם יש טקסט גדול, חלק השטח שהטקסט מכסה)."""
    w, h = size
    area = sum((b[2] - b[0]) * (b[3] - b[1]) for b in boxes) / float(w * h)
    tallest = max(((b[3] - b[1]) / h for b in boxes), default=0.0)
    return tallest >= BIG_TEXT_HEIGHT or area >= BIG_TEXT_AREA, area


# ---------- ניתוח ודירוג ----------

FOCUS_PAD = 1.1       # תקריב על הפרט מה-vision: רוחב החלון = רוחב הפרט × זה
FOCUS_MIN = 0.30      # ולפחות חלק כזה מרוחב התמונה (לא להגדיל יותר מדי)
# חדות: אחוזון 99 של עוצמת הקצוות (Laplacian) בגרסה של 512px. צילום חד (גם נירוסטה חלקה) ~120-128;
# טשטוש של רדיוס 2 ומעלה יורד מתחת ל-40. "מטושטשת" מה-vision פוסלת תמונה רק אם המדד מסכים
BLUR_EDGE = 45
# "text_graphic" (כותרת שיווקית / אינפוגרפיקה / שרטוט מידות) מה-vision פוסל רק אם ה-OCR מסכים: טקסט על
# לפחות 2% מהתמונה (לפני הפטור של הפרט). נמדד: צילומי מוצר בלי טקסט 0-0.8%; שרטוטי מידות 2.5%-4.9%;
# "3-IN-1" 17%. צג המשקל עם ספרות - 4.4%, ולכן צריך גם את התווית של ה-vision (שלא מסמנת צג)
TEXT_GRAPHIC_AREA = 0.02
LOGO_MARGIN = 0.02    # מרווח מעבר ללוגו כשחותכים את הפס שלו (חלק מהצלע)
# "לוגו" על שטח חלק (נירוסטה, רקע): לוגו אמיתי = טקסט / סמל, עם ניגוד וקצוות. מדידה על הסקלה:
# לוגואים אמיתיים - סטיית תקן 54-76 ו-19%-32% קצוות חזקים; נירוסטה ריקה - 2.6 ו-3%
FLAT_STD = 12         # סטיית תקן של הבהירות במלבן (0-255)
FLAT_EDGES = 0.08     # חלק הפיקסלים עם קצה חזק (Laplacian מעל 25)
FLAT_PAD = 0.02       # מרווח סביב המלבן של ה-vision (שלא יחטיא לוגו אמיתי בגלל מלבן לא מדויק)


def logo_strip(size: tuple[int, int], logo: tuple[float, float, float, float]) -> Box:
    """מה שנשאר מהתמונה אחרי חיתוך הפס של לוגו קטן בשוליים (logo בשברים 0-1): הפס הצר
    ביותר מבין ארבעת הצדדים שהלוגו נכנס בו כולו."""
    w, h = size
    x0, y0, x1, y1 = logo
    m = LOGO_MARGIN
    options = [  # (כמה נחתך, מה נשאר)
        (y1 + m, (0, round(min(1.0, y1 + m) * h), w, h)),            # פס עליון
        (1 - y0 + m, (0, 0, w, round(max(0.0, y0 - m) * h))),        # פס תחתון
        (x1 + m, (round(min(1.0, x1 + m) * w), 0, w, h)),            # פס שמאלי
        (1 - x0 + m, (0, 0, round(max(0.0, x0 - m) * w), h)),        # פס ימני
    ]
    return min(options, key=lambda o: o[0])[1]


def _to_pixels(box01, size: tuple[int, int], origin: Box) -> Box | None:
    """מלבן בשברים 0-1 מהתמונה המקורית -> פיקסלים בתמונה אחרי חיתוך (origin = מה שנשאר)."""
    if not box01:
        return None
    w, h = size
    ox0, oy0, ox1, oy1 = origin
    x0, y0, x1, y1 = box01
    box = (max(ox0, round(x0 * w)), max(oy0, round(y0 * h)), min(ox1, round(x1 * w)), min(oy1, round(y1 * h)))
    if box[2] - box[0] < 4 or box[3] - box[1] < 4:
        return None
    return box[0] - ox0, box[1] - oy0, box[2] - ox0, box[3] - oy0


def sharpness(img) -> int:
    """אחוזון 99 של עוצמת הקצוות (0-128). נמוך = מטושטש. לא רגיש לשטחים חלקים (נירוסטה, רקע)."""
    from PIL import Image, ImageFilter
    gray = img.convert("L")
    gray.thumbnail((512, 512), Image.LANCZOS)
    lap = gray.filter(ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128))
    hist = lap.point(lambda v: abs(v - 128)).histogram()
    total, acc = sum(hist), 0
    for value, count in enumerate(hist):
        acc += count
        if acc >= total * 0.99:
            return value
    return 0


_OCR: list = []    # פונקציית ה-OCR לאישור "text_graphic" (נבנית פעם אחת)


def raw_text_area(path: Path, ocr: OcrBoxes | None = None) -> float | None:
    """חלק התמונה שהטקסט מכסה לפי ה-OCR (כל התמונה, בלי פטורים). None = אין OCR."""
    from PIL import Image
    if ocr is None:
        if not _OCR:
            _OCR.append(make_ocr_boxes())
        ocr = _OCR[0]
    if ocr is None:
        return None
    with Image.open(path) as raw:
        size = raw.size
    return text_stats(size, filter_boxes(size, list(ocr(path))))[1]


def deterministic_issue(path: Path, issue: str, ocr: OcrBoxes | None = None) -> bool:
    """אישור דטרמיניסטי ל-"blurry" / "collage" / "text_graphic" של ה-vision: מדד החדות / זיהוי קו
    ההפרדה / שטח הטקסט ב-OCR. סוג אחר (או אין OCR) - True (סומכים על ה-vision)."""
    from PIL import Image
    if issue == "text_graphic":
        area = raw_text_area(path, ocr)
        return True if area is None else area >= TEXT_GRAPHIC_AREA
    if issue not in ("blurry", "collage"):
        return True
    with Image.open(path) as raw:
        img = raw.convert("RGB")
    if issue == "blurry":
        return sharpness(img) < BLUR_EDGE
    box, collage = frame_layout(img)
    if not collage and box != (0, 0, *img.size):
        collage = frame_layout(img.crop(box))[1]    # קו הפרדה שמתגלה רק אחרי חיתוך המסגרת
    return collage


def flat_area(path: Path, box01) -> bool:
    """המלבן (שברים 0-1, עם FLAT_PAD) חלק - בלי ניגוד ובלי קצוות, כלומר אין שם לוגו."""
    from PIL import Image, ImageFilter, ImageStat
    x0, y0, x1, y1 = box01
    with Image.open(path) as raw:
        img = raw.convert("L")
    img.thumbnail((800, 800), Image.LANCZOS)
    w, h = img.size
    left, top = int(max(0.0, x0 - FLAT_PAD) * w), int(max(0.0, y0 - FLAT_PAD) * h)
    right, bottom = int(min(1.0, x1 + FLAT_PAD) * w), int(min(1.0, y1 + FLAT_PAD) * h)
    area = img.crop((left, top, max(right, left + 3), max(bottom, top + 3)))
    lap = area.filter(ImageFilter.Kernel((3, 3), [0, 1, 0, 1, -4, 1, 0, 1, 0], scale=1, offset=128))
    hist = lap.point(lambda v: abs(v - 128)).histogram()
    edges = sum(hist[25:]) / max(1, sum(hist))
    return ImageStat.Stat(area).stddev[0] < FLAT_STD and edges < FLAT_EDGES


def _mostly_inside(box: Box, outer: Box, share: float = 0.5) -> bool:
    """לפחות share משטח box בתוך outer."""
    area = max(1, (box[2] - box[0]) * (box[3] - box[1]))
    return overlap(box, outer) >= share * area


def _hint_box(box01, size: tuple[int, int], origin: Box, trimmed: Box | None) -> Box | None:
    """מלבן מה-vision (0-1 בתמונה המקורית) -> פיקסלים בתמונה אחרי חיתוך הלוגו והפסים."""
    box = _to_pixels(box01, size, origin)
    if box and trimmed:
        tx0, ty0, tx1, ty1 = trimmed
        box = (max(0, box[0] - tx0), max(0, box[1] - ty0), min(tx1 - tx0, box[2] - tx0), min(ty1 - ty0, box[3] - ty0))
        box = box if box[2] - box[0] >= 4 and box[3] - box[1] >= 4 else None
    return box


def analyze(key: str, path: Path, workdir: Path, ocr: OcrBoxes | None = None,
            hint: dict | None = None) -> ImageInfo:
    """ניתוח תמונה אחת: מוצר, רקע, טקסט, אזור נקי וציון.
    hint (מבדיקת ה-vision של תמונות המקור): logo = לוגו קטן בשוליים - הפס שלו נחתך לפני הכל;
    scene = in_use / product; detail = הפרט המעניין לתקריב; product = מלבן המוצר (בצילום עמוס)."""
    from PIL import Image
    hint = hint or {}
    with Image.open(path) as raw:
        img = raw.convert("RGB")
    full_size = img.size
    origin: Box = (0, 0, *img.size)
    if hint.get("logo"):
        origin = logo_strip(img.size, hint["logo"])
        img = img.crop(origin)
        path = workdir / f"{key}.nologo.jpg"
        img.save(path, "JPEG", quality=94)
        log.info("%s: לוגו קטן בשוליים - נחתך פס (נשאר %s)", key, origin)
    box, collage = frame_layout(img)
    found = product_mask(img)
    trimmed = box != (0, 0, *img.size) and not found
    if trimmed:
        # צילום עם פס אחיד בשוליים (בדרך כלל לבן מתחת לתמונה): ממשיכים רק עם הצילום עצמו.
        # תמונת סטודיו (רקע אחיד) לא נחתכת - הרקע שלה הוא חלק מהתמונה
        img = img.crop(box)
        path = workdir / f"{key}.trim.jpg"
        img.save(path, "JPEG", quality=94)
        found = product_mask(img)
        collage = collage or frame_layout(img)[1]   # קו הפרדה שמתגלה רק אחרי חיתוך המסגרת
    info = ImageInfo(key=key, path=Path(path), size=img.size, bbox=(0, 0, *img.size),
                     trimmed=box if trimmed else None,
                     collage=collage and not found)
    if found:
        mask, info.bbox, info.bg_color = found
        info.plain_bg = True
        info.cutout = save_cutout(img, mask, info.bbox, workdir / f"{key}.cutout.png")
        info.cutout_box = cutout_box(img.size, info.bbox)
    else:
        info.bbox = edge_bbox(img)
    if ocr:
        try:
            info.text_boxes = filter_boxes(img.size, list(ocr(path)))
        except Exception as exc:   # OCR שנכשל לא עוצר את הריל - מתייחסים לתמונה כנקייה
            log.warning("OCR נכשל ל-%s: %s", path.name, str(exc)[:200])
    info.raw_text_boxes = list(info.text_boxes)
    info.raw_text_area = round(text_stats(img.size, info.text_boxes)[1], 4)
    focus = _hint_box(hint.get("detail"), full_size, origin, info.trimmed)
    if focus and info.text_boxes:
        # כיתוב בתוך הפרט של המוצר (ספרות בצג, "UNIT" על כפתור) הוא חלק מהמוצר, לא טקסט שיווקי
        info.text_boxes = [b for b in info.text_boxes if not _mostly_inside(b, focus)]
    info.big_text, area = text_stats(img.size, info.text_boxes)
    info.text_area = round(area, 4)
    info.clean_box = clean_region(img.size, info.text_boxes, info.bbox) if info.big_text else (0, 0, *img.size)
    if info.big_text and info.clean_box is None and small_text(img.size, info.text_boxes):
        # טקסט קטן (מידות, חיצים): לא פוסלים - crop בלי הטקסט שמשאיר את המוצר
        info.clean_box = product_crop(img.size, info.text_boxes, info.bbox)
    if info.big_text and info.clean_box:
        # המוצר מוצג רק בתוך האזור הנקי
        cb = info.clean_box
        inter = (max(cb[0], info.bbox[0]), max(cb[1], info.bbox[1]),
                 min(cb[2], info.bbox[2]), min(cb[3], info.bbox[3]))
        info.bbox = inter if inter[0] < inter[2] and inter[1] < inter[3] else cb
        info.cutout = info.cutout_box = None    # cutout של תמונה עם טקסט היה מביא את הטקסט איתו
    info.scene = "in_use" if hint.get("scene") == "in_use" else "product"
    if info.scene == "in_use" and info.cutout and not info.white_bg:
        # המוצר בשימוש: הסצנה (שולחן, אוכל) היא העניין - מציגים את הצילום, לא cutout
        info.cutout = info.cutout_box = None
    if focus and not any(intersects(focus, b) for b in info.text_boxes):
        info.focus = focus
    product = _hint_box(hint.get("product"), full_size, origin, info.trimmed)
    if product and not info.plain_bg:
        # צילום עמוס: מלבן המוצר מה-vision (לפי הקצוות הוא נופל על האוכל / הברז שסביב)
        cb = info.clean_box or (0, 0, *info.size)
        inter = (max(cb[0], product[0]), max(cb[1], product[1]), min(cb[2], product[2]), min(cb[3], product[3]))
        if inter[2] - inter[0] >= 8 and inter[3] - inter[1] >= 8:
            info.bbox = inter
    info.sharpness = sharpness(img)
    resolution = min(1.0, min(img.size) / 800)
    info.score = round(1.0 - (0.6 if info.big_text else 0.0) - min(0.3, area * 5)
                       + (0.2 if info.plain_bg else 0.0) + 0.3 * resolution, 3)
    return info


def prepare_images(media: dict[str, Path], workdir: Path, ocr: OcrBoxes | None = None,
                   hints: dict | None = None) -> list[ImageInfo]:
    """כל התמונות השמישות: קודם המוצר בשימוש (in_use), ובכל קבוצה מהנקייה לפחות נקייה.
    hints = מבדיקת ה-vision (reel_qa.vet_images): לוגו לחיתוך, scene ופרט לתקריב.
    אם אף תמונה לא שמישה - הטובה מבין הפסולות
    (עדיף crop מתמונה עם טקסט מאשר ריל בלי מוצר), עם האזור הנקי הגדול ביותר שנמצא.
    קולאז' לא נכנס בשום מצב."""
    workdir.mkdir(parents=True, exist_ok=True)
    infos = []
    for key, path in media.items():
        if not key.startswith("image_"):
            continue
        try:
            infos.append(analyze(key, path, workdir, ocr, (hints or {}).get(key)))
        except Exception as exc:
            log.warning("ניתוח התמונה %s נכשל: %s", key, exc)
    usable = sorted((i for i in infos if i.usable), key=lambda i: (i.scene != "in_use", -i.score))
    collages = [i.key for i in infos if i.collage]
    if collages:
        log.info("קולאז'ים - לא בשימוש: %s", ", ".join(collages))
    singles = [i for i in infos if not i.collage]
    if usable or not singles:
        dropped = [i.key for i in singles if not i.usable]
        if dropped:
            log.info("תמונות עם טקסט גדול בלי אזור נקי - לא בשימוש: %s", ", ".join(dropped))
        return usable
    # אף תמונה לא שמישה: הטובה מבין הפסולות (אבל לא קולאז')
    best = max(singles, key=lambda i: i.score)
    best.clean_box = clean_region(best.size, best.text_boxes, best.bbox, min_area=0.05) or (0, 0, *best.size)
    return [best]


def detail_boxes(info: ImageInfo, count: int = 3, aspect: float = 9 / 16) -> list[Box]:
    """חלונות לתקריבים (ביחס המסך) בתוך המוצר והאזור הנקי, בלי טקסט.
    רוחב החלון לפחות 45% מרוחב האזור (כדי לא להגדיל יותר מדי)."""
    area = info.clean_box or (0, 0, *info.size)
    ax0, ay0, ax1, ay1 = area
    bx0, by0, bx1, by1 = info.bbox
    aw, ah = ax1 - ax0, ay1 - ay0
    cw = max(aw * 0.45, min(aw, (bx1 - bx0) * 0.6))
    ch = cw / aspect
    if ch > ah:
        ch, cw = ah, ah * aspect
    margin = round(min(info.size) * TEXT_MARGIN)
    blocked = [_expand(b, margin, info.size) for b in info.text_boxes]
    centers = [((bx0 + bx1) / 2, (by0 + by1) / 2),
               (bx0 + (bx1 - bx0) * 0.3, by0 + (by1 - by0) * 0.3),
               (bx0 + (bx1 - bx0) * 0.7, by0 + (by1 - by0) * 0.7),
               (bx0 + (bx1 - bx0) * 0.7, by0 + (by1 - by0) * 0.3),
               (bx0 + (bx1 - bx0) * 0.3, by0 + (by1 - by0) * 0.7)]
    boxes: list[Box] = []
    if info.focus:
        # תקריב על הפרט (צג, כפתורים): חלון צמוד (מרווח FOCUS_PAD), לפחות FOCUS_MIN מרוחב האזור.
        # פרט רחב (צג) בחלון 9:16 - הרוחב קובע; מרווח גדול היה מושך את החלון לכל גובה התמונה
        fx0, fy0, fx1, fy1 = info.focus
        fw = min(aw, max(aw * FOCUS_MIN, (fx1 - fx0) * FOCUS_PAD, (fy1 - fy0) * FOCUS_PAD * aspect))
        fh = fw / aspect
        if fh > ah:
            fh, fw = ah, ah * aspect
        x0 = min(max(ax0, (fx0 + fx1) / 2 - fw / 2), ax1 - fw)
        y0 = min(max(ay0, (fy0 + fy1) / 2 - fh / 2), ay1 - fh)
        box = (round(x0), round(y0), round(x0 + fw), round(y0 + fh))
        if not any(intersects(box, b) for b in blocked):
            boxes.append(box)
    if info.scene == "in_use" and boxes:
        return boxes      # בצילום בשימוש תקריב כללי נופל על האוכל / הרקע - רק הפרט של המוצר
    for cx, cy in centers:
        x0 = min(max(ax0, cx - cw / 2), ax1 - cw)
        y0 = min(max(ay0, cy - ch / 2), ay1 - ch)
        box = (round(x0), round(y0), round(x0 + cw), round(y0 + ch))
        if any(intersects(box, b) for b in blocked) or box in boxes:
            continue
        boxes.append(box)
        if len(boxes) >= count:
            break
    return boxes or [area]
