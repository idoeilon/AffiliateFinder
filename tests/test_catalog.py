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
