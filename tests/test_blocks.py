"""קוביות בנייה: רק עיצובים מקוריים. LEGO / לגו, זיכיונות, דמויות, מיני-פיגורות והעתקים נפסלים
בכותרת, ב-vision ובטקסט - וכל ספק = פסילה (fail closed)."""

from datetime import datetime
from pathlib import Path

import pytest

from src.content import blocks
from src.content.writer import ContentError, user_message, write_draft
from src.core import pipeline
from tests.test_content import FakeClient, good_data, product, response

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 26, 9, 0)
CLEAN = {"theme": "flowers", "lego_brand": False, "licensed": False, "minifigures": False,
         "official_copy": False, "other_brand": False, "confident": True, "reason": "original flowers"}


def block(**kw):
    return product(**{"category": blocks.CATEGORY, "title": "Eternal Flower Bouquet Building Blocks Desk Decor",
                      "image_url": "https://img.example/b1.jpg", **kw})


# ---------- כותרת ----------

@pytest.mark.parametrize("title", [
    "LEGO Flower Bouquet 10280",
    "Lego Compatible Rose Building Blocks",
    "Building Blocks Flowers LEG0 style",                     # 0 במקום O
    "L-E-G-O Botanical Orchid Bricks",
    "Legos Bonsai Tree Building Set",
    "Flower Bouquet Building Blocks לגו לבית",
    "Star Wars Millennium Falcon Building Blocks",
    "Harry Potter Hogwarts Castle Building Blocks House",
    "Marvel Avengers Tower Building Blocks",
    "Disney Princess Castle Building Blocks",
    "Friends Princess Luxury Ice Castles Building Blocks House",
    "Technic Supercar Building Blocks Car",
    "1:14 Scale Technical Sports Vehicle Building Blocks Car",   # שיבוט Technic בלי המילה המדויקת
    "Ferrari Racing Car Building Blocks",
    "Porsche 911 Building Blocks Car Model",
    "Sanrio House Street View Building Blocks",
    "Flower Bouquet Building Blocks Compatible with Major Brands",
    "500pcs Flower 3742 Building Block MOC Parts",              # מספר חלק רשמי
    "MOC 42143 Building Blocks Car",                          # מספר סט רשמי
    "City Street House Building Blocks with Minifigures",
    "Cute Cat Figures Building Blocks Desk Decor",
    "6in1 Police Truck Building Blocks Sets Bricks",
    "Man-eating Flower Building Blocks Question Mark Box",     # Mario
    "Mini Ghost Racing Car Building Blocks RetroAmbulance",    # Ghostbusters
    "Polaroid Camera Flower Building Block Set",
    "Lepin Flower Bouquet Building Blocks",                    # מותג שיבוט ידוע
    "Replica Botanical Bonsai Building Blocks",
    "Dinosaur Building Blocks Set",                            # נושא לא ברשימה
    "Building Blocks Space Rocket",                            # נושא לא ברשימה
])
def test_title_exclusions(title):
    assert blocks.title_violation(title), title


@pytest.mark.parametrize("title", [
    "Eternal Flower Bouquet Bonsai Potted Plant Micro Building Blocks Home Decoration",
    "Mini City Street View Flower Shop Food House Building Blocks Kit",
    "479PCS Forest Cabin Mini Building Blocks Set Greenhouse Windmill Tree House",
    "Vintage Classic Car Building Blocks Retro Roadster Model with Display Stand",
    "2026New Building Blocks Orchid Flowers Desk Decor",       # שנה, לא מספר סט
    "1000pcs Succulent Garden Building Blocks",                 # כמות חלקים, לא מספר סט
])
def test_original_designs_pass_the_title_check(title):
    assert blocks.title_violation(title) == ""


def test_building_word_alone_is_not_a_building_theme():
    assert blocks.theme_of("Building Blocks Kit for Kids") == ""
    assert blocks.theme_of("Building Blocks Lighthouse") == "בתים ובניינים"


def test_blocks_detection_from_any_category():
    assert blocks.is_blocks(product(category="home_gadgets", title="Rose Building Blocks Set"))
    assert blocks.is_blocks(block())
    assert not blocks.is_blocks(product(category="home_organization", title="3D Brick Wall Sticker"))
    assert not blocks.is_blocks(product(title="Leg Organizer Pillow"))


# ---------- חיפוש (pipeline) ----------

def test_pipeline_drops_lego_in_any_category_and_checks_blocks():
    assert pipeline.blocks_reason(product(title="Kitchen Storage Box for LEGO Pieces")) == "LEGO / לגו בכותרת"
    assert pipeline.blocks_reason(block(title="Star Wars Flower Building Blocks"))
    assert pipeline.blocks_reason(block()) is None
    assert pipeline.blocks_reason(product()) is None


