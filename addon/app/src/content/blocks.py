"""קטגוריית קוביות בנייה (building_blocks): רק עיצובים מקוריים, ונעילה בכל ספק (fail closed).

מותר: פרחים, צמחים, בתים ובניינים, רכבים כלליים, קישוט לשולחן - בעיצוב מקורי.
אסור (נפסל מיד):
  - LEGO / "לגו" בכל מקום (כותרת, תמונות, טקסט שנועה כותבת), כולל "compatible with LEGO" כשיווק
  - זיכיונות ודמויות מוכרות (Star Wars, Harry Potter, Marvel, Disney, Mario...), לוגו של יצרן רכב,
    Technic / Ninjago / Friends וכל קו רשמי אחר, מיני-פיגורות
  - כל מה שמוצג כהעתק של סט רשמי (מספרי סט / חלקים, "compatible", "replica", מותגי שיבוט ידועים)
שלוש שכבות: כותרת (בחיפוש ובבחירה), vision על תמונות המוצר (Claude, נשמר ב-DB), וטקסט הטיוטה.
כל ספק = פסילה: כותרת בלי נושא מותר, vision שנכשל / לא בטוח / לא רץ - המוצר לא נכנס.
בכיתובים ובקריינות: "קוביות בנייה", אף פעם לא שם המותג.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

CATEGORY = "building_blocks"

# מוצר שנראה כמו סט קוביות - גם אם הגיע מקטגוריה אחרת - עובר את אותן בדיקות
_BLOCKS_TITLE = re.compile(r"(?<![a-z])(building[\s-]*(blocks?|bricks?|sets?)|(bricks?|blocks?)[\s-]*(toys?|sets?|kits?)|"
                           r"micro[\s-]*(particles?|blocks?|bricks?)|moc)(?![a-z])", re.IGNORECASE)

# LEGO בכל צורה (גם LEG0, L-E-G-O, Legos, Legoland). רווח לא נחשב מפריד (שלא ייתפס "leg organizer")
LEGO_LATIN = re.compile(r"(?<![a-z])l[-_.*]?e[-_.*]?g[-_.*]?[o0]", re.IGNORECASE)
LEGO_HEBREW = re.compile(r"(?<![א-ת])[ובהלמשכ]{0,2}לגו(?![א-ת])")

# זיכיונות, דמויות, מותגים ויצרני רכב - מילה שלמה, בלי תלות ברישיות
LICENSED = [
    # LEGO - קווים רשמיים
    "technic", "ninjago", "duplo", "friends", "speed champions", "creator expert", "brickheadz",
    "botanical collection", "ultimate collector", "ucs", "lego ideas", "icons",
    # סרטים, סדרות, משחקים, דמויות
    "star wars", "starwars", "jedi", "sith", "mandalorian", "yoda", "darth", "stormtrooper", "millennium falcon",
    "x-wing", "harry potter", "hogwarts", "hogsmeade", "gryffindor", "marvel", "avengers", "spider-man",
    "spiderman", "spider man", "iron man", "ironman", "hulk", "thor", "captain america", "batman", "batmobile",
    "superman", "joker", "gotham", "dc comics", "justice league", "disney", "pixar", "frozen", "elsa",
    "mickey", "minnie", "princess", "toy story", "mcqueen", "stitch", "winnie", "pooh", "minecraft", "roblox",
    "fortnite", "pokemon", "pokémon", "pikachu", "transformers", "optimus", "bumblebee", "jurassic",
    "lord of the rings", "hobbit", "star trek", "sonic", "mario", "luigi", "nintendo", "zelda",
    "question mark box", "piranha", "one piece", "naruto", "dragon ball", "demon slayer", "sanrio",
    "hello kitty", "kuromi", "cinnamoroll", "my melody", "barbie", "paw patrol", "peppa", "simpsons",
    "sesame", "ghostbusters", "ghost", "ecto", "back to the future", "delorean", "knight rider",
    "fast and furious", "squid game", "stranger things", "wednesday", "anime", "nasa", "polaroid",
    # יצרני רכב ומותגי תחבורה
    "ferrari", "lamborghini", "porsche", "bugatti", "mclaren", "bmw", "mercedes", "benz", "amg", "audi",
    "ford", "mustang", "chevrolet", "chevy", "camaro", "corvette", "dodge", "toyota", "supra", "nissan",
    "gtr", "gt-r", "skyline", "honda", "tesla", "jeep", "land rover", "range rover", "defender", "bentley",
    "rolls royce", "rolls-royce", "aston martin", "koenigsegg", "pagani", "maserati", "volkswagen", "vw",
    "beetle", "mini cooper", "subaru", "mazda", "lancia", "alfa romeo", "f1", "formula 1", "formula one",
    "red bull", "boeing", "airbus", "john deere", "caterpillar", "liebherr", "scania", "volvo", "kenworth",
    "peterbilt", "harley", "ducati", "kawasaki", "yamaha", "vespa",
    # סדרות "עיר" / משטרה / צבא - כמעט תמיד שיבוט של LEGO City / Speed Champions עם מיני-פיגורות
    "city police", "city fire", "city speed", "city friends", "city engineering", "city construction",
    "speed racing", "police", "swat", "military", "army", "tank", "weapon", "gun", "fire engine",
    "firefighter", "fire fighting", "fire truck",
    # מותגים אחרים שמופיעים בסטים
    "starbucks", "coca cola", "coca-cola", "mcdonald", "mcdonalds", "ikea",
]
# סימנים להעתק של סט רשמי / שיבוט / שיווק "תואם"
COPY_MARKERS = [
    "compatible", "compatibility", "major brand", "major brands", "replica", "official", "1:1",
    "same as", "authentic", "lepin", "bela", "decool", "mould king", "mouldking", "xingbao", "lari",
    "minifig", "minifigs", "minifigure", "minifigures", "figure", "figures", "figurine", "parts",
]
# מספר סט / חלק רשמי (4-6 ספרות שאינן כמות חלקים ואינן שנה)
_SET_NUMBER = re.compile(r"(?<![\d.])(\d{4,6})(?![\d])(?!\s*(?:pcs|pc|pieces?|szt|\+?\s*pcs))", re.IGNORECASE)

# נושאים מותרים (אחרי הסרת "building blocks" וכדומה, כדי ש"building" לבד לא ייחשב בניין)
THEMES = {
    "פרחים": ["flower", "flowers", "bouquet", "rose", "roses", "orchid", "orchids", "tulip", "tulips",
              "sunflower", "sunflowers", "lily", "lilies", "daisy", "daisies", "peony", "lavender",
              "blossom", "sakura", "cherry blossom", "phalaenopsis", "cymbidium"],
    "צמחים": ["plant", "plants", "potted", "succulent", "succulents", "cactus", "bonsai", "botanical",
              "botanicals", "tree", "trees", "garden", "leaf", "leaves"],
    "בתים ובניינים": ["house", "houses", "building", "buildings", "architecture", "street view", "shop",
                      "store", "cafe", "coffee shop", "bakery", "cabin", "cottage", "villa", "castle",
                      "lighthouse", "windmill", "greenhouse", "tower", "town"],
    "רכבים כלליים": ["car", "cars", "truck", "trucks", "vehicle", "vehicles", "train", "bus", "tractor",
                     "van", "camper", "caravan", "excavator", "boat", "ship", "sailboat", "plane",
                     "airplane", "aircraft", "helicopter", "motorcycle", "roadster", "racer"],
    "קישוט לשולחן": ["desk", "desktop", "decor", "decoration", "ornament", "ornaments", "display",
                     "vase", "pen holder", "night light", "music box"],
}
_STRIP = re.compile(r"(?<![a-z])(building[\s-]*(blocks?|sets?|toys?|kits?|bricks?))(?![a-z])", re.IGNORECASE)

WRITING_NOTE = (
    "המוצר הוא סט קוביות בנייה. בכל הטקסטים (פוסט, כיתובים, טקסט על המסך, קריינות והאשטגים) קוראים לו "
    "\"קוביות בנייה\" בלבד. אסור לכתוב LEGO, \"לגו\" או כל שם מותג, זיכיון, דמות או יצרן רכב, "
    "ואסור לרמוז שזה תואם או דומה לסט של מותג אחר. מציגים אותו כעיצוב מקורי, מתנה או קישוט לבית.")

VISION_MODEL = "claude-opus-5-5"
VISION_IMAGES = 4
VISION_VERSION = "2"   # 2: הלוגו של היצרן עצמו על הקופסה לא נפסל (רק מותג של צד שלישי)        # שינוי בהנחיה / בסכימה = בדיקה מחדש
VISION_MAX_PER_RUN = 6      # כמה מוצרים חדשים נבדקים בריצה אחת (השאר - בריצות הבאות; עד אז לא נכנסים)

VISION_SYSTEM = """You review product photos of a brick building-block set for an affiliate page.
We may only promote ORIGINAL designs in these themes: flowers, botanicals (plants/bonsai/trees),
buildings (houses, shops, street views), generic vehicles (no real car brand or famous vehicle),
desk decor. Anything else is theme "other".
Flag every one of these, looking at the product, the box and any text or logo in the images:
- lego_brand: the word LEGO, or a logo resembling the LEGO logo (white letters on a red square,
  or similar styling), anywhere on the box, bricks or images.
