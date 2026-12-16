"""מוצר לפי בקשה: שולחים לבוט לינק של AliExpress, ומקבלים טיוטה + ריל לאישור רגיל.

1. מחלצים את מזהה המוצר מהלינק (גם לינק מקוצר מהאפליקציה - נפתח רק מול AliExpress)
2. aliexpress.affiliate.productdetail.get - מחיר, תמונות, עמלה. מוצר בלי עמלה נדחה
3. לינק שותפים קצר (link.generate), ו-sub ID לטיוטה אם מעקב ההזמנות פעיל
4. run_content(requested=True): אותה כתיבה, אותו עורך, אותן בדיקות כללים וגילוי נאות,
   ושליחה לאישור עם הכפתורים הרגילים. רק בלי בחירת מוצרים ובלי cooldown.
כבוי כברירת מחדל (product_links_enabled / /enable product_links).
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

from src.core.models import Product

log = logging.getLogger(__name__)


class OnDemandError(RuntimeError):
    """הודעה למשתמש בטלגרם (בלי סודות)."""


def fetch_product(text: str, source, session=None) -> Product:
    from src.sources.aliexpress import AliExpressError, find_aliexpress_link, resolve_product_id
    url = find_aliexpress_link(text)
    if not url:
        raise OnDemandError("לא מצאתי לינק של AliExpress בהודעה")
    pid = resolve_product_id(url, session)
    if not pid:
        raise OnDemandError("לא הצלחתי לזהות את המוצר מהלינק. כדאי לשלוח את הלינק המלא (…/item/<מספר>.html)")
    try:
        product = source.get_product(pid)
    except AliExpressError as exc:
        raise OnDemandError(f"AliExpress לא החזיר את המוצר {pid}: {str(exc)[:200]}") from None
    if product is None:
        raise OnDemandError(f"המוצר {pid} לא נמצא בתוכנית השותפים (אין עמלה עליו)")
    if not product.commission_rate:
        raise OnDemandError(f"למוצר {pid} אין עמלה בתוכנית השותפים - לא יוצרים טיוטה")
    if not product.price or not (product.image_url or product.image_urls):
        raise OnDemandError(f"למוצר {pid} חסרים מחיר או תמונות")
    product.commission_verified = True   # productdetail.get החזיר אותו עם עמלה
    return product


def recently_posted_note(db_path: Path, product: Product, cfg: dict, now: datetime) -> str:
    from src.content.runner import CONTENT_DEFAULTS
    from src.core.storage import recently_posted
    days = int({**CONTENT_DEFAULTS, **cfg}.get("cooldown_days") or 0)
    if days and (product.source, product.id) in recently_posted(db_path, days, now):
        return f"\n⚠️ המוצר כבר נשלח כטיוטה ב-{days} הימים האחרונים"
    return ""


def draft_from_link(text: str, source, config: dict, db_path: Path, output_dir: Path,
                    credentials: dict, now: datetime | None = None, link_tagger=None,
                    run=None, session=None) -> str:
    """מחזיר הודעת סיכום. זורק OnDemandError עם הסבר למשתמש."""
    from src.content.runner import run_content
    run = run or run_content
    now = now or datetime.now()
    product = fetch_product(text, source, session)
    short = source.generate_link(product)
    if short:
        product.affiliate_url = short
    note = recently_posted_note(db_path, product, config.get("content") or {}, now)
    log.info("מוצר לפי בקשה: %s (עמלה %.1f%%)", product.id, product.commission_rate or 0)
    drafts = run([product], config, db_path, output_dir, credentials, send=True, now=now,
                 link_tagger=link_tagger, requested=True)
    if not drafts:
        raise OnDemandError("לא נוצרה טיוטה (פרטים בלוג)")
    return (f"✅ טיוטה נוצרה ל-{product.id} · עמלה {product.commission_rate:g}% · "
            f"נשלחה לאישור{note}")

