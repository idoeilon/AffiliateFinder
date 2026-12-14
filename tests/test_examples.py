"""נועה לומדת מעצמה: ספריית דוגמאות, few-shot לקופירייטר וכיול לעורך."""

import json
import sqlite3

from src.content import editor, examples, runner
from tests.test_approval import at
from tests.test_content import CFG, PROMPT, RATE, FakeClient, good_data, product, response, run, three_categories
from tests.test_learning import post

ON = {**examples.DEFAULTS, "enabled": True}


def seed(db, n=10):
    """n פוסטים: הצפיות עולות לפי הסדר (האחרון הכי טוב)."""
    return [post(db, "cat_a" if i % 2 else "cat_b", 100 * (i + 1)) for i in range(n)]


def sub_id_order(db, draft_id, n=1):
    from src.finance.orders import _connect
    with _connect(db) as conn:
        for i in range(n):
            conn.execute("INSERT INTO orders (sub_order_id, draft_id, matched_by) VALUES (?, ?, 'sub_id')",
                         (f"o{draft_id}-{i}", draft_id))


def test_needs_min_posts(tmp_path):
    db = tmp_path / "a.db"
    seed(db, 9)
    assert examples.refresh_library(db, ON, at(14, 8)) == 0
    assert examples.library(db, "good") == []
    seed(db, 1)
    assert examples.refresh_library(db, ON, at(14, 8)) == 10
    assert len(examples.library(db, "good")) == 5 and len(examples.library(db, "weak")) == 5


def test_sub_id_orders_lift_a_post(tmp_path):
    db = tmp_path / "a.db"
    ids = seed(db)
    sub_id_order(db, ids[0], 3)                # הכי מעט צפיות, אבל 3 הזמנות לפי sub ID
    examples.refresh_library(db, ON, at(14, 8))
    good = examples.library(db, "good")
    assert good[0]["draft_id"] == ids[0] and good[0]["orders"] == 3
    assert ids[0] not in [e["draft_id"] for e in examples.library(db, "weak")]


def test_writer_examples_prefer_same_category_and_warn_not_to_copy(tmp_path):
    db = tmp_path / "a.db"
    seed(db)
    examples.refresh_library(db, ON, at(14, 8))
    text = examples.writer_examples(db, "cat_b", ON)
    assert text.count("דוגמה ") == 3
    assert text.index("דוגמה 1 (cat_b") >= 0
    assert "אסור להעתיק" in text and "פתיחה:" in text and "קריינות:" in text
    calibration = examples.editor_examples(db, ON)
    assert "עבד טוב" in calibration and "עבד חלש" in calibration


def test_disabled_or_too_few_posts_changes_nothing(tmp_path, monkeypatch):
    db = tmp_path / "a.db"
    seed(db)
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    assert runner.self_learning_for({}, db, at(14, 8)) is None
    cfg = {"x": 1}
    assert runner.with_examples(cfg, None, db, product()) is cfg
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {"self_learning_enabled": True})
    empty = tmp_path / "b.db"
    seed(empty, 3)
    assert runner.self_learning_for({}, empty, at(14, 8)) is None


def test_copywriter_and_editor_receive_examples(tmp_path, monkeypatch):
    db = tmp_path / "db.sqlite"
    seed(db)
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {"self_learning_enabled": True})
    client = FakeClient(*[response(good_data()) for _ in range(3)])
    run(three_categories(), tmp_path, send=False, client=client)
    sent = [c["messages"][0]["content"] for c in client.calls]
    assert all("פוסטים שלך שעבדו הכי טוב" in m for m in sent)
    # העורך: הודעת הבדיקה כוללת כיול רק כשיש דוגמאות
    draft = runner.write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    assert "כיול" not in editor.review_message(draft)
    assert "כיול: x" in editor.review_message(draft, "כיול: x")
