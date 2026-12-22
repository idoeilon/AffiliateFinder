"""אתר הקטלוג "Shopping time": הגדרות, נתונים, דפים, מועדפים, הצטרפות, Open Graph, sitemap ופרטיות.
הכול mock: DB זמני ו-FakeGitHub, בלי רשת."""

from src.core.storage import save_sqlite
from src.publish import bio_page, catalog
from tests.test_approval import at
from tests.test_bio_page import publish
from tests.test_content import product

NICHES = {"kitchen_storage": "kitchen", "laundry": "home"}


def cat_cfg(**kw):
    return {**catalog.CATALOG_DEFAULTS, "enabled": True, **kw}


# ---------- הגדרות ----------

def test_settings_off_by_default_and_options_override():
    cfg = bio_page.bio_settings({})
    assert cfg["catalog"]["enabled"] is False
    assert cfg["catalog"]["telegram_url"] == "https://t.me/shoppingtime_il"
    assert cfg["catalog"]["whatsapp_url"] == ""
    cfg = bio_page.bio_settings({}, {"catalog_enabled": True, "telegram_channel_url": "https://t.me/other",
                                     "catalog_whatsapp_url": "https://whatsapp.com/channel/abc"})
    assert cfg["catalog"]["enabled"] is True
    assert cfg["catalog"]["telegram_url"] == "https://t.me/other"
    assert cfg["catalog"]["whatsapp_url"] == "https://whatsapp.com/channel/abc"


def test_settings_only_https_links():
    cfg = bio_page.bio_settings({"bio": {"catalog": {"whatsapp_url": "javascript:alert(1)"}}},
                                {"telegram_channel_url": "http://t.me/x"})
    assert cfg["catalog"]["whatsapp_url"] == "" and cfg["catalog"]["telegram_url"] == ""


# ---------- נתונים ----------

def test_why_text_drops_link_sentences_hashtags_and_disclosure():
    data = {"voiceover": "מכירים את הספוג הרטוב? יש מתקן קטן שמחזיק אותו יבש. כל הפרטים בלינק.",
            "facebook_post": "לא אמור להופיע"}
    assert catalog.why_text(data) == "מכירים את הספוג הרטוב? יש מתקן קטן שמחזיק אותו יבש."
    post = {"facebook_post": "מצאתי מתקן שעושה סדר 🙂\n\nהלינק בתגובה הראשונה 👇\n#פרסומת | קישור שותפים"}
    assert catalog.why_text(post) == "מצאתי מתקן שעושה סדר 🙂"
    assert catalog.why_text({"why": "כי זה עובד.", "voiceover": "x"}) == "כי זה עובד."


def test_facts_and_price_changed():
    assert catalog.facts({"orders": 15448, "positive_rate": 98.0}, "AliExpress") == [
        "15,000+ הזמנות בחודש האחרון ב-AliExpress", "98% פידבק חיובי"]
    assert catalog.facts({"orders": 40}, "AliExpress") == []
    assert catalog.price_changed(10, 12.5, 20) is True
    assert catalog.price_changed(10, 7.9, 20) is True
    assert catalog.price_changed(10, 11, 20) is False
    assert catalog.price_changed(None, 11, 20) is False and catalog.price_changed(10, None, 20) is False


def test_catalog_items_media_niche_why_and_price_flag(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10))
    # הריצה היומית: המחיר של b קפץ מ-6.59 ל-9.99 (יותר מ-20%), של a כמעט לא זז
    save_sqlite([product(id="a", price=6.79), product(id="b", price=9.99)], db, "2026-12-13T09:00")
    items = catalog.catalog_items(db, cat_cfg(), NICHES)
    assert [i["slug"] for i in items] == ["aliexpress-b", "aliexpress-a"]
    first = items[0]
    assert first["price_changed"] is True and items[1]["price_changed"] is False
    assert first["store"] == "AliExpress" and first["images"] == ["https://img.example/1.jpg"]
    assert first["category_label"] == "אחסון למטבח" and first["niche"] == "kitchen"
    assert first["why"] and "לינק" not in first["why"] and "#" not in first["why"]
    assert first["reel_url"] == "" and first["video"] == ""
    assert "_data" not in first and "_row" not in first
    assert len(catalog.catalog_items(db, cat_cfg(max_items=1))) == 1