- licensed: any franchise, movie, TV, game or cartoon reference, a known character, a famous vehicle
  (e.g. from a film), or a real car/vehicle/company brand logo, badge or name.
- minifigures: LEGO-style minifigures or any recognizable character figures.
- official_copy: it looks like a copy of an official LEGO set (a known set design, box art or layout
  imitating LEGO packaging, set numbers).
- other_brand: a third-party brand or trademark (a real shop, drink, food or company logo built into
  the model or printed on it). The set manufacturer's own small logo or name on its box or manual
  does NOT count (that is the maker of an original design).
Set confident=false when the images are unclear, do not show the built model, or you are not sure
about any flag. Not seeing the box is fine when the model itself is clearly shown.
When in doubt about any flag, set it to true. reason: up to 15 words."""

VISION_SCHEMA = {
    "type": "object",
    "properties": {
        "theme": {"type": "string", "enum": ["flowers", "botanicals", "buildings", "generic_vehicles",
                                             "desk_decor", "other"]},
        "lego_brand": {"type": "boolean"},
        "licensed": {"type": "boolean"},
        "minifigures": {"type": "boolean"},
        "official_copy": {"type": "boolean"},
        "other_brand": {"type": "boolean"},
        "confident": {"type": "boolean"},
        "reason": {"type": "string"},
    },
    "required": ["theme", "lego_brand", "licensed", "minifigures", "official_copy", "other_brand",
                 "confident", "reason"],
    "additionalProperties": False,
}
FLAG_NAMES = {"lego_brand": "לוגו / שם LEGO בתמונות", "licensed": "זיכיון / דמות / מותג רכב בתמונות",
              "minifigures": "מיני-פיגורות בתמונות", "official_copy": "נראה כהעתק של סט רשמי",
              "other_brand": "מותג של צד שלישי בתמונות"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS block_checks (
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    urls_hash TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    reason TEXT,
    model TEXT,
    checked_at TEXT,
    PRIMARY KEY (source, product_id)
);
"""


