"""בדיקות למפקח: כל התראה, בלי הצפה (פעם ב-6 שעות), גיבוי יומי עם 14 אחרונים."""

import sqlite3
from datetime import timedelta
from types import SimpleNamespace

from src.core import events as ev
from src.engage import comment_links as cl
from src.publish import queue
from src.publish.meta import MetaPublisher
from src.supervisor import backup, watchdog
from tests.test_approval import at, new_draft

TOKEN = "USER-SECRET"


class FakeGraph:
    def __init__(self, permissions=None, error=None):
        self.permissions, self.error, self.calls = permissions or [], error, []

    def request(self, method, url, headers=None, timeout=None, params=None, **kw):
        self.calls.append({"url": url, "params": params, "auth": (headers or {}).get("Authorization")})
        if self.error:
            return SimpleNamespace(status_code=400, json=lambda: {"error": self.error})
        return SimpleNamespace(status_code=200, json=lambda: {"data": self.permissions})


class FakeEleven:
    def __init__(self, used, limit, status=200):
        self.used, self.limit, self.status, self.calls = used, limit, status, []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers})
        return SimpleNamespace(status_code=self.status,
                               json=lambda: {"character_count": self.used, "character_limit": self.limit})


def supervisor(db, sent, **kw):
    cfg = {**watchdog.DEFAULTS, "backup_dir": str(db.parent / "bk")}
    return watchdog.Supervisor(db, sent.append, cfg, **kw)


def mark(db, draft_id, status, when, error=""):
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET status=?, updated_at=?, error=? WHERE id=?",
                     (status, when.isoformat(), error, draft_id))


def test_no_drafts_alert_only_after_deadline(tmp_path):
    db = tmp_path / "a.db"
    assert watchdog.check_no_drafts(db, at(14, 9, 59), "10:00") is None
    assert "לא נוצרו טיוטות" in watchdog.check_no_drafts(db, at(14, 10), "10:00")
    new_draft(db, "1", created=at(14, 7))
    assert watchdog.check_no_drafts(db, at(14, 10), "10:00") is None
    # טיוטה של אתמול לא נחשבת להיום
    assert watchdog.check_no_drafts(db, at(15, 11), "10:00") is not None


def test_two_consecutive_publish_failures(tmp_path):
    db = tmp_path / "a.db"
    ids = [new_draft(db, str(i)) for i in range(3)]
    mark(db, ids[0], "failed", at(14, 12), "x")
    mark(db, ids[1], "published", at(14, 13))
    assert watchdog.check_publish_failures(db, 2) is None
    mark(db, ids[2], "failed", at(14, 14), "y")
    assert watchdog.check_publish_failures(db, 2) is None   # רק אחד רצוף
    mark(db, ids[1], "failed", at(14, 13), "<b>boom</b>")
    msg = watchdog.check_publish_failures(db, 2)
    assert "2 כישלונות פרסום רצופים" in msg and "y" in msg


def test_meta_token_check_uses_header_and_stores_scopes(tmp_path):
    db = tmp_path / "a.db"
    graph = FakeGraph(permissions=[{"permission": "pages_manage_engagement", "status": "granted"},
                                   {"permission": "instagram_manage_messages", "status": "declined"}])
    pub = MetaPublisher(TOKEN, "PAGE1", session=graph)
    assert watchdog.check_meta_token(pub, db) is None
    call = graph.calls[0]
    assert call["url"].endswith("/me/permissions") and TOKEN not in call["url"]
    assert not call["params"] and call["auth"] == f"Bearer {TOKEN}"
    assert ev.get_state(db, watchdog.STATE_SCOPES) == "pages_manage_engagement"
    # תגובה->לינק משתמש בהרשאות שנשמרו
    assert "instagram_manage_messages" in cl.missing_permissions(db)
    assert "pages_manage_engagement" not in cl.missing_permissions(db)


def test_meta_token_invalid_alert_without_token(tmp_path):
    db = tmp_path / "a.db"
    graph = FakeGraph(error={"type": "OAuthException", "code": 190,
                             "message": f"Error validating access token {TOKEN}"})
    msg = watchdog.check_meta_token(MetaPublisher(TOKEN, "PAGE1", session=graph), db)
    assert "לא תקין" in msg and TOKEN not in msg


def test_meta_outage_is_not_reported_as_bad_token(tmp_path):
    """נמצא בסימולציית השבוע: Graph שנפל לשעה דווח כ"טוקן לא תקין"."""
    db = tmp_path / "a.db"
    graph = FakeGraph(error={"type": "OAuthException", "code": 2,
                             "message": f"Service temporarily unavailable {TOKEN}"})
    msg = watchdog.check_meta_token(MetaPublisher(TOKEN, "PAGE1", session=graph), db)
    assert "לא תקין" not in msg and "נכשלה" in msg and TOKEN not in msg


