"""למה ❌ / מה היה טוב (src/delivery/feedback.py): כפתורים אחרי החלטה, שמירה לכל טיוטה, וסיכום שבועי ב-/report."""

import json

import pytest

from src.delivery import feedback
from src.delivery.report import build_report
from src.publish import queue
from tests.test_approval import FakeBotSession, at, callback, make_bot, new_draft


def keyboard(data):
    return [b for row in json.loads(data["reply_markup"])["inline_keyboard"] for b in row]


def test_skip_asks_why_with_seven_buttons(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    session = FakeBotSession([callback(draft_id, "skip")])
    make_bot(db, session, at(12, 9)).poll_once()
    question = session.of("sendMessage")[-1]
    assert "למה?" in question["text"]
    assert [b["text"] for b in keyboard(question)] == ["נועה", "תמונות", "קצב", "טקסט", "הוק", "מוצר", "אחר"]
    assert keyboard(question)[0]["callback_data"] == f"fbrnoa:{draft_id}"


def test_approve_asks_what_was_good(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    session = FakeBotSession([callback(draft_id, "pub")])
    make_bot(db, session, at(12, 9)).poll_once()
    question = session.of("sendMessage")[-1]
    assert "מה היה טוב?" in question["text"] and "לא חובה" in question["text"]
    assert keyboard(question)[-1]["callback_data"] == f"fbgother:{draft_id}"
    assert queue.get_draft(db, draft_id)["status"] == "queued"      # השאלה לא משנה את האישור


def test_reasons_are_stored_per_draft_and_toggle(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    other = new_draft(db, pid="2")
    session = FakeBotSession([callback(draft_id, "skip", update_id=1),
                              callback(draft_id, "fbrimg", update_id=2),
                              callback(draft_id, "fbrhook", update_id=3),
                              callback(draft_id, "fbrimg", update_id=4)])    # לחיצה שנייה מבטלת
    make_bot(db, session, at(12, 9)).poll_once()
    assert feedback.reasons(db, draft_id, "reject") == ["hook"]
    assert feedback.reasons(db, other, "reject") == []
    answers = [a["text"] for a in session.of("answerCallbackQuery")]
    assert answers[1:] == ["נרשם: תמונות", "נרשם: הוק", "הוסר: תמונות"]
    edited = session.of("editMessageText")[-1]                       # הסימון ✓ על הכפתור שנבחר
    assert [b["text"] for b in keyboard(edited)][4] == "✓ הוק"


def test_unknown_feedback_button_is_ignored(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    session = FakeBotSession([callback(draft_id, "fbrxyz")])
    make_bot(db, session, at(12, 9)).poll_once()
    assert session.of("answerCallbackQuery")[0]["text"] == "כפתור לא מוכר"
    with pytest.raises(ValueError):
        feedback.toggle(db, draft_id, "reject", "xyz", at(12, 9))


def test_undo_clears_the_decision(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    session = FakeBotSession([callback(draft_id, "pub", update_id=1), callback(draft_id, "fbgnoa", update_id=2),
                              callback(draft_id, "undo", update_id=3)])
    make_bot(db, session, at(12, 9)).poll_once()
    assert feedback.weekly(db, at(12, 10))["rate"] is None
    assert feedback.reasons(db, draft_id, "good") == []


def test_weekly_counts_and_approve_rate_in_report(tmp_path):
    db = tmp_path / "db.sqlite"
    ids = [new_draft(db, pid=str(n)) for n in range(5)]
    old = new_draft(db, pid="old")
    for n, draft_id in enumerate(ids):
        feedback.record_decision(db, draft_id, "approved" if n < 3 else "rejected", at(12, 9))
    feedback.record_decision(db, old, "rejected", at(1, 9))           # לפני יותר משבוע - לא נספר
    feedback.toggle(db, ids[3], "reject", "img", at(12, 9))
    feedback.toggle(db, ids[4], "reject", "img", at(12, 9))
    feedback.toggle(db, ids[4], "reject", "pace", at(12, 9))
    feedback.toggle(db, ids[0], "good", "noa", at(12, 9))
    data = feedback.weekly(db, at(14, 21))
    assert (data["approved"], data["rejected"]) == (3, 2) and data["rate"] == pytest.approx(0.6)
    assert data["reject"] == {"img": 2, "pace": 1} and data["good"] == {"noa": 1}
    text = build_report(db, at(14, 21))
    assert "אישורים ב-7 ימים</b>: 60% (3 ✅ · 2 ❌)" in text
    assert "למה ❌: תמונות 2, קצב 1" in text and "מה היה טוב: נועה 1" in text


def test_report_without_decisions_has_no_feedback_lines(tmp_path):
    assert "אישורים ב-7 ימים" not in build_report(tmp_path / "db.sqlite", at(14, 21))
