"""אתר הקטלוג "Shopping time": הרחבה של דף הלינק בביו לאתר סטטי מלא (GitHub Pages).

כבוי כברירת מחדל (bio.catalog.enabled / catalog_enabled ב-add-on). כשהוא פעיל, update_bio_page
בונה ודוחף את כל האתר במקום הדף הבודד:
  index.html        - דף הבית: המוצרים האחרונים, סינון לפי נישה וקטגוריה וחיפוש (JS קטן, בצד הלקוח)
  p/<slug>.html     - דף לכל מוצר: וידאו/תמונות, מחיר, "למה נועה בחרה", כפתור קנייה וגילוי נאות
  favorites.html    - "המועדפים שלי": המוצרים שסומנו ב-❤️ (נשמרים ב-localStorage בלבד)
  assets/catalog.css, assets/catalog.js
  sitemap.xml       - רק כשיש site_url (sitemap צריך כתובות מלאות)
  privacy.html ...  - הדפים המשפטיים, עם סעיף על localStorage (בלי cookies מעקב)

האתר מתעדכן אחרי כל פרסום (אותו updater של דף הביו). מוצר שהמחיר הנוכחי שלו (מהריצה היומית,
טבלת products) רחוק מהמחיר בזמן הפרסום ביותר מ-price_change_pct אחוז מסומן "ייתכן שהמחיר השתנה".
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

CATALOG_DEFAULTS = {
    "enabled": False,
    "max_items": 60,
    "title": "Shopping time",
    "subtitle": "המציאות של נועה לבית ולמטבח",
    "persona": "נועה",
    "telegram_url": "https://t.me/shoppingtime_il",
    "telegram_label": "✈️ לערוץ הטלגרם",
    "whatsapp_url": "",               # ריק = הכפתור מוסתר
    "whatsapp_label": "💬 לערוץ הוואטסאפ",
    "price_change_pct": 20,           # שינוי מחיר (באחוזים) שמעליו מסמנים "ייתכן שהמחיר השתנה"
    "category_labels": {},            # דורס את CATEGORY_LABELS
}

# שמות הקטגוריות לסינון באתר (רבים, קצר)
CATEGORY_LABELS = {
    "kitchen_tools": "כלי מטבח", "cookware": "כלי בישול", "bakeware": "אפייה", "coffee_tea": "קפה ותה",
    "kitchen_storage": "אחסון למטבח", "kitchen_appliances": "מכשירי חשמל", "cleaning": "ניקיון",
    "home_organization": "ארגון ואחסון", "bathroom": "אמבטיה", "laundry": "כביסה", "lighting": "תאורה",
    "home_gadgets": "גאדג'טים לבית",
}

_HTTPS = re.compile(r"^https://\S+$")


def catalog_settings(bio_cfg: dict, config: dict | None = None, options: dict | None = None) -> dict:
    """bio.catalog מ-settings.yaml; מעליו options של ה-add-on:
    catalog_enabled, catalog_whatsapp_url, ו-telegram_channel_url (אותו ערוץ של הפוסטים)."""
    result = {**CATALOG_DEFAULTS, **(bio_cfg.get("catalog") or {})}
    options = options or {}
    from src.publish.channel import channel_settings
    channel_url = channel_settings(config or {}, options)["url"]
    if channel_url:
        result["telegram_url"] = channel_url
    if options.get("catalog_enabled") is not None:
        result["enabled"] = bool(options["catalog_enabled"])
    if str(options.get("catalog_whatsapp_url") or "").strip():
        result["whatsapp_url"] = str(options["catalog_whatsapp_url"]).strip()
    result["enabled"] = bool(result["enabled"])
    for key in ("telegram_url", "whatsapp_url"):
        url = str(result.get(key) or "").strip()
        result[key] = url if _HTTPS.match(url) else ""   # רק https - בלי javascript: ודומיו
    return result


# ---------- הנתונים ----------

_NOT_WHY = re.compile(r"(#|https?://|לינק|בביו|בתגובה|קישור)")
_SENTENCE = re.compile(r"(?<=[.!?…])\s+")


def why_text(data: dict) -> str:
    """"למה נועה בחרה": why (אם הכותב סיפק), אחרת הקריינות של נועה, אחרת הפוסט לפייסבוק -
    בלי משפטים על הלינק, בלי האשטגים ובלי שורת הגילוי (הגילוי מופיע בדף בנפרד)."""
    text = str(data.get("why") or data.get("voiceover") or data.get("facebook_post") or "")
    kept = []
    for line in text.splitlines():
        for sentence in _SENTENCE.split(line.strip()):
            if sentence and not _NOT_WHY.search(sentence):
                kept.append(sentence)
    return " ".join(kept).strip()


def facts(data: dict, store: str) -> list[str]:
    """עובדות קצרות מהחנות (הזמנות, פידבק) לצד הטקסט של נועה."""
    out = []
    orders = int(data.get("orders") or 0)
    if orders >= 100:
        rounded = orders // 1000 * 1000 if orders >= 1000 else orders // 100 * 100
        out.append(f"{rounded:,}+ הזמנות בחודש האחרון ב-{store}")
    rate = data.get("positive_rate")
    if rate:
        out.append(f"{float(rate):g}% פידבק חיובי")
    return out


def current_prices(db_path: Path) -> dict[tuple[str, str], float]:
    """(source, id) -> המחיר האחרון שנראה בריצה היומית (טבלת products). ריק כשאין טבלה."""
    if not db_path.exists():
        return {}
    with sqlite3.connect(db_path) as conn:
        try:
            rows = conn.execute("SELECT source, id, price FROM products WHERE price IS NOT NULL").fetchall()
        except sqlite3.OperationalError:
            return {}
    return {(str(s), str(i)): float(p) for s, i, p in rows}


def price_changed(published: float | None, current: float | None, pct: float) -> bool:
    """True כשהמחיר הנוכחי רחוק מהמחיר בזמן הפרסום ביותר מ-pct אחוז (לשני הכיוונים)."""
    if not published or not current or published <= 0 or pct <= 0:
        return False
    return abs(current - published) / published * 100 >= pct


def catalog_items(db_path: Path, cfg: dict, niches: dict | None = None) -> list[dict]:
    """המוצרים שפורסמו (החדשים קודם), עם כל מה שהאתר צריך: מדיה, קטגוריה, נישה,
    "למה נועה בחרה", לינק לריל וסימון שינוי מחיר."""
    from src.content.writer import STORE_NAMES
    from src.publish.bio_page import published_items, product_slug
    labels = {**CATEGORY_LABELS, **(cfg.get("category_labels") or {})}
    prices = current_prices(db_path)
    pct = float(cfg.get("price_change_pct") or 0)
    items = []
    for item in published_items(db_path, int(cfg.get("max_items") or CATALOG_DEFAULTS["max_items"]),
                                raw=True):
        data, row = item.pop("_data", {}), item.pop("_row", {})
        store = STORE_NAMES.get(item["source"], item["source"])
        images = []
        for url in [data.get("image_url"), *(data.get("image_urls") or [])]:
            if isinstance(url, str) and url.startswith("https://") and url not in images:
                images.append(url)
        video = str(data.get("video_url") or "")
        category = item.get("category") or ""
        item.update({
            "slug": product_slug(item),
            "store": store,
            "images": images,
            "image": images[0] if images else "",
            "video": video if video.startswith("https://") else "",
            "category_label": labels.get(category, ""),
            "niche": (niches or {}).get(category, ""),
            "why": why_text(data),
            "facts": facts(data, store),
            "reel_url": str(row.get("ig_url") or row.get("fb_url") or ""),
            "price_changed": price_changed(data.get("price_usd"),
                                           prices.get((item["source"], str(item["product_id"]))), pct),
        })
        if not item["reel_url"].startswith("https://"):
            item["reel_url"] = ""
        items.append(item)
    return items

