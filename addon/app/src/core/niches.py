"""נישות: כל קטגוריה שייכת לנישה (kitchen / home), והטופ מתחלק ביניהן לפי niche_split.

הנישה נקבעת ב-settings.yaml בשדה niche של כל קטגוריה. כך אפשר להוסיף
קטגוריה חדשה לנישה קיימת בלי לגעת בקוד.
"""

from __future__ import annotations

from src.core.models import Product

DEFAULT_NICHE = "kitchen"


def niche_map(config: dict) -> dict[tuple[str, str], str]:
    """(source, category) -> niche, מכל הקטגוריות של כל המקורות ב-settings.yaml."""
    mapping: dict[tuple[str, str], str] = {}
    for source, cfg in (config.get("sources") or {}).items():
        for category in (cfg or {}).get("categories") or []:
            if category.get("name"):
                mapping[(source, category["name"])] = str(category.get("niche") or DEFAULT_NICHE)
    return mapping


def niche_of(product: Product, mapping: dict[tuple[str, str], str]) -> str:
    return mapping.get((product.source, product.category), DEFAULT_NICHE)


def quotas(total: int, split: dict[str, float]) -> dict[str, int]:
    """מחלק total לפי משקלות: {kitchen: 50, home: 50}, 50 -> 25/25. שארית לנישה הראשונה."""
    weights = {k: float(v) for k, v in (split or {}).items() if float(v) > 0}
    if not weights:
        return {}
    whole = sum(weights.values())
    result = {k: int(total * w / whole) for k, w in weights.items()}
    leftover = total - sum(result.values())
    for key in list(result)[:leftover]:  # שארית לפי סדר ההגדרה
        result[key] += 1
    return result
