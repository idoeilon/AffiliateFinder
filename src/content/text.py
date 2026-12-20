"""עזרי טקסט משותפים לכתיבה ולווידאו."""

from __future__ import annotations

import re

# אימוג'י וסמלים שאין בפונט העברי (היו מופיעים כריבוע ריק על המסך)
_EMOJI = re.compile("[\U0001F000-\U0001FAFF☀-➿⬀-⯿️‍⃣]")


def clean_screen_text(text: str) -> str:
    """מסיר אימוג'י ורווחים כפולים מטקסט למסך."""
    return " ".join(_EMOJI.sub("", text).split())


def orders_number(orders: int) -> str:
    """מספר ההזמנות מעוגל כלפי מטה: לאלף (מ-1,000), למאה (מ-100), אחרת מדויק.

    15,448 → "15,000+" · 650 → "600+" · 85 → "85"
    """
    if orders >= 1000:
        return f"{orders // 1000 * 1000:,}+"
    if orders >= 100:
        return f"{orders // 100 * 100}+"
    return str(orders)


# על איזו תקופה מספר ההזמנות: month = AliExpress (lastest_volume = מכירות 30 הימים האחרונים),
# total = סך כל ההזמנות (מקור אחר) - אז בלי "בחודש" / "בשבוע"
PERIOD_WORDS = {"month": " בחודש", "total": ""}
ORDERS_PERIOD = {"aliexpress": "month", "mock": "month"}   # מקור שלא ברשימה = סך כל ההזמנות


def orders_period(source: str) -> str:
    return ORDERS_PERIOD.get(str(source or "").lower(), "total")


def orders_text(orders: int, period: str = "month") -> str:
    """הניסוח האחיד בכל הטקסטים: "15,000+ הזמנות בחודש" (total: "15,000+ הזמנות")."""
    return f"{orders_number(orders)} הזמנות{PERIOD_WORDS.get(period, '')}"


# ---------- מספרים במילים (לקריינות) ----------
# מנוע הקול קורא ספרות לא תמיד נכון ("29₪", "15,000+"), לכן בקריינות כותבים מספרים במילים.

_ONES = {False: ["", "אחד", "שניים", "שלושה", "ארבעה", "חמישה", "שישה", "שבעה", "שמונה", "תשעה"],
         True: ["", "אחת", "שתיים", "שלוש", "ארבע", "חמש", "שש", "שבע", "שמונה", "תשע"]}
_TEENS = {False: ["עשרה", "אחד עשר", "שנים עשר", "שלושה עשר", "ארבעה עשר", "חמישה עשר",
                  "שישה עשר", "שבעה עשר", "שמונה עשר", "תשעה עשר"],
          True: ["עשר", "אחת עשרה", "שתים עשרה", "שלוש עשרה", "ארבע עשרה", "חמש עשרה",
                 "שש עשרה", "שבע עשרה", "שמונה עשרה", "תשע עשרה"]}
_TENS = ["", "", "עשרים", "שלושים", "ארבעים", "חמישים", "שישים", "שבעים", "שמונים", "תשעים"]
_HUNDREDS = ["", "מאה", "מאתיים", "שלוש מאות", "ארבע מאות", "חמש מאות", "שש מאות",
             "שבע מאות", "שמונה מאות", "תשע מאות"]
# "שלושת אלפים" ... "עשרת אלפים" (צורת סמיכות)
_THOUSANDS_CONSTRUCT = {3: "שלושת", 4: "ארבעת", 5: "חמשת", 6: "ששת", 7: "שבעת", 8: "שמונת",
                        9: "תשעת", 10: "עשרת"}


def _below_thousand(n: int, feminine: bool) -> list[str]:
    parts = [_HUNDREDS[n // 100]] if n >= 100 else []
    rest = n % 100
    if 10 <= rest <= 19:
        parts.append(_TEENS[feminine][rest - 10])
    else:
        if rest >= 20:
            parts.append(_TENS[rest // 10])
        if rest % 10:
            parts.append(_ONES[feminine][rest % 10])
    return parts


def _thousands(k: int, feminine: bool = False) -> str:
    """k אלפים. feminine = כשסופרים שם עצם בנקבה ("הזמנות"): צורת נקבה גם לפני "אלף" -
    "עשר אלף הזמנות", "חמש עשרה אלף הזמנות" (ולא "עשרת אלפים" / "חמישה עשר אלף")."""
    if k == 1:
        return "אלף"
    if k == 2:
        return "אלפיים"
    if feminine and k >= 10:
        return f"{hebrew_number(k, feminine=True)} אלף"
    if k in _THOUSANDS_CONSTRUCT:
        return f"{_THOUSANDS_CONSTRUCT[k]} אלפים"
    return f"{hebrew_number(k)} אלף"


def hebrew_number(n: int, feminine: bool = False) -> str:
    """מספר שלם (1 עד 999,999) במילים. 29 → "עשרים ותשעה", 129 → "מאה עשרים ותשעה".

    feminine = לשם עצם בנקבה ("שמונים וחמש הזמנות"). ו' החיבור לפני החלק האחרון.
    """
    if not 0 < n < 1_000_000:
        return str(n)
    parts = ([_thousands(n // 1000, feminine)] if n >= 1000 else []) + _below_thousand(n % 1000, feminine)
    if len(parts) > 1:
        parts[-1] = "ו" + parts[-1]
    return " ".join(parts)


def price_spoken(price_ils: int) -> str:
    """המחיר כפי שנועה אומרת אותו: "עשרים ותשעה שקלים"."""
    if price_ils == 1:
        return "שקל אחד"
    if price_ils == 2:
        return "שני שקלים"
    return f"{hebrew_number(price_ils)} שקלים"


def orders_spoken(orders: int, period: str = "month") -> str:
    """אותו עיגול כמו orders_text, במילים ובנקבה (הזמנות): "יותר מחמש עשרה אלף הזמנות בחודש"."""
    if orders >= 1000:
        amount = "יותר מ" + _thousands(orders // 1000, feminine=True)
    elif orders >= 100:
        amount = "יותר מ" + _HUNDREDS[orders // 100]
    else:
        amount = hebrew_number(orders, feminine=True)
    return f"{amount} הזמנות{PERIOD_WORDS.get(period, '')}"