def test_category_allow_keywords_only_in_that_category():
    filters = {"exclude_keywords": ["toy", "toys", "shoe"]}
    cat = {"name": blocks.CATEGORY, "allow_keywords": ["toy", "toys"]}
    assert pipeline.category_filters(filters, cat)["exclude_keywords"] == ["shoe"]
    assert pipeline.category_filters(filters, {"name": "cookware"}) is filters
    toy = block(title="Flower Bouquet Building Blocks Toy", price=5, orders=900, positive_rate=98)
    assert pipeline.check_filters(toy, pipeline.category_filters(filters, cat)) is None
    assert pipeline.check_filters(toy, filters)                  # בקטגוריה אחרת - נפסל כרגיל


# ---------- vision ----------

def test_vision_verdict_fails_closed():
    assert blocks.verdict(CLEAN)[0] is True
    for flag in ("lego_brand", "licensed", "minifigures", "official_copy", "other_brand"):
        assert blocks.verdict({**CLEAN, flag: True})[0] is False
    assert blocks.verdict({**CLEAN, "confident": False}) == (False, "ה-vision לא בטוח")
    assert blocks.verdict({**CLEAN, "theme": "other"})[0] is False
    missing = dict(CLEAN)
    del missing["lego_brand"]
    assert blocks.verdict(missing)[0] is False                   # שדה חסר = דגל


@pytest.mark.parametrize("reply,reason", [
    (RuntimeError("overloaded"), "בדיקת ה-vision נכשלה"),
    (response(CLEAN, stop_reason="refusal"), "לא הושלמה"),
    (response(CLEAN, stop_reason="max_tokens"), "לא הושלמה"),
])
def test_vision_errors_mean_excluded(reply, reason):
    ok, why = blocks.vision_check(FakeClient(reply), block(), images=["eA=="])
    assert ok is False and reason in why


def test_vision_bad_json_and_no_images_mean_excluded():
    from types import SimpleNamespace
    bad = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text="not json")])
    assert blocks.vision_check(FakeClient(bad), block(), images=["eA=="]) == (False, "תשובת vision לא תקינה")
    client = FakeClient()
    assert blocks.vision_check(client, block(), images=[]) == (False, "אין תמונות לבדיקה")
    assert client.calls == []


def test_vision_request_sends_images_and_strict_schema():
    client = FakeClient(response(CLEAN))
    assert blocks.vision_check(client, block(), images=["eA==", "eQ=="]) == (True, "original flowers")
    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert [c["type"] for c in call["messages"][0]["content"]] == ["image", "image", "text"]
    assert call["output_config"]["format"]["schema"] is blocks.VISION_SCHEMA


# ---------- gate ----------

def test_gate_checks_once_caches_and_fails_closed(tmp_path):
    db = tmp_path / "db.sqlite"
    good, bad, title_bad = block(id="g"), block(id="b"), block(id="t", title="LEGO Flower Bouquet")
    other = product(id="k")                                     # לא קוביות - עובר כמו שהוא
    verdicts = {"g": (True, "ok"), "b": (False, "מיני-פיגורות בתמונות")}
    calls = []

    def checker(p):
        calls.append(p.id)
        return verdicts[p.id]
    kept, blocked = blocks.gate([good, bad, title_bad, other], db, set(), None, NOW, checker=checker)
    assert [p.id for p in kept] == ["k", "g"]
    assert dict(blocked) == {"b": "מיני-פיגורות בתמונות", "t": "LEGO / לגו בכותרת"}
    assert sorted(calls) == ["b", "g"]

    # ריצה שנייה: מה-cache, בלי vision
    kept, blocked = blocks.gate([good, bad], db, set(), None, NOW, checker=lambda p: pytest.fail("cached"))
    assert [p.id for p in kept] == ["g"] and dict(blocked) == {"b": "מיני-פיגורות בתמונות"}

    # תמונות אחרות = בדיקה מחדש
    changed = block(id="g", image_url="https://img.example/new.jpg")
    kept, _ = blocks.gate([changed], db, set(), None, NOW, checker=lambda p: (False, "לוגו / שם LEGO בתמונות"))
    assert kept == []