def test_aliexpress_error_only_new_events(tmp_path):
    db = tmp_path / "a.db"
    ev.record_event(db, "תוכן", "נכשל: משהו אחר", at=at(14, 6))
    assert watchdog.check_aliexpress(db) is None
    ev.record_event(db, "איתור", "הפלט לא נכתב: aliexpress: נכשל (IncompleteSignature)", at=at(14, 6, 5))
    assert "AliExpress" in watchdog.check_aliexpress(db)
    assert watchdog.check_aliexpress(db) is None            # אותה שגיאה לא חוזרת
    ev.record_event(db, "הזמנות", "order.list: 500 boom", at=at(14, 21))
    assert "הזמנות" in watchdog.check_aliexpress(db)


def test_elevenlabs_low_quota(tmp_path):
    session = FakeEleven(used=85_000, limit=100_000)
    msg = watchdog.check_elevenlabs("EL-SECRET", 0.2, session)
    assert "15%" in msg
    assert session.calls[0]["headers"] == {"xi-api-key": "EL-SECRET"}
    assert "EL-SECRET" not in session.calls[0]["url"]
    assert watchdog.check_elevenlabs("k", 0.2, FakeEleven(used=50_000, limit=100_000)) is None
    failed = watchdog.check_elevenlabs("EL-SECRET", 0.2, FakeEleven(0, 0, status=401))
    assert "נכשלה" in failed and "EL-SECRET" not in failed


def test_same_alert_once_per_six_hours(tmp_path):
    db = tmp_path / "a.db"
    sent = []
    sup = supervisor(db, sent)
    assert sup.alert("meta_token", "🔑 x", at(14, 10))
    assert not sup.alert("meta_token", "🔑 x", at(14, 12))
    assert not sup.alert("meta_token", "🔑 x", at(14, 15, 59))
    assert sup.alert("meta_token", "🔑 x", at(14, 16))
    assert len(sent) == 2 and sent[0].startswith("🛡️")
    # גם אחרי הפעלה מחדש (מצב ב-DB)
    assert not supervisor(db, sent).alert("meta_token", "🔑 x", at(14, 17))


def test_no_drafts_once_a_day_again_only_if_state_changed(tmp_path):
    db = tmp_path / "a.db"
    sent = []
    sup = supervisor(db, sent)
    assert sup.run(at(14, 10))["sent"] == ["no_drafts"]
    for hour in (12, 16, 22, 23):                     # היה: שוב ב-16:00 וב-22:00
        assert sup.run(at(14, hour))["sent"] == []
    assert supervisor(db, sent).run(at(14, 23, 30))["sent"] == []   # גם אחרי הפעלה מחדש
    assert sup.run(at(15, 10))["sent"] == ["no_drafts"]             # יום חדש
    # המצב השתנה: התוכן כובה (הבדיקה לא רצה) ... ונוצרה טיוטה = הבדיקה עברה
    sup.content_on = lambda: False
    assert sup.run(at(15, 11))["sent"] == []
    sup.content_on = lambda: True
    assert sup.run(at(15, 12))["sent"] == []          # כיבוי זמני הוא לא "הבעיה נפתרה"
    sup.clear("no_drafts", at(15, 13))                # הבדיקה עברה (למשל טיוטה שנמחקה אחר כך)
    assert sup.run(at(15, 14))["sent"] == ["no_drafts"]
    assert len(sent) == 3


def test_old_timestamp_state_still_works(tmp_path):
    from src.core import events as ev
    db = tmp_path / "a.db"
    ev.set_state(db, "alert:no_drafts", at(14, 9).isoformat())   # מגרסה קודמת
    sent = []
    assert supervisor(db, sent).run(at(14, 10))["sent"] == ["no_drafts"]


def test_network_checks_throttled(tmp_path):
    db = tmp_path / "a.db"
    new_draft(db, "1", created=at(14, 7))
    eleven = FakeEleven(used=99, limit=100)
    graph = FakeGraph(permissions=[{"permission": "x", "status": "granted"}])
    sent = []
    sup = supervisor(db, sent, publisher=MetaPublisher(TOKEN, "PAGE1", session=graph),
                     elevenlabs_key="k", http_session=eleven)
    assert sup.run(at(14, 10))["sent"] == ["elevenlabs_quota"]
    sup.run(at(14, 10, 10))
    assert len(eleven.calls) == 1 and len(graph.calls) == 1
    sup.run(at(14, 16, 10))
    assert len(eleven.calls) == 2 and len(graph.calls) == 2


