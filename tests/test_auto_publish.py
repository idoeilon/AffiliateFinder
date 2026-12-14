"""בדיקות למצב פרסום אוטומטי (publish_mode auto|approve), תזכורת עם ❌ ביטול, /pause ו-/resume."""

import json
from datetime import datetime

import pytest

from src.content.runner import auto_blockers, send_approval
from src.core.events import get_state
from src.delivery.approval_bot import PAUSED_KEY, ApprovalBot
from src.delivery.telegram import TelegramSender
from src.publish import queue
from tests.test_approval import SETTINGS, TZ, FakeBotSession, a_draft, at, callback
from tests.test_instagram import FakeBothPublisher


def good_auto_draft(pid="1", score=8):
    draft = a_draft(pid)
    draft.video_path = "reel.mp4"
    draft.editor_score, draft.editor_reason = score, "פתיחה חזקה"
    return draft


def message(text, chat_id="123", update_id=1):
    return {"update_id": update_id, "message": {"message_id": 9, "text": text,
                                                "chat": {"id": int(chat_id)}}}


def config(mode="auto"):
    return {"publish": {"slots": SETTINGS["slots"], "mode": mode}}


def bot_for(db, session, now, publisher=None, mode="auto"):
    return ApprovalBot(TelegramSender("T", "123", session=session), db,
                       {**SETTINGS, "mode": mode}, now_fn=lambda: now["t"], publisher=publisher)


# ---------- הגדרה ----------

def test_publish_mode_default_approve_and_overrides(monkeypatch):
    monkeypatch.delenv("PUBLISH_MODE", raising=False)
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    assert queue.publish_settings({})["mode"] == "approve"          # ברירת מחדל בטוחה (0.12.1+)
    assert queue.publish_settings({"publish": {"mode": "auto"}})["mode"] == "auto"
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {"publish_mode": "approve"})
    assert queue.publish_settings({"publish": {"mode": "auto"}})["mode"] == "approve"
    monkeypatch.setenv("PUBLISH_MODE", "AUTO")
    assert queue.publish_settings({})["mode"] == "auto"
    monkeypatch.setenv("PUBLISH_MODE", "yolo")
    with pytest.raises(ValueError):
        queue.publish_settings({})


def test_auto_blockers():
    settings = {**SETTINGS, "auto_min_score": 7}
    assert auto_blockers(good_auto_draft(score=7), settings, paused=False) == []
    low = auto_blockers(good_auto_draft(score=6), settings, paused=False)
    assert low == ["ציון עורך 6/10 (צריך 7)"]
    draft = good_auto_draft()
    draft.warnings = ["facebook_post: ביטוי אסור"]
    draft.video_path = ""
    assert auto_blockers(draft, settings, paused=True) == [
        "הפרסום מושהה (/resume)", "לא עברה את בדיקות הכללים", "אין ריל"]
    draft = good_auto_draft()
    draft.editor_score = None
    assert auto_blockers(draft, settings, paused=False) == ["אין ציון עורך"]


# ---------- שיבוץ אוטומטי ----------