def _words(words: list[str]) -> re.Pattern:
    return re.compile(r"(?<![a-z0-9])(" + "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
                      + r")(?![a-z0-9])", re.IGNORECASE)


_LICENSED = _words(LICENSED)
# Technic גם כתחילית ("Technical Car", "Technics") - הניסוח הקבוע של שיבוטי Technic
_TECHNIC = re.compile(r"(?<![a-z])technic", re.IGNORECASE)
_COPY = _words(COPY_MARKERS)
_THEME = {name: _words(words) for name, words in THEMES.items()}


def is_blocks(product) -> bool:
    """סט קוביות: בקטגוריה שלנו, או שהכותרת אומרת את זה (מכל קטגוריה)."""
    return product.category == CATEGORY or bool(_BLOCKS_TITLE.search(product.title or ""))


def mentions_lego(text: str) -> str:
    """האזכור הראשון של LEGO / לגו בטקסט ("" = אין)."""
    match = LEGO_LATIN.search(text or "") or LEGO_HEBREW.search(text or "")
    return match.group(0) if match else ""


def licensed_terms(text: str) -> list[str]:
    found = [m.group(1).lower() for m in _LICENSED.finditer(text or "")]
    found += [m.group(0).lower() for m in _TECHNIC.finditer(text or "")]
    return list(dict.fromkeys(found))