def test_daily_backup_keeps_last_14(tmp_path):
    db = tmp_path / "a.db"
    new_draft(db, "1")
    bk = tmp_path / "bk"
    for day in range(16):
        backup.backup_db(db, bk, at(1, 3) + timedelta(days=day), keep=14)
    files = backup.backups(bk)
    assert len(files) == 14
    assert files[0].name == "affiliate_finder-2026-12-03.db"
    assert files[-1].name == "affiliate_finder-2026-12-16.db"
    # פעם ביום בלבד, והעותק תקין
    assert backup.backup_db(db, bk, at(16, 20), keep=14) is None
    with sqlite3.connect(files[-1]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM drafts").fetchone()[0] == 1


def test_supervisor_run_makes_backup_and_default_dir(tmp_path):
    db = tmp_path / "a.db"
    new_draft(db, "1", created=at(14, 7))
    sup = watchdog.Supervisor(db, [].append, {})
    assert sup.backup_dir == tmp_path / "backups"
    assert sup.run(at(14, 9))["backup"].endswith("affiliate_finder-2026-12-14.db")
    assert sup.run(at(14, 9, 10))["backup"] == ""


# ---------- עצמאי מבוט האישור ----------

def test_no_drafts_check_skipped_when_content_off(tmp_path):
    db = tmp_path / "a.db"
    sent = []
    sup = watchdog.Supervisor(db, sent.append, {**watchdog.DEFAULTS, "check_drafts": False,
                                                 "backup_dir": str(tmp_path / "bk")})
    assert sup.run(at(14, 11))["sent"] == []


def test_runs_in_own_thread(tmp_path):
    import threading
    db = tmp_path / "a.db"
    sent = []
    sup = supervisor(db, sent)
    stop = threading.Event()
    calls = []

    def now():
        calls.append(1)
        stop.set()                       # סבב אחד ויציאה
        return at(14, 11)
    thread = watchdog.start_in_thread(sup, now, stop)
    thread.join(timeout=5)
    assert not thread.is_alive() and calls == [1] and sent and thread.name == "supervisor"


def test_build_supervisor_independent_of_bot(tmp_path, monkeypatch):
    import main
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "META_ACCESS_TOKEN", "ELEVENLABS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(main, "get_content_credentials", lambda: {})
    sup = main.build_supervisor({}, tmp_path / "a.db", content_enabled=False)
    assert sup is not None and sup.content_on() is False      # בלי תוכן: בלי בדיקת "אין טיוטות"
    sup.notify("בדיקה")                  # בלי טלגרם: רק לוג, לא נופל
    assert main.build_supervisor({"supervisor": {"enabled": False}}, tmp_path / "a.db") is None


def test_bot_no_longer_runs_supervisor(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main, "get_content_credentials",
                        lambda: {"telegram_bot_token": "T", "telegram_chat_id": "1"})
    monkeypatch.setattr(main, "build_order_source", lambda config: None)
    bot = main.build_approval_bot({}, tmp_path / "a.db")
    assert "מפקח" not in bot.interval_jobs


def test_cli_supervisor_once(tmp_path, monkeypatch, capsys):
    import main
    monkeypatch.setattr(main, "get_content_credentials", lambda: {})
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    assert main.main(["--supervisor", "--once", "--output", str(tmp_path)]) == 0
    assert "backup" in capsys.readouterr().out


def test_elevenlabs_network_error_has_no_url():
    import requests as rq
    from src.supervisor.watchdog import check_elevenlabs

    class Down:
        def get(self, url, **kw):
            raise rq.ConnectionError(f"Max retries exceeded with url: {url}")

    alert = check_elevenlabs("KEY", 0.1, session=Down())
    assert alert and "ConnectionError" in alert and "/v1/" not in alert and "KEY" not in alert


def test_aliexpress_check_ignores_timezone_order_and_old_errors(tmp_path):
    from datetime import datetime, timezone
    db = tmp_path / "a.db"
    ev.record_event(db, "איתור", "aliexpress: ישנה מלפני ההפעלה", at=at(13, 6))
    assert watchdog.check_aliexpress(db) is None               # הפעלה ראשונה: בלי התראה על ישן
    ev.record_event(db, "הזמנות", "order.list: 500", at=at(14, 21))          # 21:00+02:00
    assert watchdog.check_aliexpress(db)
    # מאוחר יותר בפועל, אבל ב-UTC המחרוזת "קטנה" יותר
    ev.record_event(db, "איתור", "aliexpress: נכשל", at=datetime(2026, 12, 14, 20, 30, tzinfo=timezone.utc))
    assert "aliexpress: נכשל" in watchdog.check_aliexpress(db)


def test_drafts_deadline_follows_run_time():
    assert watchdog.drafts_deadline_for("10:00", "06:00") == "10:00"
    assert watchdog.drafts_deadline_for("10:00", "10:30") == "13:30"
    assert watchdog.drafts_deadline_for("10:00", "22:15") == "23:00"
    assert watchdog.drafts_deadline_for("10:00", "") == "10:00"
