"""בדיקות ל-pipeline, לסינון, לדירוג ולשמירה."""

import csv
import sqlite3

import pytest

from src.core.models import Product
from src.core.pipeline import (
    check_filters, dedupe, normalize_title, rank_products, run_pipeline, select_top,
)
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
    # בלי תקרה לקטגוריה (13 ממוצרי הדמה ב-kitchen); התקרה נבדקת בנפרד
    config = {**CONFIG, "pipeline": {"max_per_category": 0}}
    result = run_pipeline({"mock": MockSource()}, config, tmp_path, top_n=50)
    top = result.products

    # 5 מוצרים נכשלים בכוונה במקור הדמה
    assert result.saved and not result.problems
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


class FixedSource(MockSource):
    """מקור בדיקה שמחזיר רשימת מוצרים קבועה ועמלות 'אמיתיות' לפי מילון."""
    name = "fixed"

    def __init__(self, products, true_rates=None):
        super().__init__()
        self.products = products
        self.true_rates = true_rates or {}
        self.verified_ids = []

    def search_products(self, category, filters):
        return [Product(**{**p.__dict__}) for p in self.products]

    def get_commissions(self, products):
        self.verified_ids = [p.id for p in products]
        return {p.id: self.true_rates.get(p.id, p.commission_rate) for p in products}


def fixed_config(**pipeline):
    return {"sources": {"fixed": {"filters": FILTERS}}, "pipeline": pipeline}


# ---------- מקור שנכשל / ריק: לא נכתב פלט ----------

def test_failing_source_writes_no_output(tmp_path):
    class Broken(MockSource):
        name = "broken"

        def search_products(self, category, filters):
            raise RuntimeError("boom")

    result = run_pipeline({"broken": Broken(), "mock": MockSource()}, CONFIG, tmp_path)
    assert not result.saved
    assert any("broken" in p for p in result.problems)
    assert not (tmp_path / "latest.csv").exists()
    assert not (tmp_path / "affiliate_finder.db").exists()


def test_empty_source_writes_no_output_and_keeps_previous(tmp_path):
    run_pipeline({"mock": MockSource()}, CONFIG, tmp_path)
    before = (tmp_path / "latest.csv").read_text(encoding="utf-8-sig")

    result = run_pipeline({"fixed": FixedSource([])}, fixed_config(), tmp_path)
    assert not result.saved
    assert result.problems == ["fixed: החזיר 0 מוצרים"]
    assert (tmp_path / "latest.csv").read_text(encoding="utf-8-sig") == before


def test_nothing_passed_filters_writes_no_output(tmp_path):
    result = run_pipeline({"fixed": FixedSource([make(price=100)])}, fixed_config(), tmp_path)
    assert not result.saved and result.problems
    assert not (tmp_path / "latest.csv").exists()


# ---------- exclude_keywords ----------

def test_exclude_keywords_whole_words_only():
    filters = {**FILTERS, "exclude_keywords": ["car", "auto", "shoes"]}
    assert check_filters(make(title="Microfiber Car Cleaning Towels"), filters)
    assert check_filters(make(title="Shoe rack for shoes"), filters)
    # גבולות מילה: לא פוסל carbon / automatic / Cardamom
    assert check_filters(make(title="Carbon Steel Wok"), filters) is None
    assert check_filters(make(title="Automatic Mosquito Swatter"), filters) is None
    assert check_filters(make(title="Cardamom Grinder"), filters) is None


# ---------- כפילויות ----------

def test_normalize_title():
    assert normalize_title("  TIMEMORE Basic-3, Coffee Scale!! ") == "timemore basic 3 coffee scale"


def test_dedupe_keeps_most_orders():
    a = make(id="a", title="TIMEMORE Basic 3 Black Mirror Coffee Scale", price=37.89, orders=8678)
    b = make(id="b", title="TIMEMORE Basic 3 Black Mirror Coffee Scale ", price=35.50, orders=8611)
    c = make(id="c", title="Silicone Spatula Set 5pcs", price=6.0, orders=500)
    assert sorted(p.id for p in dedupe([b, c, a])) == ["a", "c"]


def test_dedupe_requires_similar_price():
    a = make(id="a", title="Coffee Scale Pro", price=10.0, orders=900)
    b = make(id="b", title="Coffee Scale Pro", price=12.0, orders=100)  # 20% הפרש
    assert len(dedupe([a, b])) == 2


