"""בדיקות לתפוגת הטוקן של GitHub (דף הביו): header, התראה 14 יום לפני, פעם ביום, ו-/check."""

from datetime import timedelta
from types import SimpleNamespace

from src.core import events as ev
from src.supervisor import health, watchdog
from tests.test_approval import at
from tests.test_supervisor import supervisor

GH_TOKEN = "ghp_SECRETSECRET"


class FakeGitHub:
    def __init__(self, expiry="2026-12-30 10:00:00 UTC", status=200):
        self.expiry, self.status, self.calls = expiry, status, []

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "auth": (headers or {}).get("Authorization")})
        hdrs = {"GitHub-Authentication-Token-Expiration": self.expiry} if self.expiry else {}
        return SimpleNamespace(status_code=self.status, headers=hdrs, json=lambda: {})


def test_parse_header_formats():
    assert watchdog.parse_github_expiry("2027-01-15 10:00:00 UTC").utcoffset() == timedelta(0)
    assert watchdog.parse_github_expiry("2027-01-15 10:00:00 +0200").utcoffset() == timedelta(hours=2)
    assert watchdog.parse_github_expiry("garbage") is None


def test_reads_header_with_token_in_header_only():
    gh = FakeGitHub()
    expiry = watchdog.github_token_expiration(GH_TOKEN, gh)
    assert expiry.date().isoformat() == "2026-12-30"
    assert gh.calls[0]["url"] == "https://api.github.com/rate_limit"
    assert gh.calls[0]["auth"] == f"Bearer {GH_TOKEN}" and GH_TOKEN not in gh.calls[0]["url"]
    assert watchdog.github_token_expiration(GH_TOKEN, FakeGitHub(expiry="")) is None


def test_alert_only_within_14_days(tmp_path):
    db = tmp_path / "db.sqlite"
    far = watchdog.check_github_token(GH_TOKEN, db, at(1, 10), 14, FakeGitHub())        # 29 ימים
    assert far is None
    assert ev.get_state(db, watchdog.STATE_GITHUB_EXPIRY).startswith("2026-12-30")
    near = watchdog.check_github_token(GH_TOKEN, db, at(16, 10), 14, FakeGitHub())      # 14 ימים
    assert "בעוד 14 ימים" in near and "30.12.2026" in near and GH_TOKEN not in near
    assert "פג ב-" in watchdog.check_github_token(GH_TOKEN, db, at(31, 10), 14, FakeGitHub())
    assert watchdog.check_github_token(GH_TOKEN, db, at(16, 10), 14, FakeGitHub(expiry="")) is None
    assert "נדחה" in watchdog.check_github_token(GH_TOKEN, db, at(16, 10), 14, FakeGitHub(status=401))


def test_supervisor_alerts_once_a_day(tmp_path):
    db = tmp_path / "db.sqlite"
    sent = []
    gh = FakeGitHub()
    sup = supervisor(db, sent, github_token=GH_TOKEN, http_session=gh)
    sup.cfg["check_drafts"] = False
    sup.cfg["token_check_hours"] = 1
    sup.run(at(16, 9))
    sup.run(at(16, 12))     # שוב בדיקה (עברה שעה), אותו יום - בלי התראה נוספת
    sup.run(at(16, 20))
    assert len([m for m in sent if "GitHub" in m]) == 1
    sup.run(at(17, 9))      # יום חדש - שוב
    assert len([m for m in sent if "GitHub" in m]) == 2
    assert "בעוד 13 ימים" in sent[-1]


def test_no_github_token_no_check(tmp_path):
    sent = []
    sup = supervisor(tmp_path / "db.sqlite", sent, http_session=FakeGitHub())
    assert "github_token" not in sup.checks(at(16, 9))


def test_check_command_shows_expiry():
    status, detail = health.check_github(GH_TOKEN, FakeGitHub(), now=at(1, 10))
    assert status == health.OK and "30.12.2026" in detail and "29" in detail
    status, _ = health.check_github(GH_TOKEN, FakeGitHub(), now=at(20, 10))
    assert status == health.WARN
    assert health.check_github("", FakeGitHub())[0] == health.OFF
    assert "בלי תאריך תפוגה" in health.check_github(GH_TOKEN, FakeGitHub(expiry=""), now=at(1, 10))[1]
    text = health.run_checks({"GitHub": lambda: health.check_github(GH_TOKEN, FakeGitHub(status=401))},
                             [GH_TOKEN])
    assert "❌" in text and GH_TOKEN not in text


def test_check_text_includes_github(monkeypatch):
    import main
    monkeypatch.setattr(main, "load_ha_options", lambda: {"bio_github_token": GH_TOKEN})
    monkeypatch.setattr(main, "get_credentials", lambda: {})
    monkeypatch.setattr(main, "get_content_credentials", lambda: {})
    monkeypatch.setattr(main, "build_order_source", lambda config: None)
    monkeypatch.setattr("src.supervisor.health.check_seller_video", lambda: ("✅", "mock"))   # בלי רשת
    monkeypatch.setattr("src.supervisor.watchdog.github_token_expiration",
                        lambda token, session=None: watchdog.parse_github_expiry("2099-01-01 00:00:00 UTC"))
    text = main.check_text({})
    assert "GitHub (דף ביו)" in text and "01.01.2099" in text and GH_TOKEN not in text


def test_failed_check_shows_message_and_logs_masked_traceback(caplog):
    secret = "sk-secret-123456"

    def broken():
        raise NameError(f"name 'content_settings' is not defined ({secret})")
    with caplog.at_level("WARNING"):
        text = health.run_checks({"קול נועה": broken}, [secret])
    assert "NameError: name &#x27;content_settings&#x27; is not defined" in text or \
        "NameError: name 'content_settings' is not defined" in text
    assert secret not in text
    record = next(r for r in caplog.records if "קול נועה" in r.getMessage())
    assert "Traceback" in record.getMessage() and "broken" in record.getMessage()   # ה-traceback המלא
    assert secret not in record.getMessage()
