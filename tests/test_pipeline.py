"""בדיקות ל-pipeline, לסינון, לדירוג ולשמירה."""

import csv
import sqlite3

import pytest

from src.core.models import Product
from src.core.pipeline import check_filters, rank_products, run_pipeline
from src.sources.mock import MockSource

FILTERS = {
    "min_rating": 4.6, "min_positive_rate": 92, "min_orders": 500,
    "min_commission": 5, "min_price": 3, "max_price": 40,
}
CONFIG = {"sources": {"mock": {"filters": FILTERS, "categories": [{"name": "kitchen"}, {"name": "home"}]}}}


def make(**kw) -> Product:
    base = dict(source="t", id="1", title="x", price=10.0, orders=1000, rating=4.8, commission_rate=7.0)
    base.update(kw)
    return Product(**base)


def test_est_commission_per_sale():
    # $10 × 7.5% = $0.75
    assert make(price=10.0, commission_rate=7.5).est_commission_per_sale == pytest.approx(0.75)
    assert make(commission_rate=None).est_commission_per_sale == 0
    assert make(price=None).est_commission_per_sale == 0


def test_score_is_orders_times_price_times_commission():
    # 1000 הזמנות × $10 × 7.5% = $750
    assert make(orders=1000, price=10.0, commission_rate=7.5).score == pytest.approx(750)
    assert make(commission_rate=None).score == 0


def test_cheap_high_volume_can_lose_to_pricier_product():
    # הנוסחה החדשה מתגמלת מחיר: פחות הזמנות אבל עמלה גבוהה יותר למכירה
    cheap = make(id="cheap", orders=10000, price=2.0, commission_rate=7.0)   # $1,400
    pricey = make(id="pricey", orders=2000, price=20.0, commission_rate=7.0)  # $2,800
    assert [p.id for p in rank_products([cheap, pricey])] == ["pricey", "cheap"]


def test_filter_passes_good_product():
    assert check_filters(make(), FILTERS) is None


def test_filter_rejections():
    assert check_filters(make(price=2.5), FILTERS)
    assert check_filters(make(price=41), FILTERS)
    assert check_filters(make(orders=499), FILTERS)
    assert check_filters(make(commission_rate=4.9), FILTERS)
    assert check_filters(make(commission_rate=None), FILTERS)
    assert check_filters(make(rating=4.5), FILTERS)
    assert check_filters(make(price=None), FILTERS)


def test_filter_uses_positive_rate_when_no_rating():
    assert check_filters(make(rating=None, positive_rate=95.0), FILTERS) is None
    assert check_filters(make(rating=None, positive_rate=90.0), FILTERS)
    assert check_filters(make(rating=None, positive_rate=None), FILTERS)


def test_filter_boundaries_inclusive():
    assert check_filters(make(price=3, orders=500, commission_rate=5, rating=4.6), FILTERS) is None
    assert check_filters(make(price=40), FILTERS) is None


def test_rank_products_descending():
    ranked = rank_products([make(id="a", orders=100), make(id="b", orders=900), make(id="c", orders=500)])
    assert [p.id for p in ranked] == ["b", "c", "a"]


def test_mock_has_20_products():
    source = MockSource()
    assert len(source.all_products()) == 20
    assert all(p.category in ("kitchen", "home") for p in source.all_products())


def test_run_pipeline_with_mock(tmp_path):
    top = run_pipeline({"mock": MockSource()}, CONFIG, tmp_path, top_n=50)

    # 5 מוצרים נכשלים בכוונה במקור הדמה
    assert len(top) == 15
    assert [p.score for p in top] == sorted((p.score for p in top), reverse=True)
    # מקצף החלב: 15,600 × $6.99 × 9% ≈ $9,813.96
    assert top[0].id == "m03"
    assert top[0].score == pytest.approx(9813.96)
    assert all(p.affiliate_url for p in top)

    with sqlite3.connect(tmp_path / "affiliate_finder.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 15
        assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 15

    with open(tmp_path / "latest.csv", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 15 and rows[0]["rank"] == "1"
    assert float(rows[0]["est_commission_per_sale"]) == pytest.approx(6.99 * 0.09, abs=1e-4)


def test_old_db_without_new_column_is_migrated(tmp_path):
    db = tmp_path / "affiliate_finder.db"
    with sqlite3.connect(db) as conn:  # DB בסכמה הישנה, בלי est_commission_per_sale
        conn.execute("CREATE TABLE products (source TEXT, id TEXT, title TEXT, price REAL, "
                     "currency TEXT, orders INTEGER, rating REAL, positive_rate REAL, "
                     "commission_rate REAL, image_url TEXT, product_url TEXT, affiliate_url TEXT, "
                     "category TEXT, score REAL, first_seen TEXT, last_seen TEXT, "
                     "PRIMARY KEY (source, id))")
    run_pipeline({"mock": MockSource()}, CONFIG, tmp_path, top_n=3)
    with sqlite3.connect(db) as conn:
        value = conn.execute("SELECT est_commission_per_sale FROM products WHERE id='m03'").fetchone()[0]
    assert value == pytest.approx(0.6291)


def test_run_pipeline_twice_keeps_first_seen(tmp_path):
    run_pipeline({"mock": MockSource()}, CONFIG, tmp_path, top_n=3)
    run_pipeline({"mock": MockSource()}, CONFIG, tmp_path, top_n=3)
    with sqlite3.connect(tmp_path / "affiliate_finder.db") as conn:
        assert conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 6


def test_failing_source_does_not_crash(tmp_path):
    class Broken(MockSource):
        name = "broken"

        def search_products(self, category, filters):
            raise RuntimeError("boom")

    top = run_pipeline({"broken": Broken(), "mock": MockSource()}, CONFIG, tmp_path)
    assert len(top) == 15
