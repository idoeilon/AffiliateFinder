"""בדיקות ללולאת הלמידה: משקלי קטגוריות, exploration, 2 hooks + בחירת העורך, סיכום שבועי."""

import json
import random
import sqlite3

from src.analytics import learning
from src.analytics.insights import save_metrics
from src.content import editor
from src.content.selector import select_for_content
from src.content.writer import choose_hook, user_message, validate, write_draft
from src.engage import comment_links as cl
from src.publish import queue
from tests.test_approval import at
from tests.test_content import CFG, PROMPT, RATE, FakeClient, good_data, product, response


def post(db, category, views, hook_type="question", replies=0, n=[0]):
    """טיוטה שפורסמה בקטגוריה, עם צפיות ובקשות לינק."""
    n[0] += 1
    draft = write_draft(FakeClient(response(good_data())), product(id=str(n[0]), category=category),
                        RATE, PROMPT, CFG)
    draft.hook_type = hook_type
    draft_id = queue.add_draft(db, draft, at(10, 9))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET status='published', fb_video_id='V', fb_post_id='P' WHERE id=?",
                     (draft_id,))
    save_metrics(db, draft_id, "facebook", {"views": views}, at(12, 21))
    for i in range(replies):
        cl.record(db, "facebook", draft_id, f"u{i}", f"c{i}", at(12, 13), "sent")
    return draft_id


def test_weights_need_five_posts_and_are_clamped(tmp_path):
    db = tmp_path / "a.db"
    for _ in range(4):
        post(db, "strong", 10_000)
    for _ in range(5):
        post(db, "weak", 100)
    weights = learning.category_weights(db)
    assert "strong" not in weights            # 4 פוסטים - עוד לא משנים
    assert weights["weak"] == 0.7             # חתוך למינימום
    post(db, "strong", 10_000)
    weights = learning.category_weights(db)
    assert weights["strong"] == 1.5 and weights["weak"] == 0.7


def test_clicks_count_in_weight(tmp_path):
    db = tmp_path / "a.db"
    for _ in range(5):
        post(db, "a", 1000, replies=3)
    for _ in range(5):
        post(db, "b", 1000, replies=1)
    weights = learning.category_weights(db)
    # צפיות שוות; הקלקות: a=3, b=1, ממוצע 2 -> a=(1+1.5)/2, b=(1+0.5)/2
    assert weights == {"a": 1.25, "b": 0.75}


def test_selector_uses_weights():
    products = [product(id="1", category="weak", orders=1000), product(id="2", category="strong", orders=800)]
    assert [p.id for p in select_for_content(products, 1)] == ["1"]
    assert [p.id for p in select_for_content(products, 1, weights={"weak": 0.7, "strong": 1.5})] == ["2"]


def test_exploration_share_about_20_percent():
    products = [product(id=str(i), category=f"c{i % 5}", orders=1000 - i) for i in range(30)]
    rng = random.Random(7)
    base = [p.id for p in select_for_content(products, 3)]
    changed = total = 0
    for _ in range(500):
        chosen = [p.id for p in select_for_content(products, 3, weights={"c0": 1.0}, explore=0.2, rng=rng)]
        changed += sum(1 for a, b in zip(chosen, base) if a != b)
        total += 3
        assert len(set(chosen)) == 3
    assert 0.15 < changed / total < 0.25
    # בלי explore - בדיוק אותה בחירה
    assert [p.id for p in select_for_content(products, 3, weights={"c0": 1.0})] == base


def test_two_hooks_validated():
    data = good_data()
    assert not [p for p in validate(data, 25, CFG) if "hook" in p]
    same = {**data, "alt_hook": {"text": "שאלה אחרת?", "type": "question"}}
    assert any("אותו סוג" in p for p in validate(same, 25, CFG))
    long = {**data, "alt_hook": {"text": "אחת שתיים שלוש ארבע חמש", "type": "problem"}}
    assert any("alt_hook" in p for p in validate(long, 25, CFG))
    missing = {k: v for k, v in data.items() if k not in ("alt_hook", "hook_type")}
    assert any("hooks" in p for p in validate(missing, 25, CFG))


def test_draft_keeps_both_hooks_and_editor_choice():
    draft = write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    assert draft.hook_type == "question" and len(draft.hook_options) == 2
    choose_hook(draft, "B")
    assert draft.scenes[0]["on_screen_text"] == "ספוג רטוב בכיור?"
    assert draft.hook_type == "problem" and draft.hook_choice == "B"
    assert "ספוג רטוב בכיור?" in draft.reel_script
    saved = draft.to_dict()
    assert saved["hook_type"] == "problem" and saved["hook_choice"] == "B"


