"""ביצועי רינדור: הגדרות, מדידה, התראות, רינדור מראש בלילה ולפני הפרסום - בלי ffmpeg אמיתי."""

import json
from datetime import datetime

from src.content import render, runner, video
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.publish import queue
from tests.test_approval import SETTINGS, FakeBotSession, a_draft, at
from tests.test_meta import FakePublisher

CFG = {**runner.CONTENT_DEFAULTS, "music_dir": ""}


def test_settings_defaults_match_old_behavior_and_options_override():
    cfg = render.render_settings({})
    assert (cfg["preset"], cfg["threads"], cfg["prerender"], cfg["alerts"]) == ("veryfast", 0, False, False)
    cfg = render.render_settings({}, {"render_preset": "ultrafast", "render_threads": 3,
                                      "prerender_enabled": True, "render_alerts_enabled": True})
    assert (cfg["preset"], cfg["threads"], cfg["prerender"], cfg["alerts"]) == ("ultrafast", 3, True, True)
    assert render.render_settings({"content": {"render": {"preset": "bogus"}}})["preset"] == "veryfast"


def test_in_window():
    assert render.in_window(datetime(2026, 12, 14, 2, 0), "02:00-05:00")
    assert render.in_window(datetime(2026, 12, 14, 4, 59), "02:00-05:00")
    assert not render.in_window(datetime(2026, 12, 14, 5, 0), "02:00-05:00")
    assert render.in_window(datetime(2026, 12, 14, 23, 30), "23:00-02:00")
    assert render.in_window(datetime(2026, 12, 14, 1, 0), "23:00-02:00")
    assert not render.in_window(datetime(2026, 12, 14, 12, 0), "23:00-02:00")


def test_render_reel_passes_preset_threads_and_measures(tmp_path, monkeypatch):
    from PIL import Image
    image = tmp_path / "img.jpg"
    Image.new("RGB", (100, 100), "white").save(image)
    commands = []
    monkeypatch.setattr(video, "find_tool", lambda name: "ffmpeg")
    monkeypatch.setattr(video, "collect_media", lambda d, folder, session=None: {"image_1": image})
    monkeypatch.setattr(video, "_run", lambda cmd: commands.append(cmd))
    draft = a_draft()
    draft.scenes = [{**draft.scenes[0], "media": "image_1"}]
    timings = {}
    video.render_reel(draft, tmp_path / "out.mp4", video.Path("assets/fonts/Heebo.ttf"),
                      preset="ultrafast", threads=2, timings=timings)
    segment = commands[0]
    assert segment[segment.index("-preset") + 1] == "ultrafast"
    assert segment[segment.index("-threads") + 1] == "2"
    assert set(timings) == {"media", "scenes", "final", "total"}
    commands.clear()
    video.render_reel(draft, tmp_path / "out.mp4", video.Path("assets/fonts/Heebo.ttf"))
    assert "-threads" not in commands[0]   # ברירת המחדל: בלי הדגל, כמו קודם


def fake_reel(total=30.0, fail=False):
    def fake(draft, out, *a, **kw):
        if fail:
            raise video.VideoError("ffmpeg נכשל: boom")
        kw["timings"].update({"media": 1.0, "scenes": total - 5, "final": 4.0, "total": total})
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return out
    return fake


def test_timings_recorded_and_shown_in_status(tmp_path, monkeypatch):
    db = tmp_path / "a.db"
    monkeypatch.setattr(video, "render_reel", fake_reel(42))
    draft = a_draft()
    draft.render_timings = {"voice": 3.0}
    path = runner.render_one(draft, CFG, tmp_path, at(14, 9), db_path=db)
    assert path and draft.video_path == path
    line = render.last_render_line(db)
    assert "קריינות 3s" in line and "סצנות 37s" in line and "רינדור 42s" in line
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db, SETTINGS,
                      now_fn=lambda: at(14, 10))
    bot.status_lines = lambda: [render.last_render_line(db)]
    assert "רינדור 42s" in bot.status_text(at(14, 10))


def test_alerts_only_when_enabled_on_failure_or_slow(tmp_path, monkeypatch):
    db = tmp_path / "a.db"
    alerts = []
    monkeypatch.setattr(video, "render_reel", fake_reel(11 * 60))
    runner.render_one(a_draft(), CFG, tmp_path, at(14, 9), db_path=db, alert=alerts.append)
    assert alerts == []                                   # כבוי כברירת מחדל
    on = {**render.RENDER_DEFAULTS, "alerts": True}
    runner.render_one(a_draft(), CFG, tmp_path, at(14, 9), rcfg=on, db_path=db, alert=alerts.append)
    assert len(alerts) == 1 and "רינדור איטי" in alerts[0] and "11.0 דקות" in alerts[0]
    monkeypatch.setattr(video, "render_reel", fake_reel(fail=True))
    assert runner.render_one(a_draft(), CFG, tmp_path, at(14, 9), rcfg=on, db_path=db,
                             alert=alerts.append) == ""
    assert "רינדור נכשל" in alerts[1] and "boom" in alerts[1]
    monkeypatch.setattr(video, "render_reel", fake_reel(60))
    runner.render_one(a_draft(), CFG, tmp_path, at(14, 9), rcfg=on, db_path=db, alert=alerts.append)
    assert len(alerts) == 2                               # מהיר ותקין - בלי התראה


