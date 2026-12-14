"""בדיקות לסינון לפי קהל: סיווג Claude שנשמר ב-DB, חלוקת core/wildcard, תיוג slot_type והשוואה בדוח."""

import json
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from src.analytics import learning
from src.content import audience
from src.content.runner import run_content
from src.sources.aliexpress import AliExpressSource, parse_product
from tests.test_aliexpress import CREDS, DETAIL, FakeSession, product_response, raw
from tests.test_content import BOI_OK, CFG, FakeClient, good_data, product, response

ROOT = Path(__file__).resolve().parents[1]
ACFG = {**audience.AUDIENCE_DEFAULTS, "enabled": True}


def verdicts(*items):
    """תשובת סיווג: (id, fit, core)."""
    return response({"items": [{"id": i, "audience_fit": f, "is_core_niche": c, "reason": "x"}
                               for i, f, c in items]})


# ---------- classify ----------

def test_classify_saves_to_db_and_asks_only_once(tmp_path):
    db = tmp_path / "a.db"
    products = [product(id="1"), product(id="2", title="Tactical Knife")]
    client = FakeClient(verdicts(("1", True, True), ("2", False, False)))
    decisions = audience.classify(products, client, db, ACFG)

    assert decisions[("aliexpress", "1")]["audience_fit"] is True
    assert decisions[("aliexpress", "2")]["audience_fit"] is False
    call = client.calls[0]
    assert call["model"] == "claude-haiku-5-5" and call["output_config"]["effort"] == "low"
    sent = json.loads(call["messages"][0]["content"].split("\n", 1)[1])
    assert [s["id"] for s in sent] == ["1", "2"]

    # פעם שנייה: הכל כבר ב-DB - אין קריאה נוספת
    assert audience.classify(products, FakeClient(), db, ACFG) == decisions
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM audience").fetchone()[0] == 2


def test_classify_batches_and_survives_failure(tmp_path):
    db = tmp_path / "a.db"
    products = [product(id=str(i)) for i in range(3)]
    client = FakeClient(RuntimeError("boom"), verdicts(("2", True, False)))
    decisions = audience.classify(products, client, db, {**ACFG, "batch_size": 2})

    assert len(client.calls) == 2                       # 2 קבוצות: [0,1] נכשלה, [2] הצליחה
    assert set(decisions) == {("aliexpress", "2")}      # מה שנכשל לא מנוחש


def test_classify_ignores_unknown_ids(tmp_path):
    db = tmp_path / "a.db"
    decisions = audience.classify([product(id="1")], FakeClient(verdicts(("1", True, True), ("999", True, True))),
                                  db, ACFG)
    assert set(decisions) == {("aliexpress", "1")}


# ---------- חלוקה ----------

def test_split_pools_drops_unfit_and_undecided():
    products = [product(id="core"), product(id="wild"), product(id="bad"), product(id="new")]
    decisions = {("aliexpress", "core"): {"audience_fit": True, "is_core_niche": True},
                 ("aliexpress", "wild"): {"audience_fit": True, "is_core_niche": False},
                 ("aliexpress", "bad"): {"audience_fit": False, "is_core_niche": True}}
    core, wild = audience.split_pools(products, decisions)
    assert [p.id for p in core] == ["core"] and [p.id for p in wild] == ["wild"]


def test_wildcard_slots_average_to_share():
    # 3 טיוטות ביום, 20% -> בדיוק 3 wildcard בכל 5 ימים
    for start in (0, 7, 739_000):
        days = [audience.wildcard_slots(3, 0.2, d) for d in range(start, start + 5)]
        assert sum(days) == 3 and max(days) == 1
    assert audience.wildcard_slots(3, 0, 5) == 0
    assert audience.wildcard_slots(0, 0.2, 5) == 0


def test_pick_wildcards_best_sellers_first():
    pool = [product(id="a", orders=10), product(id="b", orders=500), product(id="c", orders=50)]
    assert [p.id for p in audience.pick_wildcards(pool, 2)] == ["b", "c"]


# ---------- בחירה בטיוטות ----------

def day_with_wildcards(n: int) -> datetime:
    """יום שבו יש בדיוק n מקומות wildcard (3 טיוטות, 20%)."""
    day = datetime(2026, 12, 12, 6, 0)
    while audience.wildcard_slots(3, 0.2, day.toordinal()) != n:
        day += timedelta(days=1)
    return day


def run_with_audience(products, tmp_path, client, now):
    config = {"content": {**CFG, "prompt_file": str(ROOT / "prompts" / "noa.md"), "video_enabled": False,
                          "editor": {"enabled": False}, "audience": {"enabled": True}}}
    return run_content(products, config, tmp_path / "db.sqlite", tmp_path, {"anthropic_api_key": "x"},
                       send=False, now=now, client=client, fx_session=BOI_OK)


