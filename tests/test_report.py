"""בדיקות לדוח היומי בטלגרם (21:00) - בלי רשת."""

from datetime import datetime

from src.core.events import record_event
from src.core.storage import save_sqlite
from src.delivery import report
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.publish import queue
from tests.test_approval import SETTINGS, TZ, FakeBotSession, a_draft, at
from tests.test_content import product


def seeded_db(tmp_path):
    """יום 14.12: ריצת איתור, 3 טיוטות (פורסמה בשתי הפלטפורמות, נכשלה, מתוזמנת למחר) ושגיאה."""
    db = tmp_path / "affiliate_finder.db"
    save_sqlite([product(id=str(i)) for i in range(12)], db, "2026-12-13T06:00:00")  # אתמול
    save_sqlite([product(id=str(i)) for i in range(40)], db, at(14, 6).isoformat())

    published = queue.add_draft(db, a_draft("1"), at(14, 6, 5))
    queue.approve(db, published, at(14, 7), SETTINGS["slots"])
    queue.start_publishing(db, published, at(14, 12, 30))
    queue.finish_publishing(db, published, at(14, 12, 31),
                            fb={"video_id": "V1", "post_id": "P1", "url": "u", "comment_id": "C1"},
                            ig={"media_id": "M1", "container_id": "C", "url": "i"})

    failed = queue.add_draft(db, a_draft("2"), at(14, 6, 6))
    queue.approve(db, failed, at(14, 7), SETTINGS["slots"])
    queue.start_publishing(db, failed, at(14, 17, 30))
    queue.finish_publishing(db, failed, at(14, 17, 31), fb_error="token <expired>",
                            ig_error="ig down")

    later = queue.add_draft(db, a_draft("3"), at(14, 6, 7))
    queue.approve(db, later, at(14, 21), SETTINGS["slots"])  # מחר 12:30

    record_event(db, "איתור", "aliexpress: החזיר 0 מוצרים", at=at(14, 6))
    record_event(db, "איתור", "אתמול", at=at(13, 6))  # לא בדוח של היום
    return db


def test_collect_counts_today_only(tmp_path):
    data = report.collect(seeded_db(tmp_path), at(14, 21))
    assert data["products"] == 40 and data["runs"] == 1
    assert data["drafts"] == 3 and data["by_status"] == {"published": 1, "failed": 1, "queued": 1}
    assert data["facebook"] == 1 and data["instagram"] == 1
    assert any("0 מוצרים" in e for e in data["errors"]) and not any("אתמול" in e for e in data["errors"])
    assert any("token <expired>" in e for e in data["errors"])
    assert any("ig down" in e for e in data["errors"])
    assert [d["scheduled_for"] for d in data["tomorrow"]] == [at(15, 12, 30).isoformat()]


def test_report_text_and_html_escaping(tmp_path):
    text = report.build_report(seeded_db(tmp_path), at(14, 21))
    assert "📊 <b>דוח יומי</b> · 14.12.2026" in text
    assert "מוצרים שנמצאו: 40" in text and "טיוטות: 3" in text
    assert "פורסמו בפייסבוק: 1" in text and "פורסמו באינסטגרם: 1" in text
    assert "token &lt;expired&gt;" in text and "<expired>" not in text
    assert "מתוזמן למחר" in text and "12:30 · מתקן לספוג לכיור · ₪25" in text


def test_report_empty_day(tmp_path):
    text = report.build_report(tmp_path / "none.db", at(14, 21))
    assert "0 (לא הייתה ריצת איתור מוצלחת היום)" in text and "בלי שגיאות" in text
    assert "אין עדיין" in text


def test_report_due_once_a_day():
    assert not report.report_due(at(14, 20, 59), "21:00", "")
    assert report.report_due(at(14, 21), "21:00", "2026-12-13")
    assert not report.report_due(at(14, 22), "21:00", "2026-12-14")
    assert not report.report_due(at(14, 22), "", "")  # כבוי


def test_naive_run_at_uses_system_clock(tmp_path):
    naive = datetime(2026, 12, 14, 6, 0).isoformat()
    expected = datetime(2026, 12, 14, 6, 0).astimezone().astimezone(TZ).date()
    assert report.local_day(naive, TZ) == expected


def test_bot_sends_report_at_21_once_and_persists(tmp_path):
    db = seeded_db(tmp_path)
    session = FakeBotSession()
    now = {"t": at(14, 20, 30)}
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: now["t"])
    assert bot.maybe_send_report() is False
    now["t"] = at(14, 21, 0)
    assert bot.maybe_send_report() is True
    assert "דוח יומי" in session.of("sendMessage")[-1]["text"]
    assert bot.maybe_send_report() is False
    # הפעלה מחדש של הבוט באותו ערב: לא נשלח שוב
    again = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                        now_fn=lambda: at(14, 22))
    assert again.maybe_send_report() is False
    now["t"] = at(15, 21, 1)
    assert bot.maybe_send_report() is True


def test_report_send_failure_retries_next_round(tmp_path):
    db = seeded_db(tmp_path)

    class Broken(FakeBotSession):
        def post(self, *a, **k):
            raise OSError("down")
    bot = ApprovalBot(TelegramSender("T", "123", session=Broken()), db, SETTINGS,
                      now_fn=lambda: at(14, 21))
    bot.sender.sleep = lambda s: None
    assert bot.maybe_send_report() is False
    assert report.last_sent(db) == ""
