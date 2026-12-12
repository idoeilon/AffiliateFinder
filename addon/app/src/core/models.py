"""מודל מוצר אחיד לכל המקורות."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field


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
    video_url: str = ""                  # סרטון המוצר (אם יש) - לריל האוטומטי
    image_urls: list[str] = field(default_factory=list)  # תמונות נוספות של המוצר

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
        data["image_urls"] = json.dumps(self.image_urls)  # רשימה → טקסט, ל-CSV ול-SQLite
        return data

    def media_images(self) -> list[str]:
        """כל התמונות בלי כפילויות: הראשית ואז הנוספות. image_1 = הראשונה ברשימה."""
        seen: list[str] = []
        for url in [self.image_url, *self.image_urls]:
            if url and url not in seen:
                seen.append(url)
        return seen
