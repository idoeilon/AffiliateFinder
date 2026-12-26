"""בדיקות להרחבה לנישת "בית": קטגוריות, חלוקה 50/50 בטופ ובתוכן היומי - בלי רשת."""

from datetime import datetime
from pathlib import Path

import yaml

from src.content.runner import niche_rotation
from src.content.selector import select_for_content
from src.content.writer import validate
from src.core.niches import niche_map, niche_of, quotas
from src.core.pipeline import run_pipeline, select_balanced
from tests.test_content import CFG, good_data, product
from tests.test_pipeline import FILTERS, FixedSource, make

ROOT = Path(__file__).resolve().parent.parent
HOME_CATEGORIES = {"cleaning", "home_organization", "bathroom", "laundry", "lighting", "home_gadgets"}
CONFIG = {"sources": {"t": {"categories": [{"name": "k", "niche": "kitchen"},
                                           {"name": "h", "niche": "home"}]}},
          "pipeline": {"niche_split": {"kitchen": 50, "home": 50}}}
MAPPING = niche_map(CONFIG)


def by_niche(p):
    return niche_of(p, MAPPING)


def test_settings_has_home_categories_and_even_split():
    config = yaml.safe_load((ROOT / "settings.yaml").read_text(encoding="utf-8"))
    ali = config["sources"]["aliexpress"]
    niches = {c["name"]: c["niche"] for c in ali["categories"]}
    assert HOME_CATEGORIES <= {name for name, niche in niches.items() if niche == "home"}
    assert "kitchen_tools" in niches and niches["kitchen_tools"] == "kitchen"
    assert config["pipeline"]["niche_split"] == {"kitchen": 50, "home": 50, "gift": 10}   # gift = קוביות בנייה (wildcard)
    # רשת הביטחון הקיימת נשמרה
    excluded = set(ali["filters"]["exclude_keywords"])
    assert {"shoe", "auto", "phone", "toy", "jewelry", "clothing"} <= excluded


def test_quotas_split_and_remainder():
    assert quotas(50, {"kitchen": 50, "home": 50}) == {"kitchen": 25, "home": 25}
    assert quotas(5, {"kitchen": 50, "home": 50}) == {"kitchen": 3, "home": 2}
    assert quotas(10, {}) == {}


def test_niche_defaults_to_kitchen_for_unknown_category():
    assert niche_of(make(category="nope"), MAPPING) == "kitchen"


def test_select_balanced_half_and_half_even_when_kitchen_stronger():
    kitchen = [make(id=f"k{i}", category="k", orders=10000 - i) for i in range(10)]
    home = [make(id=f"h{i}", category="h", orders=100 - i) for i in range(10)]
    top = select_balanced(kitchen + home, 6, niche_for=by_niche, split={"kitchen": 1, "home": 1})
    assert sorted(p.id for p in top) == ["h0", "h1", "h2", "k0", "k1", "k2"]


def test_select_balanced_fills_from_other_niche_when_short():
    kitchen = [make(id=f"k{i}", category="k", orders=1000 - i) for i in range(10)]
    home = [make(id="h0", category="h", orders=5)]
    top = select_balanced(kitchen + home, 6, niche_for=by_niche, split={"kitchen": 1, "home": 1})
    assert len(top) == 6 and "h0" in {p.id for p in top}


def test_select_balanced_respects_category_cap_when_filling():
    kitchen = [make(id=f"k{i}", category="k", orders=1000 - i) for i in range(10)]
    top = select_balanced(kitchen, 6, max_per_category=2, niche_for=by_niche,
                          split={"kitchen": 1, "home": 1})
    assert len(top) == 2


def test_pipeline_uses_niche_split(tmp_path):
    words = "spatula colander whisk grater ladle peeler tongs sieve mop brush hook lamp".split()
    products = [make(source="fixed", id=f"k{i}", title=words[i], category="k", orders=9000 - i)
                for i in range(6)]
    products += [make(source="fixed", id=f"h{i}", title=words[6 + i], category="h", orders=900 - i)
                 for i in range(6)]
    config = {"sources": {"fixed": {"filters": FILTERS, "categories": [
        {"name": "k", "niche": "kitchen"}, {"name": "h", "niche": "home"}]}},
        "pipeline": {"niche_split": {"kitchen": 50, "home": 50}}}
    result = run_pipeline({"fixed": FixedSource(products)}, config, tmp_path, top_n=4)
    assert sorted(p.id for p in result.products) == ["h0", "h1", "k0", "k1"]


def test_content_alternates_niches_and_starting_niche_changes_daily():
    config = {"sources": {"aliexpress": {"categories": [
        {"name": "cookware", "niche": "kitchen"}, {"name": "bakeware", "niche": "kitchen"},
        {"name": "cleaning", "niche": "home"}, {"name": "laundry", "niche": "home"}]}},
        "pipeline": {"niche_split": {"kitchen": 50, "home": 50}}}
    products = [product(id="c1", category="cookware", orders=9000),
                product(id="b1", category="bakeware", orders=8000),
                product(id="n1", category="cleaning", orders=500),
                product(id="l1", category="laundry", orders=400)]
    day1, day2 = datetime(2026, 12, 14), datetime(2026, 12, 15)
    first = [p.id for p in select_for_content(products, 3, **niche_rotation(config, day1))]
    second = [p.id for p in select_for_content(products, 3, **niche_rotation(config, day2))]
    assert {first[0], second[0]} == {"c1", "n1"}  # כל יום נישה אחרת פותחת
    for ids in (first, second):
        niches = ["home" if i in ("n1", "l1") else "kitchen" for i in ids]
        assert niches[0] != niches[1]  # לסירוגין
        assert niches.count("home") >= 1 and niches.count("kitchen") >= 1


def test_content_without_split_keeps_old_behavior():
    assert niche_rotation({"pipeline": {}}, datetime(2026, 12, 14)) == {}


def test_home_wrong_terms_are_flagged():
    data = good_data()
    data["facebook_post"] += " ועם רצועת לד מתחת לארון."
    data["instagram_hashtags"] = data["instagram_hashtags"][:-1] + ["#מחלק_סבון"]
    problems = " | ".join(validate(data, 25, CFG))
    assert "פס לד" in problems and "מתקן סבון" in problems


def test_noa_prompt_covers_home_and_keeps_kitchen_terms():
    prompt = (ROOT / "prompts" / "noa.md").read_text(encoding="utf-8")
    for term in ("איירפרייר", "שואב אבק", "פס לד", "אטבי כביסה", "וילון מקלחת", "כביסה", "תאורה"):
        assert term in prompt