def test_gate_budget_and_missing_client_exclude(tmp_path):
    products = [block(id=str(i), orders=1000 + i) for i in range(4)]
    kept, blocked = blocks.gate(products, tmp_path / "db.sqlite", set(), None, NOW, max_new=2,
                                checker=lambda p: (True, "ok"))
    assert len(kept) == 2
    assert sum("עוד לא נבדק" in r for _, r in blocked) == 2      # מעבר לתקציב - לא נכנס עד שייבדק
    kept, blocked = blocks.gate([block(id="x")], tmp_path / "db2.sqlite", set(), lambda: None, NOW)
    assert kept == [] and blocked == [("x", "אין חיבור ל-Claude לבדיקת vision")]


def test_gate_transient_failure_is_not_cached(tmp_path):
    db = tmp_path / "db.sqlite"
    p = block(id="z")
    blocks.gate([p], db, set(), None, NOW, checker=lambda p: (False, "בדיקת ה-vision נכשלה (APIError)"))
    assert blocks.cached(db, p) is None                         # נבדק שוב בריצה הבאה
    kept, _ = blocks.gate([p], db, set(), None, NOW, checker=lambda p: (True, "ok"))
    assert kept == [p]


def test_gate_skips_products_in_cooldown(tmp_path):
    p = block(id="c")
    kept, blocked = blocks.gate([p], tmp_path / "db.sqlite", {(p.source, p.id)}, None, NOW,
                                checker=lambda p: pytest.fail("no vision for cooldown"))
    assert kept == [p] and blocked == []


# ---------- טקסט הטיוטה ----------

def test_text_problems_lego_everywhere_and_franchises_in_blocks():
    assert blocks.text_problems({"voiceover": "סט לגו של פרחים"}, False)
    assert blocks.text_problems({"facebook_post": "כמו בלגו"}, False)            # אות שימוש
    assert blocks.text_problems({"instagram_hashtags": "#LEGO #flowers"}, False)
    assert blocks.text_problems({"voiceover": "נעים לגור בבית מסודר"}, False) == []   # "לגור" - לא לגו
    assert blocks.text_problems({"reel_caption": "Star Wars"}, True)
    assert blocks.text_problems({"reel_caption": "Star Wars"}, False) == []    # זיכיון נבדק רק בקוביות
    assert blocks.text_problems({"voiceover": "קוביות בנייה של פרחים"}, True) == []


def blocks_data(**over):
    data = good_data()
    data.update(short_name="זר פרחים מקוביות בנייה", **over)
    return data


def test_writer_tells_noa_to_say_building_blocks():
    client = FakeClient(response(blocks_data()), response(blocks_data()))
    write_draft(client, block(orders=15448), 3.7, "system", {"prompt_file": ""})
    sent = client.calls[0]["messages"][0]["content"]
    assert "קוביות בנייה" in sent and blocks.WRITING_NOTE in sent
    plain = FakeClient(response(good_data()), response(good_data()))
    write_draft(plain, product(), 3.7, "system", {"prompt_file": ""})
    assert blocks.WRITING_NOTE not in plain.calls[0]["messages"][0]["content"]


def test_writer_rejects_draft_that_keeps_the_brand():
    lego = blocks_data(voiceover=good_data()["voiceover"] + " ממש כמו לגו.")
    client = FakeClient(response(lego), response(lego))
    with pytest.raises(ContentError, match="שם מותג"):
        write_draft(client, block(orders=15448), 3.7, "system", {"prompt_file": ""})
    assert "לגו" in client.calls[1]["messages"][0]["content"]                 # בשכתוב: הבעיה נמסרה


def test_writer_fixes_brand_on_rewrite():
    lego = blocks_data(reel_caption="פרחים מלגו 😍")
    client = FakeClient(response(lego), response(blocks_data()))
    draft = write_draft(client, block(orders=15448), 3.7, "system", {"prompt_file": ""})
    assert "לגו" not in draft.reel_caption


# ---------- קהל ובחירה ----------

def test_blocks_are_wildcard_only_and_not_in_niche_rotation(tmp_path):
    from src.content import runner
    from tests.test_audience import verdicts
    config = {"content": {"audience": {"enabled": True, "wildcard_niches": ["gift"]}},
              "pipeline": {"niche_split": {"kitchen": 50, "home": 50, "gift": 10}}}
    assert runner.niche_rotation(config, NOW)["niche_order"] in (["kitchen", "home"], ["home", "kitchen"])
    b = block(id="b", orders=20000)
    k = product(id="k", category="cookware")
    client = FakeClient(verdicts(("b", True, True), ("k", True, True)))   # גם אם Claude אומר core
    chosen, types = runner.audience_selection([b, k], config, tmp_path / "db.sqlite", client, NOW, set(), {}, [])
    assert types.get(("aliexpress", "b")) in (None, "wildcard")


