"""אתר הקטלוג "Shopping time": הרחבה של דף הלינק בביו לאתר סטטי מלא (GitHub Pages).

כבוי כברירת מחדל (bio.catalog.enabled / catalog_enabled ב-add-on). כשהוא פעיל, update_bio_page
בונה ודוחף את כל האתר במקום הדף הבודד:
  index.html        - דף הבית: המוצרים האחרונים, סינון לפי נישה וקטגוריה וחיפוש (JS קטן, בצד הלקוח)
  p/<slug>.html     - דף לכל מוצר: וידאו/תמונות, מחיר, "למה נועה בחרה", כפתור קנייה וגילוי נאות
  favorites.html    - "המועדפים שלי": המוצרים שסומנו ב-❤️ (נשמרים ב-localStorage בלבד)
  assets/catalog.css, assets/catalog.js
  sitemap.xml       - רק כשיש site_url (sitemap צריך כתובות מלאות), עם lastmod לכל דף
  robots.txt        - הכול פתוח לסריקה (גם לסורקי AI, בשמם), עם הפניה ל-sitemap
  llms.txt          - תיאור האתר למודלי שפה: מה זה, גילוי נאות, הדפים הראשיים והמוצרים המובילים
  CNAME             - הדומיין שלנו (מתוך site_url) ל-GitHub Pages, בשורש ה-repo. נכתב ב-update_bio_page, לא נמחק
  privacy.html ...  - הדפים המשפטיים, עם סעיף על localStorage (בלי cookies מעקב)
  accessibility.html - הצהרת נגישות (ת"י 5568 / WCAG AA ככל שאפשר באתר סטטי), קישור בתחתית כל דף

נגישות: alt בעברית לכל תמונה, ניגודיות AA (הצבעים ב-PALETTE, נבדקים בטסט), focus נראה, דילוג לתוכן,
כותרות בהיררכיה, aria-label לכפתורים, תוויות לחיפוש ולסינון.
ניווט: כרטיס מוצר (תמונה, שם, מחיר) מוביל לדף המוצר באתר. רק "לקנייה ב-..." יוצא לחנות
(לשונית חדשה, rel="noopener sponsored nofollow"). בדף המוצר: "חזרה לכל המציאות" למעלה,
ו"עוד מציאות שאולי תאהבו" - 4 מאותה קטגוריה / נישה.

האתר מתעדכן אחרי כל פרסום (אותו updater של דף הביו). מוצר שהמחיר הנוכחי שלו (מהריצה היומית,
טבלת products) רחוק מהמחיר בזמן הפרסום ביותר מ-price_change_pct אחוז מסומן "ייתכן שהמחיר השתנה".
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from datetime import datetime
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
    "home_gadgets": "גאדג'טים לבית", "building_blocks": "קוביות בנייה",
}

_HTTPS = re.compile(r"^https://\S+$")

# צבעי המיתוג אחרי התאמה לניגודיות AA (4.5:1 לטקסט, 3:1 לגבולות של שדות). הכתום המקורי (#ff7a45)
# עם טקסט לבן היה 2.6:1, והירוק של וואטסאפ 2:1. tests/test_accessibility.py בודק את כל הזוגות.
PALETTE = {
    "text": "#2b1d16",          # טקסט רגיל
    "muted": "#6e4f40",         # טקסט משני
    "accent": "#a8380b",        # טקסט מודגש (מחיר, קישורים, כותרות) על לבן / אפרסק
    "accent_bg": "#b93a0d",     # רקע לכפתורים עם טקסט לבן (לקנייה, נישה נבחרת)
    "telegram_bg": "#1b6f9e",
    "whatsapp_bg": "#0e7a3a",
    "warn": "#8a4b00", "warn_bg": "#fff1c2",
    "field_border": "#8c6a58",  # גבול שדה החיפוש / הרשימה (3:1)
    "focus": "#1b4fd8",
    "white": "#ffffff", "page_top": "#fff4ec", "page_bottom": "#ffe1cc", "soft": "#fff7f1",
}
# (צבע, רקע, יחס מינימלי, מה)
CONTRAST_PAIRS = [
    ("text", "page_bottom", 4.5, "טקסט על הרקע"),
    ("muted", "page_bottom", 4.5, "טקסט משני על הרקע"),
    ("muted", "white", 4.5, "קטגוריה בכרטיס"),
    ("accent", "white", 4.5, "מחיר / קישור על לבן"),
    ("accent", "page_bottom", 4.5, "קישור בתחתית"),
    ("accent", "soft", 4.5, "כותרת 'למה נועה בחרה'"),
    ("white", "accent_bg", 4.5, "כפתור לקנייה"),
    ("white", "telegram_bg", 4.5, "כפתור טלגרם"),
    ("white", "whatsapp_bg", 4.5, "כפתור וואטסאפ"),
    ("warn", "warn_bg", 4.5, "אזהרת מחיר"),
    ("field_border", "white", 3.0, "גבול שדה"),
    ("focus", "white", 3.0, "מסגרת focus על לבן"),
    ("focus", "page_bottom", 3.0, "מסגרת focus על הרקע"),
]


def contrast(fg: str, bg: str) -> float:
    """יחס ניגודיות לפי WCAG 2.x."""
    def lum(color: str) -> float:
        color = color.lstrip("#")
        channels = [int(color[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]
    hi, lo = sorted((lum(fg), lum(bg)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)

NEW_TAB = "נפתח בלשונית חדשה"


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
    "למה נועה בחרה", לינק לריל וסימון שינוי מחיר. רק מוצרים שהעמלה שלהם אומתה."""
    from src.content.writer import STORE_NAMES
    from src.publish.bio_page import published_items, product_slug
    labels = {**CATEGORY_LABELS, **(cfg.get("category_labels") or {})}
    prices = current_prices(db_path)
    pct = float(cfg.get("price_change_pct") or 0)
    from src.publish import catalog_status
    status, verified = catalog_status.statuses(db_path), catalog_status.verified_products(db_path)
    limit = int(cfg.get("max_items") or CATALOG_DEFAULTS["max_items"])
    items = []
    for item in published_items(db_path, limit * 4, raw=True):
        data, row = item.pop("_data", {}), item.pop("_row", {})
        # רק עמלה מאומתת; לא מוסתר, לא נכשל באימות ולא פוסט שנמחק (src/publish/catalog_status.py)
        key = (item["source"], str(item["product_id"]))
        if not catalog_status.visible(*key, data, status.get(key), verified):
            continue
        if len(items) >= limit:
            break
        store = STORE_NAMES.get(item["source"], item["source"])
        images = []
        for url in [data.get("image_url"), *(data.get("image_urls") or [])]:
            if isinstance(url, str) and url.startswith("https://") and url not in images:
                images.append(url)
        from src.content.seller_video import public_url   # internalPullVideo לא נגיש לגולשים
        video = public_url(str(data.get("video_url") or ""))
        category = item.get("category") or ""
        item.update({
            "slug": product_slug(item),
            "store": store,
            "images": images,
            "image": images[0] if images else "",
            "video": video if video.startswith("https://") else "",
            "category_label": labels.get(category, ""),
            "niche": (niches or {}).get(category, ""),
            "title": str(data.get("title") or ""),   # השם בחנות - למפרט (src/publish/product_facts.py)
            "orders": int(data.get("orders") or 0),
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



# ---------- נכסים משותפים (CSS + JS) ----------

CSS = ("""
*{box-sizing:border-box;margin:0;padding:0}
[hidden]{display:none!important}
body{font-family:"Heebo","Assistant","Rubik",system-ui,-apple-system,"Segoe UI",Arial,sans-serif;
background:linear-gradient(180deg,%(page_top)s 0%%,%(page_bottom)s 100%%);color:%(text)s;min-height:100vh}
a{color:inherit}
.sr{position:absolute!important;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.skip{position:absolute;top:-100px;right:12px;z-index:10;background:%(white)s;color:%(text)s;padding:10px 16px;
border-radius:10px;font-weight:700;text-decoration:none}
.skip:focus{top:12px}
a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,video:focus-visible,
[tabindex]:focus-visible{outline:3px solid %(focus)s;outline-offset:2px;border-radius:6px}
.wrap{max-width:960px;margin:0 auto;padding:24px 14px 40px}
header{text-align:center;margin-bottom:18px}
.logo{width:88px;height:88px;border-radius:50%%;margin:0 auto 10px;display:flex;align-items:center;
justify-content:center;background:%(accent_bg)s;color:%(white)s;font-size:40px;box-shadow:0 6px 18px rgba(185,58,13,.3);
overflow:hidden;text-decoration:none}
.logo img{width:100%%;height:100%%;object-fit:cover}
h1{font-size:28px;font-weight:800}
.sub{font-size:15px;color:%(muted)s;margin-top:4px}
.top{margin-top:10px;font-weight:700}
.top a{color:%(accent)s;text-decoration:underline}
.join{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:12px}
.join a{display:inline-flex;align-items:center;gap:6px;color:%(white)s;text-decoration:none;font-weight:700;
font-size:15px;padding:9px 16px;border-radius:999px}
.join .tg{background:%(telegram_bg)s}.join .wa{background:%(whatsapp_bg)s}
.ext{vertical-align:-2px;flex:none}
.controls{display:flex;flex-direction:column;gap:10px;margin-bottom:16px}
.controls input,.controls select{font:inherit;font-size:16px;padding:10px 14px;border-radius:12px;
border:1px solid %(field_border)s;background:%(white)s;color:inherit;width:100%%}
.chips{display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
.chips button{font:inherit;background:%(white)s;border:1px solid %(field_border)s;border-radius:999px;padding:7px 16px;
font-weight:700;font-size:15px;cursor:pointer;color:inherit}
.chips button[aria-pressed=true]{background:%(accent_bg)s;border-color:%(accent_bg)s;color:%(white)s}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
.card{position:relative;background:%(white)s;border-radius:18px;overflow:hidden;box-shadow:0 3px 12px rgba(80,40,20,.10);
display:flex;flex-direction:column}
.card img{width:100%%;aspect-ratio:1/1;object-fit:cover;background:#f3e6dc;display:block}
.open{text-decoration:none;display:flex;flex-direction:column;flex:1;color:inherit}
.info{padding:10px 10px 12px;display:flex;flex-direction:column;gap:6px;flex:1}
.info.act{flex:0;padding-top:0}
.name{font-size:15px;font-weight:700;line-height:1.3}
.open:hover .name{text-decoration:underline}
.cat{font-size:12px;color:%(muted)s}
.price{font-size:18px;font-weight:800;color:%(accent)s}
.warn{font-size:12px;font-weight:700;color:%(warn)s;background:%(warn_bg)s;border-radius:8px;padding:3px 8px;
align-self:flex-start}
.buy{margin-top:auto;display:flex;align-items:center;justify-content:center;gap:6px;text-align:center;
background:%(accent_bg)s;color:%(white)s;text-decoration:none;font-weight:800;font-size:15px;padding:10px 8px;
border-radius:12px}
.buy:active{transform:scale(.98)}
.fav{position:absolute;top:8px;left:8px;width:44px;height:44px;border-radius:50%%;border:0;background:%(white)s;
font-size:20px;line-height:44px;cursor:pointer;box-shadow:0 2px 8px rgba(80,40,20,.18)}
.empty{text-align:center;color:%(muted)s;padding:40px 0}
.page{position:relative;background:%(white)s;border-radius:22px;overflow:hidden;box-shadow:0 3px 12px rgba(80,40,20,.10);
max-width:560px;margin:0 auto}
.media video{width:100%%;display:block;background:#000;max-height:80vh}
.gallery{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;gap:4px;background:#f3e6dc}
.gallery img{flex:0 0 100%%;width:100%%;aspect-ratio:1/1;object-fit:cover;scroll-snap-align:center}
.page .info{padding:16px;gap:10px}
.page .name{font-size:22px}.page .price{font-size:26px}
.why{background:%(soft)s;border-radius:14px;padding:12px 14px;line-height:1.7}
.why h2{font-size:17px;color:%(accent)s;margin-bottom:4px}
.why ul{padding-inline-start:20px;margin-top:6px}
.details dt{font-weight:700;margin-top:6px}
.reel,.share,.back{display:block;text-align:center;margin-top:12px;font-weight:700;text-decoration:none}
.reel{color:%(accent)s}.back{color:%(muted)s}
.top-back{display:inline-block;margin-top:6px;color:%(accent)s;text-decoration:underline}
.share{background:%(whatsapp_bg)s;color:%(white)s;border-radius:12px;padding:10px 8px;max-width:560px;margin:12px auto 0}
.more{margin-top:24px}
.more h2{font-size:20px;font-weight:800;text-align:center;margin-bottom:12px}
.more .name{font-size:15px}
footer{margin-top:28px;font-size:13px;line-height:1.7;color:%(muted)s;text-align:center}
footer a{color:%(accent)s}
.doc{background:%(white)s;border-radius:18px;box-shadow:0 3px 12px rgba(80,40,20,.10);padding:20px 18px;
line-height:1.7;font-size:15px;max-width:720px;margin:0 auto}
.doc h2{font-size:18px;font-weight:800;margin:18px 0 6px;color:%(accent)s}
.doc h2:first-child{margin-top:0}
.doc p,.doc li{margin-bottom:6px}
.doc ul{padding-inline-start:20px}
.doc a{color:%(accent)s}
@media (min-width:640px){.grid{grid-template-columns:repeat(3,1fr);gap:16px}h1{font-size:32px}
.controls{flex-direction:row;flex-wrap:wrap;align-items:center}.controls input{flex:2}.controls select{flex:1}}
@media (min-width:900px){.grid{grid-template-columns:repeat(4,1fr)}}
@media (prefers-reduced-motion:reduce){*{scroll-behavior:auto!important;transition:none!important}
.buy:active{transform:none}}
""" % PALETTE).strip() + "\n"

# JS קטן: חיפוש וסינון בצד הלקוח, ומועדפים ב-localStorage (בתוך try/catch: מצב פרטי / חסום = בלי שמירה).
# בלי cookies, בלי בקשות רשת ובלי ספריות. בלי JS: כל המוצרים מוצגים, בלי סינון ובלי ❤️.
JS = r"""(function () {
  "use strict";
  var KEY = "shoppingtime_favs";
  function load() {
    try {
      var list = JSON.parse(window.localStorage.getItem(KEY) || "[]");
      return Array.isArray(list) ? list.filter(function (s) { return typeof s === "string"; }) : [];
    } catch (e) { return []; }
  }
  function save(list) {
    try { window.localStorage.setItem(KEY, JSON.stringify(list)); return true; } catch (e) { return false; }
  }
  var favs = load();
  var page = document.body.getAttribute("data-page") || "";
  function all(sel) { return Array.prototype.slice.call(document.querySelectorAll(sel)); }
  function isFav(slug) { return favs.indexOf(slug) !== -1; }

  function paint() {
    all(".fav").forEach(function (btn) {
      var on = isFav(btn.getAttribute("data-slug"));
      btn.hidden = false;
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.setAttribute("aria-label", on ? "הסרה מהמועדפים" : "שמירה במועדפים");
      btn.textContent = on ? "❤️" : "🤍";
    });
    if (page === "favorites") {
      var shown = 0;
      all(".card").forEach(function (card) {
        var on = isFav(card.getAttribute("data-slug"));
        card.hidden = !on;
        if (on) { shown += 1; }
      });
      var none = document.getElementById("none");
      if (none) { none.hidden = shown > 0; }
    }
  }

  document.addEventListener("click", function (ev) {
    var btn = ev.target.closest ? ev.target.closest(".fav") : null;
    if (!btn) { return; }
    ev.preventDefault();
    var slug = btn.getAttribute("data-slug");
    if (isFav(slug)) { favs.splice(favs.indexOf(slug), 1); } else { favs.unshift(slug); }
    save(favs);
    paint();
  });

  function norm(s) { return (s || "").toLowerCase().replace(/\s+/g, " ").trim(); }
  function setupFilters() {
    var box = document.querySelector(".controls");
    if (!box) { return; }
    box.hidden = false;
    var q = document.getElementById("q");
    var cat = document.getElementById("cat");
    var niche = "";
    var chips = all(".chips button");
    function apply() {
      var words = norm(q ? q.value : "").split(" ").filter(Boolean);
      var shown = 0;
      all(".card").forEach(function (card) {
        var text = card.getAttribute("data-q") || "";
        var ok = (!niche || card.getAttribute("data-niche") === niche) &&
          (!cat || !cat.value || card.getAttribute("data-cat") === cat.value) &&
          words.every(function (w) { return text.indexOf(w) !== -1; });
        card.hidden = !ok;
        if (ok) { shown += 1; }
      });
      var none = document.getElementById("none");
      if (none) { none.hidden = shown > 0; }
    }
    chips.forEach(function (chip) {
      chip.addEventListener("click", function () {
        niche = chip.getAttribute("data-niche") || "";
        chips.forEach(function (c) { c.setAttribute("aria-pressed", c === chip ? "true" : "false"); });
        apply();
      });
    });
    if (q) { q.addEventListener("input", apply); }
    if (cat) { cat.addEventListener("change", apply); }
    apply();
  }

  paint();
  if (page === "home") { setupFilters(); }
})();
"""


# ---------- HTML ----------

PRODUCTS_DIR = "p"
CSS_PATH, JS_PATH = "assets/catalog.css", "assets/catalog.js"


def _esc(value) -> str:
    return html.escape(str(value or ""))


_NUMBER = re.compile(r"₪?\d[\d,.]*[%+]?")


def _bidi(text) -> str:
    """escape, ומספרים (₪25, 15,000+, 98%) בתוך <bdi> - אחרת בעמוד RTL ה-+ וה-% קופצים לצד השני."""
    return _NUMBER.sub(lambda m: f"<bdi>{m.group(0)}</bdi>", _esc(text))


def _price(item: dict) -> str:
    return f"₪{item['price_ils']}" if item.get("price_ils") else ""


def product_path(item: dict) -> str:
    return f"{PRODUCTS_DIR}/{item['slug']}.html"


def _fav_button(item: dict) -> str:
    # מוסתר עד שה-JS נטען (בלי JS אין מועדפים)
    return (f'<button class="fav" type="button" data-slug="{_esc(item["slug"])}" aria-pressed="false" '
            'aria-label="שמירה במועדפים" hidden>🤍</button>')


def _ext_icon() -> str:
    """אייקון קטן "נפתח בלשונית חדשה" (מוסתר מקורא מסך - הטקסט ב-aria-label)."""
    return ('<svg class="ext" aria-hidden="true" focusable="false" viewBox="0 0 16 16" width="14" height="14">'
            '<path d="M9 2h5v5M14 2 7 9M12 9v4a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h4" '
            'fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" '
            'stroke-linejoin="round"/></svg>')


def _buy_button(item: dict) -> str:
    """הקישור היחיד שיוצא לחנות: לשונית חדשה, קישור שותפים."""
    store = _esc(item.get("store") or "AliExpress")
    label = f"לקנייה ב-{store} ({NEW_TAB}, קישור שותפים)"
    return (f'<a class="buy" href="{_esc(item["link"])}" target="_blank" rel="noopener sponsored nofollow" '
            f'aria-label="{label}">לקנייה ב-<bdi>{store}</bdi> {_ext_icon()}</a>')


def _warn(item: dict) -> str:
    return '<div class="warn">ייתכן שהמחיר השתנה</div>' if item.get("price_changed") else ""


def card_html(item: dict, up: str = "", level: int = 2) -> str:
    """כרטיס מוצר בדף הבית, במועדפים וב"עוד מציאות". data-* לחיפוש ולסינון בצד הלקוח.
    תמונה, שם ומחיר = קישור אחד לדף המוצר באתר; רק כפתור הקנייה יוצא לחנות.
    level = רמת הכותרת של שם המוצר (h2 בדף הבית, h3 מתחת לכותרת "עוד מציאות")."""
    page = up + product_path(item)
    image = (f'<img src="{_esc(item["image"])}" alt="{_esc(item["name"])}" loading="lazy" decoding="async">'
             if item.get("image") else "")
    search = " ".join(str(x) for x in (item.get("name"), item.get("category_label")) if x).lower()
    price = _price(item)
    tag = f"h{level}"
    return (
        f'<article class="card" data-slug="{_esc(item["slug"])}" data-niche="{_esc(item.get("niche"))}" '
        f'data-cat="{_esc(item.get("category"))}" data-q="{_esc(search)}">'
        f'<a class="open" href="{_esc(page)}">{image}<span class="info">'
        f'<{tag} class="name">{_esc(item["name"])}</{tag}>'
        + (f'<span class="cat">{_esc(item["category_label"])}</span>' if item.get("category_label") else "")
        + (f'<span class="price">{_bidi(price)}</span>' if price else "")
        + f'</span></a>{_fav_button(item)}<div class="info act">{_warn(item)}{_buy_button(item)}</div></article>')


def _controls(items: list[dict], cfg: dict) -> str:
    """חיפוש, נישה (כפתורים, רק כשיש 2+) וקטגוריה (רשימה, רק כשיש 2+). מוסתר עד שה-JS נטען."""
    niches, cats = [], []
    for item in items:
        if item.get("niche") and item["niche"] not in niches:
            niches.append(item["niche"])
        if item.get("category") and item.get("category_label") and \
                item["category"] not in [c for c, _ in cats]:
            cats.append((item["category"], item["category_label"]))
    from src.publish.bio_page import BIO_DEFAULTS
    labels = {**BIO_DEFAULTS["niche_labels"], **(cfg.get("niche_labels") or {})}
    out = '<div class="controls" hidden>'
    out += ('<label class="sr" for="q">חיפוש מוצר</label>'
            '<input type="search" id="q" placeholder="חיפוש מוצר…" autocomplete="off">')
    if len(niches) > 1:
        out += ('<div class="chips" role="group" aria-label="סינון לפי נישה">'
                '<button type="button" data-niche="" aria-pressed="true">הכול</button>'
                + "".join(f'<button type="button" data-niche="{_esc(n)}" aria-pressed="false">'
                          f'{_esc(labels.get(n, n))}</button>' for n in niches) + "</div>")
    if len(cats) > 1:
        out += ('<label class="sr" for="cat">סינון לפי קטגוריה</label>'
                '<select id="cat"><option value="">כל הקטגוריות</option>'
                + "".join(f'<option value="{_esc(c)}">{_esc(label)}</option>'
                          for c, label in sorted(cats, key=lambda c: c[1])) + "</select>")
    return out + "</div>"


def _logo(cfg: dict, up: str = "") -> str:
    from src.publish.bio_page import logo_src
    inner = (f'<img src="{_esc(logo_src(cfg, up))}" alt="{_esc(_cat(cfg)["title"])}">'
             if cfg.get("logo_url") else "🛍️")
    if inner == "🛍️":   # בלי תמונה: תיאור לקורא מסך במקום האימוג'י
        return (f'<a class="logo" href="{up}index.html" aria-label="{_esc(_cat(cfg)["title"])} - דף הבית">'
                '<span aria-hidden="true">🛍️</span></a>')
    return f'<a class="logo" href="{up}index.html">{inner}</a>'


def join_buttons(cfg: dict) -> str:
    """הצטרפות: ערוץ הטלגרם (ברירת מחדל t.me/shoppingtime_il) וערוץ הוואטסאפ (מההגדרות, מוסתר כשריק).
    רק לינקים https. בלי ניוזלטר ובלי טפסים."""
    cat = _cat(cfg)
    links = []
    for key, css in (("telegram", "tg"), ("whatsapp", "wa")):
        url = str(cat.get(f"{key}_url") or "").strip()
        if _HTTPS.match(url):
            name = "הטלגרם" if key == "telegram" else "הוואטסאפ"
            links.append(f'<a class="{css}" href="{_esc(url)}" target="_blank" rel="noopener" '
                         f'aria-label="הצטרפות לערוץ {name} ({NEW_TAB})">'
                         f'{_esc(cat.get(f"{key}_label") or CATALOG_DEFAULTS[f"{key}_label"])} {_ext_icon()}</a>')
    return f'<nav class="join" aria-label="הצטרפות">{"".join(links)}</nav>' if links else ""


def _cat(cfg: dict) -> dict:
    return {**CATALOG_DEFAULTS, **(cfg.get("catalog") or {})}


def _footer(items: list[dict], cfg: dict, depth: int = 0) -> str:
    from src.publish.bio_page import _disclosure, footer_links
    up = "../" * depth
    return (f'<footer>{_disclosure(items)}<br><a href="{up}favorites.html">❤️ המועדפים שלי</a>'
            f' · <a href="{up}{ACCESSIBILITY_PATH}">הצהרת נגישות</a>'
            f'{footer_links({**cfg, "_depth": depth})}</footer>')


def og_head(cfg: dict, title: str, description: str, image: str, path: str = "",
            meta_description: str = "") -> str:
    """Open Graph + description + canonical + favicon לכל דף. og:url ו-canonical רק כשיש site_url (https).
    בלי תמונת מוצר - הלוגו (גרסת 1080). meta_description = תיאור למנועי חיפוש, כשהוא שונה מתיאור השיתוף."""
    from src.publish.bio_page import _og_tags, _page_url, favicon, logo_og
    url = _page_url(cfg, path)
    image = image or logo_og(cfg)
    head = favicon(cfg, "../" * path.count("/"))
    meta = meta_description or description
    head += f'<meta name="description" content="{_esc(meta)}">\n' if meta else ""
    head += _og_tags(title, description, image if image.startswith("https://") else "", url)
    if url:
        head += f'<link rel="canonical" href="{_esc(url)}">\n'
    return head


def _short(text: str, limit: int = 150) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + "…"


def _page(title: str, body: str, page: str, depth: int = 0, head: str = "", robots: str = "") -> str:
    up = "../" * depth
    return (
        '<!DOCTYPE html>\n<html lang="he" dir="rtl">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{_esc(title)}</title>\n'
        + (f'<meta name="robots" content="{robots}">\n' if robots else "")
        + f'{head}<meta name="theme-color" content="#ff7a45">\n'
        f'<link rel="stylesheet" href="{up}{CSS_PATH}">\n'
        f'<script src="{up}{JS_PATH}" defer></script>\n'
        f'</head>\n<body data-page="{page}">\n<a class="skip" href="#main">דילוג לתוכן</a>\n'
        f'<div class="wrap">\n{body}\n</div>\n</body>\n</html>\n')


def google_verification(cfg: dict) -> str:
    """תגית האימות של Google Search Console (seo.google_verification ב-settings.yaml). ריק = בלי תגית."""
    token = str((cfg.get("seo") or {}).get("google_verification") or "").strip()
    return f'<meta name="google-site-verification" content="{_esc(token)}" />\n' if token else ""


def set_seo_names(items: list[dict]) -> None:
    """שם ייחודי לכל מוצר ל-title ולתיאור: כששני מוצרים נקראים אותו דבר, מוסיפים את מספר המוצר."""
    names = [item["name"] for item in items]
    for item in items:
        item["seo_name"] = (f'{item["name"]} (מוצר {item["product_id"]})' if names.count(item["name"]) > 1
                            else item["name"])


def product_description(item: dict, cfg: dict) -> str:
    """meta description בעברית לדף מוצר: שם, מחיר ו"למה נועה בחרה" (או משפט כללי)."""
    price = _price(item)
    name = item.get("seo_name") or item["name"]
    why = item.get("why") or (f'מציאה שבחרה {_cat(cfg)["persona"]}, עם תמונות, פרטים '
                              f'וקישור לקנייה ב-{item.get("store") or "AliExpress"}.')
    return _short(f"{name} ב-{price}. {why}" if price else f"{name}. {why}", 160)


def _json_ld(data: dict) -> str:
    """תגית JSON-LD. התווים < > & מקודדים, כדי ששום טקסט לא יוכל לסגור את תגית ה-script."""
    text = json.dumps(data, ensure_ascii=False)
    for char in "<>&":
        text = text.replace(char, f"\\u{ord(char):04x}")
    return f'<script type="application/ld+json">{text}</script>\n'


def organization_json_ld(cfg: dict) -> str:
    """Organization (schema.org) לדף הבית: שם, כתובת, לוגו ו-sameAs - הפרופילים מ-social ב-settings.yaml.
    רק לינקים https; שדה ריק לא נכנס."""
    from src.publish.bio_page import _page_url, logo_og
    cat = _cat(cfg)
    data = {"@context": "https://schema.org", "@type": "Organization", "name": cat["title"],
            "description": cat["subtitle"]}
    if _page_url(cfg):
        data["url"] = _page_url(cfg)
    if logo_og(cfg):
        data["logo"] = logo_og(cfg)
    social = cfg.get("social") or {}
    links = [str(social.get(name) or "").strip() for name in ("instagram", "facebook", "telegram")]
    links = [url for url in links if _HTTPS.match(url)]
    if links:
        data["sameAs"] = links
    return _json_ld(data)


def product_json_ld(item: dict, cfg: dict) -> str:
    """Product (schema.org): רק נתונים שמופיעים בדף - שם, תמונות ומחיר בש"ח. בלי דירוגים וביקורות.
    בלי מחיר אין offers."""
    from src.publish.bio_page import _page_url
    url = _page_url(cfg, product_path(item))
    data = {"@context": "https://schema.org", "@type": "Product", "name": item["name"]}
    images = item.get("images") or ([item["image"]] if item.get("image") else [])
    if images:
        data["image"] = images
    if url:
        data["url"] = url
    if item.get("price_ils"):
        data["offers"] = {"@type": "Offer", "price": str(item["price_ils"]), "priceCurrency": "ILS"}
        if url:
            data["offers"]["url"] = url
    return _json_ld(data)


def build_home(items: list[dict], cfg: dict, now: datetime | None = None) -> str:
    """דף הבית: המוצרים האחרונים, חיפוש וסינון (JS), ❤️ ולינק למועדפים."""
    cat = _cat(cfg)
    cards = "".join(card_html(item) for item in items)
    main = (f'<main id="main">{_controls(items, cfg)}<h2 class="sr">המוצרים</h2><div class="grid">{cards}</div>'
            '<p class="empty" id="none" role="status" hidden>לא מצאנו מוצר כזה. אולי מילה אחרת? 🙂</p></main>'
            ) if items else '<main id="main"><p class="empty">המציאות הראשונות בדרך 🙂</p></main>'
    updated = f" · עודכן {now.strftime('%d.%m.%Y')}" if now else ""
    header = (f'<header>{_logo(cfg)}<h1>{_esc(cat["title"])}</h1><p class="sub">{_esc(cat["subtitle"])}</p>'
              f'{join_buttons(cfg)}<nav class="top"><a href="favorites.html">❤️ המועדפים שלי</a></nav></header>')
    footer = _footer(items, cfg).replace("</footer>", f"{updated}</footer>", 1)
    head = google_verification(cfg)
    head += og_head(cfg, cat["title"], cat["subtitle"], items[0].get("image", "") if items else "")
    head += organization_json_ld(cfg)
    return _page(f'{cat["title"]} · {cat["subtitle"]}', f"{header}\n{main}\n{footer}", "home", head=head)


def related_items(item: dict, items: list[dict], count: int = 4) -> list[dict]:
    """"עוד מציאות שאולי תאהבו": קודם מאותה קטגוריה, אחר כך מאותה נישה (החדשים קודם)."""
    others = [i for i in items if i["slug"] != item["slug"]]
    same_cat = [i for i in others if item.get("category") and i.get("category") == item["category"]]
    same_niche = [i for i in others if item.get("niche") and i.get("niche") == item["niche"]
                  and i not in same_cat]
    return (same_cat + same_niche)[:count]


def details_html(item: dict) -> str:
    """"פרטי המוצר" כטקסט (לא רק בתמונות): מה זה פותר, למי, מפרט ומחיר - רק מנתוני המוצר."""
    from src.publish.product_facts import fact_rows
    rows = fact_rows(item)
    if not rows:
        return ""
    return ('<section class="why details"><h2>פרטי המוצר</h2><dl>'
            + "".join(f"<dt>{_esc(label)}</dt><dd>{_bidi(text)}</dd>" for label, text in rows)
            + "</dl></section>")


def build_product(item: dict, cfg: dict, related: list[dict] | None = None) -> str:
    """דף מוצר: חזרה לכל המציאות, וידאו (אם יש) ותמונות, שם, מחיר, "למה נועה בחרה", קנייה, ❤️, "פרטי המוצר",
    "עוד מציאות שאולי תאהבו" וגילוי נאות."""
    cat = _cat(cfg)
    media = ""
    if item.get("video"):
        poster = f' poster="{_esc(item["image"])}"' if item.get("image") else ""
        media += (f'<div class="media"><video controls playsinline preload="none"{poster} '
                  f'aria-label="סרטון של {_esc(item["name"])} (מהחנות, בלי כתוביות)" '
                  f'src="{_esc(item["video"])}"></video></div>')
    if item.get("images"):
        images = []
        for n, url in enumerate(item["images"]):
            alt = item["name"] if n == 0 else f'{item["name"]} ({n + 1})'
            lazy = "" if n == 0 else ' loading="lazy"'
            images.append(f'<img src="{_esc(url)}" alt="{_esc(alt)}"{lazy} decoding="async">')
        media += '<div class="gallery">' + "".join(images) + '</div>'
    why = ""
    if item.get("why") or item.get("facts"):
        persona = _esc(cat["persona"])
        why = (f'<section class="why"><h2>למה {persona} בחרה</h2>'
               + (f'<p>{_esc(item["why"])}</p>' if item.get("why") else "")
               + ("<ul>" + "".join(f"<li>{_bidi(f)}</li>" for f in item["facts"]) + "</ul>"
                  if item.get("facts") else "") + "</section>")
    price = _price(item)
    reel = (f'<a class="reel" href="{_esc(item["reel_url"])}" target="_blank" rel="noopener" '
            f'aria-label="לצפייה בסרטון של {_esc(cat["persona"])} ({NEW_TAB})">'
            f'▶️ לצפייה בסרטון של {_esc(cat["persona"])} {_ext_icon()}</a>') if item.get("reel_url") else ""
    more = ""
    if related:
        more = ('<section class="more" aria-labelledby="more-title"><h2 id="more-title">עוד מציאות שאולי תאהבו</h2>'
                '<div class="grid">' + "".join(card_html(r, "../", level=3) for r in related) + '</div></section>\n')
    body = (
        f'<header>{_logo(cfg, "../")}<nav aria-label="ניווט"><a class="back top-back" href="../index.html">'
        f'<span aria-hidden="true">→</span> חזרה לכל המציאות</a></nav></header>\n'
        f'<main id="main"><article class="page">{media}{_fav_button(item)}<div class="info">'
        f'<h1 class="name">{_esc(item["name"])}</h1>'
        + (f'<div class="cat">{_esc(item["category_label"])}</div>' if item.get("category_label") else "")
        + (f'<div class="price">{_bidi(price)}</div>' if price else "")
        + f'{_warn(item)}{why}{_buy_button(item)}{reel}{details_html(item)}</div></article>\n{more}</main>\n'
        f'<a class="back" href="../index.html">← לכל המציאות של {_esc(cat["title"])}</a>\n'
        f'{join_buttons(cfg)}{_footer([item], cfg, depth=1)}')
    description = _short(" · ".join(x for x in (price, item.get("why") or cat["title"]) if x))
    head = og_head(cfg, item["name"], description, item.get("image", ""), product_path(item),
                   product_description(item, cfg))
    head += product_json_ld(item, cfg)
    return _page(f'{item.get("seo_name") or item["name"]} · {cat["title"]}', body, "product", depth=1, head=head)


def build_favorites(items: list[dict], cfg: dict) -> str:
    """"המועדפים שלי": כל הכרטיסים מוסתרים, וה-JS מציג רק את מה שסומן ב-❤️ (localStorage).
    הרשימה נשארת בדפדפן בלבד. noindex - דף אישי."""
    cat = _cat(cfg)
    cards = "".join(card_html(item).replace('<article class="card"', '<article class="card" hidden', 1)
                    for item in items)
    body = (f'<header>{_logo(cfg)}<h1>❤️ המועדפים שלי</h1>'
            '<p class="sub">המוצרים שסימנת נשמרים רק בדפדפן הזה</p>'
            f'{join_buttons(cfg)}<nav class="top"><a href="index.html">← לכל המציאות של {_esc(cat["title"])}</a></nav></header>\n'
            f'<main id="main"><div class="grid">{cards}</div>\n'
            '<p class="empty" id="none" role="status">עוד לא סימנת מוצרים. לוחצים על 🤍 ליד מוצר כדי לשמור אותו כאן.</p>\n'
            '<noscript><p class="empty">כדי לראות מועדפים צריך להפעיל JavaScript בדפדפן.</p></noscript></main>\n'
            f'{_footer(items, cfg)}')
    head = og_head(cfg, f'המועדפים שלי · {cat["title"]}', cat["subtitle"], "", "favorites.html")
    return _page(f'המועדפים שלי · {cat["title"]}', body, "favorites", head=head, robots="noindex")


# ---------- הצהרת נגישות ----------

ACCESSIBILITY_PATH = "accessibility.html"


def build_accessibility(cfg: dict, items: list[dict] | None = None) -> str:
    """הצהרת נגישות בעברית: מה הונגש, מה ידוע כחסר, ודרך ליצור קשר (legal.contact_email)."""
    from src.publish.legal_pages import legal_settings
    cat = _cat(cfg)
    legal = legal_settings(cfg)
    mail = str(legal.get("contact_email") or "").strip()
    operator = str(legal.get("operator_name") or "").strip()
    contact = (f'<a href="mailto:{_esc(mail)}">{_esc(mail)}</a>' if mail
               else "דרך כתובת הקשר בפרופיל שלנו ברשתות")
    date = str(legal.get("effective_date") or "").strip()
    done = [
        "כל התמונות באתר כוללות טקסט חלופי בעברית (שם המוצר).",
        "ניגודיות צבעים ברמה AA לכל טקסט וכפתור (לפחות 4.5:1), כולל צבעי הכפתורים של המותג.",
        "ניווט מלא במקלדת (Tab / Shift+Tab / Enter), עם מסגרת focus בולטת וקישור \"דילוג לתוכן\" בראש כל דף.",
        "הגדרת שפה וכיווון (עברית, מימין לשמאל), כותרות בהיררכיה נכונה ואזורי דף (header / main / footer).",
        "תוויות לשדה החיפוש ולסינון, ו-aria-label לכפתור הלב (מועדפים) ולכפתורי ההצטרפות לערוצים.",
        "קישורים שנפתחים בלשונית חדשה (קנייה בחנות, ערוצים) מסומנים באייקון ובתיאור לקורא מסך.",
        "האתר מותאם לנייד ולהגדלת טקסט עד 200% בלי לאבד תוכן, ומכבד את ההגדרה \"הפחתת תנועה\".",
        "האתר סטטי: בלי חלונות קופצים, בלי טפסים ובלי הגבלת זמן.",
    ]
    missing = [
        "סרטוני המוצרים מגיעים מהחנות (המוכרים), בלי כתוביות ובלי תמליל.",
        "תמונות המוצרים מהחנות עשויות לכלול טקסט (לרוב באנגלית או בסינית) שאין לו חלופה בעברית.",
        "אתר החנות (למשל AliExpress), שאליו מובילים כפתורי הקנייה, אינו בשליטתנו ואינו מכוסה בהצהרה זו.",
        "סינון והמועדפים דורשים JavaScript. בלעדיו כל המוצרים מוצגים, בלי סינון ובלי מועדפים.",
        "הבדיקה נעשתה בכלים אוטומטיים ובמקלדת; עדיין לא נעשתה בדיקה מלאה עם כל קוראי המסך.",
    ]
    li = lambda rows: "<ul>" + "".join(f"<li>{_esc(r)}</li>" for r in rows) + "</ul>"  # noqa: E731
    body = (
        f'<header>{_logo(cfg)}<h1>הצהרת נגישות</h1><p class="sub">{_esc(cat["title"])}'
        + (f" · עודכנה {_esc(date)}" if date else "") + '</p></header>\n'
        '<main id="main" class="doc">'
        '<h2>המחויבות שלנו</h2>'
        f'<p>אנחנו רוצים שאתר {_esc(cat["title"])} יהיה נוח לכל אחד ואחת, כולל אנשים עם מוגבלות. '
        'האתר הונגש לפי התקן הישראלי ת"י 5568 (המבוסס על הנחיות WCAG 2.x), ברמה AA ככל שאפשר '
        'באתר סטטי שהתוכן שלו מגיע בחלקו מהחנויות.</p>'
        f'<h2>מה הונגש</h2>{li(done)}'
        f'<h2>מה ידוע כחסר</h2>{li(missing)}'
        '<h2>נתקלת בבעיה?</h2>'
        f'<p>נשמח לשמוע ולתקן. אפשר לכתוב לנו: {contact}'
        + (f" ({_esc(operator)})" if operator else "")
        + '. כדאי לציין את הדף ואת הבעיה, ואם אפשר גם את הדפדפן ואת הטכנולוגיה המסייעת. '
        'נחזור אליך בהקדם.</p>'
        '</main>\n'
        f'<a class="back" href="index.html">← לכל המציאות של {_esc(cat["title"])}</a>\n'
        f'{_footer(items or [], cfg)}')
    head = og_head(cfg, f'הצהרת נגישות · {cat["title"]}', "הצהרת הנגישות של האתר", "", ACCESSIBILITY_PATH)
    return _page(f'הצהרת נגישות · {cat["title"]}', body, "accessibility", head=head)


# ---------- sitemap ----------

def build_sitemap(items: list[dict], cfg: dict, legal_pages: list[str] | None = None,
                  lastmod: dict[str, str] | None = None) -> str:
    """sitemap.xml עם כתובות מלאות: דף הבית, דפי המוצרים והדפים המשפטיים. ריק בלי site_url.
    lastmod = יום הפרסום (יציב: לא משתנה בלי מוצר חדש); לדפים הקבועים - lastmod (page_dates). המועדפים לא נכנסים (דף אישי, noindex)."""
    from src.publish.bio_page import _page_url
    if not _page_url(cfg):
        return ""
    newest = max((str(i.get("published_at") or "")[:10] for i in items), default="")
    entries = [(_page_url(cfg), newest)]
    entries += [(_page_url(cfg, product_path(i)), str(i.get("published_at") or "")[:10]) for i in items]
    entries += [(_page_url(cfg, name), (lastmod or {}).get(name, "")) for name in [*(legal_pages or []), ACCESSIBILITY_PATH]]
    rows = "".join(f"<url><loc>{_esc(loc)}</loc>" + (f"<lastmod>{day}</lastmod>" if _DAY.match(day) else "")
                   + "</url>\n" for loc, day in entries)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{rows}</urlset>\n')


_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# סורקי AI וחיפוש שמותרים בשמם (גם אם יום אחד יתווסף כלל מגביל ל-*)
AI_CRAWLERS = ("GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot", "Google-Extended", "Bingbot")


def build_robots(cfg: dict) -> str:
    """robots.txt: הכול פתוח לסריקה, AI_CRAWLERS מותרים בשמם, והפניה ל-sitemap (רק כשיש site_url - אז יש sitemap)."""
    from src.publish.bio_page import _page_url
    url = _page_url(cfg, "sitemap.xml")
    groups = "\n".join(f"User-agent: {name}\nAllow: /\n" for name in ("*", *AI_CRAWLERS))
    return groups + (f"\nSitemap: {url}\n" if url else "")


# ---------- llms.txt ----------

LLMS_TOP_PRODUCTS = 10


def _md(text) -> str:
    """טקסט בשורה אחת ל-Markdown: סוגריים מרובעים ולוכסן הפוך לא ישברו קישור."""
    return re.sub(r"([\\\[\]])", r"\\\1", " ".join(str(text or "").split()))


def build_llms(items: list[dict], cfg: dict, legal_titles: dict[str, str] | None = None) -> str:
    """llms.txt (llmstxt.org): מה האתר, גילוי נאות, הדפים הראשיים והמוצרים המובילים (לפי מספר ההזמנות בחנות).
    legal_titles = שם קובץ -> כותרת. בלי site_url הקישורים יחסיים. בלי תאריך - הקובץ משתנה רק עם התוכן."""
    from src.publish.bio_page import _page_url
    cat = _cat(cfg)
    persona = cat["persona"]

    def link(name: str, path: str) -> str:
        return f"[{_md(name)}]({_page_url(cfg, path) or '/' + path})"

    lines = [
        f'# {_md(cat["title"])}', "",
        f'> {_md(cat["title"])} is a Hebrew site with curated AliExpress home & kitchen finds and gifts for shoppers in Israel. '
        "Product links are affiliate links. Noa, the site's persona, is an AI character.", "",
        f'{_md(cat["title"])} הוא אתר בעברית עם מציאות נבחרות לבית ולמטבח, וגם מתנות, מ-AliExpress, לקונים בישראל.', "",
        "- הקישורים לחנות הם קישורי שותפים: על קנייה דרכם אנחנו עשויים לקבל עמלה, בלי עלות נוספת לקונה.",
        f"- {_md(persona)} היא דמות AI, לא אדם אמיתי. היא לא קנתה ולא בדקה את המוצרים.",
        '- המחירים בש"ח משוערים, נכונים ליום הפרסום ועשויים להשתנות. הקנייה עצמה מתבצעת בחנות.', "",
        "## דפים ראשיים", "",
        f'- {link("דף הבית", "")}: כל המוצרים, עם חיפוש וסינון',
        *(f"- {link(title, name)}" for name, title in (legal_titles or {}).items()),
        f'- {link("הצהרת נגישות", ACCESSIBILITY_PATH)}',
    ]
    if _HTTPS.match(str(cat.get("telegram_url") or "")):
        lines.append(f'- [ערוץ הטלגרם]({cat["telegram_url"]}): דילים יומיים')
    top = sorted(items, key=lambda i: -(i.get("orders") or 0))[:LLMS_TOP_PRODUCTS]   # שוויון: החדש קודם
    if top:
        lines += ["", "## מוצרים מובילים", ""]
        for item in top:
            details = " · ".join(x for x in (item.get("category_label"), _price(item)) if x)
            lines.append(f'- {link(item.get("seo_name") or item["name"], product_path(item))}'
                         + (f": {_md(details)}" if details else ""))
    return "\n".join(lines) + "\n"


def page_dates(db_path: Path, pages: dict[str, str], now: datetime | None = None) -> dict[str, str]:
    """שם דף -> היום שבו התוכן שלו השתנה לאחרונה (lastmod לדפים בלי תאריך פרסום).
    נשמר ב-state כ-"hash יום"; תוכן זהה = אותו תאריך, כדי שה-sitemap לא ישתנה כל יום."""
    from src.core.events import get_state, set_state
    today = (now or datetime.now().astimezone()).date().isoformat()
    dates = {}
    for name, page in pages.items():
        digest = hashlib.sha256(page.encode("utf-8")).hexdigest()
        saved, _, day = get_state(db_path, LASTMOD_PREFIX + name).partition(" ")
        if saved != digest or not _DAY.match(day):
            day = today
            set_state(db_path, LASTMOD_PREFIX + name, f"{digest} {day}")
        dates[name] = day
    return dates


# ---------- כל האתר ----------

SITE_HASH_PREFIX = "catalog_hash:"
LASTMOD_PREFIX = "catalog_lastmod:"


def site_cfg(cfg: dict) -> dict:
    """באתר הקטלוג הדפים המשפטיים תמיד נבנים: דף הפרטיות מסביר את ה-localStorage של המועדפים."""
    return {**cfg, "legal": {**(cfg.get("legal") or {}), "enabled": True}}


def _title_of(page: str) -> str:
    found = re.search(r"<title>(.*?)</title>", page, re.S)
    return html.unescape(found.group(1)).strip() if found else ""


def site_files(db_path: Path, cfg: dict, now: datetime | None = None, niches: dict | None = None,
               retention_days: int = 90) -> tuple[list[dict], list[tuple[str, str, str, str]]]:
    """(המוצרים, [(נתיב, תוכן, תוכן יציב ל-hash, מפתח state)]) - כל קובצי האתר, יחסית לתיקיית האתר.
    "תוכן יציב" = בלי שורת "עודכן", כדי שהאתר לא "ישתנה" כל יום בלי מוצר חדש."""
    from src.publish.bio_page import LAST_HASH_KEY, LEGAL_HASH_PREFIX, PRODUCT_HASH_PREFIX
    from src.publish.legal_pages import build_pages
    cfg = site_cfg(cfg)
    items = catalog_items(db_path, _cat(cfg), niches)
    set_seo_names(items)
    files = [("index.html", build_home(items, cfg, now), build_home(items, cfg), LAST_HASH_KEY)]
    for item in items:
        page = build_product(item, cfg, related_items(item, items))
        files.append((product_path(item), page, page, PRODUCT_HASH_PREFIX + item["slug"]))
    favorites = build_favorites(items, cfg)
    accessibility = build_accessibility(cfg, items)
    files += [("favorites.html", favorites, favorites, SITE_HASH_PREFIX + "favorites.html"),
              (CSS_PATH, CSS, CSS, SITE_HASH_PREFIX + CSS_PATH),
              (ACCESSIBILITY_PATH, accessibility, accessibility, SITE_HASH_PREFIX + ACCESSIBILITY_PATH),
              (JS_PATH, JS, JS, SITE_HASH_PREFIX + JS_PATH)]
    legal = build_pages(cfg, retention_days)
    files += [(name, page, page, LEGAL_HASH_PREFIX + name) for name, page in legal.items()]
    dates = page_dates(db_path, {**legal, ACCESSIBILITY_PATH: accessibility}, now)
    sitemap = build_sitemap(items, cfg, list(legal), dates)
    if sitemap:
        files.append(("sitemap.xml", sitemap, sitemap, SITE_HASH_PREFIX + "sitemap.xml"))
    robots = build_robots(cfg)
    files.append(("robots.txt", robots, robots, SITE_HASH_PREFIX + "robots.txt"))
    llms = build_llms(items, cfg, {name: _title_of(page) for name, page in legal.items()})
    files.append(("llms.txt", llms, llms, SITE_HASH_PREFIX + "llms.txt"))
    return items, files
