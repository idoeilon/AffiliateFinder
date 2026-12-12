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

    @property
    def score(self) -> float:
        """ציון דירוג: הזמנות × אחוז עמלה."""
        return self.orders * (self.commission_rate or 0.0)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["score"] = self.score
        return data
