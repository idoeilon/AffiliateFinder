"""רעננות האיתור: סבב יומי של ביטויים, מזהי קטגוריה וערוצים (sales / hot / newest), ורישום חדשים מול
מועמדים שנראו כבר. ה-cooldown לא משתנה."""

from datetime import date, timedelta
from pathlib import Path

from src.content.seasonal import with_keywords
from src.core import discovery, pipeline
from src.core.models import Product
from src.core.storage import record_candidates, save_sqlite
from src.sources.aliexpress import AliExpressSource
from tests.test_aliexpress import CREDS, FakeSession, raw

ROOT = Path(__file__).resolve().parents[1]
DAY = date(2026, 12, 27)


def config(**disc):
    return {
        "discovery": {"enabled": True, "keywords_per_day": 2, "sorts": ["sales", "hot", "newest"],
                      "feed_pages": 2, "feed_depth": 6,
                      "feeds": {"hot": {"promotion_name": "HOT", "category_ids": ["15"]},
                                "newest": {"promotion_name": "NEW", "category_ids": ["15"], "depth": 2}},
                      "category_map": {"200000920": "cookware"}, **disc},
        "sources": {"aliexpress": {"categories": [
            {"name": "cookware", "category_ids": "200000920", "keywords": ["pan", "pot"],
             "keyword_pool": ["wok", "lid", "steamer", "tray"]},
            {"name": "lighting", "category_ids": "39", "keywords": "led", "category_id_pool": ["1504"]},
        ]}},
    }


def categories(cfg):
    return {c["name"]: c for c in cfg["sources"]["aliexpress"]["categories"]}


def test_disabled_changes_nothing():
    cfg = config(enabled=False)
    assert discovery.apply(cfg, DAY) is cfg


def test_keywords_ids_and_sort_rotate_daily():
    days = [discovery.apply(config(), DAY + timedelta(days=i)) for i in range(6)]
    sorts = [d["_discovery_plan"]["sort"] for d in days]
    assert sorts[:3] == sorts[3:] and set(sorts) == {"sales", "hot", "newest"}
    phrases = [tuple(categories(d)["cookware"]["keywords"]) for d in days]
    assert all(p[:2] == ("pan", "pot") and len(p) == 4 for p in phrases)    # הקבועים כל יום + 2 מתחלפים
    assert len({p[2:] for p in phrases}) == 2                                # החלון מתחלף
    assert {w for p in phrases for w in p[2:]} == {"wok", "lid", "steamer", "tray"}   # כל הביטויים מגיעים לתורם
    ids = {categories(d)["lighting"]["category_ids"] for d in days}
    assert ids == {"39", "1504"}
    assert all("keyword_pool" not in categories(d)["cookware"] for d in days)  # לא נשלח ל-API


def test_same_day_same_plan():
    assert discovery.apply(config(), DAY) == discovery.apply(config(), DAY)


def test_feeds_only_on_hot_and_newest_with_moving_pages():
    plans = {}
    for i in range(9):
        d = discovery.apply(config(), DAY + timedelta(days=i))
        plans.setdefault(d["_discovery_plan"]["sort"], []).append(d["sources"]["aliexpress"].get("feeds"))
    assert all(f is None for f in plans["sales"])
    hot = [f[0] for f in plans["hot"]]
    assert {f["promotion_name"] for f in hot} == {"HOT"}
    assert len({tuple(f["pages"]) for f in hot}) == 3                          # החלון זז: 1-2, 3-4, 5-6
    assert all(max(f["pages"]) <= 6 for f in hot)
    assert all(f[0]["pages"] == [1, 2] for f in plans["newest"])               # depth: 2 לערוץ הזה
    assert hot[0]["category_map"] == {"200000920": "cookware"}


def test_seasonal_keywords_survive_the_rotation():
    """העונתיים מתווספים אחרי הסבב (כמו ב-main.job), אז הם בחיפוש בכל יום."""
    for i in range(4):
        cfg = with_keywords(discovery.apply(config(), DAY + timedelta(days=i)), {"cookware": ["hanukkah pan"]})
        assert "hanukkah pan" in categories(cfg)["cookware"]["keywords"]


def test_production_settings_rotate_and_keep_cooldown():
    from src.content.runner import CONTENT_DEFAULTS
    from src.core.settings import load_config
    cfg = load_config(ROOT / "settings.yaml")
    assert discovery.settings(cfg)["enabled"] is True
    assert int({**CONTENT_DEFAULTS, **cfg["content"]}["cooldown_days"]) == 30
    first, second = discovery.apply(cfg, DAY), discovery.apply(cfg, DAY + timedelta(days=1))
    assert categories(first)["cookware"]["keywords"] != categories(second)["cookware"]["keywords"]
    feeds = discovery.settings(cfg)["feeds"]
    assert {"hot", "newest"} <= set(feeds) and set(discovery.settings(cfg)["sorts"]) == {"sales", "hot", "newest"}


# ---------- ערוץ featuredpromo ----------

def promo_response(items):
    return {"aliexpress_affiliate_featuredpromo_products_get_response": {"resp_result": {
        "resp_code": 200, "result": {"products": {"product": items}}}}}


def test_search_feed_maps_categories_and_skips_other_niches():
    session = FakeSession(promo_response([
        {**raw("1"), "second_level_category_id": 200000920, "first_level_category_id": 15},
        {**raw("2"), "second_level_category_id": 100006664, "first_level_category_id": 15},   # חיות - לא שלנו
        {**raw("3"), "second_level_category_id": 1504, "first_level_category_id": 39},
    ]))
    source = AliExpressSource({"call_interval": 0, "page_size": 50}, credentials=CREDS, session=session)
    found = source.search_feed({"name": "hot:HOT", "promotion_name": "HOT", "category_ids": ["15"], "pages": [3],
                                "category_map": {"200000920": "cookware", "39": "lighting"}})
    assert [(p.id, p.category) for p in found] == [("1", "cookware"), ("3", "lighting")]
    params = session.calls[0]
    assert params["method"] == "aliexpress.affiliate.featuredpromo.products.get"
    assert params["promotion_name"] == "HOT" and str(params["page_no"]) == "3" and params["category_id"] == "15"


