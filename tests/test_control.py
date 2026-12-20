"""משימה 23: שליטה מטלגרם - רק מה-chat_id המורשה, נשמר ב-DB, גובר על options עד /reset."""

import json

from src.core import features, settings
from src.core.events import events
from src.delivery.approval_bot import ApprovalBot
from src.delivery.control import Control
from src.delivery.telegram import TelegramSender
from src.publish import queue
from src.supervisor import health
from tests.test_approval import SETTINGS, FakeBotSession, at


def message(text, chat_id="123"):
    return {"update_id": 1, "message": {"chat": {"id": chat_id}, "text": text}}


def control_bot(tmp_path, actions=None, reconfigured=None):
    db = tmp_path / "db.sqlite"
    session = FakeBotSession()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS, now_fn=lambda: at(14, 10))
    bot.control = Control(db, bot._notify, bot.now_fn, actions=actions or {},
                          feature_states=lambda: {"content": (True, True)},
                          reconfigure=lambda: (reconfigured if reconfigured is not None else []).append(1),
                          report=lambda: "דוח", background=False)
    return bot, session, db


def texts(session):
    return [d["text"] for d in session.of("sendMessage")]


def test_unauthorized_chat_is_ignored(tmp_path):
    bot, session, db = control_bot(tmp_path)
    bot.handle_update(message("/enable content", chat_id="999"))
    bot.handle_update(message("/run", chat_id="999"))
    assert texts(session) == [] and features.overrides(db) == {}


def test_enable_disable_reset_saved_in_db_and_logged(tmp_path, monkeypatch):
    applied = []
    bot, session, db = control_bot(tmp_path, reconfigured=applied)
    bot.handle_update(message("/enable comment_links"))
    bot.handle_update(message("/disable publish"))
    assert features.overrides(db) == {"comment_links_enabled": True, "publish_enabled": False}
    assert len(applied) == 2                                     # ההגדרות הוחלו מיד
    # הערך מה-DB גובר על options
    options = tmp_path / "options.json"
    options.write_text(json.dumps({"comment_links_enabled": False, "publish_enabled": True}))
    monkeypatch.setattr(settings, "HA_OPTIONS_PATH", options)
    monkeypatch.setattr(settings.load_ha_options, "__defaults__", (options,))
    settings.register_overrides(db)
    assert settings.load_ha_options()["comment_links_enabled"] is True
    assert settings.load_ha_options()["publish_enabled"] is False
    bot.handle_update(message("/reset comment_links"))
    assert settings.load_ha_options()["comment_links_enabled"] is False
    logged = [e["message"] for e in events(db) if e["kind"] == "שליטה"]
    assert logged == ["/enable comment_links", "/disable publish", "/reset comment_links"]
    assert all(e["level"] == "info" for e in events(db) if e["kind"] == "שליטה")
    bot.handle_update(message("/enable nonsense"))
    assert "פיצ'ר לא מוכר" in texts(session)[-1]


def test_mode_overrides_options_and_env(tmp_path, monkeypatch):
    bot, session, db = control_bot(tmp_path)
    monkeypatch.setenv("PUBLISH_MODE", "auto")
    settings.register_overrides(db)
    assert queue.publish_settings({})["mode"] == "auto"
    bot.handle_update(message("/mode approve"))
    assert queue.publish_settings({})["mode"] == "approve"
    bot.handle_update(message("/mode banana"))
    assert "שימוש" in texts(session)[-1]
    bot.handle_update(message("/reset mode"))
    assert queue.publish_settings({})["mode"] == "auto"


def test_features_help_report_and_unknown(tmp_path):
    bot, session, db = control_bot(tmp_path)
    bot.handle_update(message("/features"))
    out = texts(session)[-1]
    assert "🟢 <code>content</code>" in out and "מטלגרם" in out and "⚪ <code>tiktok</code>" in out
    bot.handle_update(message("/help"))
    assert "/categories" in texts(session)[-1] and "/check" in texts(session)[-1]
    bot.handle_update(message("/report"))
    assert texts(session)[-1] == "דוח"
    bot.handle_update(message("/status"))
    assert "מצב פרסום" in texts(session)[-1]          # הפקודות הישנות עדיין עובדות


def test_background_actions_run_and_report(tmp_path):
    ran = []
    bot, session, db = control_bot(tmp_path, actions={"run": lambda: ran.append(1) or "✅ סיום",
                                                      "check": lambda: "🩺 בדיקה"})
    bot.handle_update(message("/run"))
    assert ran == [1] and texts(session)[-2:] == ["🏃 מתחיל מחזור איתור + תוכן...", "✅ סיום"]
    assert any(e["message"] == "/run" for e in events(db))
    bot.handle_update(message("/check"))
    assert texts(session)[-1] == "🩺 בדיקה"
    bot.handle_update(message("/categories"))
    assert "לא זמין" in texts(session)[-1]


