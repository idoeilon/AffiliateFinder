"""מודל מוצר אחיד לכל המקורות."""

from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass
class Product:
    source: str                          # שם המקור, למשל "aliexpress"
    id: str                              # מזהה המוצר אצל המקור
    title: str
    price: float | None                  # מחיר במטבע currency
    currency: str = "USD"
    orders: int = 0                      # מספר הזמנות (אצל AliExpress: 30 יום אחרונים)
    rating: float | None = None          # דירוג כוכבים 0-5 (אם המקור מספק)
    commission_rate: float | None = None # עמלה באחוזים: 7.5 = 7.5%
    image_url: str = ""
    product_url: str = ""
    affiliate_url: str = ""              # לינק שותפים (ריק עד שנוצר)
    category: str = ""
    positive_rate: float | None = None   # אחוז פידבק חיובי 0-100 (AliExpress במקום דירוג)
    commission_verified: bool = False    # האם העמלה אומתה מול פרטי המוצר (ולא רק מהחיפוש)

    @property
    def est_commission_per_sale(self) -> float:
        """עמלה משוערת בדולר למכירה אחת: מחיר × אחוז עמלה."""
        return (self.price or 0.0) * (self.commission_rate or 0.0) / 100

    @property
    def score(self) -> float:
        """ציון דירוג = רווח משוער בדולר: הזמנות × מחיר × אחוז עמלה."""
        return self.orders * self.est_commission_per_sale

    def to_dict(self) -> dict:
        data = asdict(self)
        data["est_commission_per_sale"] = round(self.est_commission_per_sale, 4)
        data["score"] = round(self.score, 2)
        return data
