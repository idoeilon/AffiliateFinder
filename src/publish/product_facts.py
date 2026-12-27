"""טקסט עובדתי קצר בעברית לדף מוצר: מה זה פותר, למי זה מתאים, מפרט ומחיר.

הכול בקוד, בלי מודל: רק מה שיש בנתוני המוצר. "מה זה פותר" ו"למי" כלליים לפי הקטגוריה (לא הבטחה על
המוצר עצמו), והמפרט נקרא משם המוצר בחנות (מידות, נפח, כמות, חומר...). מה שלא מופיע בנתונים - לא נכתב.
בלי ביקורות, דירוגים או סופרלטיבים.
"""

from __future__ import annotations

import re

# קטגוריה -> (מה זה פותר, למי זה מתאים)
CATEGORY_USE = {
    "kitchen_tools": ("עבודות יומיומיות של הכנת אוכל במטבח", "למי שמבשל בבית"),
    "cookware": ("בישול וטיגון בבית", "למי שמבשל בבית"),
    "bakeware": ("אפייה והכנת מאפים בבית", "למי שאופה בבית"),
    "coffee_tea": ("הכנת קפה ותה בבית", "למי שמכין קפה או תה בבית"),
    "kitchen_storage": ("ארגון ואחסון במטבח", "למי שמחפש סדר במטבח"),
    "kitchen_appliances": ("הכנת אוכל ושתייה בעזרת מכשיר חשמלי", "למי שמחפש מכשיר חשמלי למטבח"),
    "cleaning": ("ניקיון שוטף של הבית", "למי שמחפש כלי עזר לניקיון הבית"),
    "home_organization": ("ארגון ואחסון בבית", "למי שמחפש סדר בארונות, במגירות ובחדרים"),
    "bathroom": ("סידור ושימוש יומיומי בחדר האמבטיה", "למי שמסדר או מצייד את חדר האמבטיה"),
    "laundry": ("כביסה, ייבוש וגיהוץ בבית", "למי שמטפל בכביסה בבית"),
    "lighting": ("תאורה בבית", "למי שמחפש תוספת תאורה בבית"),
    "home_gadgets": ("שימושים יומיומיים קטנים בבית", "למי שמחפש פתרונות קטנים לבית"),
    "building_blocks": ("תחביב של בנייה והרכבה, וקישוט לבית", "למי שאוהב להרכיב, או כמתנה"),
}

# "10", "1.5" או כמה אפשרויות בשם המוצר: "500/750"
_NUM = r"\d+(?:\.\d+)?(?:/\d+(?:\.\d+)?)*"
# לא באמצע מילה / מספר (גם 1,5L), ולא אחרי for ("for 500ml bottle" מתאר מוצר אחר)
_START = r"(?<![\w.,/-])(?<!for )(?<!fits )"
_END = r"(?![\w/])(?!\s?-\s?\d)"   # טווח ("500ml-1L") לא נכתב חלקית
_UNITS = {"ml": 'מ"ל', "l": "ליטר", "cm": 'ס"מ', "mm": 'מ"מ', "inch": "אינץ'", "g": "גרם", "kg": 'ק"ג', "w": "וואט"}

_SIZE = re.compile(rf"{_START}(\d+(?:\.\d+)?(?:\s?[x×*]\s?\d+(?:\.\d+)?){{0,2}})\s?(cm|mm|inch){_END}", re.I)
_VOLUME = re.compile(rf"{_START}({_NUM})\s?(ml|l|liters?|litres?){_END}", re.I)
_WEIGHT = re.compile(rf"{_START}({_NUM})\s?(kg|g){_END}", re.I)
_POWER = re.compile(rf"{_START}({_NUM})\s?(w|watts?){_END}", re.I)
_COUNT = re.compile(rf"{_START}({_NUM})[\s-]?(?:pcs|pc|pieces?|packs?){_END}", re.I)
_IN_ONE = re.compile(rf"{_START}(\d+)[\s-]in[\s-](?:1|one){_END}", re.I)

