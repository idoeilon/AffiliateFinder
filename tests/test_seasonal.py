"""לוח עונתי: תאריכים עבריים מחושבים, חלונות, משקלים, מילות חיפוש והקשר לנועה."""

from datetime import date

import pytest

from src.content import seasonal
from src.core import hebcal

FILE = "seasons.yaml"


@pytest.mark.parametrize("year,month,day,expected", [
    (5784, "tishrei", 1, date(2023, 9, 16)),   # ראש השנה
    (5787, "tishrei", 1, date(2026, 9, 12)),
    (5785, "nisan", 15, date(2025, 4, 13)),    # פסח
    (5786, "nisan", 15, date(2026, 4, 2)),
    (5788, "nisan", 15, date(2028, 4, 11)),
    (5784, "adar", 14, date(2024, 3, 24)),     # פורים בשנה מעוברת = אדר ב'
    (5786, "adar", 14, date(2026, 3, 3)),
    (5787, "kislev", 25, date(2026, 12, 5)),   # חנוכה
    (5786, "tishrei", 15, date(2025, 10, 7)),  # סוכות
])
def test_hebrew_dates_computed(year, month, day, expected):
    assert hebcal.to_gregorian(year, month, day) == expected


def test_year_lengths_are_valid():
    for year in range(5700, 5900):
        assert hebcal.year_length(year) in (353, 354, 355, 383, 384, 385)
        assert (hebcal.year_length(year) > 380) == hebcal.is_leap(year)
        # ראש השנה לא בא' / ד' / ו' (לא אד"ו ראש). weekday: שני=0 ... ראשון=6
        assert hebcal.to_gregorian(year, "tishrei", 1).weekday() not in (6, 2, 4)


def test_black_friday():
    assert seasonal.black_friday(2026) == date(2026, 11, 27)
    assert seasonal.black_friday(2025) == date(2025, 11, 28)


def test_disabled_changes_nothing():
    config = {"sources": {"aliexpress": {"categories": [{"name": "cleaning", "keywords": ["mop"]}]}}}
    season = seasonal.current_season(config, date(2026, 3, 20))
    assert not season.events and not season.weights
    assert seasonal.with_keywords(config, season.keywords) is config
    assert seasonal.combine_weights({"a": 1.2}, season.weights) == {"a": 1.2}


def test_pesach_window_weights_keywords_and_context():
    config = {"seasonal": {"enabled": True, "file": FILE},
              "sources": {"aliexpress": {"categories": [
                  {"name": "cleaning", "keywords": ["mop"]},
                  {"name": "kitchen_appliances", "category_ids": "1"}]}}}
    season = seasonal.current_season(config, date(2026, 3, 20))   # 13 ימים לפני פסח
    assert "פסח" in season.names
    assert season.weights["cleaning"] == 1.6
    assert "מתכוננים לפסח" in season.context() and "בעוד 13 ימים" in season.context()
    searched = seasonal.with_keywords(config, season.keywords)
    cleaning = searched["sources"]["aliexpress"]["categories"][0]["keywords"]
    assert cleaning[0] == "mop" and "kitchen cleaning brush" in cleaning
    assert config["sources"]["aliexpress"]["categories"][0]["keywords"] == ["mop"]   # המקור לא השתנה
    # 40 יום לפני פסח - מחוץ לחלון
    assert "פסח" not in seasonal.current_season(config, date(2026, 2, 21)).names


def test_category_without_keywords_keeps_general_search():
    config = {"sources": {"aliexpress": {"categories": [{"name": "laundry", "category_ids": "15"}]}}}
    out = seasonal.with_keywords(config, {"laundry": ["indoor drying rack"]})
    assert out["sources"]["aliexpress"]["categories"][0]["keywords"] == [None, "indoor drying rack"]


def test_overlapping_events_multiply_with_cap(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("events:\n"
                    "  - {name: a, date: '05-10', categories: {x: 1.5}}\n"
                    "  - {name: b, date: '05-12', categories: {x: 1.6}}\n"
                    "  - {name: bad, hebrew: {month: nope, day: 1}}\n", encoding="utf-8")
    config = {"seasonal": {"enabled": True, "file": str(path), "max_weight": 2.0}}
    season = seasonal.current_season(config, date(2026, 5, 1))
    assert season.names == ["a", "b"]
    assert season.weights == {"x": 2.0}
    assert seasonal.combine_weights({"y": 0.8}, season.weights) == {"x": 2.0, "y": 0.8}


def test_after_days_keeps_season_active():
    events = seasonal.load_events(FILE)
    names = [e.name for e in seasonal.active_events(events, date(2026, 7, 20))]
    assert "קיץ" in names
    names = [e.name for e in seasonal.active_events(events, date(2026, 12, 10))]
    assert "חורף" in names and "חנוכה" in names   # חנוכה: 25 כסלו + 7 ימים


def test_writer_gets_seasonal_context_only_when_given():
    from src.content.writer import user_message
    from tests.test_content import product
    p = product()
    assert "הקשר עונתי" not in user_message(p, 50)
    assert "הקשר עונתי: פסח" in user_message(p, 50, extra="הקשר עונתי: פסח")


def test_addon_option_overrides():
    assert seasonal.seasonal_settings({}, {"seasonal_enabled": True})["enabled"] is True
    assert seasonal.seasonal_settings({"seasonal": {"enabled": True}}, {"seasonal_enabled": False})["enabled"] is False
