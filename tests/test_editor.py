"""בדיקות לעורך השיווקי: ציון 1-10, שכתוב אחד מתחת ל-7, ושמירה/הצגה בטלגרם - בלי רשת."""

import json
from pathlib import Path

from src.content import editor
from src.content.writer import write_draft
from src.delivery.approval_bot import pending_message
from src.delivery.telegram import TelegramSender
from src.publish import queue
from tests.test_approval import at
from tests.test_content import (
    BOI_OK, CFG, PROMPT, RATE, ROOT, FakeClient, FakeTelegramSession, good_data, product, response,
)
from src.content.runner import run_content
from datetime import datetime

EDITOR_PROMPT = (ROOT / "prompts" / "editor.md").read_text(encoding="utf-8")


def verdict(score, reason="פתיחה חזקה, ריל ברור", **kw):
    data = {"hook": score, "clarity": score, "scroll_stop": score, "noa_rules": score,
            "score": score, "reason": reason, "suggestions": ["לפתוח בשאלה חדה"]}
    data.update(kw)
    return response(data)


def a_draft(client):
    return write_draft(client, product(), RATE, PROMPT, CFG)


def run_edit(client):
    draft = a_draft(client)
    return editor.edit(client, draft, RATE, PROMPT, CFG, editor_prompt=EDITOR_PROMPT,
                       sleep=lambda s: None)


def test_high_score_no_rewrite():
    client = FakeClient(response(good_data()), verdict(8))
    draft = run_edit(client)
    assert draft.editor_score == 8 and draft.editor_reason == "פתיחה חזקה, ריל ברור"
    assert draft.editor_scores == {"hook": 8, "clarity": 8, "scroll_stop": 8, "noa_rules": 8}
    assert not draft.editor_rewritten and len(client.calls) == 2
    system = client.calls[1]["system"]
    assert "העורך השיווקי" in system and "כללי אמת" in system  # כללי נועה מצורפים
    message = client.calls[1]["messages"][0]["content"]
    assert "עברה את כל בדיקות הכללים" in message and "מתקן לספוג" in message


def test_low_score_rewrites_once_with_feedback_and_keeps_better():
    client = FakeClient(response(good_data()), verdict(5, "פתיחה כללית ומשעממת"),
                        response(good_data()), verdict(8, "עכשיו עוצר גלילה"))
    draft = run_edit(client)
    assert draft.editor_score == 8 and draft.editor_rewritten
    assert len(client.calls) == 4  # כתיבה, ציון, שכתוב, ציון חוזר - ולא יותר
    rewrite_prompt = client.calls[2]["messages"][0]["content"]
    assert "ציון 5/10" in rewrite_prompt and "פתיחה כללית" in rewrite_prompt
    assert "לפתוח בשאלה חדה" in rewrite_prompt


def test_rewrite_scoring_lower_keeps_original():
    client = FakeClient(response(good_data()), verdict(6), response(good_data()), verdict(4))
    draft = run_edit(client)
    assert draft.editor_score == 6 and not draft.editor_rewritten
    assert "השכתוב קיבל 4/10" in draft.editor_reason
    assert len(client.calls) == 4


def test_rule_violations_cap_score_at_4():
    bad = good_data()
    bad["facebook_post"] += " קניתי אחד כזה."
    client = FakeClient(response(bad), response(bad), verdict(9), response(bad), response(bad),
                        verdict(9))
    draft = run_edit(client)
    assert draft.warnings and draft.editor_score == 4 and draft.editor_scores["noa_rules"] == 4


def test_scores_are_clamped():
    client = FakeClient(response(good_data()), verdict(12, hook=0))
    draft = run_edit(client)
    assert draft.editor_score == 10 and draft.editor_scores["hook"] == 1


def test_editor_failure_leaves_draft_without_score():
    client = FakeClient(response(good_data()), ValueError("boom"))
    draft = run_edit(client)
    assert draft.editor_score is None and "העורך לא זמין" in draft.editor_reason
    assert not draft.warnings  # כשל של העורך הוא לא הפרת כללים


def test_score_saved_in_draft_table_and_shown_in_telegram(tmp_path):
    client = FakeClient(response(good_data()), verdict(5, "הוק חלש"), response(good_data()),
                        verdict(9, "פתיחה מצוינת"))
    draft = run_edit(client)
    db = tmp_path / "db.sqlite"
    draft_id = queue.add_draft(db, draft, at(12, 9))
    row = queue.get_draft(db, draft_id)
    assert row["editor_score"] == 9
    data = json.loads(row["data"])
    assert data["editor_score"] == 9 and data["editor_reason"] == "פתיחה מצוינת"
    text, _ = pending_message(row, 1, 3)
    assert "⭐ עורך: 9/10 (אחרי שכתוב) · פתיחה מצוינת" in text


def test_run_content_runs_editor_per_draft(tmp_path):
    session = FakeTelegramSession()
    client = FakeClient(response(good_data()), verdict(8), response(good_data()), verdict(7))
    products = [product(id="a", category="a", orders=15900), product(id="b", category="b", orders=15600)]
    config = {"content": {**CFG, "prompt_file": str(ROOT / "prompts" / "noa.md"),
                          "video_enabled": False, "posts_per_day": 2,
                          "editor": {"prompt_file": str(ROOT / "prompts" / "editor.md")}}}
    drafts = run_content(products, config, tmp_path / "db.sqlite", tmp_path, {"anthropic_api_key": "x"},
                         now=datetime(2026, 12, 12, 6), client=client,
                         sender=TelegramSender("T", "1", session=session), fx_session=BOI_OK)
    assert [d.editor_score for d in drafts] == [8, 7]
    texts = [data.get("text", "") for method, data in session.calls if method == "sendMessage"]
    assert any("⭐ עורך: 8/10" in t for t in texts) and any("⭐ עורך: 7/10" in t for t in texts)


def test_editor_prompt_exists_and_names_criteria():
    for word in ("hook", "clarity", "scroll_stop", "noa_rules", "reason"):
        assert word in EDITOR_PROMPT