def test_dedupe_requires_similar_title():
    a = make(id="a", title="Coffee Scale", price=10.0)
    b = make(id="b", title="Garlic Press", price=10.0)
    assert len(dedupe([a, b])) == 2


def test_pipeline_dedupes(tmp_path):
    products = [make(id="a", title="Kitchen Scale 5kg", orders=900),
                make(id="b", title="Kitchen Scale 5KG!", orders=1200)]
    result = run_pipeline({"fixed": FixedSource(products)}, fixed_config(), tmp_path)
    assert [p.id for p in result.products] == ["b"]


# ---------- אימות עמלה ----------

def test_verify_commission_updates_and_reranks(tmp_path):
    products = [
        make(id="a", title="Alpha Pan", orders=3000, commission_rate=7.0),  # 2100$
        make(id="b", title="Bravo Pot", orders=2000, commission_rate=7.0),  # 1400$
        make(id="c", title="Charlie Mold", orders=1000, commission_rate=7.0),  # 700$
    ]
    # עמלה אמיתית: b קופץ ל-15% (3000$), a יורד ל-3% (מתחת לסף 5% -> נפסל)
    source = FixedSource(products, true_rates={"a": 3.0, "b": 15.0})
    result = run_pipeline({"fixed": source}, fixed_config(), tmp_path)

    assert source.verified_ids == ["a", "b", "c"]  # ברירת המחדל: כולם מאומתים
    assert [p.id for p in result.products] == ["b", "c"]
    assert result.products[0].commission_rate == 15.0
    assert all(p.commission_verified for p in result.products)


def test_verify_commission_top_limit_drops_the_rest(tmp_path):
    """עם תקרה (verify_commission_top) - מי שלא אומת לא נכנס לטופ (require_verified_commission)."""
    products = [make(id="a", title="Alpha Pan", orders=3000), make(id="b", title="Bravo Pot", orders=2000),
                make(id="c", title="Charlie Mold", orders=1000)]
    source = FixedSource(products)
    result = run_pipeline({"fixed": source}, fixed_config(verify_commission_top=2), tmp_path)
    assert source.verified_ids == ["a", "b"]
    assert [p.id for p in result.products] == ["a", "b"]


def test_product_missing_from_detail_is_dropped(tmp_path):
    """productdetail.get לא החזיר את המוצר (או החזיר בלי עמלה) = לא בתוכנית השותפים."""
    class Partial(FixedSource):
        def get_commissions(self, products):
            self.verified_ids = [p.id for p in products]
            return {"a": 9.0, "b": None}   # c חסר לגמרי, b בלי עמלה

    products = [make(id="a", title="Alpha Pan"), make(id="b", title="Bravo Pot"),
                make(id="c", title="Charlie Mold")]
    result = run_pipeline({"fixed": Partial(products)}, fixed_config(), tmp_path)
    assert [p.id for p in result.products] == ["a"]
    assert result.products[0].commission_rate == 9.0


def test_unverified_can_be_kept_when_not_required(tmp_path):
    class Partial(FixedSource):
        def get_commissions(self, products):
            return {}

    result = run_pipeline({"fixed": Partial([make(id="a")])},
                          fixed_config(require_verified_commission=False), tmp_path)
    assert [p.id for p in result.products] == ["a"]
    assert result.products[0].commission_verified is False


def test_verify_commission_failure_writes_nothing(tmp_path):
    """האימות נפל לגמרי: אין מוצר מאומת, אז לא נכתב פלט (התוצאות הקודמות נשמרות)."""
    class FailingVerify(FixedSource):
        def get_commissions(self, products):
            raise RuntimeError("api down")

    result = run_pipeline({"fixed": FailingVerify([make(id="a")])}, fixed_config(), tmp_path)
    assert not result.saved
    assert not (tmp_path / "latest.csv").exists()


# ---------- גיוון: max_per_category ----------

def test_select_top_caps_each_category():
    # 5 מוצרים חזקים ב-a, 3 חלשים ב-b: עם תקרה 2 נכנסים גם מ-b
    a = [make(id=f"a{i}", category="a", orders=10000 - i) for i in range(5)]
    b = [make(id=f"b{i}", category="b", orders=600 - i) for i in range(3)]
    top = select_top(a + b, top_n=4, max_per_category=2)
    assert [p.id for p in top] == ["a0", "a1", "b0", "b1"]


