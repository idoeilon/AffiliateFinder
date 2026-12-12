"""ממשק אחיד לכל מקור אפיליאייט. כל אתר = adapter נפרד שיורש מכאן."""

from __future__ import annotations

from abc import ABC, abstractmethod

from src.core.models import Product


class AffiliateSource(ABC):
    name: str = "base"

    def __init__(self, settings: dict | None = None):
        # settings = החלק של המקור הזה מתוך settings.yaml
        self.settings = settings or {}

    @abstractmethod
    def search_products(self, category: dict, filters: dict) -> list[Product]:
        """מחזיר מוצרים לקטגוריה.

        category: רשומת קטגוריה מ-settings.yaml (name + פרמטרים ספציפיים למקור).
        filters:  ספי הסינון. מקור יכול להשתמש בהם לצמצום הקריאה ל-API,
                  אבל הסינון הסופי נעשה תמיד ב-pipeline.
        """

    @abstractmethod
    def get_commission(self, product: Product) -> float | None:
        """אחוז העמלה של המוצר (7.5 = 7.5%), או None אם לא ידוע."""

    def get_commissions(self, products: list[Product]) -> dict[str, float | None]:
        """עמלה מאומתת לכמה מוצרים: מזהה -> אחוז. מקור עם API קבוצתי יכול לדרוס את זה."""
        return {p.id: self.get_commission(p) for p in products}

    @abstractmethod
    def generate_link(self, product: Product) -> str | None:
        """יוצר לינק שותפים למוצר, או None אם נכשל."""