def test_draft_roundtrip_keeps_media_for_late_render():
    draft = a_draft()
    draft.product.image_urls = ["https://img/2.jpg"]
    draft.product.video_url = "https://v/1.mp4"
    draft.voice_seconds = 4.5
    again = render.draft_from_data(json.loads(json.dumps(draft.to_dict())))
    assert again.product.media_images() == draft.product.media_images()
    assert again.product.video_url == "https://v/1.mp4"
    assert again.scenes == draft.scenes and again.voice_seconds == 4.5


def queued_draft(db, pid="1", video_path=""):
    draft = a_draft(pid)
    draft.video_path = video_path
    draft_id = queue.add_draft(db, draft, at(13, 9))
    queue.approve(db, draft_id, at(13, 9), SETTINGS["slots"])
    return draft_id


def test_render_queued_at_night_and_failed_not_retried_same_night(tmp_path):
    db = tmp_path / "a.db"
    first, second = queued_draft(db, "1"), queued_draft(db, "2")
    calls = []

    def fake(draft):
        calls.append(draft.product.id)
        if draft.product.id == "2":
            return ""
        out = tmp_path / f"{draft.product.id}.mp4"
        out.write_bytes(b"x")
        return str(out)

    assert render.render_queued(db, fake, "2026-12-14") == 1
    assert queue.get_draft(db, first)["video_path"].endswith("1.mp4")
    assert json.loads(queue.get_draft(db, first)["data"])["video_path"].endswith("1.mp4")
    assert render.render_queued(db, fake, "2026-12-14") == 0
    assert calls == ["1", "2"]                            # 1 כבר מוכן, 2 נכשל הלילה
    render.render_queued(db, fake, "2026-12-15")
    assert calls == ["1", "2", "2"]


class ManualThreads:
    """threads מדומים: הרינדור "רץ ברקע" עד finish() - כדי לבדוק שהבוט עונה בינתיים."""

    def __init__(self):
        self.pending = []

    def __call__(self, target):
        self.pending.append(target)

    def finish(self):
        while self.pending:
            self.pending.pop(0)()


def render_bot(db, tmp_path, now, publisher=None, fail=False):
    clock = {"now": now}
    session = FakeBotSession()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: clock["now"], publisher=publisher or FakePublisher())
    reel = tmp_path / "late.mp4"
    calls = []

    def fake_render(draft):
        calls.append(draft.product.id)
        if fail:
            return ""
        reel.write_bytes(b"x")
        return str(reel)

    bot.prepare_video = lambda row: render.render_row(row, fake_render, db)
    bot.start_thread = ManualThreads()
    return bot, clock, session, calls, reel


def test_render_runs_in_background_before_slot_and_bot_keeps_answering(tmp_path):
    from datetime import timedelta
    db = tmp_path / "a.db"
    draft_id = queued_draft(db)                     # סלוט 12:30
    slot = datetime.fromisoformat(queue.get_draft(db, draft_id)["scheduled_for"])
    bot, clock, session, calls, reel = render_bot(db, tmp_path, slot - timedelta(hours=3))
    assert not bot.prepare_upcoming()               # רחוק מדי מהסלוט
    clock["now"] = slot - timedelta(minutes=60)
    assert bot.prepare_upcoming() and bot.rendering() == draft_id
    assert not bot.prepare_upcoming()               # אחד בכל פעם
    # בזמן הרינדור: הבוט עונה ל-/pause ול-/status
    bot.handle_command({"chat": {"id": 123}, "text": "/pause"})
    assert bot.paused()
    bot.handle_command({"chat": {"id": 123}, "text": "/status"})
    assert "ברינדור עכשיו" in session.of("sendMessage")[-1]["text"]
    bot.handle_command({"chat": {"id": 123}, "text": "/resume"})
    bot.start_thread.finish()
    assert bot.rendering() is None and calls == ["1"]
    clock["now"] = slot
    assert bot.publish_due() == 1
    assert bot.publisher.calls[0][0] == str(reel)
    assert queue.get_draft(db, draft_id)["status"] == "published"


def test_cancel_during_render_wins(tmp_path):
    from datetime import timedelta
    from tests.test_auto_publish import good_auto_draft
    db = tmp_path / "a.db"
    draft = good_auto_draft()
    draft.video_path = ""
    draft_id = queue.add_draft(db, draft, at(13, 9))
    slot = queue.auto_queue(db, draft_id, at(13, 9), SETTINGS["slots"], 60)
    bot, clock, session, calls, reel = render_bot(db, tmp_path, slot - timedelta(minutes=30))
    assert bot.prepare_upcoming()
    assert bot.handle_action("cancel", draft_id).startswith("❌")   # בזמן שהרינדור רץ
    bot.start_thread.finish()
    clock["now"] = slot
    assert bot.publish_due() == 0 and bot.publisher.calls == []
    assert queue.get_draft(db, draft_id)["status"] == "pending"


