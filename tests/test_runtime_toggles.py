"""/enable ו-/disable מטלגרם מפעילים ועוצרים תהליכי רקע מיד, בלי הפעלה מחדש (חיווט אמיתי של main)."""

import logging
from datetime import timedelta

import pytest

from tests.test_week_simulation import Simulation


@pytest.fixture
def sim(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    s = Simulation(tmp_path, monkeypatch)
    s.options["comment_links_enabled"] = False
    s.start_bot()
    return s


def comment_reads(world):
    return [c for c in world.requests if c[0] == "GET" and c[1].endswith("/comments")] \
        if hasattr(world, "requests") else []


def test_enable_comment_links_starts_polling_and_disable_stops(sim, caplog):
    sim.bot.tick()
    assert "תגובה->לינק" not in sim.bot.interval_jobs

    sim.world.command("/enable comment_links")
    sim.bot.tick()                                   # הפקודה מתקבלת ומוחלת
    assert "תגובה->לינק" in sim.bot.interval_jobs
    sim.bot.tick()                                   # הסבב הראשון רץ מיד, לא בעוד 15 דקות
    assert any("תגובות: נבדקו" in r.getMessage() for r in caplog.records)

    caplog.clear()
    sim.world.command("/disable comment_links")
    sim.bot.tick()
    assert "תגובה->לינק" not in sim.bot.interval_jobs
    sim.clock.now += timedelta(minutes=30)
    sim.bot.tick()
    assert not any("תגובות: נבדקו" in r.getMessage() for r in caplog.records)


def test_prerender_and_bio_jobs_follow_toggles(sim):
    sim.bot.tick()
    assert "רינדור מראש" in sim.bot.interval_jobs and "דף ביו" in sim.bot.interval_jobs
    for name, job in (("prerender", "רינדור מראש"), ("bio", "דף ביו")):
        sim.world.command(f"/disable {name}")
        sim.bot.tick()
        assert job not in sim.bot.interval_jobs
        sim.world.command(f"/enable {name}")
        sim.bot.tick()
        assert job in sim.bot.interval_jobs


def test_ha_sensors_loop_checks_switch_every_round():
    """ה-thread של החיישנים בודק את המתג בכל סבב: /enable ו-/disable חלים בסבב הבא."""
    import threading
    from src.ha import sensors
    state = {"on": False}
    pushed = []
    stop = threading.Event()

    class Pub:
        def push(self, states):
            pushed.append(1)
            if len(pushed) == 1:
                state["on"] = False      # /disable
            return 1

    rounds = iter(range(4))

    def collect():
        return {}

    def enabled():
        n = next(rounds, None)
        if n is None:
            stop.set()
            return False
        if n == 1:
            state["on"] = True           # /enable באמצע
        return state["on"]

    sensors.run_forever(enabled, Pub, collect, stop, minutes=0)
    assert pushed == [1]                 # רק הסבב שבו היה דלוק


def test_supervisor_token_from_s6_env_file(tmp_path, monkeypatch):
    from src.ha import sensors
    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert sensors.supervisor_token(tmp_path) == ""
    (tmp_path / "SUPERVISOR_TOKEN").write_text("tok123\n", encoding="utf-8")
    assert sensors.supervisor_token(tmp_path) == "tok123"
    monkeypatch.setenv("SUPERVISOR_TOKEN", "from-env")
    assert sensors.supervisor_token(tmp_path) == "from-env"


def test_run_sh_uses_with_contenv():
    from pathlib import Path
    run = (Path(__file__).resolve().parents[1] / "addon" / "run.sh").read_bytes()
    assert run.startswith(b"#!/usr/bin/with-contenv bashio\n") and b"\r\n" not in run
    config = (Path(__file__).resolve().parents[1] / "addon" / "config.yaml").read_text(encoding="utf-8")
    assert "homeassistant_api: true" in config


def test_scheduled_run_reports_commission_check_unavailable(monkeypatch):
    import main
    from src.core.pipeline import RunResult
    sent = []

    class Sender:
        def __init__(self, *a):
            pass

        def send_text(self, text):
            sent.append(text)
    monkeypatch.setattr("src.delivery.telegram.TelegramSender", Sender)
    problem = "aliexpress: אימות העמלות לא זמין (29 מתוך 29 מוצרים לא נבדקו)"
    assert main.notify_commission_unavailable([problem])
    assert "אימות העמלות לא זמין" in sent[0] and "29 מתוך 29" in sent[0]
    assert not main.notify_commission_unavailable(["aliexpress: החזיר 0 מוצרים"])

    events = []
    monkeypatch.setattr("src.core.events.record_event", lambda *a: events.append(a))
    monkeypatch.setattr(main, "content_on", lambda: True)
    job = lambda: RunResult(products=[], problems=[problem])
    sent.clear()
    main.run_cycle(job, {}, None, None, notify=True)
    assert len(sent) == 1
    main.run_cycle(job, {}, None, None)          # /run: הבעיה מופיעה בהודעת הסיכום, לא פעמיים
    assert len(sent) == 1
