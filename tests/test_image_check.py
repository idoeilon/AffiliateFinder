"""איכות לפי תמונות: בלי וידאו שמיש ופחות מ-3 תמונות שמישות = ×0.6, תמונה שמישה אחת = לא נכנס."""

from src.content import image_check
from src.content.selector import select_for_content
from tests.test_content import product

CFG = {"image_check": {"check_top": 10}}


def products():
    return [product(id="good", orders=900, image_urls=["https://i/1", "https://i/2"]),
            product(id="two", orders=800, image_urls=["https://i/3"]),
            product(id="one", orders=700, image_urls=["https://i/4"]),
            product(id="video", orders=600, video_url="https://v/1")]


COUNTS = {"good": (4, 6), "two": (2, 6), "one": (1, 6), "video": (0, 6)}


def test_penalty_and_drop_by_usable_images(tmp_path):
    seen = []
    counter = lambda p: seen.append(p.id) or COUNTS[p.id]
    bonus, dropped = image_check.image_quality(products(), CFG, tmp_path / "db.sqlite", set(),
                                               {("aliexpress", "video")}, counter=counter)
    assert bonus == {("aliexpress", "two"): 0.6}
    assert dropped == {("aliexpress", "one")}
    assert "video" not in seen                       # וידאו שמיש - התמונות לא נבדקות


def test_results_are_cached_until_images_change(tmp_path):
    db = tmp_path / "db.sqlite"
    calls = []
    counter = lambda p: calls.append(p.id) or COUNTS[p.id]
    image_check.image_quality(products(), CFG, db, set(), set(), counter=counter)
    image_check.image_quality(products(), CFG, db, set(), set(), counter=counter)
    assert sorted(calls) == ["good", "one", "two", "video"]
    changed = products()
    changed[0].image_urls = ["https://i/new"]
    image_check.image_quality(changed, CFG, db, set(), set(), counter=counter)
    assert calls[-1] == "good"


def test_download_failure_is_not_saved_or_judged(tmp_path):
    db = tmp_path / "db.sqlite"
    bonus, dropped = image_check.image_quality(products()[:1], CFG, db, set(), set(), counter=lambda p: (0, 0))
    assert bonus == {} and dropped == set()
    assert image_check.load(db, products()[0], products()[0].media_images()) is None


def test_disabled_and_check_top(tmp_path):
    assert image_check.image_quality(products(), {"image_check": {"enabled": False}}, None, set(), set(),
                                     counter=lambda p: (0, 6)) == ({}, set())
    seen = []
    image_check.image_quality(products(), {"image_check": {"check_top": 2}}, None, set(), set(),
                              counter=lambda p: seen.append(p.id) or (5, 6))
    assert seen == ["good", "two"]


def test_penalty_changes_selection_order():
    items = [product(id="a", orders=1000, category="x"), product(id="b", orders=700, category="x")]
    assert [p.id for p in select_for_content(items, 1)] == ["a"]
    assert [p.id for p in select_for_content(items, 1, bonus={("aliexpress", "a"): 0.6})] == ["b"]


def test_runner_drops_and_penalizes_before_selection(tmp_path, monkeypatch):
    from src.content import runner
    monkeypatch.setattr(image_check, "count_usable", lambda p, ocr=None, max_images=6: COUNTS[p.id])
    cfg = {"video_check": {"enabled": True, "bonus": 1.3}}
    bonus, dropped = runner.media_penalty(products(), cfg, tmp_path / "db.sqlite", set(),
                                          {("aliexpress", "video"): 1.3})
    assert bonus == {("aliexpress", "two"): 0.6} and dropped == {("aliexpress", "one")}
    # בלי בדיקת וידאו: מוצר עם סרטון נחשב כבעל וידאו (לא נבדק ולא נפסל)
    _, dropped = runner.media_penalty(products(), {"video_check": {"enabled": False}}, tmp_path / "x.sqlite",
                                      set(), {})
    assert ("aliexpress", "video") not in dropped
