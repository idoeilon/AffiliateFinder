"""בחירת מוצרים יומית לתוכן: מגוון קטגוריות ונישות, בלי מוצר שפורסם לאחרונה."""

from __future__ import annotations

from typing import Callable

from src.core.models import Product


def select_for_content(products: list[Product], count: int = 3,
                       exclude: set[tuple[str, str]] | None = None,
                       niche_for: Callable[[Product], str] | None = None,
                       niche_order: list[str] | None = None) -> list[Product]:
    """בוחר count מוצרים מהטופ.

    סבב על הקטגוריות לפי סדר החוזק שלהן (המוצר הכי טוב בכל אחת): בכל סבב
    נלקח המוצר הבא מכל קטגוריה. כך 3 מוצרים = 3 קטגוריות שונות, וקטגוריה
    חוזרת רק אם אין מספיק קטגוריות. exclude = (source, id) שפורסמו לאחרונה.

    niche_for + niche_order: לסירוגין בין הנישות (בית, מטבח, בית...), ובתוך כל
    נישה אותו סבב קטגוריות. נישה שנגמרו לה המוצרים - האחרות ממשיכות.
    """
    exclude = exclude or set()
    eligible = sorted((p for p in products if (p.source, p.id) not in exclude),
                      key=lambda p: p.score, reverse=True)
    if niche_for is None or not niche_order:
        return _round_robin_categories(eligible, count)

    per_niche = {niche: _round_robin_categories([p for p in eligible if niche_for(p) == niche], count)
                 for niche in niche_order}
    # מוצרים מנישה שלא ברשימה - בסוף, רק אם חסר
    others = _round_robin_categories([p for p in eligible if niche_for(p) not in niche_order], count)
    chosen: list[Product] = []
    while len(chosen) < count and any(per_niche.values()):
        for niche in niche_order:
            if per_niche[niche] and len(chosen) < count:
                chosen.append(per_niche[niche].pop(0))
    return chosen + others[:count - len(chosen)]


def _round_robin_categories(eligible: list[Product], count: int) -> list[Product]:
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