def test_requested_block_product_is_refused_with_reason(tmp_path):
    from src.content.runner import run_content
    from tests.test_content import BOI_OK, CFG
    config = {"content": {**CFG, "prompt_file": str(ROOT / "prompts" / "noa.md"), "video_enabled": False,
                          "editor": {"enabled": False}}}
    with pytest.raises(ContentError, match="LEGO"):
        run_content([block(title="LEGO Flower Bouquet")], config, tmp_path / "db.sqlite", tmp_path,
                    {"anthropic_api_key": "x"}, send=False, now=NOW, client=FakeClient(), fx_session=BOI_OK,
                    requested=True)


def test_settings_have_the_blocks_category():
    from src.core.settings import load_config
    cfg = load_config(ROOT / "settings.yaml")
    cat = next(c for c in cfg["sources"]["aliexpress"]["categories"] if c["name"] == blocks.CATEGORY)
    assert cat["niche"] == "gift" and cat["category_ids"] == "200001383"
    assert "gift" in cfg["content"]["audience"]["wildcard_niches"]
    assert cfg["pipeline"]["niche_split"]["gift"] > 0


# ---------- התווית "קוביות בנייה" בכל מקום ----------

def test_blocks_label_on_site_llms_and_bot(tmp_path):
    from pathlib import Path

    import yaml

    from src.core.niches import niche_map
    from src.delivery.approval_bot import display_name, pending_message
    from src.publish import bio_page, catalog, queue
    from tests.test_approval import SETTINGS, a_draft, at

    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    niches = {category: niche for (_, category), niche in niche_map(config).items()}
    assert niches[blocks.CATEGORY] == "gift"

    db = tmp_path / "db.sqlite"
    for pid, category in (("b", blocks.CATEGORY), ("k", "cookware")):
        draft = a_draft(pid)
        draft.product.category, draft.product.affiliate_url = category, f"https://s.click.example/{pid}"
        draft_id = queue.add_draft(db, draft, at(12, 9))
        if pid == "b":
            row = queue.get_draft(db, draft_id)
            assert display_name({**row, "short_name": ""}) == "קוביות בנייה"
            assert "קוביות בנייה" in pending_message({**row, "short_name": ""}, 1, 1)[0]
        queue.approve(db, draft_id, at(12, 9), SETTINGS["slots"])
        queue.start_publishing(db, draft_id, at(12, 9))
        queue.finish_publishing(db, draft_id, at(12, 9), ig={"media_id": pid, "container_id": "C", "url": "u"})

    cfg = bio_page.bio_settings(config)
    files = {name: text for name, text, *_ in catalog.site_files(db, cfg, at(12, 11), niches)[1]}
    home, page, llms = files["index.html"], files["p/aliexpress-b.html"], files["llms.txt"]
    card = next(c for c in home.split("<article")[1:] if 'data-cat="building_blocks"' in c)
    assert '<span class="cat">קוביות בנייה</span>' in card and 'data-niche="gift"' in card
    assert '<option value="building_blocks">קוביות בנייה</option>' in home                       # סינון
    assert 'data-niche="gift" aria-pressed="false">מתנות</button>' in home
    assert '<div class="cat">קוביות בנייה</div>' in page and "למי שאוהב להרכיב, או כמתנה" in page
    line = next(ln for ln in llms.splitlines() if "p/aliexpress-b.html" in ln)
    assert ": קוביות בנייה · ₪" in line
    # שם הקטגוריה הפנימי לא מוצג כטקסט באף דף
    import re
    for text in (home, page):
        assert "building_blocks" not in re.sub(r"<[^>]+>", " ", text)
    assert "building_blocks" not in llms


def test_gift_niche_label_in_code_and_bio_filter():
    from src.analytics.summary import NICHE_NAMES
    from src.publish import bio_page
    from tests.test_bio_page import at
    assert bio_page.BIO_DEFAULTS["niche_labels"]["gift"] == NICHE_NAMES["gift"] == "מתנות"
    base = {"price_ils": 25, "image": "https://img/1.jpg", "link": "https://s.click/1", "source": "aliexpress",
            "published_at": "2026-12-12T09:00:00"}
    items = [{**base, "name": "זר", "product_id": "1", "category": blocks.CATEGORY},
             {**base, "name": "סל", "product_id": "2", "category": "laundry"}]
    page = bio_page.build_html(items, {**bio_page.BIO_DEFAULTS, "extras": True}, at(12, 11),
                               {blocks.CATEGORY: "gift", "laundry": "home"})
    assert '<label for="f-gift">מתנות</label>' in page
