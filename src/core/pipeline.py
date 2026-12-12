"""ה-pipeline: מריץ מקורות, מוודא עמלה, מסנן, מדרג, יוצר לינקים ושומר."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from src.core.models import Product
from src.core.storage import save_csv, save_sqlite
from src.sources.base import AffiliateSource

log = logging.getLogger(__name__)


def check_filters(product: Product, filters: dict) -> str | None:
    """מחזיר את סיבת הפסילה, או None אם המוצר עבר. סף שלא הוגדר = לא נבדק."""
    min_price, max_price = filters.get("min_price"), filters.get("max_price")
    if product.price is None:
        return "אין מחיר"
    if min_price is not None and product.price < min_price:
        return f"מחיר {product.price} < {min_price}"
    if max_price is not None and product.price > max_price:
        return f"מחיר {product.price} > {max_price}"

    min_orders = filters.get("min_orders")
    if min_orders is not None and product.orders < min_orders:
        return f"הזמנות {product.orders} < {min_orders}"

    min_commission = filters.get("min_commission")
    if min_commission is not None and (
        product.commission_rate is None or product.commission_rate < min_commission
    ):
        return f"עמלה {product.commission_rate} < {min_commission}"

    # איכות: דירוג כוכבים (min_rating) ו/או אחוז פידבק חיובי (min_positive_rate).
    # כל סף נבדק רק אם למוצר יש את הנתון; מוצר בלי אף נתון איכות נפסל.
    min_rating, min_positive = filters.get("min_rating"), filters.get("min_positive_rate")
    if min_rating is None and min_positive is None:
        return None
    if product.rating is None and product.positive_rate is None:
        return "אין נתוני דירוג"
    if min_rating is not None and product.rating is not None and product.rating < min_rating:
        return f"דירוג {product.rating} < {min_rating}"
    if (min_positive is not None and product.positive_rate is not None
            and product.positive_rate < min_positive):
        return f"פידבק חיובי {product.positive_rate}% < {min_positive}%"
    return None


def rank_products(products: list[Product]) -> list[Product]:
    """מיון לפי רווח משוער (orders × price × commission), מהגבוה לנמוך."""
    return sorted(products, key=lambda p: p.score, reverse=True)


def collect_from_source(source: AffiliateSource, source_cfg: dict) -> list[Product]:
    """מושך את כל הקטגוריות של מקור אחד, משלים עמלה ומסנן."""
    filters = source_cfg.get("filters", {})
    seen: set[str] = set()
    passed: list[Product] = []
    for category in source_cfg.get("categories", [{}]):
        for product in source.search_products(category, filters):
            if product.id in seen:  # אותו מוצר בשתי קטגוריות
                continue
            seen.add(product.id)
            if product.commission_rate is None:
                product.commission_rate = source.get_commission(product)
            reason = check_filters(product, filters)
            if reason:
                log.debug("נפסל %s/%s: %s", source.name, product.id, reason)
                continue
            passed.append(product)
    log.info("%s: %d מוצרים נבדקו, %d עברו סינון", source.name, len(seen), len(passed))
    return passed


def run_pipeline(sources: dict[str, AffiliateSource], config: dict, output_dir: Path,
                 top_n: int = 50) -> list[Product]:
    """מריץ את המקורות שקיבל, ושומר את top_n המובילים ל-SQLite ול-CSV.

    sources: שם מקור -> מופע מוכן (הבנייה נעשית ב-main כדי שיהיה קל להחליף בבדיקות).
    """
    all_passed: list[Product] = []
    for name, source in sources.items():
        source_cfg = config.get("sources", {}).get(name, {})
        try:
            all_passed.extend(collect_from_source(source, source_cfg))
        except Exception:  # מקור אחד שנכשל לא מפיל את השאר
            log.exception("המקור %s נכשל", name)

    top = rank_products(all_passed)[:top_n]

    # לינקי שותפים רק למובילים, כדי לחסוך קריאות API
    for product in top:
        if product.affiliate_url:
            continue
        try:
            product.affiliate_url = sources[product.source].generate_link(product) or ""
        except Exception as exc:
            log.warning("יצירת לינק נכשלה ל-%s/%s: %s", product.source, product.id, exc)

    run_at = datetime.now().replace(microsecond=0).isoformat()
    save_sqlite(top, output_dir / "affiliate_finder.db", run_at)
    csv_path = save_csv(top, output_dir, run_at)
    log.info("נשמרו %d מוצרים: %s", len(top), csv_path)
    return top
