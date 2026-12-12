"""מקור דמה: 20 מוצרי בית ומטבח לבדיקות ול---dry-run. בלי רשת ובלי מפתחות.

חלק מהמוצרים נכשלים בכוונה בסינון (מחיר, הזמנות, דירוג, עמלה)
כדי שאפשר יהיה לראות שהסינון עובד.
"""

from __future__ import annotations

from src.core.models import Product
from src.sources.base import AffiliateSource

# (id, כותרת, מחיר $, הזמנות, דירוג, עמלה %, קטגוריה)
_MOCK_DATA = [
    ("m01", "Silicone Stretch Lids 6-Pack", 5.89, 12450, 4.8, 8.0, "kitchen"),
    ("m02", "Stainless Steel Garlic Press", 4.27, 8320, 4.7, 7.0, "kitchen"),
    ("m03", "Handheld Electric Milk Frother", 6.99, 15600, 4.8, 9.0, "kitchen"),
    ("m04", "14-in-1 Vegetable Chopper", 18.50, 6210, 4.7, 6.0, "kitchen"),
    ("m05", "Magnetic Knife Strip 40cm", 12.30, 2140, 4.8, 7.5, "kitchen"),
    ("m06", "Reusable Silicone Food Bags 10-Pack", 9.80, 4780, 4.6, 8.5, "kitchen"),
    ("m07", "Digital Kitchen Scale 5kg", 7.45, 21300, 4.8, 5.5, "kitchen"),
    ("m08", "Over-Sink Dish Drying Rack", 24.90, 1830, 4.7, 6.0, "kitchen"),
    ("m09", "Rotating Spice Rack Organizer", 15.20, 960, 4.6, 7.0, "kitchen"),
    ("m10", "Glass Oil Sprayer Bottle 200ml", 3.95, 18900, 4.7, 9.0, "kitchen"),
    ("m11", "Under-Cabinet LED Motion Light", 8.60, 7340, 4.7, 10.0, "home"),
    ("m12", "Vacuum Storage Bags 8-Pack", 13.80, 3120, 4.6, 6.5, "home"),
    ("m13", "Pre-Seasoned Cast Iron Skillet 26cm", 32.40, 740, 4.8, 5.0, "kitchen"),
    ("m14", "Air Fryer Silicone Liners 2pcs", 3.20, 25400, 4.7, 7.0, "kitchen"),
    ("m15", "Self-Adhesive Wall Hooks 10pcs", 2.10, 30500, 4.6, 8.0, "home"),      # מחיר נמוך מדי
    ("m16", "Electric Gooseneck Kettle", 46.90, 2200, 4.8, 6.0, "kitchen"),        # מחיר גבוה מדי
    ("m17", "Bamboo Drawer Organizer", 19.99, 380, 4.7, 7.0, "home"),              # מעט הזמנות
    ("m18", "Fruit Fly Trap 4-Pack", 5.40, 9100, 4.3, 8.0, "home"),                # דירוג נמוך
    ("m19", "Mini Handheld Bag Sealer", 4.60, 14200, 4.6, 3.0, "kitchen"),         # עמלה נמוכה
    ("m20", "Soap Dispenser with Sponge Holder", 6.30, 11800, 4.7, 7.5, "kitchen"),
]


def _make_product(row: tuple) -> Product:
    pid, title, price, orders, rating, commission, category = row
    return Product(
        source=MockSource.name,
        id=pid,
        title=title,
        price=price,
        currency="USD",
        orders=orders,
        rating=rating,
        commission_rate=commission,
        image_url=f"https://example.com/mock/img/{pid}.jpg",
        product_url=f"https://example.com/mock/item/{pid}",
        category=category,
    )


class MockSource(AffiliateSource):
    name = "mock"

    def all_products(self) -> list[Product]:
        return [_make_product(row) for row in _MOCK_DATA]

    def search_products(self, category: dict, filters: dict) -> list[Product]:
        wanted = category.get("name")
        return [p for p in self.all_products() if not wanted or p.category == wanted]

    def get_commission(self, product: Product) -> float | None:
        return product.commission_rate

    def generate_link(self, product: Product) -> str | None:
        return f"https://example.com/mock/aff/{product.id}?tracking=dry-run"
