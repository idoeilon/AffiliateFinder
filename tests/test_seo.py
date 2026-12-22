"""SEO באתר הקטלוג: אימות Google, sitemap + robots, title / תיאור / JSON-LD לדף מוצר,
והגנה על קבצים ב-repo שהמערכת לא יצרה. הכול mock: DB זמני ו-GitHub מדומה, בלי רשת."""

import base64
import json
import re
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import yaml

from src.publish import bio_page, catalog, catalog_status
from tests.test_approval import at
from tests.test_bio_page import TOKEN, publish
from tests.test_catalog import PUSH, SITE, SITE_URL, an_item, two_items

BASE = "https://shoppingtimeisrael.github.io/"
VERIFICATION = "tYBVvcOU6taNtXj2rtqZ-SbqsOH4yhyXI6sbF5ujql0"
TAG = f'<meta name="google-site-verification" content="{VERIFICATION}" />'
LEGAL = ["privacy.html", "privacy-en.html", "terms.html", "terms-en.html"]


class FakeRepo:
    """repo בזיכרון עם Contents API: GET / PUT / DELETE על קבצים אמיתיים."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        self.deleted = []

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        path = url.rsplit("/contents/", 1)[1]
        if method == "GET":
            if path in self.files:
                return SimpleNamespace(status_code=200, json=lambda: {"sha": "abc"})
            return SimpleNamespace(status_code=404, json=lambda: {"message": "Not Found"})
        if method == "DELETE":
            del self.files[path]
            self.deleted.append(path)
            return SimpleNamespace(status_code=200, json=lambda: {})
        assert method == "PUT"
        self.files[path] = base64.b64decode(json["content"])
        return SimpleNamespace(status_code=201, json=lambda: {"commit": {"sha": "abc1234"}, "content": {}})

    def text(self, path):
        return self.files[path].decode("utf-8")


def update(db, repo, now, cfg=PUSH):
    return bio_page.update_bio_page(db, cfg, TOKEN, now, session=repo)


def head_value(page, pattern):
    found = re.findall(pattern, page.split("</head>")[0])
    assert len(found) == 1, found
    return found[0]


def title_of(page):
    return head_value(page, r"<title>(.*?)</title>")


def description_of(page):
    return head_value(page, r'<meta name="description" content="(.*?)">')


def json_ld(page):
    return json.loads(head_value(page, r'<script type="application/ld\+json">(.*?)</script>'))


# ---------- אימות Google ----------

def test_google_verification_from_settings_in_home_head_only():
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    assert config["seo"]["google_verification"] == VERIFICATION
    cfg = bio_page.bio_settings(config, {"catalog_enabled": True})
    assert TAG in catalog.build_home(two_items(), cfg).split("</head>")[0]
    assert "google-site-verification" not in catalog.build_product(an_item(), cfg)
    # הערך רק בהגדרות, לא בקוד
    assert all(VERIFICATION not in p.read_text(encoding="utf-8") for p in Path("src").rglob("*.py"))


def test_google_verification_empty_and_escaped():
    assert "google-site-verification" not in catalog.build_home([], SITE)
    page = catalog.build_home([], {**SITE, "seo": {"google_verification": '"><script>'}})
    assert 'content="&quot;&gt;&lt;script&gt;" />' in page


# ---------- sitemap + robots ----------

def sitemap_dates(repo):
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    root = ElementTree.fromstring(repo.files["sitemap.xml"])
    return {url.findtext(ns + "loc"): url.findtext(ns + "lastmod") for url in root}


def test_publish_creates_robots_and_sitemap_with_lastmod_everywhere(tmp_path):
    db, repo = tmp_path / "db.sqlite", FakeRepo()
    publish(db, "a", at(12, 9))
    update(db, repo, at(12, 11))
    assert repo.text("robots.txt") == f"User-agent: *\nAllow: /\n\nSitemap: {BASE}sitemap.xml\n"
    dates = sitemap_dates(repo)
    assert set(dates) == {BASE, BASE + "p/aliexpress-a.html", BASE + "accessibility.html",
                          *(BASE + name for name in LEGAL)}
    assert set(dates.values()) == {at(12, 9).date().isoformat()}

    # פרסום חדש: הבית והמוצר החדש מתעדכנים; המוצר הישן והדפים המשפטיים (שלא השתנו) נשארים
    publish(db, "b", at(14, 9))
    update(db, repo, at(14, 11))
    dates = sitemap_dates(repo)
    old, new = at(12, 9).date().isoformat(), at(14, 9).date().isoformat()
    assert dates[BASE] == dates[BASE + "p/aliexpress-b.html"] == new
    assert dates[BASE + "p/aliexpress-a.html"] == dates[BASE + "privacy.html"] == old

    # הדף המשפטי השתנה: lastmod חדש
    cfg = {**PUSH, "legal": {"operator_name": "מפעיל אחר"}}
    update(db, repo, at(15, 11), cfg)
    assert sitemap_dates(repo)[BASE + "privacy.html"] == at(15, 11).date().isoformat()
    assert update(db, repo, at(16, 11), cfg) == "unchanged"


def test_robots_without_site_url_has_no_sitemap_line():
    assert catalog.build_robots(SITE) == "User-agent: *\nAllow: /\n"


# ---------- דף מוצר ----------

def test_product_page_seo_head():
    page = catalog.build_product(an_item(), SITE_URL)
    assert '<html lang="he" dir="rtl">' in page
    assert title_of(page) == "מחבת &quot;פלא&quot; · Shopping time"
    assert description_of(page) == "מחבת &quot;פלא&quot; ב-₪59. מחבת שלא נדבק לה כלום."
    assert f'<link rel="canonical" href="{BASE}p/aliexpress-1.html">' in page
    assert json_ld(page) == {
        "@context": "https://schema.org", "@type": "Product", "name": 'מחבת "פלא"',
        "image": ["https://img/1.jpg", "https://img/2.jpg"], "url": BASE + "p/aliexpress-1.html",
        "offers": {"@type": "Offer", "price": "59", "priceCurrency": "ILS", "url": BASE + "p/aliexpress-1.html"}}
    for fake in ("aggregateRating", "ratingValue", "reviewCount", '"review"'):
        assert fake not in page


def test_product_page_seo_without_price_why_or_images():
    page = catalog.build_product(an_item(price_ils=None, why="", images=[], image=""), SITE_URL)
    data = json_ld(page)
    assert "offers" not in data and "image" not in data
    assert description_of(page).startswith("מחבת &quot;פלא&quot;. מציאה שבחרה נועה")


def test_json_ld_cannot_break_out_of_script_tag():
    name = "</script><script>alert(1)</script> & עוד"
    page = catalog.build_product(an_item(name=name), SITE_URL)
    assert "<script>alert" not in page and json_ld(page)["name"] == name


def test_titles_and_descriptions_unique_even_for_same_name(tmp_path):
    db, repo = tmp_path / "db.sqlite", FakeRepo()
    for hour, (pid, name) in enumerate([("a", "סל כביסה"), ("b", "סל כביסה"), ("c", "מתקן ייבוש")], 8):
        publish(db, pid, at(12, hour), name)
    update(db, repo, at(12, 12))
    pages = {pid: repo.text(f"p/aliexpress-{pid}.html") for pid in "abc"}
    assert len({title_of(p) for p in pages.values()}) == 3
    assert len({description_of(p) for p in pages.values()}) == 3
    assert title_of(pages["a"]) == "סל כביסה (מוצר a) · Shopping time"
    assert title_of(pages["c"]) == "מתקן ייבוש · Shopping time"


# ---------- קבצים שלא נוצרו כאן ----------

def test_publish_never_deletes_files_it_did_not_create(tmp_path):
    foreign = {"google1234567890abcdef.html": b"google-site-verification: google1234567890abcdef.html",
               "CNAME": b"shop.example", ".nojekyll": b"", "p/manual.html": b"mine",
               "p/aliexpress-x.html": b"not ours", "assets/extra.png": b"png"}
    db, repo = tmp_path / "db.sqlite", FakeRepo(foreign)
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10))
    update(db, repo, at(12, 11))

    # b הוסתר: הדף שלנו נמחק מיד. x הוסתר ורשום כ"נראה", אבל את הדף שלו לא אנחנו דחפנו
    from src.core.events import set_state
    set_state(db, bio_page.PRODUCT_SEEN_PREFIX + "aliexpress-x", "2026-01-01")
    catalog_status.set_hidden(db, "b", True)
    catalog_status.set_hidden(db, "x", True)
    update(db, repo, at(12, 12))
    assert repo.deleted == ["p/aliexpress-b.html"]

    # גם אחרי יותר מ-30 יום, כשכל המוצרים יצאו
    catalog_status.set_hidden(db, "a", True)
    update(db, repo, at(12, 12) + timedelta(days=60))
    assert repo.deleted == ["p/aliexpress-b.html", "p/aliexpress-a.html"]
    assert {path: repo.files.get(path) for path in foreign} == foreign
