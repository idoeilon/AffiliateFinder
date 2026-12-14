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


def test_tiktok_interactive_crash_mid_upload_reported_after_restart(tmp_path):
    """ttgo -> קריסה באמצע ההעלאה: אחרי הפעלה מחדש interrupted + הודעה, ו-ttgo שוב לא מעלה."""
    from src.publish import tiktok_flow
    db = tmp_path / "db.sqlite"
    draft_id = due_draft(db)
    calls = []

    class TT:
        def creator_info(self):
            return {"privacy_level_options": ["SELF_ONLY"], "creator_nickname": "noa"}

        def publish(self, video, caption, choice=None):
            calls.append(choice["privacy"])
            raise Crash()
    session = FakeBotSession()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: at(12, 13), publisher=FakeBothPublisher(), tiktok=TT(),
                      tiktok_cfg={"interactive": True})
    queue.set_tiktok(db, draft_id, at(12, 13), "awaiting")
    tiktok_flow.save(db, draft_id, {**tiktok_flow.new_choice(TT().creator_info(), 0), "privacy": "SELF_ONLY"})
    try:
        bot.handle_tiktok("ttgo", draft_id)
    except Crash:
        pass
    assert queue.get_draft(db, draft_id)["tt_status"] == "uploading"
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: at(12, 14), publisher=FakeBothPublisher(), tiktok=TT(),
                      tiktok_cfg={"interactive": True})
    bot.startup()
    row = queue.get_draft(db, draft_id)
    assert row["tt_status"] == "interrupted" and row["tt_error"]
    assert any("TikTok נקטע" in m.get("text", "") for m in session.of("sendMessage"))
    assert bot.handle_tiktok("ttgo", draft_id) == "כבר טופל"
    assert bot.publish_tiktok(row, {}) == "" and calls == ["SELF_ONLY"]
    bot.startup()   # עלייה נוספת: לא מודיעים שוב
    assert sum("TikTok נקטע" in m.get("text", "") for m in session.of("sendMessage")) == 1