_MATERIALS = [
    ("stainless steel", "נירוסטה"), ("carbon steel", "פלדת פחמן"), ("cast iron", "ברזל יצוק"),
    ("aluminum", "אלומיניום"), ("silicone", "סיליקון"), ("bamboo", "במבוק"), ("ceramic", "קרמיקה"),
    ("acrylic", "אקריל"), ("microfiber", "מיקרופייבר"), ("wooden", "עץ"),
    ("borosilicate glass", "זכוכית בורוסיליקט"), ("tempered glass", "זכוכית מחוסמת"),
]
# מילה לפני / אחרי החומר שאומרת שהמוצר עצמו לא עשוי ממנו
_NOT_BEFORE = r"(?<!for )(?<!no )(?<!non )(?<!non-)(?<!not )(?<!faux )(?<!imitation )"
_NOT_AFTER = r"(?![\s-](?:free|cleaner|cleaning|polish|look|style|color|colour|effect|pattern|coated|coating|cooktop|stove)\b)"
_FEATURES = [
    (re.compile(r"\brechargeable\b", re.I), "נטען"),
    (re.compile(r"\b(?:foldable|folding|collapsible)\b", re.I), "מתקפל"),
    (re.compile(r"\b(?:motion sensor|led motion)\b", re.I), "חיישן תנועה"),
    (re.compile(r"(?<!non )(?<!non-)\bmagnetic\b", re.I), "מגנטי"),
    (re.compile(r"\bself[\s-]adhesive\b", re.I), "הדבקה עצמית"),
]


def _join(pattern: re.Pattern, title: str) -> str:
    """כל ההתאמות בכותרת, בלי כפילויות: '20 ס"מ, 30 ס"מ'."""
    found = []
    for number, unit in pattern.findall(title):
        unit = unit.lower()
        unit = "l" if unit.startswith("lit") else "w" if unit.startswith("watt") else unit
        number = re.sub(r"\s?[x×*]\s?", "×", number, flags=re.I)
        text = f"{number} {_UNITS[unit]}"
        if text not in found:
            found.append(text)
    return ", ".join(found)


def product_specs(title: str) -> list[tuple[str, str]]:
    """[(תווית, ערך)] מתוך שם המוצר בחנות (אנגלית). ריק כשאין בשם מפרט."""
    title = " ".join(str(title or "").split())
    specs = [("מידות", _join(_SIZE, title)), ("נפח", _join(_VOLUME, title)),
             # משקל המוצר או עומס מרבי (משקל מטבח 5kg) - השם לא אומר מה מהם
             ("משקל / עומס", _join(_WEIGHT, title)), ("הספק", _join(_POWER, title))]
    count = _COUNT.search(title)
    specs.append(("כמות יחידות", count.group(1) if count else ""))
    in_one = _IN_ONE.search(title)
    specs.append(("שימושים", f"{in_one.group(1)} ב-1" if in_one else ""))
    materials = [name for word, name in _MATERIALS
                 if re.search(rf"{_NOT_BEFORE}\b{word}\b{_NOT_AFTER}", title, re.I)]
    specs.append(("חומר", ", ".join(materials)))
    specs.append(("תכונות", ", ".join(name for pattern, name in _FEATURES if pattern.search(title))))
    return [(label, value) for label, value in specs if value]


def fact_rows(item: dict) -> list[tuple[str, str]]:
    """השורות של "פרטי המוצר" בדף: [(תווית, טקסט)]. רק שורות שיש להן נתון."""
    rows = []
    solves, audience = CATEGORY_USE.get(item.get("category") or "", ("", ""))
    if solves:
        rows += [("מה זה פותר", solves), ("למי זה מתאים", audience)]
    specs = product_specs(item.get("title", ""))
    if specs:
        rows.append(("מפרט (לפי שם המוצר בחנות)", " · ".join(f"{label}: {value}" for label, value in specs)))
    if item.get("price_ils"):
        day = str(item.get("published_at") or "")[:10]
        date = ".".join(reversed(day.split("-"))) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else ""
        when = f". נכון ל-{date}" if date else ""   # התאריך בסוף: פסיק צמוד למספר קופץ צד ב-RTL
        rows.append(("מחיר", f"₪{item['price_ils']} (משוער, עשוי להשתנות{when})"))
    return rows
