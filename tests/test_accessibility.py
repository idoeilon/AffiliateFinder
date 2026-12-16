"""נגישות באתר הקטלוג (ת"י 5568 / WCAG AA ככל שאפשר באתר סטטי): alt, lang/dir, כותרות, תוויות,
aria-label, ניגודיות צבעי המיתוג, הצהרת נגישות - וניווט פנימי (רק "לקנייה" יוצא מהאתר)."""

import re
from html.parser import HTMLParser

from src.publish import bio_page, catalog
from tests.test_approval import at
from tests.test_bio_page import publish
from tests.test_catalog import SITE, an_item, cat_cfg

LEGAL = {"enabled": True, "operator_name": "נועה בע\"מ", "contact_email": "a11y@example.com",
         "effective_date": "1.1.2027"}
CFG = {**SITE, "logo_url": bio_page.LOGO_PATH, "legal": LEGAL,
       "catalog": cat_cfg(whatsapp_url="https://whatsapp.com/channel/abc")}


class Page(HTMLParser):
    """אוסף את מה שצריך לבדיקה: תגיות עם המאפיינים שלהן, כותרות ותוויות."""

    def __init__(self, text):
        super().__init__(convert_charrefs=True)
        self.tags, self.headings, self.labels = [], [], set()
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs))
        if re.fullmatch(r"h[1-6]", tag):
            self.headings.append(int(tag[1]))
        if tag == "label" and attrs.get("for"):
            self.labels.add(attrs["for"])

    def all(self, tag):
        return [a for t, a in self.tags if t == tag]


def site(tmp_path):
    db = tmp_path / "db.sqlite"
    for n, pid in enumerate(["a", "b", "c"]):
        publish(db, pid, at(12, 9 + n))
    _, files = catalog.site_files(db, CFG, at(12, 12))
    return {path: content for path, content, _, _ in files if path.endswith(".html")}


def test_every_page_lang_dir_alt_headings_labels_and_links(tmp_path):
    pages = site(tmp_path)
    assert {"index.html", "favorites.html", "accessibility.html", "privacy.html", "p/aliexpress-a.html"} <= set(pages)
    for path, text in pages.items():
        page = Page(text)
        (html_attrs,) = page.all("html")
        english = path.endswith("-en.html")
        assert html_attrs.get("lang") == ("en" if english else "he"), path
        assert html_attrs.get("dir") == ("ltr" if english else "rtl"), path
        for img in page.all("img"):
            assert "alt" in img, (path, img)
            if "/logo" not in img.get("src", ""):            # תמונת מוצר: alt בעברית = שם המוצר
                assert img["alt"].strip() and re.search(r"[֐-׿]", img["alt"]), (path, img)
        assert page.headings and page.headings[0] == 1 and page.headings.count(1) == 1, path
        for before, after in zip(page.headings, page.headings[1:]):
            assert after <= before + 1, (path, page.headings)   # בלי קפיצה (h1 -> h3)
        for field in page.all("input") + page.all("select"):
            assert field.get("id") in page.labels or field.get("aria-label"), (path, field)
        for button in page.all("button"):
            assert button.get("aria-label"), (path, button)
        for link in page.all("a"):
            if link.get("target") == "_blank":
                assert "noopener" in link.get("rel", ""), (path, link)
                if path in ("privacy.html", "privacy-en.html", "terms.html", "terms-en.html"):
                    continue
                assert "לשונית חדשה" in link.get("aria-label", ""), (path, link)
        if not path.startswith(("privacy", "terms")):
            assert 'class="skip" href="#main"' in text and 'id="main"' in text, path
        assert 'accessibility.html">הצהרת נגישות</a>' in text, path      # קישור בתחתית כל דף


def test_heart_join_and_search_are_labelled():
    page = catalog.build_home([an_item("1"), an_item("2", niche="home", category="laundry", category_label="כביסה")],
                              CFG)
    assert 'class="fav" type="button" data-slug="aliexpress-1" aria-pressed="false" aria-label="שמירה במועדפים"' in page
    assert 'aria-label="הצטרפות לערוץ הטלגרם (נפתח בלשונית חדשה)"' in page
    assert 'aria-label="הצטרפות לערוץ הוואטסאפ (נפתח בלשונית חדשה)"' in page
    assert '<label class="sr" for="q">חיפוש מוצר</label>' in page
    assert '<label class="sr" for="cat">סינון לפי קטגוריה</label>' in page
    assert 'btn.setAttribute("aria-label"' in catalog.JS                # הלב מתעדכן גם אחרי לחיצה
    no_logo = catalog.build_home([], {**SITE, "logo_url": ""})
    assert 'aria-label="Shopping time - דף הבית"><span aria-hidden="true">🛍️</span>' in no_logo


# ---------- ניגודיות ----------