def test_catalog_items_without_products_table(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    assert catalog.catalog_items(db, cat_cfg())[0]["price_changed"] is False
    assert catalog.catalog_items(tmp_path / "missing.sqlite", cat_cfg()) == []


# ---------- דף הבית ודף מוצר ----------

def an_item(pid="1", **kw):
    base = {"name": "מחבת \"פלא\"", "price_ils": 59, "image": "https://img/1.jpg",
            "images": ["https://img/1.jpg", "https://img/2.jpg"], "link": "https://s.click/1",
            "source": "aliexpress", "product_id": pid, "slug": f"aliexpress-{pid}", "store": "AliExpress",
            "category": "cookware", "category_label": "כלי בישול", "niche": "kitchen", "video": "",
            "why": "מחבת שלא נדבק לה כלום.", "facts": ["15,000+ הזמנות"], "reel_url": "",
            "price_changed": False, "published_at": "2026-12-12T09:00:00"}
    base.update(kw)
    return base


def two_items():
    return [an_item("1"), an_item("2", name="סל כביסה", category="laundry", category_label="כביסה",
                                  niche="home", price_changed=True)]


SITE = {**bio_page.BIO_DEFAULTS, "catalog": cat_cfg()}


def test_home_rtl_mobile_cards_search_and_filters():
    page = catalog.build_home(two_items(), SITE, at(12, 11))
    assert '<html lang="he" dir="rtl">' in page and 'name="viewport"' in page
    assert '<link rel="stylesheet" href="assets/catalog.css">' in page
    assert '<script src="assets/catalog.js" defer></script>' in page
    assert "<h1>Shopping time</h1>" in page and 'data-page="home"' in page
    assert 'data-slug="aliexpress-1" data-niche="kitchen" data-cat="cookware"' in page
    assert 'data-q="מחבת &quot;פלא&quot; כלי בישול"' in page
    assert ('<div class="controls" hidden><label class="sr" for="q">חיפוש מוצר</label>'
            '<input type="search" id="q"') in page
    assert 'data-niche="home" aria-pressed="false">🏠 בית</button>' in page
    assert '<option value="laundry">כביסה</option>' in page
    assert 'href="p/aliexpress-1.html"' in page
    assert ('target="_blank" rel="noopener sponsored nofollow" aria-label="לקנייה ב-AliExpress '
            '(נפתח בלשונית חדשה, קישור שותפים)">לקנייה ב-<bdi>AliExpress</bdi> <svg class="ext"') in page
    assert '<span class="price"><bdi>₪59</bdi></span>' in page
    assert page.count("ייתכן שהמחיר השתנה") == 1
    assert 'href="favorites.html">❤️ המועדפים שלי' in page
    footer = page.split("<footer>")[1]
    assert "#פרסומת" in footer and "קישורי שותפים" in footer and "דמות AI" in footer and "עודכן 12.12.2026" in footer
    # escape בכל הטקסטים
    assert 'מחבת "פלא"' not in page


def test_home_single_niche_and_empty():
    page = catalog.build_home([an_item("1")], SITE)
    assert "chips" not in page and "<select" not in page and 'id="q"' in page
    assert "המציאות הראשונות בדרך" in catalog.build_home([], SITE)


def test_product_page_media_why_buy_and_disclosure():
    item = an_item("1", video="https://video.example/1.mp4", reel_url="https://www.instagram.com/reel/x",
                   price_changed=True)
    page = catalog.build_product(item, SITE)
    assert '<link rel="stylesheet" href="../assets/catalog.css">' in page and 'data-page="product"' in page
    assert ('<video controls playsinline preload="none" poster="https://img/1.jpg" '
            'aria-label="סרטון של מחבת &quot;פלא&quot; (מהחנות, בלי כתוביות)" '
            'src="https://video.example/1.mp4">') in page
    assert '<div class="gallery"><img src="https://img/1.jpg"' in page and 'alt="מחבת &quot;פלא&quot; (2)" loading="lazy"' in page
    assert '<h1 class="name">מחבת &quot;פלא&quot;</h1>' in page and "<bdi>₪59</bdi>" in page
    assert "<h2>למה נועה בחרה</h2><p>מחבת שלא נדבק לה כלום.</p><ul><li><bdi>15,000+</bdi> הזמנות</li></ul>" in page
    assert 'href="https://s.click/1" target="_blank" rel="noopener sponsored nofollow"' in page
    assert 'href="https://www.instagram.com/reel/x"' in page and "ייתכן שהמחיר השתנה" in page
    assert 'class="fav" type="button" data-slug="aliexpress-1"' in page
    assert 'href="../index.html"' in page and 'href="../favorites.html"' in page
    assert "#פרסומת" in page and "דמות AI" in page


def test_product_page_without_video_or_why():
    page = catalog.build_product(an_item("1", video="", why="", facts=[], images=[]), SITE)
    assert "<video" not in page and "gallery" not in page and "למה נועה בחרה" not in page


def test_js_favorites_in_try_catch_no_cookies_no_network():
    js = catalog.JS
    assert "localStorage.getItem" in js and "localStorage.setItem" in js
    assert js.count("try {") >= 2 and js.count("catch (e)") >= 2
    for banned in ("cookie", "fetch(", "XMLHttpRequest", "sendBeacon", "http"):
        assert banned not in js
    assert "[hidden]{display:none!important}" in catalog.CSS


def test_favorites_page_hidden_cards_noindex_and_empty_message():
    page = catalog.build_favorites(two_items(), SITE)
    assert 'data-page="favorites"' in page and '<meta name="robots" content="noindex">' in page
    assert page.count('<article class="card" hidden data-slug=') == 2
    assert 'id="none" role="status">עוד לא סימנת מוצרים' in page and "<noscript>" in page
    assert 'href="index.html">← לכל המציאות של Shopping time' in page
    assert "#פרסומת" in page.split("<footer>")[1]
    assert 'if (page === "favorites")' in catalog.JS


# ---------- הצטרפות ----------

def test_join_buttons_telegram_default_whatsapp_hidden_when_empty():
    page = catalog.build_home(two_items(), SITE)
    assert ('<a class="tg" href="https://t.me/shoppingtime_il" target="_blank" rel="noopener" '
            'aria-label="הצטרפות לערוץ הטלגרם (נפתח בלשונית חדשה)">✈️ לערוץ הטלגרם <svg') in page
    assert 'class="wa"' not in page and "newsletter" not in page.lower() and "<form" not in page
    with_wa = {**SITE, "catalog": cat_cfg(whatsapp_url="https://whatsapp.com/channel/abc")}
    for page in (catalog.build_home(two_items(), with_wa), catalog.build_product(an_item(), with_wa),
                 catalog.build_favorites(two_items(), with_wa)):
        assert 'class="tg"' in page
        assert '<a class="wa" href="https://whatsapp.com/channel/abc"' in page and "💬 לערוץ הוואטסאפ" in page
    nothing = {**SITE, "catalog": cat_cfg(telegram_url="", whatsapp_url="javascript:x")}
    assert 'class="join"' not in catalog.build_home(two_items(), nothing)


# ---------- Open Graph, sitemap ופרטיות ----------

SITE_URL = {**SITE, "site_url": "https://shoppingtimeisrael.github.io/"}


def test_open_graph_on_every_page():
    home = catalog.build_home(two_items(), SITE_URL)
    assert '<meta property="og:title" content="Shopping time">' in home
    assert '<meta property="og:image" content="https://img/1.jpg">' in home
    assert '<meta property="og:url" content="https://shoppingtimeisrael.github.io/">' in home
    assert '<link rel="canonical" href="https://shoppingtimeisrael.github.io/">' in home
    assert 'name="robots"' not in home   # הקטלוג פתוח לאינדוקס
    product = catalog.build_product(an_item(), SITE_URL)
    assert '<meta property="og:title" content="מחבת &quot;פלא&quot;">' in product
    assert '<meta property="og:description" content="₪59 · מחבת שלא נדבק לה כלום.">' in product
    assert 'og:url" content="https://shoppingtimeisrael.github.io/p/aliexpress-1.html"' in product
    favorites = catalog.build_favorites(two_items(), SITE_URL)
    assert 'og:url" content="https://shoppingtimeisrael.github.io/favorites.html"' in favorites
    # בלי site_url: עדיין og:title, בלי og:url ובלי canonical
    bare = catalog.build_product(an_item(), SITE)
    assert "og:title" in bare and "og:url" not in bare and "canonical" not in bare


def test_sitemap_absolute_urls_stable_lastmod_and_no_favorites():
    xml = catalog.build_sitemap(two_items(), SITE_URL, ["privacy.html", "terms.html"])
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    assert '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' in xml
    assert "<url><loc>https://shoppingtimeisrael.github.io/</loc><lastmod>2026-12-12</lastmod></url>" in xml
    assert "<loc>https://shoppingtimeisrael.github.io/p/aliexpress-2.html</loc><lastmod>2026-12-12</lastmod>" in xml
    assert "<url><loc>https://shoppingtimeisrael.github.io/privacy.html</loc></url>" in xml
    assert "favorites" not in xml
    assert catalog.build_sitemap(two_items(), SITE) == ""


def test_privacy_page_mentions_local_storage_and_no_tracking_cookies():
    from src.publish import legal_pages
    legal = {"enabled": True, "operator_name": "נועה בע\"מ", "contact_email": "a@b.c", "effective_date": "1.1.2027"}
    he = legal_pages.build_page("privacy", "he", legal, SITE_URL)
    assert "localStorage" in he and "בלי עוגיות מעקב" in he and "לא נשלחת אלינו" in he
    assert "חיפוש וסינון" in he
    assert 'og:url" content="https://shoppingtimeisrael.github.io/privacy.html"' in he
    en = legal_pages.build_page("privacy", "en", legal, SITE_URL)
    assert "localStorage" in en and "no tracking cookies" in en
    # בלי הקטלוג - הנוסח הקודם, בלי OG
    old = legal_pages.build_page("privacy", "he", legal, bio_page.BIO_DEFAULTS)
    assert "localStorage" not in old and "בלי עוגיות, בלי כלי מדידה" in old and "og:title" not in old


# ---------- עדכון אחרי פרסום (mock GitHub) ----------

from tests.test_bio_page import TOKEN, FakeGitHub  # noqa: E402

PUSH = {**bio_page.BIO_DEFAULTS, "enabled": True, "repo": "shoppingtimeisrael/shoppingtimeisrael.github.io", "branch": "main",
        "site_url": "https://shoppingtimeisrael.github.io/", "catalog": cat_cfg()}


def puts(gh):
    return [c["url"].rsplit("/contents/", 1)[1] for c in gh.calls if c["method"] == "PUT"]


def test_update_pushes_whole_site_then_only_changes(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    gh = FakeGitHub()
    assert bio_page.update_bio_page(db, PUSH, TOKEN, at(12, 11), session=gh, output_dir=tmp_path,
                                    niches=NICHES) == "pushed"
    assert puts(gh) == ["index.html", "p/aliexpress-a.html", "favorites.html", "assets/catalog.css",
                        "accessibility.html",
                        "assets/catalog.js", "privacy.html", "privacy-en.html", "terms.html", "terms-en.html",
                        "sitemap.xml", "robots.txt", "llms.txt"]
    assert all(c["json"]["branch"] == "main" for c in gh.calls if c["method"] == "PUT")
    assert "github.com/repos/shoppingtimeisrael/shoppingtimeisrael.github.io/contents/" in gh.calls[0]["url"]
    local = (tmp_path / "bio" / "p" / "aliexpress-a.html").read_text(encoding="utf-8")
    assert "למה נועה בחרה" in local and TOKEN not in local
    assert "localStorage" in (tmp_path / "bio" / "privacy.html").read_text(encoding="utf-8")

    # יום אחר, בלי פרסום חדש: שום דבר לא נדחף (גם לא index עם תאריך חדש)
    gh = FakeGitHub()
    assert bio_page.update_bio_page(db, PUSH, TOKEN, at(13, 11), session=gh, niches=NICHES) == "unchanged"
    assert puts(gh) == []

    # פרסום חדש: הבית, דף המוצר החדש, המועדפים, ה-sitemap ו-llms.txt
    publish(db, "b", at(13, 12))
    gh = FakeGitHub()
    assert bio_page.update_bio_page(db, PUSH, TOKEN, at(13, 13), session=gh, niches=NICHES) == "pushed"
    # גם הדף של a משתנה: b מופיע אצלו ב"עוד מציאות שאולי תאהבו"
    assert puts(gh) == ["index.html", "p/aliexpress-b.html", "p/aliexpress-a.html", "favorites.html", "sitemap.xml",
                        "llms.txt"]


def test_update_marks_big_price_change(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    bio_page.update_bio_page(db, PUSH, TOKEN, at(12, 11), session=FakeGitHub())
    save_sqlite([product(id="a", price=13.0)], db, "2026-12-14T09:00")   # המחיר כמעט הוכפל
    publish(db, "b", at(14, 12))
    gh = FakeGitHub()
    bio_page.update_bio_page(db, PUSH, TOKEN, at(14, 13), session=gh, output_dir=tmp_path)
    assert "p/aliexpress-a.html" in puts(gh)
    page = (tmp_path / "bio" / "p" / "aliexpress-a.html").read_text(encoding="utf-8")
    assert "ייתכן שהמחיר השתנה" in page
    other = (tmp_path / "bio" / "p" / "aliexpress-b.html").read_text(encoding="utf-8")
    assert "ייתכן שהמחיר השתנה" not in other.split('<section class="more"')[0]   # רק בכרטיס של a ב"עוד מציאות"


def test_catalog_off_keeps_old_bio_page(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    gh = FakeGitHub()
    off = {**PUSH, "catalog": cat_cfg(enabled=False)}
    bio_page.update_bio_page(db, off, TOKEN, at(12, 11), session=gh, output_dir=tmp_path)
    assert puts(gh) == ["index.html"]
    assert "catalog.js" not in (tmp_path / "bio" / "index.html").read_text(encoding="utf-8")


# ---------- הלוגו ----------

LOGO = {**PUSH, "logo_url": bio_page.LOGO_PATH}


def test_logo_files_exist_and_settings_point_to_them():
    import yaml
    from pathlib import Path
    from PIL import Image
    assert Image.open(bio_page.BRAND_FILES["assets/logo.png"]).size == (512, 512)
    assert Image.open(bio_page.BRAND_FILES["assets/logo_1080.png"]).size == (1080, 1080)
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    assert config["bio"]["logo_url"] == "assets/logo.png"


def test_logo_pushed_once_as_png_with_site(tmp_path):
    import base64
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    gh = FakeGitHub()
    bio_page.update_bio_page(db, LOGO, TOKEN, at(12, 11), session=gh, output_dir=tmp_path, niches=NICHES)
    assert puts(gh)[-2:] == ["assets/logo.png", "assets/logo_1080.png"]
    sent = next(c for c in gh.calls if c["method"] == "PUT" and c["url"].endswith("assets/logo.png"))
    raw = base64.b64decode(sent["json"]["content"])
    assert raw == bio_page.BRAND_FILES["assets/logo.png"].read_bytes() and raw[:8] == b"\x89PNG\r\n\x1a\n"
    assert (tmp_path / "bio" / "assets" / "logo_1080.png").read_bytes()[:4] == b"\x89PNG"
    gh = FakeGitHub()
    bio_page.update_bio_page(db, LOGO, TOKEN, at(13, 11), session=gh, niches=NICHES)
    assert puts(gh) == []                                               # לא משתנה = לא נדחף שוב
    assert bio_page.brand_files({**LOGO, "logo_url": ""}) == []          # לוגו טקסט / כתובת חיצונית
    assert bio_page.brand_files({**LOGO, "logo_url": "https://x/logo.png"}) == []


def test_logo_in_header_favicon_and_og_fallback():
    cfg = {**SITE_URL, "logo_url": bio_page.LOGO_PATH}
    no_image = [an_item("1", image="", images=[])]
    home = catalog.build_home(no_image, cfg)
    assert '<link rel="icon" type="image/png" href="assets/logo.png">' in home
    assert '<a class="logo" href="index.html"><img src="assets/logo.png"' in home
    assert ('<meta property="og:image" content="https://shoppingtimeisrael.github.io/assets/logo_1080.png">'
            in home)
    product = catalog.build_product(no_image[0], cfg)
    assert '<link rel="icon" type="image/png" href="../assets/logo.png">' in product
    assert '<img src="../assets/logo.png"' in product
    assert "assets/logo_1080.png" in product
    # עם תמונת מוצר - התמונה של המוצר ב-OG, לא הלוגו
    assert '<meta property="og:image" content="https://img/1.jpg">' in catalog.build_product(an_item(), cfg)
    # בלי site_url אין כתובת מלאה ל-OG, אבל ה-favicon נשאר
    bare = catalog.build_home(no_image, {**SITE, "logo_url": bio_page.LOGO_PATH})
    assert "og:image" not in bare and 'rel="icon"' in bare
    from src.publish import legal_pages
    legal = {"enabled": True, "operator_name": "x", "contact_email": "a@b.c", "effective_date": "1.1.2027"}
    assert 'rel="icon"' in legal_pages.build_page("privacy", "he", legal, cfg)
    assert 'rel="icon"' in legal_pages.build_page("privacy", "he", legal, {**bio_page.BIO_DEFAULTS, **{
        "logo_url": bio_page.LOGO_PATH}})
    # הדף הבודד (בלי קטלוג)
    old = bio_page.build_html([], {**bio_page.BIO_DEFAULTS, "logo_url": bio_page.LOGO_PATH})
    assert 'rel="icon"' in old and '<img src="assets/logo.png"' in old


def test_feature_toggle_and_addon_option():
    import yaml
    from pathlib import Path
    from src.core.features import FEATURES
    assert FEATURES["catalog"][0] == "catalog_enabled"
    addon = yaml.safe_load(Path("addon/config.yaml").read_text(encoding="utf-8"))
    assert addon["options"]["catalog_enabled"] is False and addon["options"]["catalog_whatsapp_url"] == ""
    assert "catalog_whatsapp_url" in addon["schema"]
