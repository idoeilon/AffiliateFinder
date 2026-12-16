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

import html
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



# ---------- נכסים משותפים (CSS + JS) ----------

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
[hidden]{display:none!important}
body{font-family:"Heebo","Assistant","Rubik",system-ui,-apple-system,"Segoe UI",Arial,sans-serif;
background:linear-gradient(180deg,#fff4ec 0%,#ffe1cc 100%);color:#2b1d16;min-height:100vh}
a{color:inherit}
.wrap{max-width:960px;margin:0 auto;padding:24px 14px 40px}
header{text-align:center;margin-bottom:18px}
.logo{width:88px;height:88px;border-radius:50%;margin:0 auto 10px;display:flex;align-items:center;
justify-content:center;background:#ff7a45;color:#fff;font-size:40px;box-shadow:0 6px 18px rgba(255,122,69,.35);
overflow:hidden;text-decoration:none}
.logo img{width:100%;height:100%;object-fit:cover}
h1{font-size:28px;font-weight:800}
.sub{font-size:15px;color:#7a5a4a;margin-top:4px}
.top{margin-top:10px;font-weight:700}
.top a{color:#e4572e;text-decoration:none}
.join{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-top:12px}
.join a{display:inline-block;color:#fff;text-decoration:none;font-weight:700;font-size:15px;padding:9px 16px;
border-radius:999px}
.join .tg{background:#229ed9}.join .wa{background:#25d366}
.controls{display:flex;flex-direction:column;gap:10px;margin-bottom:16px}
.controls input,.controls select{font:inherit;font-size:16px;padding:10px 14px;border-radius:12px;
border:1px solid #f0cdb8;background:#fff;color:inherit;width:100%}
.chips{display:flex;gap:8px;justify-content:center;flex-wrap:wrap}
.chips button{font:inherit;background:#fff;border:0;border-radius:999px;padding:7px 16px;font-weight:700;
font-size:15px;cursor:pointer;box-shadow:0 2px 8px rgba(80,40,20,.08);color:inherit}
.chips button[aria-pressed=true]{background:#ff7a45;color:#fff}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
.card{position:relative;background:#fff;border-radius:18px;overflow:hidden;box-shadow:0 3px 12px rgba(80,40,20,.10);
display:flex;flex-direction:column}
.card img{width:100%;aspect-ratio:1/1;object-fit:cover;background:#f3e6dc;display:block}
.open{text-decoration:none;display:block}
.info{padding:10px 10px 12px;display:flex;flex-direction:column;gap:6px;flex:1}
.name{font-size:15px;font-weight:700;line-height:1.3}
.cat{font-size:12px;color:#7a5a4a}
.price{font-size:18px;font-weight:800;color:#e4572e}
.warn{font-size:12px;font-weight:700;color:#8a4b00;background:#fff1c2;border-radius:8px;padding:3px 8px;
align-self:flex-start}
.buy{margin-top:auto;display:block;text-align:center;background:#ff7a45;color:#fff;text-decoration:none;
font-weight:800;font-size:15px;padding:10px 8px;border-radius:12px}
.buy:active{transform:scale(.98)}
.fav{position:absolute;top:8px;left:8px;width:38px;height:38px;border-radius:50%;border:0;background:#fff;
font-size:20px;line-height:38px;cursor:pointer;box-shadow:0 2px 8px rgba(80,40,20,.18)}
.empty{text-align:center;color:#7a5a4a;padding:40px 0}
.page{position:relative;background:#fff;border-radius:22px;overflow:hidden;box-shadow:0 3px 12px rgba(80,40,20,.10);
max-width:560px;margin:0 auto}
.media video{width:100%;display:block;background:#000;max-height:80vh}
.gallery{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;gap:4px;background:#f3e6dc}
.gallery img{flex:0 0 100%;width:100%;aspect-ratio:1/1;object-fit:cover;scroll-snap-align:center}
.page .info{padding:16px;gap:10px}
.page .name{font-size:22px}.page .price{font-size:26px}
.why{background:#fff7f1;border-radius:14px;padding:12px 14px;line-height:1.7}
.why h2{font-size:17px;color:#e4572e;margin-bottom:4px}
.why ul{padding-inline-start:20px;margin-top:6px}
.reel,.share,.back{display:block;text-align:center;margin-top:12px;font-weight:700;text-decoration:none}
.reel{color:#e4572e}.back{color:#7a5a4a}
.share{background:#25d366;color:#fff;border-radius:12px;padding:10px 8px;max-width:560px;margin:12px auto 0}
footer{margin-top:28px;font-size:12px;line-height:1.7;color:#7a5a4a;text-align:center}
footer a{color:#e4572e}
@media (min-width:640px){.grid{grid-template-columns:repeat(3,1fr);gap:16px}h1{font-size:32px}
.controls{flex-direction:row;flex-wrap:wrap;align-items:center}.controls input{flex:2}.controls select{flex:1}}
@media (min-width:900px){.grid{grid-template-columns:repeat(4,1fr)}}
""".strip() + "\n"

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


def _buy_button(item: dict) -> str:
    return (f'<a class="buy" href="{_esc(item["link"])}" target="_blank" rel="sponsored nofollow noopener">'
            f'לקנייה ב-<bdi>{_esc(item.get("store") or "AliExpress")}</bdi></a>')


def _warn(item: dict) -> str:
    return '<div class="warn">ייתכן שהמחיר השתנה</div>' if item.get("price_changed") else ""


def card_html(item: dict, up: str = "") -> str:
    """כרטיס מוצר בדף הבית ובמועדפים. data-* לחיפוש ולסינון בצד הלקוח."""
    page = up + product_path(item)
    image = (f'<img src="{_esc(item["image"])}" alt="{_esc(item["name"])}" loading="lazy" decoding="async">'
             if item.get("image") else '<img alt="">')
    search = " ".join(str(x) for x in (item.get("name"), item.get("category_label")) if x).lower()
    price = _price(item)
    return (
        f'<article class="card" data-slug="{_esc(item["slug"])}" data-niche="{_esc(item.get("niche"))}" '
        f'data-cat="{_esc(item.get("category"))}" data-q="{_esc(search)}">'
        f'<a class="open" href="{_esc(page)}">{image}</a>{_fav_button(item)}<div class="info">'
        f'<a class="open" href="{_esc(page)}"><div class="name">{_esc(item["name"])}</div></a>'
        + (f'<div class="cat">{_esc(item["category_label"])}</div>' if item.get("category_label") else "")
        + (f'<div class="price">{_bidi(price)}</div>' if price else "")
        + f'{_warn(item)}{_buy_button(item)}</div></article>')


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
    out += '<input type="search" id="q" placeholder="חיפוש מוצר…" aria-label="חיפוש מוצר" autocomplete="off">'
    if len(niches) > 1:
        out += ('<div class="chips" role="group" aria-label="נישה">'
                '<button type="button" data-niche="" aria-pressed="true">הכול</button>'
                + "".join(f'<button type="button" data-niche="{_esc(n)}" aria-pressed="false">'
                          f'{_esc(labels.get(n, n))}</button>' for n in niches) + "</div>")
    if len(cats) > 1:
        out += ('<select id="cat" aria-label="קטגוריה"><option value="">כל הקטגוריות</option>'
                + "".join(f'<option value="{_esc(c)}">{_esc(label)}</option>'
                          for c, label in sorted(cats, key=lambda c: c[1])) + "</select>")
    return out + "</div>"


def _logo(cfg: dict, up: str = "") -> str:
    from src.publish.bio_page import logo_src
    inner = (f'<img src="{_esc(logo_src(cfg, up))}" alt="{_esc(_cat(cfg)["title"])}">'
             if cfg.get("logo_url") else "🛍️")
    return f'<a class="logo" href="{up}index.html">{inner}</a>'


def join_buttons(cfg: dict) -> str:
    """הצטרפות: ערוץ הטלגרם (ברירת מחדל t.me/shoppingtime_il) וערוץ הוואטסאפ (מההגדרות, מוסתר כשריק).
    רק לינקים https. בלי ניוזלטר ובלי טפסים."""
    cat = _cat(cfg)
    links = []
    for key, css in (("telegram", "tg"), ("whatsapp", "wa")):
        url = str(cat.get(f"{key}_url") or "").strip()
        if _HTTPS.match(url):
            links.append(f'<a class="{css}" href="{_esc(url)}" target="_blank" rel="noopener">'
                         f'{_esc(cat.get(f"{key}_label") or CATALOG_DEFAULTS[f"{key}_label"])}</a>')
    return f'<nav class="join" aria-label="הצטרפות">{"".join(links)}</nav>' if links else ""


def _cat(cfg: dict) -> dict:
    return {**CATALOG_DEFAULTS, **(cfg.get("catalog") or {})}


def _footer(items: list[dict], cfg: dict, depth: int = 0) -> str:
    from src.publish.bio_page import _disclosure, footer_links
    up = "../" * depth
    return (f'<footer>{_disclosure(items)}<br><a href="{up}favorites.html">❤️ המועדפים שלי</a>'
            f'{footer_links({**cfg, "_depth": depth})}</footer>')


def og_head(cfg: dict, title: str, description: str, image: str, path: str = "") -> str:
    """Open Graph + description + canonical + favicon לכל דף. og:url ו-canonical רק כשיש site_url (https).
    בלי תמונת מוצר - הלוגו (גרסת 1080)."""
    from src.publish.bio_page import _og_tags, _page_url, favicon, logo_og
    url = _page_url(cfg, path)
    image = image or logo_og(cfg)
    head = favicon(cfg, "../" * path.count("/"))
    head += f'<meta name="description" content="{_esc(description)}">\n' if description else ""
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
        f'</head>\n<body data-page="{page}">\n<div class="wrap">\n{body}\n</div>\n</body>\n</html>\n')


def build_home(items: list[dict], cfg: dict, now: datetime | None = None) -> str:
    """דף הבית: המוצרים האחרונים, חיפוש וסינון (JS), ❤️ ולינק למועדפים."""
    cat = _cat(cfg)
    cards = "".join(card_html(item) for item in items)
    main = (f'{_controls(items, cfg)}<main class="grid">{cards}</main>'
            '<p class="empty" id="none" hidden>לא מצאנו מוצר כזה. אולי מילה אחרת? 🙂</p>') if items else \
        '<p class="empty">המציאות הראשונות בדרך 🙂</p>'
    updated = f" · עודכן {now.strftime('%d.%m.%Y')}" if now else ""
    header = (f'<header>{_logo(cfg)}<h1>{_esc(cat["title"])}</h1><p class="sub">{_esc(cat["subtitle"])}</p>'
              f'{join_buttons(cfg)}<nav class="top"><a href="favorites.html">❤️ המועדפים שלי</a></nav></header>')
    footer = _footer(items, cfg).replace("</footer>", f"{updated}</footer>", 1)
    head = og_head(cfg, cat["title"], cat["subtitle"], items[0].get("image", "") if items else "")
    return _page(f'{cat["title"]} · {cat["subtitle"]}', f"{header}\n{main}\n{footer}", "home", head=head)


def build_product(item: dict, cfg: dict) -> str:
    """דף מוצר: וידאו (אם יש) ותמונות, שם, מחיר, "למה נועה בחרה", קנייה, ❤️ וגילוי נאות."""
    cat = _cat(cfg)
    media = ""
    if item.get("video"):
        poster = f' poster="{_esc(item["image"])}"' if item.get("image") else ""
        media += (f'<div class="media"><video controls playsinline preload="none"{poster} '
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
    reel = (f'<a class="reel" href="{_esc(item["reel_url"])}" target="_blank" rel="noopener">'
            f'▶️ לצפייה בסרטון של {_esc(cat["persona"])}</a>') if item.get("reel_url") else ""
    body = (
        f'<header>{_logo(cfg, "../")}</header>\n'
        f'<article class="page">{media}{_fav_button(item)}<div class="info">'
        f'<h1 class="name">{_esc(item["name"])}</h1>'
        + (f'<div class="cat">{_esc(item["category_label"])}</div>' if item.get("category_label") else "")
        + (f'<div class="price">{_bidi(price)}</div>' if price else "")
        + f'{_warn(item)}{why}{_buy_button(item)}{reel}</div></article>\n'
        f'<a class="back" href="../index.html">← לכל המציאות של {_esc(cat["title"])}</a>\n'
        f'{join_buttons(cfg)}{_footer([item], cfg, depth=1)}')
    description = _short(" · ".join(x for x in (price, item.get("why") or cat["title"]) if x))
    head = og_head(cfg, item["name"], description, item.get("image", ""), product_path(item))
    return _page(f'{item["name"]} · {cat["title"]}', body, "product", depth=1, head=head)


def build_favorites(items: list[dict], cfg: dict) -> str:
    """"המועדפים שלי": כל הכרטיסים מוסתרים, וה-JS מציג רק את מה שסומן ב-❤️ (localStorage).
    הרשימה נשארת בדפדפן בלבד. noindex - דף אישי."""
    cat = _cat(cfg)
    cards = "".join(card_html(item).replace('<article class="card"', '<article class="card" hidden', 1)
                    for item in items)
    body = (f'<header>{_logo(cfg)}<h1>❤️ המועדפים שלי</h1>'
            '<p class="sub">המוצרים שסימנת נשמרים רק בדפדפן הזה</p>'
            f'{join_buttons(cfg)}<nav class="top"><a href="index.html">← לכל המציאות של {_esc(cat["title"])}</a></nav></header>\n'
            f'<main class="grid">{cards}</main>\n'
            '<p class="empty" id="none">עוד לא סימנת מוצרים. לוחצים על 🤍 ליד מוצר כדי לשמור אותו כאן.</p>\n'
            '<noscript><p class="empty">כדי לראות מועדפים צריך להפעיל JavaScript בדפדפן.</p></noscript>\n'
            f'{_footer(items, cfg)}')
    head = og_head(cfg, f'המועדפים שלי · {cat["title"]}', cat["subtitle"], "", "favorites.html")
    return _page(f'המועדפים שלי · {cat["title"]}', body, "favorites", head=head, robots="noindex")


# ---------- sitemap ----------

def build_sitemap(items: list[dict], cfg: dict, legal_pages: list[str] | None = None) -> str:
    """sitemap.xml עם כתובות מלאות: דף הבית, דפי המוצרים והדפים המשפטיים. ריק בלי site_url.
    lastmod = יום הפרסום (יציב: לא משתנה בלי מוצר חדש). המועדפים לא נכנסים (דף אישי, noindex)."""
    from src.publish.bio_page import _page_url
    if not _page_url(cfg):
        return ""
    newest = max((str(i.get("published_at") or "")[:10] for i in items), default="")
    entries = [(_page_url(cfg), newest)]
    entries += [(_page_url(cfg, product_path(i)), str(i.get("published_at") or "")[:10]) for i in items]
    entries += [(_page_url(cfg, name), "") for name in legal_pages or []]
    rows = "".join(f"<url><loc>{_esc(loc)}</loc>" + (f"<lastmod>{day}</lastmod>" if _DAY.match(day) else "")
                   + "</url>\n" for loc, day in entries)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{rows}</urlset>\n')


_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------- כל האתר ----------

SITE_HASH_PREFIX = "catalog_hash:"


def site_cfg(cfg: dict) -> dict:
    """באתר הקטלוג הדפים המשפטיים תמיד נבנים: דף הפרטיות מסביר את ה-localStorage של המועדפים."""
    return {**cfg, "legal": {**(cfg.get("legal") or {}), "enabled": True}}


def site_files(db_path: Path, cfg: dict, now: datetime | None = None, niches: dict | None = None,
               retention_days: int = 90) -> tuple[list[dict], list[tuple[str, str, str, str]]]:
    """(המוצרים, [(נתיב, תוכן, תוכן יציב ל-hash, מפתח state)]) - כל קובצי האתר, יחסית לתיקיית האתר.
    "תוכן יציב" = בלי שורת "עודכן", כדי שהאתר לא "ישתנה" כל יום בלי מוצר חדש."""
    from src.publish.bio_page import LAST_HASH_KEY, LEGAL_HASH_PREFIX, PRODUCT_HASH_PREFIX
    from src.publish.legal_pages import build_pages
    cfg = site_cfg(cfg)
    items = catalog_items(db_path, _cat(cfg), niches)
    files = [("index.html", build_home(items, cfg, now), build_home(items, cfg), LAST_HASH_KEY)]
    for item in items:
        page = build_product(item, cfg)
        files.append((product_path(item), page, page, PRODUCT_HASH_PREFIX + item["slug"]))
    favorites = build_favorites(items, cfg)
    files += [("favorites.html", favorites, favorites, SITE_HASH_PREFIX + "favorites.html"),
              (CSS_PATH, CSS, CSS, SITE_HASH_PREFIX + CSS_PATH),
              (JS_PATH, JS, JS, SITE_HASH_PREFIX + JS_PATH)]
    legal = build_pages(cfg, retention_days)
    files += [(name, page, page, LEGAL_HASH_PREFIX + name) for name, page in legal.items()]
    sitemap = build_sitemap(items, cfg, list(legal))
    if sitemap:
        files.append(("sitemap.xml", sitemap, sitemap, SITE_HASH_PREFIX + "sitemap.xml"))
    return items, files