def test_search_feed_failure_returns_what_it_has():
    session = FakeSession({"error_response": {"code": "InvalidParameter", "msg": "bad promo"}})
    source = AliExpressSource({"call_interval": 0}, credentials=CREDS, session=session)
    assert source.search_feed({"name": "x", "promotion_name": "HOT", "category_ids": ["15"], "pages": [1]}) == []


class FeedSource:
    name = "aliexpress"

    def __init__(self, regular, feed):
        self.regular, self.feed = regular, feed

    def search_products(self, category, filters):
        return [p for p in self.regular if p.category == category["name"]]

    def search_feed(self, feed):
        return list(self.feed)

    def get_commission(self, product):
        return product.commission_rate


def prod(pid, **kw):
    base = dict(source="aliexpress", id=pid, title=f"Kitchen Pan {pid}", price=9.0, orders=900, positive_rate=98.0,
                commission_rate=7.0, category="cookware")
    base.update(kw)
    return Product(**base)


def test_feed_products_get_the_same_filters_and_no_duplicates():
    regular = [prod("1")]
    feed = [prod("1"), prod("2"), prod("3", orders=10), prod("4", title="Pan Shoe Rack"), prod("5", price=99)]
    cfg = {"filters": {"min_orders": 200, "max_price": 40, "exclude_keywords": ["shoe"]},
           "categories": [{"name": "cookware"}],
           "feeds": [{"name": "hot:HOT"}]}
    passed, fetched = pipeline.collect_from_source(FeedSource(regular, feed), cfg)
    assert [p.id for p in passed] == ["1", "2"] and fetched == 5


def test_source_without_feeds_is_unchanged():
    class Plain:
        name = "mock"

        def search_products(self, category, filters):
            return [prod("1")]

        def get_commission(self, product):
            return 7.0
    passed, _ = pipeline.collect_from_source(Plain(), {"categories": [{"name": "cookware"}],
                                                       "feeds": [{"name": "hot"}]})
    assert [p.id for p in passed] == ["1"]


# ---------- חדשים מול נראו כבר ----------

def test_record_candidates_counts_new_vs_seen(tmp_path):
    db = tmp_path / "db.sqlite"
    save_sqlite([prod("old")], db, "2026-12-01T09:00:00")          # היסטוריה מלפני הטבלה
    assert record_candidates([prod("old"), prod("a"), prod("b")], db, "2026-12-27T09:00:00") == (2, 1)
    assert record_candidates([prod("a"), prod("c"), prod("c")], db, "2026-12-28T09:00:00") == (1, 1)
    import sqlite3
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT times, first_seen FROM candidates_seen WHERE id='a'").fetchone() == \
            (2, "2026-12-27T09:00:00")


def test_run_pipeline_reports_freshness(tmp_path, caplog):
    cfg = {"sources": {"aliexpress": {"filters": {}, "categories": [{"name": "cookware"}]}},
           "pipeline": {"require_verified_commission": False}}

    class Source(FeedSource):
        def generate_link(self, product):
            return "https://s.click.example/x"

        def get_commissions(self, products):
            return {p.id: 7.0 for p in products}
    with caplog.at_level("INFO"):
        first = pipeline.run_pipeline({"aliexpress": Source([prod("1"), prod("2")], [])}, cfg, tmp_path)
        second = pipeline.run_pipeline({"aliexpress": Source([prod("2"), prod("3")], [])}, cfg, tmp_path)
    assert first.freshness == {"aliexpress": {"new": 2, "seen": 0}}
    assert second.freshness == {"aliexpress": {"new": 1, "seen": 1}}
    assert any("רעננות - 1 מועמדים חדשים, 1 נראו כבר" in r.getMessage() for r in caplog.records)


def test_category_without_pool_keeps_its_keywords():
    cfg = config()
    del cfg["sources"]["aliexpress"]["categories"][0]["keyword_pool"]
    assert categories(discovery.apply(cfg, DAY))["cookware"]["keywords"] == ["pan", "pot"]


def test_freshness_not_recorded_when_output_is_not_written(tmp_path):
    class Broken(FeedSource):
        def search_products(self, category, filters):
            raise RuntimeError("boom")
    cfg = {"sources": {"aliexpress": {"filters": {}, "categories": [{"name": "cookware"}]}}}
    result = pipeline.run_pipeline({"aliexpress": Broken([], [])}, cfg, tmp_path)
    assert not result.saved and result.freshness == {}
    assert not (tmp_path / "affiliate_finder.db").exists()


def test_feed_products_get_lego_and_blocks_rules():
    """מוצר מערוץ hot / newest עובר את אותה פסילה של LEGO / זיכיונות כמו החיפוש הרגיל."""
    lego = prod("f1", title="Flower bouquet compatible with LEGO bricks", category="home_gadgets")
    fine = prod("f2", title="Stainless kitchen gadget organizer", category="home_gadgets")
    source = FeedSource([], [lego, fine])
    cfg = {"filters": {}, "categories": [{"name": "home_gadgets"}], "feeds": [{"name": "hot:x"}]}
    passed, _ = pipeline.collect_from_source(source, cfg)
    assert [p.id for p in passed] == ["f2"]