def test_select_top_zero_means_no_cap():
    products = [make(id=str(i), category="a", orders=1000 + i) for i in range(5)]
    assert len(select_top(products, top_n=3, max_per_category=0)) == 3


def test_select_top_same_category_name_in_different_sources_counted_separately():
    products = [make(source="s1", id="1", category="k"), make(source="s2", id="2", category="k")]
    assert len(select_top(products, top_n=10, max_per_category=1)) == 2


def test_pipeline_applies_max_per_category(tmp_path):
    # כותרות שונות, אחרת איחוד הכפילויות מאחד אותם
    titles = ["spatula", "colander", "whisk", "grater", "ladle", "peeler", "tongs", "sieve"]
    products = [make(source="fixed", id=f"a{i}", title=titles[i], category="a",
                     orders=5000 - i) for i in range(4)]
    products += [make(source="fixed", id=f"b{i}", title=titles[4 + i], category="b",
                      orders=1000 - i) for i in range(4)]
    result = run_pipeline({"fixed": FixedSource(products)}, fixed_config(max_per_category=2),
                          tmp_path, top_n=10)
    assert [p.id for p in result.products] == ["a0", "a1", "b0", "b1"]


def test_select_top_min_reserves_weak_category():
    # a חזקה מאוד, b חלשה: בלי רצפה b לא נכנסת, עם רצפה 2 היא מקבלת 2 מקומות
    a = [make(id=f"a{i}", category="a", orders=10000 - i) for i in range(5)]
    b = [make(id=f"b{i}", category="b", orders=600 - i) for i in range(3)]
    assert {p.category for p in select_top(a + b, top_n=4)} == {"a"}
    top = select_top(a + b, top_n=4, min_per_category=2)
    assert [p.id for p in top] == ["a0", "a1", "b0", "b1"]  # ממוין לפי score


def test_select_top_min_with_small_category_fills_rest():
    a = [make(id=f"a{i}", category="a", orders=10000 - i) for i in range(5)]
    b = [make(id="b0", category="b", orders=600)]  # רק אחד, רצפה 3
    top = select_top(a + b, top_n=4, min_per_category=3)
    assert [p.id for p in top] == ["a0", "a1", "a2", "b0"]


def test_select_top_min_capped_by_max_and_top_n():
    a = [make(id=f"a{i}", category="a", orders=10000 - i) for i in range(5)]
    b = [make(id=f"b{i}", category="b", orders=600 - i) for i in range(5)]
    # רצפה 4 גבוהה מהתקרה 2: התקרה קובעת
    assert len(select_top(a + b, top_n=10, max_per_category=2, min_per_category=4)) == 4
    # רצפה × קטגוריות > top_n: נשארים החזקים מבין השמורים
    assert [p.id for p in select_top(a + b, top_n=3, min_per_category=3)] == ["a0", "a1", "a2"]


def test_verify_call_failed_is_unknown_not_rejected(tmp_path, caplog):
    """הקריאה נכשלה (ApiCallLimit אחרי כל הניסיונות): לא "בלי עמלה מאומתת", לא נכתב פלט, ובעיה מדווחת."""
    import logging
    from src.sources.aliexpress import CommissionCheckFailed
    caplog.set_level(logging.INFO)

    class Banned(FixedSource):
        def get_commissions(self, products):
            raise CommissionCheckFailed("ApiCallLimit", {}, {p.id for p in products})

    products = [make(id="a", title="Alpha Pan"), make(id="b", title="Bravo Pot")]
    result = run_pipeline({"fixed": Banned(products)}, fixed_config(), tmp_path)
    assert not result.saved and not (tmp_path / "latest.csv").exists()
    assert any("אימות העמלות לא זמין" in p for p in result.problems)
    assert "בלי עמלה מאומתת" not in caplog.text


def test_verify_partial_failure_still_writes_nothing(tmp_path):
    """חלק אומת וחלק לא ידוע: לא מפרסמים מטופ חלקי, והטופ הקודם נשמר."""
    from src.sources.aliexpress import CommissionCheckFailed

    class Half(FixedSource):
        def get_commissions(self, products):
            raise CommissionCheckFailed("ApiCallLimit", {"a": 9.0}, {"b"})

    result = run_pipeline({"fixed": Half([make(id="a", title="Alpha Pan"), make(id="b", title="Bravo Pot")])},
                          fixed_config(), tmp_path)
    assert not result.saved
    assert any("1 מתוך 2" in p for p in result.problems)