def test_not_ready_at_slot_moves_to_next_slot_with_alert(tmp_path):
    db = tmp_path / "a.db"
    draft_id = queued_draft(db)
    slot = datetime.fromisoformat(queue.get_draft(db, draft_id)["scheduled_for"])
    bot, clock, session, calls, reel = render_bot(db, tmp_path, slot, fail=True)
    assert bot.publish_due() == 0 and bot.publisher.calls == []
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "queued" and datetime.fromisoformat(row["scheduled_for"]) > slot
    assert any("הריל לא מוכן בזמן" in m["text"] for m in session.of("sendMessage"))
    assert bot.rendering() == draft_id               # ניסיון רינדור חדש התחיל
    bot.start_thread.finish()
    # "פרסם עכשיו" בלי ריל: לא מפרסם, הטיוטה נשארת בסלוט שלה
    assert "ברינדור" in bot.handle_action("now", draft_id)
    bot.start_thread.finish()
    # עוד שתי דחיות, ובשלישית - נכשלה
    for _ in range(3):
        clock["now"] = datetime.fromisoformat(queue.get_draft(db, draft_id)["scheduled_for"])
        bot.publish_due()
        bot.start_thread.finish()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "failed" and "לא רונדר" in row["error"]
    assert bot.publisher.calls == []


def test_no_prepare_video_no_change(tmp_path):
    """prerender כבוי (prepare_video=None): publish_due מתנהג כמו קודם."""
    db = tmp_path / "a.db"
    draft_id = queued_draft(db)
    publisher = FakePublisher()
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db, SETTINGS,
                      now_fn=lambda: at(13, 12, 30), publisher=publisher)
    assert not bot.prepare_upcoming()
    assert bot.publish_due() == 1 and queue.get_draft(db, draft_id)["status"] == "published"


def test_prerender_sends_drafts_without_video_and_auto_not_blocked(tmp_path, monkeypatch):
    from src.content.runner import auto_blockers
    from tests.test_auto_publish import good_auto_draft
    draft = good_auto_draft()
    draft.video_path = ""
    assert "אין ריל" in auto_blockers(draft, SETTINGS, paused=False)
    assert "אין ריל" not in auto_blockers(draft, SETTINGS, paused=False, video_later=True)

    session, drafts, called = run_with_prerender(tmp_path, monkeypatch, "auto")
    assert drafts and not drafts[0].video_path and called == []
    assert any("ירונדר מראש בלילה" in d.get("text", "") for d in session.of("sendMessage"))


def run_with_prerender(tmp_path, monkeypatch, mode):
    called = []
    monkeypatch.setattr(runner, "render_videos", lambda *a, **kw: called.append(1))
    options = {"prerender_enabled": True, "publish_mode": mode}
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: options)
    from tests.test_content import BOI_OK, CFG as CONTENT_CFG, ROOT, FakeClient, good_data, product, response
    session = FakeBotSession()
    config = {"content": {**CONTENT_CFG, "prompt_file": str(ROOT / "prompts" / "noa.md"),
                          "editor": {"enabled": False}, "music_dir": ""},
              "voice": {"enabled": False}}
    drafts = runner.run_content([product()], config, tmp_path / "a.db", tmp_path,
                                {"anthropic_api_key": "x"}, now=datetime(2026, 12, 12, 6, 0),
                                client=FakeClient(response(good_data())), fx_session=BOI_OK,
                                sender=TelegramSender("T", "123", session=session))
    return session, drafts, called


def test_prerender_only_in_auto_mode(tmp_path, monkeypatch):
    """ב-approve: מרונדרים לפני השליחה לאישור, כמו בלי הפיצ'ר."""
    assert render.prerender_active({"prerender": True}, "auto")
    assert not render.prerender_active({"prerender": True}, "approve")
    assert not render.prerender_active({"prerender": False}, "auto")
    session, drafts, called = run_with_prerender(tmp_path, monkeypatch, "approve")
    assert drafts and called == [1]
    assert not any("ירונדר מראש" in d.get("text", "") for d in session.of("sendMessage"))


def test_features_shows_prerender_only_in_auto(monkeypatch):
    import main
    from src.core.features import FEATURES
    assert "רק ב-/mode auto" in FEATURES["prerender"][1]
    for mode, expected in (("auto", True), ("approve", False)):
        monkeypatch.setattr(main, "load_ha_options", lambda: {"prerender_enabled": True, "publish_mode": mode})
        monkeypatch.setattr("src.core.settings.load_ha_options",
                            lambda: {"prerender_enabled": True, "publish_mode": mode})
        assert main.feature_states({})["prerender"][0] is expected
