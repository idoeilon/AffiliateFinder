"""בחירת מוצרים יומית לתוכן: מגוון קטגוריות ונישות, בלי מוצר שפורסם לאחרונה."""

from __future__ import annotations

import logging
import random
from typing import Callable

from src.core.models import Product

log = logging.getLogger(__name__)


def select_for_content(products: list[Product], count: int = 3,
                       exclude: set[tuple[str, str]] | None = None,
                       niche_for: Callable[[Product], str] | None = None,
                       niche_order: list[str] | None = None,
                       weights: dict[str, float] | None = None, explore: float = 0.0,
                       rng: random.Random | None = None,
                       bonus: dict[tuple[str, str], float] | None = None) -> list[Product]:
    """בוחר count מוצרים מהטופ.

    סבב על הקטגוריות לפי סדר החוזק שלהן (המוצר הכי טוב בכל אחת): בכל סבב
    נלקח המוצר הבא מכל קטגוריה. כך 3 מוצרים = 3 קטגוריות שונות, וקטגוריה
    חוזרת רק אם אין מספיק קטגוריות. exclude = (source, id) שפורסמו לאחרונה.

    niche_for + niche_order: לסירוגין בין הנישות (בית, מטבח, בית...), ובתוך כל
    נישה אותו סבב קטגוריות. נישה שנגמרו לה המוצרים - האחרות ממשיכות.

    weights = משקל לקטגוריה מלולאת הלמידה (0.7-1.5): הציון כפול המשקל קובע את הסדר.
    explore = חלק הבחירות שמוחלפות במוצר אקראי (מאותה נישה), כדי להמשיך ללמוד.
    bonus = מכפיל לציון של מוצר מסוים, (source, id) -> x (למשל ×1.3 למוצר עם וידאו שמיש).
    """
    exclude = exclude or set()
    weights = weights or {}
    bonus = bonus or {}
    eligible = sorted((p for p in products if (p.source, p.id) not in exclude),
                      key=lambda p: p.score * weights.get(p.category, 1.0) * bonus.get((p.source, p.id), 1.0),
                      reverse=True)
    chosen = _choose(eligible, count, niche_for, niche_order)
    if explore > 0:
        chosen = _explore(chosen, eligible, explore, rng or random.Random(), niche_for)
    return chosen


def _explore(chosen: list[Product], eligible: list[Product], share: float, rng: random.Random,
             niche_for: Callable[[Product], str] | None) -> list[Product]:
    result = list(chosen)
    for i, product in enumerate(result):
        if rng.random() >= share:
            continue
        pool = [p for p in eligible if p not in result
                and (niche_for is None or niche_for(p) == niche_for(product))]
        if pool:
            result[i] = rng.choice(pool)
            log.info("exploration: %s [%s] במקום %s", result[i].id, result[i].category, product.id)
    return result


def _choose(eligible: list[Product], count: int, niche_for, niche_order) -> list[Product]:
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
