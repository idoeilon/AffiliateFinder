"""הגדרות מעבדת התוכן (lab.yaml) ו"כפתורי הסגנון" של הריל.

כל כפתור דורס זמנית ערך במודולים של הרינדור (captions / image_template / video) רק בזמן
ריצת lab, ומוחזר בסוף. ברירות המחדל כאן = מה שרץ היום בייצור, כך ש-lab.yaml ריק = אותו ריל.
מה שמאשרים מעבירים אחר כך ל-settings.yaml / לקבועים בקוד.
"""

from __future__ import annotations

import copy
from contextlib import contextmanager
from pathlib import Path

import yaml

from src.avatar.talk import VEO_NEGATIVE, VEO_PROMPT
from src.core import noa_identity

IMAGE_VARIANTS = ["img_parallax", "img_problem", "img_details"]
ALL_VARIANTS = ["video_first", *IMAGE_VARIANTS]
# ניסויים: רק כשמבקשים במפורש (--variants img_broll), לא ב-all ולא בסבב של הייצור
EXPERIMENT_VARIANTS = ["img_broll", "img_beat", "img_aivideo"]   # img_beat: feature/greenscreen, מעבדה בלבד
# img_aivideo (feature/ai-product-video): פתיחה של נועה -> קליפ AI של המוצר שעבר את שער הנאמנות -> תמונות
# -> כרטיס מחיר. הקליפים מ-scripts/aivideo_lab.py
POSITIONS = ("bottom", "middle", "top")
TRANSITIONS = ("whip_punch", "punch", "cut")

LAB_DEFAULTS: dict = {
    "count": 3,
    "variants": list(ALL_VARIANTS),
    "cost_cap_usd": 5.0,
    # הערכות לבדיקת התקרה לפני כל שלב (העלות בפועל נרשמת מה-usage של כל קריאה)
    "estimates": {"claude_per_product": 0.30, "vision_per_video": 0.01},
    "reuse_vision": True,    # Claude vision גם ב---reuse (כ-$0.01 לסרטון); False = רק הבדיקה האוטומטית
    "style": {
        "captions": {
            "size": 76,                 # גודל הפונט של הכתוביות
            "color": "#FFD64A",         # המילה שמוקראת עכשיו
            "text_color": "#FFFFFF",    # שאר המילים
            "position": "bottom",       # bottom / middle / top
            "max_words": 4,             # מילים בשורה
        },
        "cuts": {"shot_min": 1.0, "shot_target": 1.25, "shot_max": 1.5},   # קצב החיתוך (שניות)
        "transitions": "whip_punch",    # whip_punch / punch / cut
        "music_volume": 0.55,           # עוצמת המוזיקה מתחת לקריינות
        "opening_seconds": 3.0,         # משך פתיחת נועה לכל היותר (0 = בלי פתיחה)
        "price_card": {"min": 1.5, "max": 2.5},   # משך כרטיס המחיר (שניות)
        # הקול (כולל המהירות) נעול ב-noa_identity.yaml - אין כפתור קול ב-lab
    },
    "talk": {
        "max_clips": 3,                 # קליפים חדשים בריצה אחת (אחד לכל מוצר); יותר - רק באישור
        # library = הספרייה של הייצור (רגש לפי ה-hook + lip-sync); veo = קליפ Veo חדש לריצה
        "source": "library",
        # תמונת הבסיס, מודל Veo, הפרומפט וה-negative: נעולים ב-noa_identity.yaml (load_lab כופה אותם)
        "images": [noa_identity.canonical_image()],
        "veo_model": noa_identity.veo()["model"],
        "veo_seconds": 4,               # 4 / 6 / 8 (מה ש-Veo 3.1 מקבל)
        "resolution": "720p",
        "veo_per_second": 0.10,         # Veo 3.1 Fast בלי אודיו (נמדד ביתרת fal 19.12.2026)
        "prompt": VEO_PROMPT,           # noa_identity.veo_prompt() (משותף לספרייה של הייצור)
        "negative_prompt": VEO_NEGATIVE,
        "lipsync_model": "fal-ai/sync-lipsync/v2/pro",
        "lipsync_per_second": 0.0833,   # sync v2 pro ($5 לדקה); fal מעגל לשנייה שלמה (נמדד 19.12.2026)
        "sync_mode": "cut_off",
        "crossfade": 0.3,
        # בדיקת זהות (src/lab/identity.py): דמיון פנים SFace מול תמונת הבסיס. כיול: אותה דמות
        # 0.67-0.88, דורות קודמים של נועה (פנים אחרות) 0.30-0.55
        "identity": {"enabled": True, "threshold": 0.60, "frames": 8},
    },
}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (extra or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_lab(path: str | Path = "lab.yaml") -> dict:
    """lab.yaml מעל ברירות המחדל. קובץ חסר = ברירות המחדל."""
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else {}
    cfg = _merge(LAB_DEFAULTS, data or {})
    # הזהות של נועה לא משתנה מ-lab.yaml: ערך אחר = שגיאה (לא דריסה שקטה)
    locked = {"images": LAB_DEFAULTS["talk"]["images"], "veo_model": LAB_DEFAULTS["talk"]["veo_model"],
              "prompt": VEO_PROMPT, "negative_prompt": VEO_NEGATIVE}
    for key, value in locked.items():
        if cfg["talk"].get(key) != value:
            raise ValueError(f"talk.{key} נעול ב-assets/avatar/noa_identity.yaml - להסיר מ-lab.yaml")
    if "speech_speed" in cfg["style"]:
        raise ValueError("style.speech_speed: הקול נעול ב-assets/avatar/noa_identity.yaml - להסיר מ-lab.yaml")
    check_style(cfg["style"])
    return cfg


def check_style(style: dict) -> None:
    """ערכים לא חוקיים נעצרים לפני שמוציאים כסף."""
    position = style["captions"]["position"]
    if position not in POSITIONS:
        raise ValueError(f"style.captions.position: {position} (מותר: {', '.join(POSITIONS)})")
    if style["transitions"] not in TRANSITIONS:
        raise ValueError(f"style.transitions: {style['transitions']} (מותר: {', '.join(TRANSITIONS)})")
    cuts = style["cuts"]
    if not 0 < float(cuts["shot_min"]) <= float(cuts["shot_target"]) <= float(cuts["shot_max"]):
        raise ValueError("style.cuts: צריך shot_min ≤ shot_target ≤ shot_max")
    card = style["price_card"]
    if not 0 < float(card["min"]) <= float(card["max"]):
        raise ValueError("style.price_card: צריך 0 < min ≤ max")
    hex_color(style["captions"]["color"])
    hex_color(style["captions"]["text_color"])


def hex_color(value: str) -> tuple[int, int, int]:
    text = str(value).strip().lstrip("#")
    if len(text) != 6:
        raise ValueError(f"צבע לא תקין: {value} (למשל #FFD64A)")
    return tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))


