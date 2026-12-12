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


def orders_text(orders: int) -> str:
    """הניסוח האחיד בכל הטקסטים: "15,000+ הזמנות בחודש"."""
    return f"{orders_number(orders)} הזמנות בחודש"