def test_only_one_background_action_at_a_time(tmp_path):
    bot, session, db = control_bot(tmp_path, actions={"run": lambda: "x"})
    bot.control._busy.acquire()
    bot.control._running = "check"
    bot.handle_update(message("/run"))
    assert "כבר רץ: /check" in texts(session)[-1]


def test_action_failure_reports_type_only(tmp_path):
    def boom():
        raise ConnectionError("https://api.example/x?token=SECRET123")
    bot, session, db = control_bot(tmp_path, actions={"supervisor": boom})
    bot.handle_update(message("/supervisor"))
    assert texts(session)[-1] == "❌ /supervisor נכשל: ConnectionError"


def test_without_control_old_behavior(tmp_path):
    db = tmp_path / "db.sqlite"
    session = FakeBotSession()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS, now_fn=lambda: at(14, 10))
    bot.handle_update(message("/enable content"))
    assert texts(session) == ["פקודות: /pause /resume /status"] and features.overrides(db) == {}


def test_forget_command(tmp_path):
    from src.engage import comment_links
    bot, session, db = control_bot(tmp_path)
    comment_links.record(db, "instagram", 1, "U9", "C9", at(14, 9), "sent")
    bot.handle_update(message("/forget U9"))
    assert "נמחקו 1" in texts(session)[-1]


# ---------- /check ----------

class FakeMeta:
    token = "META-SECRET-TOKEN"

    def __init__(self, granted):
        self.granted = granted

    def _request(self, method, url, token):
        assert url == "me/permissions" and token == self.token
        return {"data": [{"permission": p, "status": "granted"} for p in self.granted]}


def test_check_reports_each_service_without_secrets():
    publish = health.META_NEEDED["פרסום"]

    def leaky():
        raise RuntimeError("bad key sk-ant-SECRETKEY in request")

    class NetFail(Exception):
        pass

    def network():
        raise NetFail("https://x/?key=FALSECRET")
    out = health.run_checks({
        "Meta": lambda: health.check_meta(FakeMeta(publish)),
        "Meta חסר": lambda: health.check_meta(FakeMeta([])),
        "fal": network,
        "Claude": leaky,
        "ElevenLabs": lambda: health.check_elevenlabs(""),
    }, secrets=["sk-ant-SECRETKEY", "FALSECRET"])
    lines = out.split("\n")
    assert lines[1].startswith("✅ <b>Meta</b>") and "DM באינסטגרם: חסר instagram_manage_messages" in lines[1]
    assert lines[2].startswith("❌ <b>Meta חסר</b>")
    assert lines[3] == "❌ <b>fal</b>: NetFail: https://x/?key=***"     # הסוג וההודעה, הסוד ממוסך
    assert "SECRETKEY" not in out and "FALSECRET" not in out and "***" in lines[4]
    assert lines[5].startswith("⚪ <b>ElevenLabs</b>")


def test_check_fal_and_claude():
    from types import SimpleNamespace

    class Fal:
        def __init__(self, code):
            self.code = code

        def get(self, url, headers, timeout):
            assert headers["Authorization"] == "Key K" and "K" not in url
            return SimpleNamespace(status_code=self.code)
    assert health.check_fal("K", Fal(401))[0] == health.FAIL
    assert health.check_fal("K", Fal(404))[0] == health.OK
    client = SimpleNamespace(models=SimpleNamespace(
        list=lambda limit: SimpleNamespace(data=[SimpleNamespace(id="claude-x")])))
    assert health.check_claude("KEY", client) == (health.OK, "המפתח תקין · claude-x")


def test_main_bot_applies_changes_without_restart(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main, "get_content_credentials",
                        lambda: {"telegram_bot_token": "T", "telegram_chat_id": "123"})
    monkeypatch.setattr(main, "build_order_source", lambda config: None)
    monkeypatch.delenv("PUBLISH_MODE", raising=False)
    db = tmp_path / "a.db"
    settings.register_overrides(db)
    monkeypatch.setenv("TELEGRAM_CONTROL", "")
    assert main.build_approval_bot({}, db).control is None        # כבוי כברירת מחדל
    monkeypatch.setenv("TELEGRAM_CONTROL", "1")
    bot = main.build_approval_bot({}, db, cycle=lambda: "done")
    session = FakeBotSession()
    bot.sender.session = session
    bot.control.background = False
    bot.handle_update(message("/mode approve"))
    assert bot.settings["mode"] == "approve"                       # חל מיד, בלי הפעלה מחדש
    bot.handle_update(message("/mode auto"))
    assert bot.settings["mode"] == "auto"
    bot.handle_update(message("/run"))
    assert texts(session)[-1] == "done"
    states = main.feature_states({})
    assert set(states) == set(features.FEATURES) and states["content"] == (False, False)
    bot.handle_update(message("/enable content"))
    assert main.feature_states({})["content"] == (True, True) and main.content_on()