def theme_of(title: str) -> str:
    """הנושא המותר הראשון שמופיע בכותרת ("" = אין נושא מותר)."""
    cleaned = _STRIP.sub(" ", title or "")
    return next((name for name, pattern in _THEME.items() if pattern.search(cleaned)), "")


def title_violation(title: str) -> str:
    """סיבת הפסילה לפי הכותרת ("" = עבר). כל ספק = פסילה."""
    title = title or ""
    if mentions_lego(title):
        return "LEGO / לגו בכותרת"
    found = licensed_terms(title)
    if found:
        return f"זיכיון / מותג בכותרת ({found[0]})"
    copy = _COPY.search(title)
    if copy:
        return f"מוצג כהעתק / תואם ({copy.group(1).lower()})"
    for number in _SET_NUMBER.findall(title):
        if not 1990 <= int(number) <= 2039:   # שנה ("2026New") - לא מספר סט
            return f"מספר סט / חלק ({number})"
    if not theme_of(title):
        return "נושא לא מותר (רק פרחים, צמחים, בתים, רכבים כלליים, קישוט לשולחן)"
    return ""


def text_problems(texts: dict[str, str], blocks_product: bool) -> list[str]:
    """בעיות בטקסט הטיוטה: LEGO / לגו אסור תמיד; בסט קוביות גם זיכיונות ומותגים."""
    problems = []
    for name, text in texts.items():
        lego = mentions_lego(text)
        if lego:
            problems.append(f'{name}: "{lego}" - שם מותג אסור, כותבים "קוביות בנייה"')
        if blocks_product:
            for term in licensed_terms(text):
                problems.append(f'{name}: "{term}" - זיכיון / מותג אסור בסט קוביות')
    return problems


# ---------- vision ----------

def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=30)
    conn.executescript(SCHEMA)
    return conn


def _urls_hash(urls: list[str]) -> str:
    return hashlib.sha256(("\n".join(urls) + f"\nv={VISION_VERSION}").encode("utf-8")).hexdigest()[:16]


def cached(db_path: Path | None, product) -> tuple[bool, str] | None:
    if not db_path or not Path(db_path).exists():
        return None
    urls = product.media_images()[:VISION_IMAGES]
    with _connect(db_path) as conn:
        row = conn.execute("SELECT allowed, reason, urls_hash FROM block_checks WHERE source=? AND product_id=?",
                           (product.source, product.id)).fetchone()
    if not row or row[2] != _urls_hash(urls):
        return None
    return bool(row[0]), row[1] or ""


def _store(db_path: Path | None, product, allowed: bool, reason: str, model: str, now: datetime) -> None:
    if not db_path:
        return
    with _connect(db_path) as conn:
        conn.execute("INSERT OR REPLACE INTO block_checks VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (product.source, product.id, _urls_hash(product.media_images()[:VISION_IMAGES]),
                      int(allowed), reason[:300], model, now.isoformat(timespec="seconds")))


def _images_b64(product, session=None) -> list[str]:
    from src.content.reel_qa import _thumb_b64
    from src.content.video import MAX_IMAGE_BYTES, _download, _normalize_image
    found = []
    with tempfile.TemporaryDirectory(prefix="blocks_") as tmp:
        for i, url in enumerate(product.media_images()[:VISION_IMAGES], start=1):
            raw = _download(url, Path(tmp) / f"image_{i}.img", MAX_IMAGE_BYTES, session)
            image = _normalize_image(raw) if raw else None
            if image:
                found.append(_thumb_b64(image))
    return found


