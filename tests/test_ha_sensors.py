"""משימה 25: חיישנים ב-Home Assistant דרך Supervisor API."""

import threading
from types import SimpleNamespace

from src.core import events as ev
from src.ha import sensors
from src.publish import queue
from tests.test_approval import at, new_draft


class FakeHA:
    def __init__(self, codes=None):
        self.calls = []
        self.codes = codes or {}

    def post(self, url, timeout, json, headers):
        self.calls.append({"url": url, "json": json, "headers": headers})
        return SimpleNamespace(status_code=self.codes.get(url.rsplit("/", 1)[-1], 200))


def test_collect_states(tmp_path):
    db = tmp_path / "a.db"
    published = new_draft(db, "1")
    queue.approve(db, published, at(14, 8), ["09:00"])
    queue.start_publishing(db, published, at(14, 9))
    queue.finish_publishing(db, published, at(14, 9), fb={"video_id": "v", "post_id": "p", "url": "u"})
    new_draft(db, "2")
    ev.record_event(db, "איתור", "x" * 400, at=at(14, 8))
    states = sensors.collect_states(db, at(14, 12), "approve", paused=False, usd_to_ils=3.5)
    assert states["sensor.affiliate_finder_posts_today"][0] == 1
    assert states["sensor.affiliate_finder_pending_drafts"][0] >= 1
    assert states["sensor.affiliate_finder_mode"][0] == "approve"
    assert states["sensor.affiliate_finder_income_month"][0] == 0
    assert states["sensor.affiliate_finder_income_month"][1]["unit_of_measurement"] == "ILS"
    error, attrs = states["sensor.affiliate_finder_last_error"]
    assert len(error) == 255 and error.startswith("איתור:") and attrs["at"]
    assert sensors.collect_states(db, at(14, 12), "auto", paused=True, usd_to_ils=3.5)[
        "sensor.affiliate_finder_mode"][0] == "paused"
    assert sensors.collect_states(tmp_path / "none.db", at(14, 12), "auto", False, 3.5)[
        "sensor.affiliate_finder_last_error"][0] == "none"


def test_push_token_only_in_header_and_failures_isolated(caplog):
    ha = FakeHA(codes={"sensor.affiliate_finder_mode": 401})
    pub = sensors.SensorPublisher("SUPER-SECRET", session=ha)
    written = pub.push({"sensor.affiliate_finder_mode": ("auto", {}),
                        "sensor.affiliate_finder_pending_drafts": (2, {"icon": "x"})})
    assert written == 1
    call = ha.calls[1]
    assert call["url"] == "http://supervisor/core/api/states/sensor.affiliate_finder_pending_drafts"
    assert call["headers"] == {"Authorization": "Bearer SUPER-SECRET"}
    assert call["json"] == {"state": 2, "attributes": {"icon": "x"}}
    assert all("SUPER-SECRET" not in c["url"] for c in ha.calls)
    assert "SUPER-SECRET" not in caplog.text and "401" in caplog.text


def test_loop_respects_switch_and_missing_token(caplog):
    stop = threading.Event()
    on = {"value": False}
    pushed = []

    def enabled():
        if pushed or on["value"] == "stop":
            stop.set()
        return on["value"] is True

    def collect():
        pushed.append(1)
        return {}
    # כבוי: לא נוצר publisher ולא נאסף כלום
    calls = {"n": 0}

    def disabled():
        calls["n"] += 1
        if calls["n"] > 1:
            stop.set()
        return False
    sensors.run_forever(disabled, lambda: 1 / 0, collect, stop=stop, minutes=0)
    assert pushed == []
    # בלי טוקן: שגיאה אחת בלוג, בלי לקרוס
    stop.clear()
    calls["n"] = 0

    def once():
        calls["n"] += 1
        if calls["n"] > 2:
            stop.set()
        return True
    sensors.run_forever(once, lambda: sensors.SensorPublisher(""), collect, stop=stop, minutes=0)
    assert caplog.text.count("SUPERVISOR_TOKEN") == 1
    # פעיל עם טוקן: נכתב
    stop.clear()
    ha = FakeHA()
    calls["n"] = 0
    sensors.run_forever(once, lambda: sensors.SensorPublisher("T", session=ha),
                        lambda: {"sensor.affiliate_finder_mode": ("auto", {})}, stop=stop, minutes=0)
    assert len(ha.calls) >= 1


def test_addon_config_has_api_and_switch_off():
    import yaml
    config = yaml.safe_load(open("addon/config.yaml", encoding="utf-8"))
    assert config["homeassistant_api"] is True
    for option in ("ha_sensors_enabled", "product_links_enabled", "telegram_control"):
        assert config["options"][option] is False and config["schema"][option] == "bool"
