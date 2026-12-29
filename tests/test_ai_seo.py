"""מנועי AI: robots.txt, llms.txt, Organization JSON-LD ו"פרטי המוצר" כטקסט. הכול mock, בלי רשת."""

import re
from pathlib import Path
from urllib.robotparser import RobotFileParser

import pytest
import yaml

from src.publish import bio_page, catalog
from src.publish.product_facts import CATEGORY_USE, fact_rows, product_specs
from tests.test_approval import at
from tests.test_bio_page import publish
from tests.test_catalog import SITE, SITE_URL, an_item, two_items
from tests.test_seo import BASE, FakeRepo, json_ld, update

BOTS = ["GPTBot", "OAI-SearchBot", "ClaudeBot", "PerplexityBot", "Google-Extended", "Bingbot"]


# ---------- robots.txt ----------

def test_robots_allows_each_ai_crawler_by_name():
    text = catalog.build_robots(SITE_URL)
    groups = [g.splitlines() for g in text.strip().split("\n\n")]
    parser = RobotFileParser()
    parser.parse(text.splitlines())
    for bot in BOTS:
        assert [f"User-agent: {bot}", "Allow: /"] in groups
        assert parser.can_fetch(bot, BASE + "p/aliexpress-1.html")
    assert ["User-agent: *", "Allow: /"] in groups and "Disallow" not in text


# ---------- llms.txt ----------

def test_llms_says_what_the_site_is_and_links_pages():
    text = catalog.build_llms(two_items(), SITE_URL, {"privacy.html": "מדיניות פרטיות"})
    assert text.startswith("# Shopping time\n\n> ")
    for part in ("AliExpress home & kitchen finds and gifts", "לבית ולמטבח, וגם מתנות", "Israel", "affiliate links", "AI character",
                 "קישורי שותפים", "נועה היא דמות AI"):
        assert part in text
    assert f"[דף הבית]({BASE})" in text and f"[מדיניות פרטיות]({BASE}privacy.html)" in text
    assert f"({BASE}accessibility.html)" in text and "(https://t.me/shoppingtime_il)" in text
    assert f'[מחבת "פלא"]({BASE}p/aliexpress-1.html): כלי בישול · ₪59' in text


def test_llms_top_products_by_orders_limited_and_escaped():
    items = [an_item(str(n), name=f"מוצר {n}", orders=n) for n in range(15)]
    links = re.findall(r"p/aliexpress-(\d+)\.html", catalog.build_llms(items, SITE_URL))
    assert links == [str(n) for n in range(14, 4, -1)]
    text = catalog.build_llms([an_item(name="א](https://evil)\n# ב")], SITE_URL)
    assert "[א\\](https://evil) # ב](" in text


def test_llms_without_site_url_or_products():
    text = catalog.build_llms([], SITE)
    assert "[דף הבית](/)" in text and "מוצרים מובילים" not in text


def test_llms_pushed_on_every_publish_and_only_when_changed(tmp_path):
    db, repo = tmp_path / "db.sqlite", FakeRepo()
    publish(db, "a", at(12, 9))
    update(db, repo, at(12, 11))
    first = repo.text("llms.txt")
    assert BASE + "p/aliexpress-a.html" in first and BASE + "terms.html" in first
    assert update(db, repo, at(13, 11)) == "unchanged"
    publish(db, "b", at(14, 9))
    update(db, repo, at(14, 11))
    assert BASE + "p/aliexpress-b.html" in repo.text("llms.txt")


# ---------- Organization ----------

def test_home_organization_same_as_from_settings():
    social = {"instagram": "https://www.instagram.com/x/", "facebook": "https://www.facebook.com/1",
              "telegram": "https://t.me/shoppingtime_il"}
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    assert set(config["social"]) == set(social)
    cfg = bio_page.bio_settings({**config, "social": social})
    data = json_ld(catalog.build_home(two_items(), cfg))
    assert data["@type"] == "Organization" and data["name"] == "Shopping time" and data["url"] == BASE
    assert data["logo"] == BASE + "assets/logo_1080.png"
    assert data["sameAs"] == list(social.values())
    assert "Organization" not in catalog.build_product(an_item(), cfg)


def test_home_same_as_includes_our_instagram():
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    assert config["social"]["instagram"] == "https://www.instagram.com/shoppingtime.il/"
    data = json_ld(catalog.build_home(two_items(), bio_page.bio_settings(config)))
    assert data["sameAs"] == [config["social"][name] for name in ("instagram", "facebook", "telegram")]


def test_organization_skips_empty_and_non_https():
    cfg = {**SITE_URL, "social": {"instagram": "", "facebook": "javascript:x", "telegram": "https://t.me/a"}}
    assert json_ld(catalog.build_home([], cfg))["sameAs"] == ["https://t.me/a"]
    assert "sameAs" not in json_ld(catalog.build_home([], SITE_URL))


# ---------- פרטי המוצר ----------

@pytest.mark.parametrize("title, specs", [
    ("Pre-Seasoned Cast Iron Skillet 26cm", {"מידות": '26 ס"מ', "חומר": "ברזל יצוק"}),
    ("Towel 3 pack 40*60cm", {"מידות": '40×60 ס"מ', "כמות יחידות": "3"}),
    ("Bottle 500/750ml", {"נפח": '500/750 מ"ל'}),
    ("14-in-1 Vegetable Chopper", {"שימושים": "14 ב-1"}),
    ("Digital Kitchen Scale 5kg", {"משקל / עומס": '5 ק"ג'}),
    # לא ודאי = לא נכתב
    ("Stainless Steel Cleaner", {}), ("Brush for 500ml bottle", {}), ("Silicone-free Pan", {}),
    ("Pot 1,5L", {}), ("Bottle 500ml-1L", {}), ("5LED Light", {}), ("Sink Drain Rack", {}), ("", {}),
])
def test_specs_only_what_the_title_says(title, specs):
    assert dict(product_specs(title)) == specs


def test_every_category_has_text_without_banned_claims():
    from src.content.writer import BANNED_PHRASES
    assert set(CATEGORY_USE) == set(catalog.CATEGORY_LABELS)
    text = " ".join(" ".join(pair) for pair in CATEGORY_USE.values())
    assert not [p for p in BANNED_PHRASES if p in text]


def test_product_page_has_details_as_text():
    page = catalog.build_product(an_item(title="Frying Pan 28cm"), SITE_URL)
    section = page.split('<section class="why details">')[1].split("</section>")[0]
    plain = re.sub(r"<[^>]+>", " ", section)
    for part in ("פרטי המוצר", "מה זה פותר", "בישול וטיגון בבית", "למי זה מתאים", "למי שמבשל בבית",
                 "לפי שם המוצר בחנות", "₪59", "12.12.2026"):
        assert part in " ".join(plain.split())
    assert "<bdi>28</bdi>" in section and "img" not in section


def test_details_missing_data_is_left_out():
    assert fact_rows({"category": "unknown", "title": "Rack"}) == []
    page = catalog.build_product(an_item(category="", price_ils=None), SITE_URL)
    assert "פרטי המוצר" not in page


def test_catalog_items_carry_title_for_specs(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    item = catalog.catalog_items(db, SITE["catalog"])[0]
    assert item["title"] and item["orders"] > 0