def test_auto_mode_queues_good_draft_at_least_an_hour_ahead(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    db, session = tmp_path / "db.sqlite", FakeBotSession()
    sender = TelegramSender("T", "123", session=session)
    send_approval(sender, db, good_auto_draft(), 1, 2, at(14, 11, 45), config())
    row = queue.get_draft(db, 1)
    # 12:30 רחוק פחות משעה -> הסלוט הבא 17:30
    assert row["status"] == "queued" and row["auto"] == 1
    assert row["scheduled_for"] == at(14, 17, 30).isoformat()
    sent = session.of("sendMessage")[-1]
    assert "תתפרסם אוטומטית" in sent["text"] and "היום ב-17:30" in sent["text"]
    assert "cancel:1" in sent["reply_markup"] and "⭐ עורך: 8/10" in sent["text"]


def test_auto_mode_failed_checks_wait_for_manual_approval(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    db, session = tmp_path / "db.sqlite", FakeBotSession()
    draft = good_auto_draft(score=9)
    draft.warnings = ["facebook_post: ביטוי אסור \"קניתי\""]
    send_approval(TelegramSender("T", "123", session=session), db, draft, 1, 1, at(14, 9), config())
    row = queue.get_draft(db, 1)
    assert row["status"] == "pending" and not row["auto"]
    sent = session.of("sendMessage")[-1]
    assert "pub:1" in sent["reply_markup"] and "לא עברה את בדיקות הכללים" in sent["text"]


def test_auto_mode_low_score_waits(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    db, session = tmp_path / "db.sqlite", FakeBotSession()
    send_approval(TelegramSender("T", "123", session=session), db, good_auto_draft(score=6), 1, 1,
                  at(14, 9), config())
    assert queue.get_draft(db, 1)["status"] == "pending"


def test_approve_mode_never_auto_queues(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    db, session = tmp_path / "db.sqlite", FakeBotSession()
    send_approval(TelegramSender("T", "123", session=session), db, good_auto_draft(score=10), 1, 1,
                  at(14, 9), config("approve"))
    row = queue.get_draft(db, 1)
    assert row["status"] == "pending"
    assert "לא תתפרסם לבד" not in session.of("sendMessage")[-1]["text"]


def test_auto_drafts_take_different_slots(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    db, session = tmp_path / "db.sqlite", FakeBotSession()
    sender = TelegramSender("T", "123", session=session)
    for i in range(3):
        send_approval(sender, db, good_auto_draft(str(i)), i + 1, 3, at(14, 6), config())
    slots = [queue.get_draft(db, i)["scheduled_for"] for i in (1, 2, 3)]
    assert slots == [at(14, 12, 30).isoformat(), at(14, 17, 30).isoformat(), at(14, 20, 30).isoformat()]


# ---------- תזכורת שעה לפני + ביטול ----------

def auto_queued(tmp_path, now):
    db = tmp_path / "db.sqlite"
    draft_id = queue.add_draft(db, good_auto_draft(), at(14, 6))
    queue.set_message_id(db, draft_id, 55)
    queue.auto_queue(db, draft_id, at(14, 6), SETTINGS["slots"], 60)  # 12:30
    session = FakeBotSession()
    return db, draft_id, session, bot_for(db, session, now, FakeBothPublisher())


def test_reminder_sent_once_an_hour_before_with_cancel(tmp_path):
    now = {"t": at(14, 11, 29)}
    db, draft_id, session, bot = auto_queued(tmp_path, now)
    assert bot.send_reminders() == 0
    now["t"] = at(14, 11, 30)
    assert bot.send_reminders() == 1
    sent = session.of("sendMessage")[-1]
    assert "בעוד 60 דקות מתפרסם אוטומטית" in sent["text"] and f"cancel:{draft_id}" in sent["reply_markup"]
    assert queue.get_draft(db, draft_id)["reminder_message_id"]
    assert bot.send_reminders() == 0  # פעם אחת בלבד


def test_cancel_returns_draft_to_manual_and_skips_publish(tmp_path):
    now = {"t": at(14, 11, 30)}
    db, draft_id, session, bot = auto_queued(tmp_path, now)
    bot.send_reminders()
    session.updates = [callback(draft_id, "cancel", update_id=4)]
    bot.poll_once()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "pending" and row["scheduled_for"] is None and row["auto"] == 0
    assert "בוטל" in session.of("answerCallbackQuery")[-1]["text"]
    edits = session.of("editMessageText")
    assert any(f"pub:{draft_id}" in e["reply_markup"] for e in edits)  # חזרו ✅ / ❌
    assert any("הפרסום האוטומטי בוטל" in e["text"] for e in edits)  # הודעת התזכורת עודכנה
    now["t"] = at(14, 12, 31)
    assert bot.publish_due() == 0 and bot.publisher.calls == []
    # אפשר עדיין לאשר ידנית
    session.updates = [callback(draft_id, "pub", update_id=5)]
    bot.poll_once()
    assert queue.get_draft(db, draft_id)["status"] == "queued"


def test_cancel_only_for_auto(tmp_path):
    now = {"t": at(14, 9)}
    db = tmp_path / "db.sqlite"
    draft_id = queue.add_draft(db, good_auto_draft(), at(14, 6))
    queue.approve(db, draft_id, at(14, 6), SETTINGS["slots"])  # אישור ידני
    bot = bot_for(db, FakeBotSession(), now)
    assert "אי אפשר לבטל" in bot.handle_action("cancel", draft_id)


def test_auto_draft_publishes_to_both_platforms_at_slot(tmp_path):
    now = {"t": at(14, 12, 30)}
    db, draft_id, session, bot = auto_queued(tmp_path, now)
    assert bot.publish_due() == 1
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["fb_video_id"] == "V1" and row["ig_media_id"] == "M1"


# ---------- /pause /resume ----------

def test_pause_blocks_publishing_and_reminders_resume_reschedules(tmp_path):
    now = {"t": at(14, 10)}
    db, draft_id, session, bot = auto_queued(tmp_path, now)
    session.updates = [message("/pause")]
    bot.poll_once()
    assert get_state(db, PAUSED_KEY) == "1" and "מושהה" in session.of("sendMessage")[-1]["text"]

    now["t"] = at(14, 11, 45)
    assert bot.send_reminders() == 0
    now["t"] = at(14, 13)  # עבר הסלוט של 12:30
    assert bot.publish_due() == 0 and bot.publisher.calls == []

    session.updates = [message("/resume", update_id=2)]
    bot.poll_once()
    row = queue.get_draft(db, draft_id)
    # לא מתפרסם מיד: עובר לסלוט הבא שרחוק לפחות שעה (17:30), עם תזכורת חדשה
    assert row["status"] == "queued" and row["scheduled_for"] == at(14, 17, 30).isoformat()
    assert row["reminder_sent_at"] is None
    assert "חודש" in session.of("sendMessage")[-1]["text"] and "17:30" in session.of("sendMessage")[-1]["text"]
    assert bot.publish_due() == 0
    now["t"] = at(14, 16, 30)
    assert bot.send_reminders() == 1
    now["t"] = at(14, 17, 30)
    assert bot.publish_due() == 1


def test_paused_new_drafts_wait_for_manual(tmp_path, monkeypatch):
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    db, session = tmp_path / "db.sqlite", FakeBotSession()
    bot = bot_for(db, session, {"t": at(14, 6)})
    session.updates = [message("/pause")]
    bot.poll_once()
    send_approval(TelegramSender("T", "123", session=session), db, good_auto_draft(), 1, 1, at(14, 6),
                  config())
    assert queue.get_draft(db, 1)["status"] == "pending"
    assert "מושהה" in session.of("sendMessage")[-1]["text"]


def test_commands_from_other_chat_ignored(tmp_path):
    db, session = tmp_path / "db.sqlite", FakeBotSession()
    bot = bot_for(db, session, {"t": at(14, 6)})
    session.updates = [message("/pause", chat_id="999")]
    bot.poll_once()
    assert get_state(db, PAUSED_KEY) == "" and session.of("sendMessage") == []


def test_status_command_and_plain_text(tmp_path):
    now = {"t": at(14, 9)}
    db, draft_id, session, bot = auto_queued(tmp_path, now)
    session.updates = [message("/status@noa_bot"), message("שלום", update_id=2)]
    bot.poll_once()
    texts = [m["text"] for m in session.of("sendMessage")]
    assert len(texts) == 1  # טקסט רגיל לא מקבל תשובה
    assert "אוטומטי" in texts[0] and "היום ב-12:30" in texts[0] and "🤖" in texts[0]
    assert "facebook + instagram" in texts[0]


def test_get_updates_asks_for_messages_too():
    session = FakeBotSession()
    TelegramSender("T", "123", session=session).get_updates(None, 1)
    assert json.loads(session.of("getUpdates")[0]["allowed_updates"]) == ["callback_query", "message"]