def verdict(data: dict) -> tuple[bool, str]:
    """(מותר, סיבה) מתשובת ה-vision. רק נושא מותר, אפס דגלים ו-confident = מותר."""
    flags = [FLAG_NAMES[k] for k in FLAG_NAMES if data.get(k) is not False]   # חסר = דגל (fail closed)
    if flags:
        return False, flags[0]
    if data.get("confident") is not True:
        return False, "ה-vision לא בטוח"
    if data.get("theme") not in ("flowers", "botanicals", "buildings", "generic_vehicles", "desk_decor"):
        return False, "נושא לא מותר (vision)"
    return True, str(data.get("reason") or "")


def vision_check(client, product, model: str = VISION_MODEL, images: list[str] | None = None,
                 session=None) -> tuple[bool, str]:
    """(מותר, סיבה). כל כשל (אין תמונות, שגיאה, סירוב, JSON לא תקין) = לא מותר."""
    from src.content.writer import _create
    try:
        images = images if images is not None else _images_b64(product, session)
    except Exception as exc:
        log.warning("הורדת התמונות לבדיקת הקוביות נכשלה ל-%s: %s", product.id, exc, exc_info=True)
        return False, "התמונות לא ירדו (לא נבדק)"
    if not images:
        return False, "אין תמונות לבדיקה"
    content = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": b}}
               for b in images]
    content.append({"type": "text", "text": f"Product title: {product.title[:200]}"})
    try:
        response = _create(client, model=model, max_tokens=2000, system=VISION_SYSTEM,
                           messages=[{"role": "user", "content": content}],
                           output_config={"effort": "low", "format": {"type": "json_schema", "schema": VISION_SCHEMA}})
    except Exception as exc:
        log.warning("בדיקת הקוביות (vision) נכשלה ל-%s: %s", product.id, exc, exc_info=True)
        return False, f"בדיקת ה-vision נכשלה ({type(exc).__name__})"
    if response.stop_reason != "end_turn":
        return False, f"בדיקת ה-vision לא הושלמה ({response.stop_reason})"
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return verdict(json.loads(text))
    except (json.JSONDecodeError, TypeError, AttributeError):
        return False, "תשובת vision לא תקינה"


@dataclass
class BlocksFunnel:
    """משפך קוביות הבנייה בריצה אחת: מהאיתור ועד הבחירה (שורה אחת בלוג)."""
    found: int = 0          # סטי קוביות שהגיעו מהאיתור
    cooldown: int = 0       # פורסמו לאחרונה (לא נבדקים)
    title: int = 0          # נפסלו בכותרת (LEGO / זיכיון / העתק / נושא)
    vision: int = 0         # נפסלו ב-vision (כולל החלטה שמורה)
    pending: int = 0        # עוד לא נבדקו / כשל זמני - לא נכנסים הפעם (fail closed)
    passed: int = 0         # עברו את כל הבדיקות
    fit: int | None = None  # במאגר ה-wildcard אחרי סינון הקהל (None = לא הגיע לשם)
    due: bool | None = None  # התור של קוביות היום (כל wildcard_every_days ימים)
    picked: str = ""        # המוצר שנבחר כ-wildcard היום
    next_due: str = ""      # מתי התור הבא (כשלא היום)

    def line(self) -> str:
        parts = [f"{self.found} מהאיתור", f"{self.cooldown} ב-cooldown", f"{self.title} נפסלו בכותרת",
                 f"{self.vision} נפסלו ב-vision", f"{self.pending} ממתינים ל-vision", f"{self.passed} עברו"]
        if self.fit is not None:
            parts.append(f"{self.fit} מתאימים לקהל")
        if self.due is not None:
            parts.append(f"נבחר {self.picked}" if self.picked else
                         ("התור היום, אין מועמד" if self.due else f"התור הבא {self.next_due or '?'}"))
        return "קוביות בנייה - משפך: " + " · ".join(parts)


PENDING_REASONS = ("עוד לא נבדק", "אין חיבור ל-Claude", "התמונות לא ירדו", "בדיקת ה-vision נכשלה",
                   "בדיקת ה-vision לא הושלמה")


