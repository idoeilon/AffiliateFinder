"""כתיבת טיוטות עם Claude API: פוסט לפייסבוק, כיתוב לאינסטגרם, ריל (טקסטים למסך + כיתוב).

- פלט מובנה (JSON schema), כך שהתשובה תמיד JSON תקין עם השדות הנכונים.
- כללי האמת נבדקים גם בקוד (ביטויים אסורים, מחיר, האשטגים, אורך הריל).
  טיוטה שנכשלה נכתבת מחדש פעם אחת; אם שוב נכשלה - נשלחת עם סימון אזהרה.
- הקישור/ההפניה לביו וגילוי הנאות מתווספים ע"י הקוד, אף פעם לא ע"י המודל.
- גיוון: לכל מוצר ביום מבנה פוסט אחר, וביטויים חוזרים מוגבלים לפעם אחת ביום.
- המפתח מועבר ישירות ל-Anthropic(api_key=...). לא משתמשים במשתני הסביבה
  הסטנדרטיים של ה-SDK, כדי לא להתנגש בהתחברות של Claude Code.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field

from src.content.fx import to_ils
from src.content.text import (
    clean_screen_text, orders_number, orders_period, orders_spoken, orders_text, price_spoken,
)
from src.core.models import Product

log = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-opus-5-5"
MAX_TOKENS = 16000
# fallback בצד השרת: אם המודל מסרב (סיווג בטיחות), השרת מריץ את אותה בקשה על מודל גיבוי
FALLBACK_BETA = "server-side-fallback-2026-07-01"
# טיוטה לוקחת בדרך כלל 20-30 שניות. חיבור תקוע נחתך אחרי 2 דקות ומנסים שוב.
CLAUDE_TIMEOUT = 120
CLAUDE_RETRY_DELAYS = [5, 15]  # המתנה לפני ניסיון 2 ו-3

# גילוי נאות: שורה אחת בסוף כל טקסט. {store} = שם החנות של המוצר
DISCLOSURE = "#פרסומת | קישור שותפים {store} · נועה היא דמות AI"
STORE_NAMES = {"aliexpress": "AliExpress", "iherb": "iHerb"}


def disclosure_line(product: Product, template: str = DISCLOSURE) -> str:
    store = STORE_NAMES.get(product.source, product.source)
    return template.format(store=store)

# ביטויים שאסור שיופיעו: טענה לשימוש אישי במוצר, או ציטוט/תיאור של ביקורות.
# בדיקה כמחרוזת (לא מילה שלמה), כך ש"קניתי" תופס גם "שקניתי" ו"וקניתי".
BANNED_PHRASES = [
    # שימוש אישי
    "קניתי", "ניסיתי", "הזמנתי", "השתמשתי", "קיבלתי את", "הגיע אליי", "הגיע אלי",
    "אצלי במטבח", "אצלי בבית", "יש לי את", "יש לי כזה", "אני משתמשת", "אני משתמש",
    "בדקתי בעצמי", "מניסיון אישי", "מהניסיון שלי", "החזקתי",
    # ביקורות
    "בביקורות", "ביקורות כותבים", "הביקורות אומרות", "לקוחות כותבים", "לקוחות אומרים",
    "קונים כותבים", "קונים אומרים", "מישהי כתבה", "מישהו כתב", "כתבו בביקורת",
    "reviews say", "customers say",
]

# מונחים: תרגום מילולי/אקדמי -> מה שישראלים אומרים באמת (המילון המלא ב-prompts/noa.md).
# רק צירופים שאין להם משמעות אחרת, כדי לא לפסול טקסט תקין.
WRONG_TERMS = {
    "סיר אוויר": "איירפרייר", "סיר טיגון באוויר": "איירפרייר", "מטגנת אוויר": "איירפרייר",
    "מטגן אוויר": "איירפרייר", "מטגן בלי שמן": "איירפרייר",
    "תנור טוסטר": "טוסטר אובן", "מגהץ קיטור": "מגהץ אדים", "מצנם": "טוסטר",
    "מקצפת חלב": "מקציף חלב", "מטחנת פולי קפה": "מטחנת קפה",
    "טחינה קוני": "טחינה אחידה", "טחינה קונית": "טחינה אחידה",
    # בית: ניקיון, אמבטיה, כביסה, תאורה
    "מנקה ואקום": "שואב אבק", "שואב ואקום": "שואב אבק", "רובוט ניקוי רצפות": "שואב רובוטי",
    "מיקרו-סיבים": "מיקרופייבר", "מיקרו סיבים": "מיקרופייבר",
    "מחלק סבון": "מתקן סבון", "דיספנסר סבון": "מתקן סבון", "מסך מקלחת": "וילון מקלחת",
    "קאדי למקלחת": "מדף למקלחת", "מתלה ייבוש בגדים": "מתקן ייבוש",
    "מהדקי כביסה": "אטבי כביסה",
    "רצועת לד": "פס לד", "רצועת LED": "פס לד",
    "מנקה אוויר": "מטהר אוויר",
    # פיד: גוללים (לגלול), לא "מגללים"
    "מגללים": "גוללים", "מגללות": "גוללות", "מגללת": "גוללת", "שמגלל": "שגולל",
}

# מותגים: אסורים אלא אם הם בכותרת המוצר עצמה. שם -> כתיבים לבדיקה.
# לטינית נבדקת כמילה שלמה; בעברית רק כתיבים שלא מתנגשים במילים רגילות.
BRANDS = {
    "Ninja": ["ninja", "נינג'ה", "נינג׳ה", "נינגה"],
    "Philips": ["philips", "פיליפס"],
    "Tefal": ["tefal", "טפאל"],
    "Nespresso": ["nespresso", "נספרסו"],
    "Kenwood": ["kenwood", "קנווד"],
    "KitchenAid": ["kitchenaid", "קיצ'נאייד", "קיצ׳נאייד"],
    "Bosch": ["bosch"],
    "Braun": ["braun", "בראון"],
    "De'Longhi": ["delonghi", "de'longhi", "de longhi", "דלונגי", "דה לונגי"],
    "Xiaomi": ["xiaomi", "שיאומי"],
    "Dyson": ["dyson", "דייסון"],
    "Moulinex": ["moulinex", "מולינקס"],
    "Russell Hobbs": ["russell hobbs", "ראסל הובס"],
    "Breville": ["breville", "ברוויל"],
    "Cosori": ["cosori", "קוסורי"],
    "Instant Pot": ["instant pot", "אינסטנט פוט"],
    "Smeg": ["smeg", "סמג"],
    "Tupperware": ["tupperware", "טאפרוור", "טפרוור"],
    "Pyrex": ["pyrex", "פיירקס"],
    "IKEA": ["ikea", "איקאה"],
    "Nutribullet": ["nutribullet", "נוטריבולט"],
    "SodaStream": ["sodastream", "סודהסטרים", "סודה סטרים"],
    "Le Creuset": ["le creuset", "לה קרוזה"],
    "Joseph Joseph": ["joseph joseph", "ג'וזף ג'וזף"],
}

# מבני פוסט (התיאור המלא ב-prompts/noa.md). כל מוצר ביום מקבל מבנה אחר.
POST_STRUCTURES = ["question", "story", "three_reasons", "price_compare", "surprising_fact"]

# סוגי hook (פתיחת הריל). הקופירייטר כותב 2 מסוגים שונים, העורך בוחר אחד,
# והסוג נשמר בטיוטה ללולאת הלמידה (אילו סוגים מביאים יותר צפיות)
HOOK_TYPES = {
    "question": "שאלה", "problem": "בעיה מוכרת", "price": "מחיר",
    "curiosity": "סקרנות", "pov": "POV / סיטואציה", "number": "מספר / עובדה",
}

# ביטויים שמותרים לכל היותר פעם אחת בכל הטיוטות של יום אחד
LIMITED_PHRASES = ["נתקלתי", "מה תפס אותי", "שווה הצצה"]

# סכמת הפלט המובנה. מגבלות כמותיות (מספר האשטגים, שניות) נבדקות בקוד.
OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "short_name": {"type": "string"},  # שם קצר בעברית להודעות בטלגרם
        "facebook_post": {"type": "string"},
        "instagram_caption": {"type": "string"},
        "instagram_hashtags": {"type": "array", "items": {"type": "string"}},
        "reel_caption": {"type": "string"},
        "voiceover": {"type": "string"},  # קריינות הריל בקול של נועה, מספרים במילים
        "reel_scenes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start_sec": {"type": "integer"},
                    "end_sec": {"type": "integer"},
                    "on_screen_text": {"type": "string"},
                    "media": {"type": "string"},  # "video" או "image_N" מתוך available_media
                },
                "required": ["start_sec", "end_sec", "on_screen_text", "media"],
                "additionalProperties": False,
            },
        },
        # hook א' = הטקסט של הסצנה הראשונה, וזה הסוג שלו. hook ב' = חלופה מסוג אחר
        "hook_type": {"type": "string", "enum": list(HOOK_TYPES)},
        "alt_hook": {
            "type": "object",
            "properties": {"text": {"type": "string"},
                           "type": {"type": "string", "enum": list(HOOK_TYPES)}},
            "required": ["text", "type"],
            "additionalProperties": False,
        },
    },
    "required": ["short_name", "facebook_post", "instagram_caption", "instagram_hashtags",
                 "reel_caption", "voiceover", "reel_scenes", "hook_type", "alt_hook"],
    "additionalProperties": False,
}

# סכום בש"ח בטקסט: ₪25 / 25₪ / 25 ש"ח / 25 שקלים
_SHEKEL = re.compile(r'₪\s?(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s?(?:₪|ש"ח|ש״ח|שקלים|שקל)')
_HEBREW = re.compile(r"[֐-׿]")
_LATIN = re.compile(r"[A-Za-z]")
# מספר צמוד ל"הזמנות" ("15,000+ הזמנות", "15 אלף הזמנות") או אחרי "הוזמן" ("הוזמן 15,448 פעמים")
_ORDERS_MENTION = re.compile(r"(\d[\d,]*\+?)\s*(?:אלף\s*)?הזמנות|הוזמן[^.\n\d]{0,15}(\d[\d,]*\+?)")
_THOUSANDS_WORD = re.compile(r"\d\s*אלף")
HOOK_MAX_WORDS = 4
# הפניה ללינק בפוסט הפייסבוק (הלינק עצמו בתגובה הראשונה)
FB_LINK_NOTE = "הלינק בתגובה הראשונה 👇"
# מונח באנגלית בסוגריים, כמו "מנגנון טחינה קוני (burr)" - נשמע כמו תרגום
_ENGLISH_IN_PARENS = re.compile(r"\(\s*[A-Za-z][A-Za-z0-9 .'/\-]*\)")
_URL = re.compile(r"https?://|www\.|\.com\b|s\.click", re.IGNORECASE)
# קריינות: מילים בלבד (מנוע הקול קורא ספרות וסמלים לא תמיד נכון)
_DIGIT_OR_SYMBOL = re.compile(r"[0-9₪%+#@]")
VOICEOVER_MIN_WORDS, VOICEOVER_MAX_WORDS = 25, 42


class ContentError(RuntimeError):
    """המודל לא החזיר טיוטה שמישה (סירוב, קטיעה, JSON לא תקין)."""


@dataclass
class Draft:
    product: Product
    price_ils: int
    facebook_post: str
    instagram_caption: str
    reel_script: str                      # טקסטים למסך לפי סצנות + איזה חומר להציג
    reel_caption: str                     # כיתוב לריל: טקסט + ביו + האשטגים + גילוי נאות
    facebook_first_comment: str = ""      # התגובה הראשונה בפייסבוק: הלינק + גילוי נאות
    short_name: str = ""                  # שם קצר בעברית ("משקל מטבח דיגיטלי")
    scenes: list[dict] = field(default_factory=list)   # הסצנות הגולמיות, לרינדור הווידאו
    structure: str = ""                   # מבנה הפוסט שנבחר
    warnings: list[str] = field(default_factory=list)  # כללים שלא עמדו בהם גם אחרי ניסיון חוזר
    video_path: str = ""                  # הריל המרונדר (אם נוצר)
    music_track: str = ""                 # קובץ השיר ברקע הריל (למקרה ש-Meta תשתיק/תחסום)
    voiceover: str = ""                   # טקסט הקריינות (נועה מדברת בריל)
    voice_path: str = ""                  # קובץ הקריינות (mp3), אם נוצר
    voice_seconds: float = 0.0            # אורך הדיבור
    editor_score: int | None = None       # ציון העורך השיווקי 1-10 (None = לא נבדק / נכשל)
    editor_reason: str = ""               # נימוק קצר של העורך
    editor_scores: dict = field(default_factory=dict)  # hook / clarity / scroll_stop / noa_rules
    editor_rewritten: bool = False        # האם זו הגרסה המשוכתבת אחרי ציון נמוך
    hook_options: list[dict] = field(default_factory=list)  # [{text, type}] - א' (בריל) ו-ב' (חלופה)
    hook_type: str = ""                   # סוג ה-hook שבריל (ללולאת הלמידה)
    hook_choice: str = ""                 # "A" / "B" לפי העורך ("" = העורך לא בחר)
    sub_id: str = ""                      # מזהה הטיוטה בלינק השותפים (מעקב הזמנות לפי פוסט)
    slot_type: str = ""                   # core / wildcard ("מציאה חמה") - להשוואה בלולאת הלמידה
    template: str = ""                    # תבנית הריל: video_first / images
    template_variant: str = ""            # תבנית המשנה של התמונות (img_parallax / img_problem / img_details)
    noa_opening: str = ""                 # on / off: נועה מדברת בפתיחת הריל (תגית A/B, src/analytics/ab.py)
    render_timings: dict = field(default_factory=dict)  # זמני רינדור לפי שלב (לא נשמר בטיוטה)
    visual_qa: dict = field(default_factory=dict)       # הבדיקה הוויזואלית של הריל (src/content/reel_qa.py)

    def to_dict(self) -> dict:
        p = self.product
        return {
            "source": p.source, "id": p.id, "title": p.title, "category": p.category,
            "price_usd": p.price, "price_ils": self.price_ils, "orders": p.orders,
            "positive_rate": p.positive_rate, "image_url": p.image_url,
            "image_urls": list(p.image_urls), "video_url": p.video_url,   # לרינדור מאוחר
            "affiliate_url": p.affiliate_url or p.product_url,
            # האם העמלה אומתה מול productdetail.get - הקטלוג מציג רק מוצרים מאומתים
            "commission_verified": bool(p.commission_verified), "commission_rate": p.commission_rate,
            "short_name": self.short_name,
            "facebook_post": self.facebook_post,
            "facebook_first_comment": self.facebook_first_comment,
            "instagram_caption": self.instagram_caption,
            "post_structure": self.structure,
            "reel_script": self.reel_script,
            "reel_caption": self.reel_caption,
            "reel_scenes": self.scenes,
            "video_path": self.video_path,
            "music_track": self.music_track,
            "voiceover": self.voiceover,
            "voice_path": self.voice_path,
            "voice_seconds": self.voice_seconds,
            "warnings": self.warnings,
            "editor_score": self.editor_score,
            "editor_reason": self.editor_reason,
            "editor_scores": self.editor_scores,
            "editor_rewritten": self.editor_rewritten,
            "hook_options": self.hook_options,
            "hook_type": self.hook_type,
            "hook_choice": self.hook_choice,
            "sub_id": self.sub_id,
            "slot_type": self.slot_type,
            "template": self.template,
            "template_variant": self.template_variant,
            "noa_opening": self.noa_opening,
            "visual_qa": self.visual_qa,
        }


def make_client(api_key: str):
    """לקוח Anthropic עם המפתח שהועבר. בלי מפתח - שגיאה, ולא נפילה לפרטי התחברות אחרים."""
    if not api_key:
        raise ContentError("חסר מפתח ל-Claude API (NOA_ANTHROPIC_KEY ב-.env או anthropic_api_key ב-add-on)")
    import anthropic  # ייבוא כאן, כדי שהאיתור יעבוד גם בלי החבילה
    # max_retries=0: את הניסיונות החוזרים עושים ב-_create, כדי לרשום ללוג את הסיבה של כל כישלון
    return anthropic.Anthropic(api_key=api_key, timeout=CLAUDE_TIMEOUT, max_retries=0)


def _is_retryable(exc: Exception) -> bool:
    """שגיאות זמניות: timeout, ניתוק, עומס (429/529) ושגיאות שרת."""
    try:
        import anthropic
    except ImportError:
        return False
    if isinstance(exc, anthropic.APIConnectionError):  # כולל APITimeoutError
        return True
    status = getattr(exc, "status_code", None)
    return isinstance(exc, anthropic.APIStatusError) and (status in (408, 409, 429) or status >= 500)


def _failure_reason(exc: Exception) -> str:
    status = getattr(exc, "status_code", None)
    return f"{type(exc).__name__}{f' {status}' if status else ''}: {exc}"


def _create(client, sleep=time.sleep, **kwargs):
    """קריאה ל-Claude עם עד 3 ניסיונות; כל כישלון נרשם ללוג עם הסיבה."""
    attempts = len(CLAUDE_RETRY_DELAYS) + 1
    for attempt in range(1, attempts + 1):
        started = time.monotonic()
        try:
            response = client.beta.messages.create(**kwargs)
        except Exception as exc:
            elapsed = time.monotonic() - started
            if not _is_retryable(exc) or attempt == attempts:
                log.error("Claude: ניסיון %d/%d נכשל אחרי %.0f שניות (%s)",
                          attempt, attempts, elapsed, _failure_reason(exc))
                raise
            delay = CLAUDE_RETRY_DELAYS[attempt - 1]
            log.warning("Claude: ניסיון %d/%d נכשל אחרי %.0f שניות (%s), מנסים שוב בעוד %d שניות",
                        attempt, attempts, elapsed, _failure_reason(exc), delay)
            sleep(delay)
            continue
        if attempt > 1:
            log.info("Claude: הצליח בניסיון %d/%d", attempt, attempts)
        from src.finance.ledger import track_claude
        track_claude(response, kwargs.get("model", ""))  # הערכת עלות לפי usage
        return response


def price_text(price_ils: int) -> str:
    return f"₪{price_ils}"


def available_media(product: Product) -> list[str]:
    """החומרים שאפשר להציג בריל: video (אם יש סרטון) ו-image_1..image_N.

    מוצר בלי שום חומר מקבל image_1, שמרונדר כרקע גיבוי.
    """
    media = ["video"] if product.video_url else []
    media += [f"image_{i}" for i in range(1, len(product.media_images()) + 1)]
    return media or ["image_1"]


def product_payload(product: Product, price_ils: int) -> dict:
    """רק עובדות אמיתיות שהמודל רשאי להשתמש בהן."""
    return {
        "title": product.title,
        "category": product.category,
        "price_text": price_text(price_ils),
        # הניסוח היחיד המותר למספר ההזמנות (עם "בחודש" רק כשהנתון הוא של החודש האחרון)
        "orders_text": orders_text(product.orders, orders_period(product.source)),
        "price_spoken": price_spoken(price_ils),       # המחיר במילים - לקריינות
        "orders_spoken": orders_spoken(product.orders, orders_period(product.source)),  # במילים - לקריינות
        "positive_feedback_percent": product.positive_rate,
        "available_media": available_media(product),
    }


def user_message(product: Product, price_ils: int, problems: list[str] | None = None,
                 structure: str = "", avoid_phrases: list[str] | None = None,
                 hook_hint: str = "", extra: str = "") -> str:
    """extra = הקשר נוסף (לוח עונתי, דוגמאות מהעבר). ריק = ההודעה כמו קודם."""
    text = ("נתוני המוצר (רק אלה מותרים לשימוש):\n"
            + json.dumps(product_payload(product, price_ils), ensure_ascii=False, indent=2))
    if structure:
        text += f"\n\nמבנה הפוסט לפייסבוק: {structure} (לפי הפירוט בהנחיות)."
    if hook_hint in HOOK_TYPES:
        text += (f"\n\nלפי הנתונים, פתיחות מסוג {hook_hint} ({HOOK_TYPES[hook_hint]}) עובדות אצלנו טוב"
                 " לאחרונה. כדאי שאחד משני ה-hooks יהיה מהסוג הזה.")
    if extra:
        text += "\n\n" + extra.strip()
    if avoid_phrases:
        text += ("\n\nהביטויים האלה כבר הופיעו היום בטיוטות אחרות, אל תשתמשי בהם: "
                 + ", ".join(f'"{p}"' for p in avoid_phrases))
    if problems:
        text += ("\n\nבטיוטה הקודמת למוצר הזה היו הבעיות הבאות. כתבי מחדש ותקני את כולן:\n- "
                 + "\n- ".join(problems))
    return text


# ---------- בדיקות ----------

def _amounts(text: str) -> list[str]:
    return [(a or b).replace(",", "") for a, b in _SHEKEL.findall(text)]


def _all_text(data: dict) -> str:
    scenes = " ".join(s.get("on_screen_text", "") for s in data.get("reel_scenes") or [])
    return " ".join([data.get("facebook_post", ""), data.get("instagram_caption", ""),
                     data.get("reel_caption", ""), scenes, data.get("voiceover", "")])


def validate(data: dict, price_ils: int, cfg: dict, media: list[str] | None = None,
             used_today: list[str] | None = None, orders: int | None = None,
             title: str = "", period: str = "month", blocks_product: bool = False) -> list[str]:
    """מחזיר רשימת בעיות (ריקה = הטיוטה עומדת בכללים).

    media = החומרים הזמינים לריל; used_today = ביטויים מוגבלים שכבר הופיעו היום;
    orders = מספר ההזמנות האמיתי (לבדיקת הפורמט "15,000+ הזמנות בחודש");
    title = כותרת המוצר (מותג מותר רק אם הוא מופיע בה);
    period = על איזו תקופה מספר ההזמנות (month = החודש האחרון, total = סך הכול - בלי "בחודש").
    """
    problems: list[str] = []
    scenes = data.get("reel_scenes") or []
    reel_text = " ".join(s.get("on_screen_text", "") for s in scenes)
    texts = {"facebook_post": data.get("facebook_post", ""),
             "instagram_caption": data.get("instagram_caption", ""),
             "reel_caption": data.get("reel_caption", ""),
             "reel_scenes": reel_text,
             "voiceover": data.get("voiceover", "")}

    for name, text in texts.items():
        lowered = text.lower()
        for phrase in BANNED_PHRASES:
            if phrase.lower() in lowered:
                problems.append(f'{name}: ביטוי אסור "{phrase}"')
        for amount in _amounts(text):
            if amount not in (str(price_ils), f"{price_ils}.0", f"{price_ils}.00"):
                problems.append(f"{name}: מחיר {amount} ש\"ח שונה מהמחיר שנמסר ({price_text(price_ils)})")
    problems += _validate_short_name(data.get("short_name", ""), title)
    problems += _validate_voiceover(data.get("voiceover", ""), price_ils, orders, cfg, period)
    problems += _validate_orders(texts, orders, period)
    problems += _validate_terms(texts, data.get("instagram_hashtags") or [], title)
    problems += _blocks_problems(data, texts, blocks_product)
    problems += _validate_words(data, texts)
    problems += _validate_timing(texts)
    for name, text in texts.items():
        if _ENGLISH_IN_PARENS.search(text):
            problems.append(f"{name}: מונח באנגלית בסוגריים {_ENGLISH_IN_PARENS.search(text).group()}"
                            " - להסביר בעברית פשוטה מה זה נותן")
        if _URL.search(text):
            problems.append(f"{name}: אסור לינק בטקסט (הקוד מוסיף אותו)")
    for name in ("facebook_post", "instagram_caption"):
        if str(price_ils) not in _amounts(texts[name]):
            problems.append(f"{name}: חסר המחיר {price_text(price_ils)}")

    tags = data.get("instagram_hashtags") or []
    low, high = int(cfg.get("hashtags_min", 10)), int(cfg.get("hashtags_max", 15))
    if not low <= len(tags) <= high:
        problems.append(f"instagram_hashtags: {len(tags)} האשטגים, צריך {low}-{high}")
    bad = [t for t in tags if not t.startswith("#") or " " in t.strip() or len(t.strip()) < 2]
    if bad:
        problems.append(f"instagram_hashtags: האשטגים לא תקינים {bad}")
    if not any(_HEBREW.search(t) for t in tags) or not any(_LATIN.search(t) for t in tags):
        problems.append("instagram_hashtags: צריך גם עברית וגם אנגלית")

    # גיוון: כל ביטוי מוגבל לכל היותר פעם אחת ביום (כולל הטיוטות הקודמות של היום)
    all_text = _all_text(data)
    for phrase in cfg.get("limited_phrases", LIMITED_PHRASES):
        count = all_text.count(phrase)
        if phrase in (used_today or []) and count:
            problems.append(f'"{phrase}" כבר הופיע היום בטיוטה אחרת')
        elif count > 1:
            problems.append(f'"{phrase}" מופיע {count} פעמים, מותר פעם אחת ביום')

    problems += _validate_reel(scenes, cfg)
    problems += _validate_hooks(data)
    if media is not None:
        bad_media = sorted({s.get("media") for s in scenes} - set(media))
        if bad_media:
            problems.append(f"reel_scenes: חומר לא קיים {bad_media}, זמינים: {media}")
    return problems


def _brand_pattern(spelling: str) -> re.Pattern:
    if _LATIN.search(spelling):
        return re.compile(rf"(?<![a-z]){re.escape(spelling)}(?![a-z])", re.IGNORECASE)
    # בעברית: מותרות אותיות שימוש לפני (ו/ה/ב/ל/מ/ש/כ), ואחרי - לא אות עברית
    return re.compile(rf"(?<![א-ת])[ובהלמשכ]{{0,2}}{re.escape(spelling)}(?![א-ת])")


def find_brands(text: str, title: str = "") -> list[str]:
    """מותגים שמופיעים בטקסט ולא בכותרת המוצר."""
    found = []
    for brand, spellings in BRANDS.items():
        if any(_brand_pattern(s).search(title) for s in spellings):
            continue  # המותג בכותרת - מותר
        if any(_brand_pattern(s).search(text) for s in spellings):
            found.append(brand)
    return found


# יום או זמן ספציפי: זמן הפרסום לא ידוע בזמן הכתיבה (הכלל ב-prompts/noa.md).
# מותרות אותיות שימוש לפני (ו/ה/ב/ל/מ/ש/כ). "כל בוקר" / "בבוקר" כהרגל כללי - מותר.
_TIME_WORDS = ["יום ראשון", "יום שני", "יום שלישי", "יום רביעי", "יום חמישי", "יום שישי",
               "שישי", "שבת", "מוצ\"ש", "מוצאי שבת", "סופ\"ש", "סוף השבוע", "סוף שבוע",
               "הבוקר", "הערב", "הלילה", "הצהריים", "מחר", "מחרתיים", "אתמול", "השבוע",
               "היום"]
_TIME_PATTERN = re.compile(
    r"(?<![א-ת])[ובהלמשכ]{0,2}(" + "|".join(re.escape(w) for w in sorted(_TIME_WORDS, key=len, reverse=True))
    + r")(?![א-ת])")
_CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3]):[0-5]\d(?!\d)|בשעה\s*\d|(?<![א-ת])ב-?\d{1,2}\s*(בבוקר|בערב|בלילה)")
_TIME_OK = re.compile(r"עד\s+היום")   # "עד היום" = לא זמן פרסום


def find_time_mentions(text: str) -> list[str]:
    """אזכורי יום / שעה ספציפיים בטקסט ("שישי בבוקר", "הערב", "20:00")."""
    cleaned = _TIME_OK.sub(" ", text)
    # "לשבת" / "ולשבת" = לשבת (פועל), לא היום
    found = [m.group(0).strip() for m in _TIME_PATTERN.finditer(cleaned)
             if not re.fullmatch(r"ו?לשבת", m.group(0).strip())]
    found += [m.group(0).strip() for m in _CLOCK.finditer(cleaned)]
    return list(dict.fromkeys(found))


def _validate_timing(texts: dict[str, str]) -> list[str]:
    problems = []
    for name, text in texts.items():
        found = find_time_mentions(text)
        if found:
            problems.append(f"{name}: אזכור יום/שעה {found} - זמן הפרסום לא ידוע, לכתוב בלי זמן ספציפי")
    return problems


def _validate_terms(texts: dict[str, str], hashtags: list[str], title: str) -> list[str]:
    problems = []
    for name, text in {**texts, "instagram_hashtags": " ".join(hashtags)}.items():
        plain = text.replace("_", " ")  # #סיר_אוויר נבדק כמו "סיר אוויר"
        for wrong, right in WRONG_TERMS.items():
            if wrong in plain:
                problems.append(f'{name}: "{wrong}" - בישראל אומרים "{right}"')
        for brand in find_brands(plain, title):
            problems.append(f"{name}: שם מותג {brand} שלא מופיע בכותרת המוצר")
    return problems


def _blocks_problems(data: dict, texts: dict[str, str], blocks_product: bool) -> list[str]:
    """LEGO / לגו אסור בכל טיוטה; בסט קוביות גם זיכיונות ומותגים (src/content/blocks.py)."""
    from src.content.blocks import text_problems
    every = {**texts, "short_name": data.get("short_name", ""),
             "instagram_hashtags": " ".join(data.get("instagram_hashtags") or [])}
    return text_problems(every, blocks_product)


def _validate_words(data: dict, texts: dict[str, str]) -> list[str]:
    """מילים מומצאות / פעלים מאנגלית מהרשימה הנעולה (assets/avatar/noa_words.yaml), בכל טקסט של הטיוטה."""
    from src.core.noa_words import find_banned
    every = {**texts, "short_name": data.get("short_name", ""),
             "alt_hook": (data.get("alt_hook") or {}).get("text", ""),
             "instagram_hashtags": " ".join(data.get("instagram_hashtags") or [])}
    return [f'{name}: "{word}" היא לא מילה תקנית בעברית - לכתוב {instead}'
            for name, text in every.items() for word, instead in find_banned(text)]


SHORT_NAME_MAX_WORDS = 4


def _validate_short_name(name: str, title: str) -> list[str]:
    words = name.split()
    if not words:
        return ["short_name: חסר שם קצר בעברית"]
    problems = []
    if len(words) > SHORT_NAME_MAX_WORDS:
        problems.append(f"short_name: {len(words)} מילים, מותר עד {SHORT_NAME_MAX_WORDS}")
    if not _HEBREW.search(name) or _LATIN.search(name):
        problems.append("short_name: רק בעברית")
    problems += [p.replace("short_name_check", "short_name")
                 for p in _validate_terms({"short_name_check": name}, [], title)]
    return problems


# מילות מילוי שלא נשמעות טבעיות בקריינות ("אולי זה הקמח בערך"). "בערך" מותר רק ליד המחיר
_FILLER = re.compile(r"(?<![֐-׿])בערך(?![֐-׿])")
# מספר בזכר לפני "אלף הזמנות" ("חמישה עשר אלף", "עשרת אלפים הזמנות") - הזמנות בנקבה
_MASC_THOUSANDS = re.compile(r"(?:חמישה|שלושה|ארבעה|שישה|שבעה|שמונה|תשעה)\s+עשר\s+אלף|עשרת\s+אלפים\s+הזמנות")


def _validate_voiceover(text: str, price_ils: int, orders: int | None, cfg: dict,
                        period: str = "month") -> list[str]:
    """קריינות: באורך של ריל, מילים בלבד, המחיר כמו ב-price_spoken, הזמנות כמו ב-orders_spoken,
    מספרים בנקבה לפני "אלף הזמנות", בלי מילות מילוי."""
    words = text.split()
    if not words:
        return ["voiceover: חסרה קריינות"]
    problems = []
    low = int(cfg.get("voiceover_min_words", VOICEOVER_MIN_WORDS))
    high = int(cfg.get("voiceover_max_words", VOICEOVER_MAX_WORDS))
    if not low <= len(words) <= high:
        problems.append(f"voiceover: {len(words)} מילים, צריך {low}-{high}")
    if _DIGIT_OR_SYMBOL.search(text):
        problems.append("voiceover: ספרות או סמלים - לכתוב מספרים במילים (כמו price_spoken)")
    if _LATIN.search(text):
        problems.append("voiceover: אותיות באנגלית - הקריינות רק בעברית")
    from src.content.text import _EMOJI
    if _EMOJI.search(text):
        problems.append("voiceover: אימוג'י - הקריינות נקראת בקול")
    spoken = price_spoken(price_ils)
    if spoken not in text:
        problems.append(f'voiceover: המחיר צריך להופיע בדיוק כך: "{spoken}"')
    if orders is not None and "הזמנות" in text and orders_spoken(orders, period) not in text:
        problems.append(f'voiceover: מספר ההזמנות צריך להופיע בדיוק כך: "{orders_spoken(orders, period)}"')
    if _MASC_THOUSANDS.search(text):
        problems.append('voiceover: "הזמנות" בנקבה - גם לפני "אלף": "חמש עשרה אלף הזמנות", "עשר אלף הזמנות"')
    for sentence in re.split(r"[.?!]", text):
        if _FILLER.search(sentence) and "שקל" not in sentence:
            problems.append(f'voiceover: מילת מילוי "בערך" ב"{sentence.strip()}" - לכתוב משפט ישיר')
    return problems


_ORDERS_PERIOD = re.compile(r"הזמנות\s+(ב(?:חודש|שבוע|יום|שנה))")


def _validate_orders(texts: dict[str, str], orders: int | None, period: str = "month") -> list[str]:
    """מספר ההזמנות רק בפורמט "15,000+ הזמנות בחודש" (מעוגל כלפי מטה). "בחודש" רק כשהנתון
    הוא של החודש האחרון; "בשבוע" / "ביום" אף פעם (אין לנו נתון כזה)."""
    if orders is None:
        return []
    expected, wanted = orders_number(orders), orders_text(orders, period)
    allowed = {"month": "בחודש"}.get(period)
    exact_differs = expected.rstrip("+") != f"{orders:,}"
    problems = []
    for name, text in texts.items():
        for a, b in _ORDERS_MENTION.findall(text):
            if (a or b) != expected:
                problems.append(f'{name}: מספר הזמנות "{a or b}", צריך בדיוק "{wanted}"')
        if _THOUSANDS_WORD.search(text):
            problems.append(f'{name}: "אלף" במילים, צריך בדיוק "{wanted}"')
        if exact_differs and (f"{orders:,}" in text or str(orders) in text):
            problems.append(f'{name}: מספר הזמנות מדויק ({orders}), צריך "{wanted}"')
        for word in _ORDERS_PERIOD.findall(text):
            if word != allowed:
                what = "סך כל ההזמנות" if period == "total" else "ההזמנות בחודש האחרון"
                problems.append(f'{name}: "הזמנות {word}" - הנתון הוא {what}, צריך בדיוק "{wanted}"')
    return problems


def _validate_reel(scenes: list[dict], cfg: dict) -> list[str]:
    if not scenes:
        return ["reel_scenes: אין סצנות"]
    problems = []
    hook_words = len(clean_screen_text(scenes[0].get("on_screen_text", "")).split())
    if hook_words > HOOK_MAX_WORDS:
        problems.append(f"reel_scenes: ה-hook {hook_words} מילים, מותר עד {HOOK_MAX_WORDS}")
    if scenes[0]["start_sec"] != 0 or scenes[0]["end_sec"] > 2:
        problems.append("reel_scenes: ה-hook צריך להתחיל ב-0 ולהיגמר עד שנייה 2")
    for prev, cur in zip(scenes, scenes[1:]):
        if cur["start_sec"] != prev["end_sec"]:
            problems.append(f"reel_scenes: רווח/חפיפה בין {prev['end_sec']} ל-{cur['start_sec']}")
            break
    if any(s["end_sec"] <= s["start_sec"] for s in scenes):
        problems.append("reel_scenes: סצנה באורך 0 או שלילי")
    low, high = int(cfg.get("reel_min_seconds", 15)), int(cfg.get("reel_max_seconds", 20))
    total = scenes[-1]["end_sec"]
    if not low <= total <= high:
        problems.append(f"reel_scenes: אורך {total} שניות, צריך {low}-{high}")
    if any(not s.get("on_screen_text", "").strip() for s in scenes):
        problems.append("reel_scenes: חסר טקסט מסך בסצנה")
    return problems


def _validate_hooks(data: dict) -> list[str]:
    """2 hooks מסוגים שונים, שניהם עד HOOK_MAX_WORDS מילים."""
    alt = data.get("alt_hook") or {}
    if not data.get("hook_type") or not alt.get("text"):
        return ["hooks: חסרים hook_type ו-alt_hook (2 פתיחות מסוגים שונים)"]
    problems = []
    if data["hook_type"] not in HOOK_TYPES or alt.get("type") not in HOOK_TYPES:
        problems.append(f"hooks: סוג לא מוכר, מותר: {list(HOOK_TYPES)}")
    elif data["hook_type"] == alt["type"]:
        problems.append("hooks: שני ה-hooks מאותו סוג, צריך סוגים שונים")
    words = len(clean_screen_text(alt["text"]).split())
    if words > HOOK_MAX_WORDS:
        problems.append(f"alt_hook: {words} מילים, מותר עד {HOOK_MAX_WORDS}")
    first = (data.get("reel_scenes") or [{}])[0].get("on_screen_text", "")
    if " ".join(alt["text"].split()) == " ".join(first.split()):
        problems.append("alt_hook: זהה ל-hook של הסצנה הראשונה")
    return problems


def hook_options(data: dict, scenes: list[dict]) -> list[dict]:
    options = []
    if scenes:
        options.append({"text": scenes[0].get("on_screen_text", ""), "type": data.get("hook_type", "")})
    alt = data.get("alt_hook") or {}
    if alt.get("text"):
        options.append({"text": alt["text"], "type": alt.get("type", "")})
    return options


def choose_hook(draft: "Draft", choice: str) -> "Draft":
    """העורך בחר: B = הטקסט של הסצנה הראשונה מתחלף בחלופה. הסוג נשמר."""
    choice = (choice or "").upper()
    if choice not in ("A", "B"):
        return draft
    if choice == "B" and len(draft.hook_options) > 1 and draft.scenes:
        alt = draft.hook_options[1]
        draft.scenes = [dict(draft.scenes[0], on_screen_text=alt["text"]), *draft.scenes[1:]]
        draft.reel_script = format_reel(draft.scenes)
        draft.hook_type = alt.get("type", "")
    elif draft.hook_options:
        draft.hook_type = draft.hook_options[0].get("type", "")
    draft.hook_choice = choice
    return draft


# ---------- הרכבה ----------

def _media_label(media: str) -> str:
    return "סרטון המוצר" if media == "video" else media.replace("image_", "תמונה ")


def format_reel(scenes: list[dict]) -> str:
    """טקסטים למסך לפי סצנות, ולכל סצנה איזה חומר מוצג."""
    return "\n\n".join(f"[{s['start_sec']}-{s['end_sec']} שנ׳] · {_media_label(s['media'])}\n"
                         f"{s['on_screen_text']}" for s in scenes)


def assemble(data: dict, product: Product, price_ils: int, warnings: list[str],
             disclosure: str = DISCLOSURE, structure: str = "") -> Draft:
    """הטקסטים הסופיים: גוף מהמודל + קישור/ביו + גילוי נאות (תמיד בסוף).

    reel_script הוא טקסטים למסך בלבד (בלי גילוי נאות); הגילוי נמצא ב-reel_caption.
    """
    disclosure = disclosure_line(product, disclosure)
    link = product.affiliate_url or product.product_url
    hashtags = " ".join(t.strip() for t in data["instagram_hashtags"])
    return Draft(
        product=product,
        price_ils=price_ils,
        short_name=" ".join(str(data.get("short_name", "")).split()),
        facebook_post=f"{data['facebook_post'].strip()}\n\n{FB_LINK_NOTE}\n{disclosure}",
        facebook_first_comment=f"👈 לפרטים ולהזמנה: {link}\n{disclosure}",
        instagram_caption=(f"{data['instagram_caption'].strip()}\n\n🔗 הלינק בביו\n\n"
                           f"{hashtags}\n{disclosure}"),
        reel_script=format_reel(data["reel_scenes"]),
        reel_caption=(f"{data['reel_caption'].strip()}\n\n🔗 הלינק בביו\n\n"
                      f"{hashtags}\n{disclosure}"),
        scenes=data["reel_scenes"],
        voiceover=" ".join(str(data.get("voiceover", "")).split()),
        structure=structure,
        warnings=warnings,
        hook_options=hook_options(data, data["reel_scenes"]),
        hook_type=str(data.get("hook_type") or ""),
    )


IG_BIO_NOTE = "🔗 הלינק בביו"
IG_CAPTION_LIMIT = 2200  # מגבלת אינסטגרם לכיתוב


def instagram_reel_caption(data: dict, last_line: str = "") -> str:
    """כיתוב ל-Reel באינסטגרם מטיוטה שמורה: reel_caption, עם "הלינק בביו" ושורת הגילוי.

    assemble כבר מוסיף את שניהם; כאן מוודאים (טיוטות ישנות / עריכה ידנית), ואם הכיתוב
    ארוך מהמגבלה - מקצרים את הגוף ולא את הסוף (הביו, ההאשטגים והגילוי נשארים).
    last_line = השורה שסוגרת את הכיתוב (channel.caption_line). נשארת גם כשמקצרים.
    """
    caption = (data.get("reel_caption") or data.get("instagram_caption") or "").strip()
    store = STORE_NAMES.get(data.get("source", ""), data.get("source", "") or "AliExpress")
    disclosure = DISCLOSURE.format(store=store)
    if "הלינק בביו" not in caption:
        caption = f"{caption}\n\n{IG_BIO_NOTE}".strip()
    if "#פרסומת" not in caption or "דמות AI" not in caption:
        caption = f"{caption}\n{disclosure}"
    limit = IG_CAPTION_LIMIT - (len(last_line) + 2 if last_line else 0)   # מקום לשורה האחרונה
    if len(caption) > limit:
        cut = caption.find(f"\n\n{IG_BIO_NOTE}")
        cut = cut if cut > 0 else caption.rfind("\n")
        tail = caption[cut:]
        caption = caption[:max(0, limit - len(tail) - 1)].rstrip() + "…" + tail
    from src.publish.channel import end_with_line
    return end_with_line(caption, last_line)


# ---------- קריאה ל-Claude ----------

def _call(client, system_prompt: str, message: str, cfg: dict, sleep=time.sleep) -> dict:
    response = _create(
        client, sleep,
        model=cfg.get("model", DEFAULT_MODEL),
        max_tokens=MAX_TOKENS,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        system=system_prompt,
        messages=[{"role": "user", "content": message}],
        output_config={
            "effort": cfg.get("effort", "medium"),
            "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
        },
    )
    if response.stop_reason == "refusal":
        details = getattr(response, "stop_details", None)
        raise ContentError(f"המודל סירב: {getattr(details, 'category', None)}")
    if response.stop_reason == "max_tokens":
        raise ContentError("התשובה נקטעה (max_tokens)")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContentError(f"JSON לא תקין מהמודל: {exc}") from exc


def write_draft(client, product: Product, usd_to_ils: float, system_prompt: str,
                cfg: dict, structure: str = "", used_today: list[str] | None = None,
                feedback: list[str] | None = None) -> Draft:
    """טיוטה למוצר אחד: כתיבה, בדיקה, וניסיון חוזר אחד אם יש בעיות.

    structure = מבנה הפוסט למוצר הזה; used_today = ביטויים מוגבלים שכבר הופיעו היום;
    feedback = הערות לשכתוב (מהעורך השיווקי), נשלחות כבר בכתיבה הראשונה.
    """
    from src.content import blocks
    price_ils = to_ils(product.price, usd_to_ils)
    media = available_media(product)
    avoid = list(used_today or [])
    is_blocks = blocks.is_blocks(product)
    extra = cfg.get("extra_context", "")
    if is_blocks:   # "קוביות בנייה" בלבד, בלי שם מותג / זיכיון
        extra = f"{extra}\n\n{blocks.WRITING_NOTE}".strip()
    data = _call(client, system_prompt,
                 user_message(product, price_ils, feedback, structure, avoid,
                              cfg.get("hook_hint", ""), extra), cfg)
    period = orders_period(product.source)
    problems = validate(data, price_ils, cfg, media, avoid, product.orders, product.title, period, is_blocks)
    if problems:
        log.warning("טיוטה ל-%s לא עמדה בכללים, כותבים מחדש: %s", product.id, "; ".join(problems))
        data = _call(client, system_prompt,
                     user_message(product, price_ils, problems + list(feedback or []), structure,
                                  avoid, cfg.get("hook_hint", ""), extra), cfg)
        problems = validate(data, price_ils, cfg, media, avoid, product.orders, product.title, period, is_blocks)
        if problems:
            log.warning("גם הטיוטה החוזרת ל-%s לא עמדה בכללים: %s", product.id, "; ".join(problems))
        brand = [p for p in problems if "LEGO" in p or "לגו" in p or "שם מותג אסור" in p or "זיכיון / מותג אסור" in p]
        if brand:   # שם מותג / זיכיון אסור לא יוצא גם כטיוטה לאישור (fail closed)
            raise ContentError("הטיוטה נפסלה - שם מותג / זיכיון אסור: " + "; ".join(brand))
    if not data.get("instagram_hashtags") or not data.get("reel_scenes"):
        raise ContentError("חסרים האשטגים או סצנות בתשובת המודל")
    return assemble(data, product, price_ils, problems, cfg.get("disclosure") or DISCLOSURE,
                    structure)