def overrides(style: dict) -> list[tuple[object, str, object]]:
    """(מודול, שם, ערך) לכל כפתור שדורס קבוע ברינדור."""
    from src.content import captions, image_template, video
    cap, cuts, card = style["captions"], style["cuts"], style["price_card"]
    return [
        (captions, "CAPTION_SIZE", int(cap["size"])),
        (captions, "HIGHLIGHT", hex_color(cap["color"])),
        (captions, "WHITE", hex_color(cap["text_color"])),
        (captions, "MAX_WORDS", int(cap["max_words"])),
        (image_template, "SHOT_MIN", float(cuts["shot_min"])),
        (image_template, "SHOT_TARGET", float(cuts["shot_target"])),
        (image_template, "SHOT_MAX", float(cuts["shot_max"])),
        (image_template, "CARD_MIN", float(card["min"])),
        (image_template, "CARD_MAX", float(card["max"])),
        (video, "CARD_MAX", float(card["max"])),
        (image_template, "TRANSITIONS", style["transitions"]),
        (video, "MUSIC_VOLUME", float(style["music_volume"])),
    ]


@contextmanager
def applied(style: dict):
    """הכפתורים פעילים בתוך ה-with, והערכים המקוריים חוזרים ביציאה (גם בשגיאה)."""
    saved = []
    try:
        for module, name, value in overrides(style):
            saved.append((module, name, getattr(module, name)))
            setattr(module, name, value)
        yield
    finally:
        for module, name, value in reversed(saved):
            setattr(module, name, value)


def layout_for(style: dict) -> dict:
    """מיקום הכתוביות כ-layout ל-render_reel (bottom = ברירת המחדל, בלי שינוי)."""
    position = style["captions"]["position"]
    return {} if position == "bottom" else {"caption_position": position}


def cap_opening(intro: dict, style: dict) -> dict:
    """משך הפתיחה לפי ה-lab: 0 = בלי פתיחה, אחרת לכל היותר opening_seconds."""
    limit = float(style["opening_seconds"])
    if not intro or limit <= 0:
        return {}
    if float(intro.get("intro_seconds", 0)) > limit:
        intro = {**intro, "intro_seconds": limit}
    return intro
