"""באגים שנמצאו בסימולציית השבוע: קריסה באמצע פרסום והפעלה מחדש של הבוט."""

from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.publish import queue
from tests.test_approval import SETTINGS, FakeBotSession, a_draft, at
from tests.test_instagram import FakeBothPublisher


class Crash(BaseException):
    pass


class CrashingIG(FakeBothPublisher):
    def publish_instagram(self, video_path, caption):
        raise Crash()


def due_draft(db):
    draft = a_draft()
    draft.video_path = "reel.mp4"
    draft_id = queue.add_draft(db, draft, at(12, 9))
    queue.approve(db, draft_id, at(12, 9), SETTINGS["slots"])
    return draft_id


def test_crash_after_facebook_then_retry_publishes_only_instagram(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = due_draft(db)
    session = FakeBotSession()
    crashing = CrashingIG()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: at(12, 12, 30), publisher=crashing)
    try:
        bot.publish_due()
    except Crash:
        pass
    assert len(crashing.calls) == 1                     # פייסבוק עלה לפני הקריסה
    assert queue.get_draft(db, draft_id)["fb_video_id"] == "V1"   # ונשמר מיד
    # הפעלה מחדש: פייסבוק ידוע -> published, ו-🔁 משלים רק אינסטגרם
    good = FakeBothPublisher()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: at(12, 13), publisher=good)
    bot.startup()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["ig_error"]
    bot.handle_action("retryig", draft_id)
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert good.calls == [] and len(good.ig_calls) == 1 and row["ig_media_id"] == "M1"


def test_telegram_offset_survives_restart(tmp_path):
    db = tmp_path / "db.sqlite"
    update = {"update_id": 41, "message": {"chat": {"id": 123}, "text": "/status"}}
    session = FakeBotSession([update])
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS, now_fn=lambda: at(12, 10))
    assert bot.poll_once() == 1
    # הבוט עולה מחדש לפני שהספיק לאשר את ה-update בקריאה הבאה
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS, now_fn=lambda: at(12, 10))
    bot.poll_once()
    assert session.of("getUpdates")[-1]["offset"] == 42


def test_tiktok_interrupted_upload_not_repeated(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = due_draft(db)
    calls = []

    class TT:
        def publish(self, video, caption):
            calls.append(video)
            raise Crash()
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db, SETTINGS,
                      now_fn=lambda: at(12, 13), publisher=FakeBothPublisher(), tiktok=TT())
    row = queue.get_draft(db, draft_id)
    try:
        bot.publish_tiktok(row, {})
    except Crash:
        pass
    row = queue.get_draft(db, draft_id)
    assert row["tt_status"] == "uploading"
    assert bot.publish_tiktok(row, {}) == "" and len(calls) == 1
