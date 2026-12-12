"""בחירת מוצרים יומית לתוכן: מגוון קטגוריות, בלי מוצר שפורסם לאחרונה."""

from __future__ import annotations

from src.core.models import Product


def select_for_content(products: list[Product], count: int = 3,
                       exclude: set[tuple[str, str]] | None = None) -> list[Product]:
    """בוחר count מוצרים מהטופ.

    סבב על הקטגוריות לפי סדר החוזק שלהן (המוצר הכי טוב בכל אחת): בכל סבב
    נלקח המוצר הבא מכל קטגוריה. כך 3 מוצרים = 3 קטגוריות שונות, וקטגוריה
    חוזרת רק אם אין מספיק קטגוריות. exclude = (source, id) שפורסמו לאחרונה.
    """
    exclude = exclude or set()
    eligible = sorted((p for p in products if (p.source, p.id) not in exclude),
                      key=lambda p: p.score, reverse=True)

    # קטגוריות לפי סדר הופעת המוצר הכי טוב שלהן (eligible כבר ממוין)
    by_category: dict[tuple[str, str], list[Product]] = {}
    for product in eligible:
        by_category.setdefault((product.source, product.category), []).append(product)

    chosen: list[Product] = []
    queues = list(by_category.values())
    while len(chosen) < count and any(queues):
        for queue in queues:
            if queue and len(chosen) < count:
                chosen.append(queue.pop(0))
    return chosen