def test_run_content_tags_core_and_wildcard_and_drops_unfit(tmp_path):
    products = [product(id="k1", category="a", orders=15900), product(id="k2", category="b", orders=15800),
                product(id="k3", category="c", orders=15700), product(id="w1", category="d", orders=15100),
                product(id="w2", category="e", orders=15600), product(id="no", category="f", orders=16000)]
    client = FakeClient(verdicts(("k1", True, True), ("k2", True, True), ("k3", True, True),
                                 ("w1", True, False), ("w2", True, False), ("no", False, True)),
                        *[response(good_data()) for _ in range(3)])
    drafts = run_with_audience(products, tmp_path, client, day_with_wildcards(1))

    slots = {d.product.id: d.slot_type for d in drafts}
    assert "no" not in slots                                     # audience_fit=false לא נכנס
    assert list(slots.values()).count("wildcard") == 1
    assert slots.get("w2") == "wildcard"                         # הנמכר ביותר מבין ה-wildcard
    assert all(slots[i] == "core" for i in slots if i.startswith("k"))
    assert drafts[0].to_dict()["slot_type"] in ("core", "wildcard")


def test_run_content_all_core_on_a_core_day(tmp_path):
    products = [product(id=f"k{i}", category=c, orders=15900 - i) for i, c in enumerate("abc")]
    products.append(product(id="w1", category="d", orders=16000))
    client = FakeClient(verdicts(("k0", True, True), ("k1", True, True), ("k2", True, True), ("w1", True, False)),
                        *[response(good_data()) for _ in range(3)])
    drafts = run_with_audience(products, tmp_path, client, day_with_wildcards(0))
    assert {d.slot_type for d in drafts} == {"core"} and len(drafts) == 3


def test_run_content_fills_with_wildcards_when_core_is_short(tmp_path):
    products = [product(id="k1", category="a", orders=15900), product(id="w1", category="d", orders=15100),
                product(id="w2", category="e", orders=15600)]
    client = FakeClient(verdicts(("k1", True, True), ("w1", True, False), ("w2", True, False)),
                        *[response(good_data()) for _ in range(3)])
    drafts = run_with_audience(products, tmp_path, client, day_with_wildcards(0))
    assert sorted(d.slot_type for d in drafts) == ["core", "wildcard", "wildcard"]


def test_run_content_skips_unverified_commission(tmp_path):
    products = [product(id="v", category="a", orders=15900),
                product(id="u", category="b", orders=15800, commission_verified=False)]
    client = FakeClient(verdicts(("v", True, True)), response(good_data()))
    drafts = run_with_audience(products, tmp_path, client, day_with_wildcards(0))
    assert [d.product.id for d in drafts] == ["v"]
    sent = json.loads(client.calls[0]["messages"][0]["content"].split("\n", 1)[1])
    assert [s["id"] for s in sent] == ["v"]                      # מוצר לא מאומת לא נשלח אפילו לסיווג


# ---------- דוח שבועי ----------

def test_slot_comparison_averages_per_post():
    stats = [{"slot_type": "core", "views": 100, "orders": 2, "commission": 1.0},
             {"slot_type": "core", "views": 300, "orders": 0, "commission": 0.0},
             {"slot_type": "wildcard", "views": 50, "orders": 1, "commission": 2.0},
             {"slot_type": "", "views": 999}]
    cmp = learning.slot_comparison(stats)
    assert cmp["core"] == {"posts": 2, "views": 200, "orders": 1, "commission": 0.5}
    assert cmp["wildcard"]["commission"] == 2.0


def test_weekly_summary_compares_core_and_wildcard(tmp_path, monkeypatch):
    stats = [{"category": "a", "views": 100, "clicks": 1, "slot_type": "core", "orders": 1, "commission": 0.4},
             {"category": "a", "views": 80, "clicks": 0, "slot_type": "wildcard", "orders": 2, "commission": 0.9}]
    monkeypatch.setattr(learning, "stats_with_clicks", lambda db, niches=None: stats)
    text = learning.weekly_summary(tmp_path / "a.db")
    assert "core מול wildcard" in text
    assert "wildcard (מציאה חמה): 80 · 2.00 · $0.90 (1)" in text
    assert "→ מוביל כרגע: wildcard" in text


# ---------- אימות עמלה ----------

def test_get_commissions_failed_batch_leaves_others(monkeypatch):
    error = {"error_response": {"code": "isp", "msg": "boom"}}
    # הקבוצה הראשונה נכשלת גם בניסיון החוזר; השנייה מצליחה. הנכשלים = "לא ידוע", לא "בלי עמלה"
    import pytest
    from src.sources.aliexpress import CommissionCheckFailed
    session = FakeSession(error, error, product_response(DETAIL, raw(21, commission="6.0%")))
    monkeypatch.setattr("src.sources.aliexpress.time.sleep", lambda s: None)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    products = [parse_product(raw(i)) for i in range(1, 22)]      # 21 = שתי קבוצות
    with pytest.raises(CommissionCheckFailed) as info:
        source.get_commissions(products)
    assert info.value.rates == {"21": 6.0}
    assert info.value.failed_ids == {str(i) for i in range(1, 21)}