def gate(products: list, db_path: Path | None, exclude: set, client_factory, now: datetime | None = None,
         max_new: int = VISION_MAX_PER_RUN, model: str = VISION_MODEL,
         checker=None, stats: BlocksFunnel | None = None) -> tuple[list, list[tuple[str, str]]]:
    """(מה שנשאר, [(id, סיבה)] של סטי קוביות שנפסלו). מוצר שאינו קוביות עובר כמו שהוא.

    בודקים רק סטים שלא ב-cooldown (exclude). כותרת -> cache -> vision (עד max_new חדשים בריצה,
    לפי score). סט שלא נבדק לא נכנס (fail closed). checker(product) -> (ok, reason) בבדיקות.
    stats = BlocksFunnel שמתמלא (כמה נפלו בכל שלב)."""
    now = now or datetime.now()
    stats = stats if stats is not None else BlocksFunnel()
    kept, blocked = [], []
    todo = []

    def block(product, reason: str) -> None:
        blocked.append((product.id, reason))
        if reason.startswith(PENDING_REASONS):
            stats.pending += 1
        else:
            stats.vision += 1

    for product in products:
        if not is_blocks(product):
            kept.append(product)
            continue
        stats.found += 1
        if (product.source, product.id) in exclude:
            stats.cooldown += 1
            kept.append(product)          # ב-cooldown ממילא לא ייבחר; לא מבזבזים בדיקה
            continue
        reason = title_violation(product.title)
        if reason:
            stats.title += 1
            blocked.append((product.id, reason))
            continue
        found = cached(db_path, product)
        if found is not None:
            if found[0]:
                stats.passed += 1
                kept.append(product)
            else:
                block(product, found[1])
            continue
        todo.append(product)
    client = None
    for i, product in enumerate(sorted(todo, key=lambda p: p.score, reverse=True)):
        if i >= max_new:
            block(product, "עוד לא נבדק ב-vision (ייבדק בריצה הבאה)")
            continue
        if checker is None and client is None:
            client = client_factory() if client_factory else None
        if checker is None and client is None:
            block(product, "אין חיבור ל-Claude לבדיקת vision")
            continue
        ok, reason = checker(product) if checker else vision_check(client, product, model)
        transient = reason.startswith(("התמונות לא ירדו", "בדיקת ה-vision נכשלה"))
        if not transient:                 # כשל זמני לא נשמר - נבדק שוב בריצה הבאה
            _store(db_path, product, ok, reason, model, now)
        log.info("קוביות %s: %s (%s)", product.id, "מותר" if ok else "נפסל", reason)
        if ok:
            stats.passed += 1
            kept.append(product)
        else:
            block(product, reason)
    return kept, blocked


# ---------- תור ה-wildcard: סט קוביות אחד כל wildcard_every_days ימים ----------

WILDCARD_EVERY_DAYS = 3
STATE_KEY = "blocks:last_wildcard"


def wildcard_due(db_path: Path | None, now: datetime, every_days: int = WILDCARD_EVERY_DAYS) -> bool:
    """לפי תאריך: עברו every_days ימים מאז שסט קוביות נשלח כ-wildcard (או שעוד לא נשלח אף פעם)."""
    last = last_wildcard(db_path)
    return last is None or (now.date() - last.date()).days >= every_days


def last_wildcard(db_path: Path | None) -> datetime | None:
    if not db_path:
        return None
    from src.core.events import get_state
    value = get_state(db_path, STATE_KEY)
    try:
        return datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def next_wildcard(db_path: Path | None, every_days: int = WILDCARD_EVERY_DAYS) -> str:
    from datetime import timedelta
    last = last_wildcard(db_path)
    return (last + timedelta(days=every_days)).strftime("%d.%m") if last else ""


def mark_wildcard(db_path: Path, now: datetime) -> None:
    """נרשם כשטיוטת קוביות (wildcard) נשלחה בפועל - לא בבחירה ולא ב-dry-run."""
    from src.core.events import set_state
    set_state(db_path, STATE_KEY, now.isoformat(timespec="seconds"))
