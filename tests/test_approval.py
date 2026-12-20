"""בדיקות לשלב 3, חלק 1: טבלת הטיוטות, תור הסלוטים ובוט האישור - בלי רשת."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from src.content.writer import write_draft
from src.delivery.approval_bot import ApprovalBot, created_now, slot_text
from src.delivery.telegram import TelegramSender
from src.publish import queue
from tests.test_content import (
    CFG, PROMPT, RATE, FakeClient, good_data, product, response, run, three_categories,
)

TZ = ZoneInfo("Asia/Jerusalem")
SLOTS = ["12:30", "17:30", "20:30"]
SETTINGS = {**queue.PUBLISH_DEFAULTS, "slots": SLOTS}


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


class FakeBotSession:
    """טלגרם מזויף: שומר קריאות, מחזיר message_id רץ, ומגיש updates מוכנים."""

    def __init__(self, updates=None):
        self.calls = []
        self.updates = list(updates or [])
        self.next_id = 100

    def post(self, url, data, timeout, files=None):
        method = url.rsplit("/", 1)[1]
        self.calls.append((method, data))
        if method == "getUpdates":
            result, self.updates = self.updates, []
        else:
            self.next_id += 1
            result = {"message_id": self.next_id}
        return SimpleNamespace(status_code=200, json=lambda: {"ok": True, "result": result})

    def of(self, method):
        return [data for m, data in self.calls if m == method]


def a_draft(pid="1"):
    return write_draft(FakeClient(response(good_data())), product(id=pid), RATE, PROMPT, CFG)


def new_draft(db, pid="1", created=None):
    return queue.add_draft(db, a_draft(pid), created or at(12, 9))


def callback(draft_id, action="pub", chat_id="123", update_id=1):
    return {"update_id": update_id, "callback_query": {
        "id": f"cb{update_id}", "data": f"{action}:{draft_id}",
        "message": {"message_id": 55, "chat": {"id": int(chat_id)}}}}


def make_bot(db, session, now):
    sender = TelegramSender("TOKEN", "123", session=session)
    return ApprovalBot(sender, db, SETTINGS, now_fn=lambda: now)


# ---------- סלוטים ----------

def test_next_free_slot_today_tomorrow_and_taken():
    assert queue.next_free_slot(at(12, 9), SLOTS, set()) == at(12, 12, 30)
    assert queue.next_free_slot(at(12, 18), SLOTS, set()) == at(12, 20, 30)
    assert queue.next_free_slot(at(12, 21), SLOTS, set()) == at(13, 12, 30)  # עבר הסלוט האחרון
    assert queue.next_free_slot(at(12, 12, 30), SLOTS, set()) == at(12, 17, 30)  # בדיוק בשעה = עבר
    taken = {at(12, 12, 30).isoformat(), at(12, 17, 30).isoformat()}
    assert queue.next_free_slot(at(12, 9), SLOTS, taken) == at(12, 20, 30)


def test_slot_text():
    now = at(12, 9)  # שבת
    assert slot_text(at(12, 17, 30), now) == "היום ב-17:30"
    assert slot_text(at(13, 12, 30), now) == "מחר ב-12:30"
    assert slot_text(at(15, 20, 30), now) == "יום ג׳ 15.12 ב-20:30"


def test_created_now_converts_naive_local_time():
    aware = created_now(datetime(2026, 12, 12, 10, 0, tzinfo=ZoneInfo("UTC")), "Asia/Jerusalem")
    assert aware.hour == 12 and aware.utcoffset() == timedelta(hours=2)
    assert created_now(datetime(2026, 12, 12, 10, 0), "Asia/Jerusalem").tzinfo is not None


# ---------- טבלה ומעברים ----------

def test_approve_assigns_next_free_slot_in_order(tmp_path):
    db = tmp_path / "db.sqlite"
    ids = [new_draft(db, str(i)) for i in range(4)]
    slots = [queue.approve(db, i, at(12, 9), SLOTS) for i in ids]
    assert slots == [at(12, 12, 30), at(12, 17, 30), at(12, 20, 30), at(13, 12, 30)]
    row = queue.get_draft(db, ids[0])
    assert row["status"] == "queued" and row["scheduled_for"] == "2026-12-12T12:30:00+02:00"
    assert json.loads(row["data"])["facebook_first_comment"]  # הטיוטה המלאה נשמרת לפרסום


def test_music_track_saved_and_shown(tmp_path):
    from src.delivery.approval_bot import pending_message
    db = tmp_path / "db.sqlite"
    draft = a_draft()
    draft.music_track = "freepd_happy_whistling_ukulele.mp3"
    draft_id = queue.add_draft(db, draft, at(12, 9))
    row = queue.get_draft(db, draft_id)
    assert row["music_track"] == "freepd_happy_whistling_ukulele.mp3"
    assert json.loads(row["data"])["music_track"] == "freepd_happy_whistling_ukulele.mp3"
    assert "🎵 Happy Whistling Ukulele" in pending_message(row)[0]


def test_old_drafts_table_gets_music_column(tmp_path):
    import sqlite3
    db = tmp_path / "db.sqlite"
    with sqlite3.connect(db) as conn:  # טבלה בלי music_track, כמו בגרסה 0.7.0
        conn.execute("CREATE TABLE drafts (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,"
                     " product_id TEXT NOT NULL, title TEXT, price_ils INTEGER, created_at TEXT NOT NULL,"
                     " status TEXT NOT NULL, data TEXT, video_path TEXT, telegram_message_id INTEGER,"
                     " scheduled_for TEXT, published_at TEXT, error TEXT, updated_at TEXT)")
    draft_id = new_draft(db)
    assert queue.get_draft(db, draft_id)["music_track"] == ""


def test_double_click_and_skip_after_approve_do_nothing(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    assert queue.approve(db, draft_id, at(12, 9), SLOTS)
    assert queue.approve(db, draft_id, at(12, 9), SLOTS) is None
    assert not queue.skip(db, draft_id, at(12, 9))
    assert queue.get_draft(db, draft_id)["status"] == "queued"


def test_unqueue_frees_the_slot(tmp_path):
    db = tmp_path / "db.sqlite"
    first, second = new_draft(db, "1"), new_draft(db, "2")
    queue.approve(db, first, at(12, 9), SLOTS)
    assert queue.unqueue(db, first, at(12, 9))
    assert queue.get_draft(db, first)["scheduled_for"] is None
    assert queue.approve(db, second, at(12, 9), SLOTS) == at(12, 12, 30)


def test_expire_only_old_pending(tmp_path):
    db = tmp_path / "db.sqlite"
    old = new_draft(db, "old", created=at(10, 9))
    fresh = new_draft(db, "fresh", created=at(12, 8))
    approved = new_draft(db, "approved", created=at(10, 9))
    queue.approve(db, approved, at(10, 10), SLOTS)
    expired = queue.expire_pending(db, at(12, 10), 48)
    assert [r["id"] for r in expired] == [old]
    assert queue.get_draft(db, fresh)["status"] == "pending"
    assert queue.get_draft(db, approved)["status"] == "queued"


# ---------- הבוט ----------

def test_bot_approve_edits_message_and_answers(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    queue.set_message_id(db, draft_id, 55)
    session = FakeBotSession([callback(draft_id)])
    bot = make_bot(db, session, at(12, 9))
    assert bot.poll_once() == 1
    assert bot.offset == 2
    edit = session.of("editMessageText")[0]
    assert edit["message_id"] == 55 and "בתור לפרסום" in edit["text"] and "היום ב-12:30" in edit["text"]
    buttons = json.loads(edit["reply_markup"])["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == [f"now:{draft_id}", f"undo:{draft_id}"]
    assert "בתור" in session.of("answerCallbackQuery")[0]["text"]
    assert queue.get_draft(db, draft_id)["status"] == "queued"


def test_bot_skip_removes_buttons(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    queue.set_message_id(db, draft_id, 55)
    session = FakeBotSession([callback(draft_id, "skip")])
    make_bot(db, session, at(12, 9)).poll_once()
    edit = session.of("editMessageText")[0]
    assert "דולג" in edit["text"] and json.loads(edit["reply_markup"]) == {"inline_keyboard": []}
    assert queue.get_draft(db, draft_id)["status"] == "skipped"


def test_bot_undo_returns_to_pending_buttons(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    queue.set_message_id(db, draft_id, 55)
    session = FakeBotSession([callback(draft_id, "pub", update_id=1),
                              callback(draft_id, "undo", update_id=2)])
    make_bot(db, session, at(12, 9)).poll_once()
    last = session.of("editMessageText")[-1]
    buttons = json.loads(last["reply_markup"])["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == [f"pub:{draft_id}", f"skip:{draft_id}", f"nonoa:{draft_id}"]
    assert queue.get_draft(db, draft_id)["status"] == "pending"


def test_bot_ignores_other_chats(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    session = FakeBotSession([callback(draft_id, chat_id="999")])
    make_bot(db, session, at(12, 9)).poll_once()
    assert queue.get_draft(db, draft_id)["status"] == "pending"
    assert session.of("answerCallbackQuery")[0]["text"] == "אין הרשאה"
    assert session.of("editMessageText") == []


def test_bot_double_click_answers_already_handled(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    session = FakeBotSession([callback(draft_id, update_id=1), callback(draft_id, update_id=2)])
    make_bot(db, session, at(12, 9)).poll_once()
    answers = [a["text"] for a in session.of("answerCallbackQuery")]
    assert answers[0].startswith("✅") and "כבר טופלה" in answers[1]


def test_bot_expire_edits_message(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db, created=at(10, 9))
    queue.set_message_id(db, draft_id, 55)
    session = FakeBotSession()
    assert make_bot(db, session, at(12, 10)).expire() == 1
    assert "פג תוקף" in session.of("editMessageText")[0]["text"]


def test_bot_bad_update_does_not_stop_loop(tmp_path):
    db = tmp_path / "db.sqlite"
    session = FakeBotSession([{"update_id": 7, "callback_query": {"id": "x", "data": "pub:abc",
                               "message": {"chat": {"id": 123}}}}])
    bot = make_bot(db, session, at(12, 9))
    bot.poll_once()
    assert bot.offset == 8 and session.of("answerCallbackQuery")[0]["text"] == "כפתור לא מוכר"


# ---------- חיבור ל-runner ----------

def test_run_content_registers_drafts_and_sends_buttons(tmp_path):
    session = FakeBotSession()
    client = FakeClient(response(good_data()), response(good_data()), response(good_data()))
    run(three_categories(), tmp_path, client=client, sender=TelegramSender("T", "123", session=session))
    approvals = [d for d in session.of("sendMessage") if "reply_markup" in d]
    assert len(approvals) == 3
    assert "טיוטה 1/3" in approvals[0]["text"]
    first = json.loads(approvals[0]["reply_markup"])["inline_keyboard"][0]
    assert [b["text"] for b in first] == ["✅ פרסם", "❌ דלג", "🔇 בלי נועה"]
    row = queue.get_draft(tmp_path / "db.sqlite", 1)
    assert row["status"] == "pending" and row["telegram_message_id"]
    assert row["created_at"].endswith("+02:00")


# ---------- שם קצר בעברית ----------

def test_short_name_saved_and_used_in_messages(tmp_path):
    from src.delivery.approval_bot import pending_message
    db = tmp_path / "db.sqlite"
    draft_id = new_draft(db)
    row = queue.get_draft(db, draft_id)
    assert row["short_name"] == "מתקן לספוג לכיור"
    text = pending_message(row)[0]
    assert "מתקן לספוג לכיור · ₪25" in text and "Sink Drain Rack" not in text


def test_display_name_falls_back_to_category():
    from src.delivery.approval_bot import display_name
    assert display_name({"short_name": "", "data": json.dumps({"category": "bakeware"})}) == "מוצר לאפייה"
    assert display_name({"data": "{}"}) == "מוצר"


def test_short_name_validation():
    from src.content.writer import validate
    data = good_data()
    for bad, problem in [("", "חסר"), ("משקל מטבח דיגיטלי מדויק במיוחד", "מילים"),
                         ("Kitchen Scale", "רק בעברית"), ("מטחנה של פיליפס", "Philips")]:
        data["short_name"] = bad
        assert any(problem in p for p in validate(data, 25, {}, title="Scale")), bad