def test_editor_picks_hook():
    draft = write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    review = {"hook": 8, "clarity": 8, "scroll_stop": 8, "noa_rules": 9, "score": 8,
              "reason": "טוב", "suggestions": [], "hook_choice": "B"}
    client = FakeClient(response(review))
    result = editor.edit(client, draft, RATE, PROMPT, CFG, editor_prompt="עורך")
    assert result.hook_choice == "B" and result.hook_type == "problem"
    sent = json.loads(client.calls[0]["messages"][0]["content"].split("\n", 1)[1])
    assert set(sent["hooks"]) == {"A", "B"}
    assert "hook_choice" in client.calls[0]["output_config"]["format"]["schema"]["required"]


def test_hook_hint_and_message(tmp_path):
    db = tmp_path / "a.db"
    for _ in range(5):
        post(db, "x", 5000, hook_type="problem")
    for _ in range(5):
        post(db, "y", 500, hook_type="question")
    never_explore = random.Random()
    never_explore.random = lambda: 0.99
    assert learning.hook_hint(db, rng=never_explore) == "problem"
    always_explore = random.Random()
    always_explore.random = lambda: 0.0
    assert learning.hook_hint(db, rng=always_explore) == ""
    assert "problem" in user_message(product(), 25, hook_hint="problem")
    assert "פתיחות מסוג" not in user_message(product(), 25)


def test_weekly_summary_sunday(tmp_path):
    db = tmp_path / "a.db"
    assert "עוד אין נתוני ביצועים" in learning.weekly_summary(db)
    for _ in range(5):
        post(db, "strong", 10_000, hook_type="problem")
    for _ in range(5):
        post(db, "weak", 100)
    post(db, "new", 3000)
    text = learning.weekly_summary(db)
    assert "📈 strong" in text and "📉 weak" in text and "עוד 4 פוסטים" in text
    assert "בעיה מוכרת" in text and "✅ עובד: strong" in text and "20%" in text
    assert learning.weekly_due(at(13, 21), learning.DEFAULTS)       # 13.12.2026 = יום ראשון
    assert not learning.weekly_due(at(14, 21), learning.DEFAULTS)


def test_weekly_job_in_bot(tmp_path, monkeypatch):
    import main
    sent = []
    job = main.build_weekly_summary({}, tmp_path / "a.db", sent.append)
    job(at(14, 21))
    assert sent == []
    job(at(13, 21))
    assert sent and sent[0].startswith("🧠")


def test_runner_learning_without_data_is_deterministic(tmp_path):
    from src.content.runner import learning_for
    assert learning_for({}, tmp_path / "a.db") == {"selection": {}, "hook_hint": ""}
    assert learning_for({"learning": {"enabled": False}}, tmp_path / "a.db")["selection"] == {}


# ---------- תבניות ריל ----------

def post_with_template(db, variant, views, replies=0, n=[1000]):
    n[0] += 1
    draft = write_draft(FakeClient(response(good_data())), product(id=str(n[0]), category="kitchen"),
                        RATE, PROMPT, CFG)
    draft.template, draft.template_variant = "images", variant
    draft_id = queue.add_draft(db, draft, at(10, 9))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET status='published', fb_video_id='V', fb_post_id='P' WHERE id=?",
                     (draft_id,))
    save_metrics(db, draft_id, "facebook", {"views": views}, at(12, 21))
    for i in range(replies):
        cl.record(db, "facebook", draft_id, f"u{i}", f"c{i}", at(12, 13), "sent")


def test_weekly_summary_compares_image_variants(tmp_path):
    db = tmp_path / "a.db"
    for _ in range(5):
        post_with_template(db, "img_problem", 3000, replies=2)
        post_with_template(db, "img_parallax", 1000)
    post_with_template(db, "img_details", 500)
    stats = learning.stats_with_clicks(db)
    cmp = learning.template_comparison(stats)
    assert cmp["img_problem"]["posts"] == 5 and cmp["img_problem"]["clicks"] == 2
    text = learning.weekly_summary(db)
    assert "תבניות ריל" in text and "בעיה ← פתרון" in text and "תקריבים" in text
    assert "תבנית מובילה: תמונות · בעיה ← פתרון" in text


def test_weekly_summary_templates_too_early(tmp_path):
    db = tmp_path / "a.db"
    post_with_template(db, "img_problem", 3000)
    post_with_template(db, "img_details", 100)
    assert "עוד מוקדם להשוות" in learning.weekly_summary(db)