def test_brand_colors_meet_aa_contrast():
    pal = catalog.PALETTE
    for fg, bg, minimum, what in catalog.CONTRAST_PAIRS:
        ratio = catalog.contrast(pal[fg], pal[bg])
        assert ratio >= minimum, f"{what}: {pal[fg]} על {pal[bg]} = {ratio:.2f} < {minimum}"
    # הכתום המקורי עם טקסט לבן לא עובר - ולא נשאר ב-CSS
    assert catalog.contrast("#ffffff", "#ff7a45") < 4.5
    for old in ("#ff7a45", "#e4572e", "#229ed9", "#25d366"):
        assert old not in catalog.CSS, old
    assert "%(" not in catalog.CSS and "%%" not in catalog.CSS            # כל הצבעים הוצבו
    assert ":focus-visible{outline:3px solid" in catalog.CSS
    assert catalog.contrast("#000000", "#ffffff") > 20.9


def test_legal_pages_use_accessible_accent():
    from src.publish import legal_pages
    assert "#e4572e" not in legal_pages.EXTRA_CSS
    assert catalog.contrast("#a8380b", "#ffffff") >= 4.5


# ---------- הצהרת נגישות ----------

def test_accessibility_statement_content_and_contact():
    page = catalog.build_accessibility(CFG, [an_item("1")])
    assert '<html lang="he" dir="rtl">' in page and "<h1>הצהרת נגישות</h1>" in page
    assert 'ת"י 5568' in page and "WCAG" in page
    for heading in ("מה הונגש", "מה ידוע כחסר", "נתקלת בבעיה?"):
        assert f"<h2>{heading}</h2>" in page
    assert "בלי כתוביות" in page                                          # סרטוני המוכרים
    assert '<a href="mailto:a11y@example.com">a11y@example.com</a>' in page
    assert "עודכנה 1.1.2027" in page
    bare = catalog.build_accessibility({**SITE, "legal": {}}, [])
    assert "mailto:" not in bare and "כתובת הקשר בפרופיל" in bare


def test_statement_in_sitemap_and_legal_footer():
    from src.publish import legal_pages
    url = {**CFG, "site_url": "https://noa.github.io/shop/"}
    assert "<loc>https://noa.github.io/shop/accessibility.html</loc>" in catalog.build_sitemap([], url, [])
    assert 'accessibility.html">הצהרת נגישות' in legal_pages.build_page("privacy", "he", LEGAL, CFG)
    assert "הצהרת נגישות" not in legal_pages.build_page("privacy", "he", LEGAL, bio_page.BIO_DEFAULTS)


# ---------- ניווט פנימי: לא להוציא את הגולש מהאתר ----------

def test_card_image_name_price_go_to_product_page_only_buy_leaves():
    page = catalog.build_home([an_item("1")], CFG)
    card = page.split('<article class="card"')[1].split("</article>")[0]
    link = card.split('<a class="open" href="p/aliexpress-1.html">')[1].split("</a>")[0]
    assert "<img" in link and '<h2 class="name">' in link and 'class="price"' in link
    external = [a for t, a in Page(card).tags if t == "a" and not a["href"].startswith("p/")]
    assert len(external) == 1 and external[0]["class"] == "buy"
    assert external[0]["target"] == "_blank" and external[0]["rel"] == "noopener sponsored nofollow"
    assert external[0]["aria-label"] == "לקנייה ב-AliExpress (נפתח בלשונית חדשה, קישור שותפים)"
    assert '<svg class="ext" aria-hidden="true"' in card


def test_related_items_same_category_then_niche_max_four():
    me = an_item("1", category="cookware", niche="kitchen")
    others = [an_item("2", category="laundry", niche="home"),
              an_item("3", category="cookware", niche="kitchen"),
              an_item("4", category="coffee_tea", niche="kitchen"),
              an_item("5", category="cookware", niche="kitchen"),
              an_item("6", category="bakeware", niche="kitchen"),
              an_item("7", category="kitchen_tools", niche="kitchen")]
    related = catalog.related_items(me, [me, *others])
    assert [i["product_id"] for i in related] == ["3", "5", "4", "6"]
    assert catalog.related_items(an_item("9", category="", niche=""), others) == []


def test_product_page_back_button_on_top_and_more_finds():
    me = an_item("1")
    related = [an_item(str(n)) for n in range(2, 6)]
    page = catalog.build_product(me, CFG, related)
    top = page.split("<main")[0]
    assert '<a class="back top-back" href="../index.html"><span aria-hidden="true">→</span> חזרה לכל המציאות</a>' in top
    more = page.split('<section class="more"')[1].split("</section>")[0]
    assert "<h2 id=\"more-title\">עוד מציאות שאולי תאהבו</h2>" in more
    assert more.count('<article class="card"') == 4 and '<h3 class="name">' in more
    for n in range(2, 6):
        assert f'<a class="open" href="../p/aliexpress-{n}.html">' in more
    assert 'class="more"' not in catalog.build_product(me, CFG, [])
