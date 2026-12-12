"""בדיקות למתזמן ולטעינת מפתחות."""

import json
from datetime import datetime

import pytest

from src.core.scheduler import next_run, parse_run_time, run_daily
from src.core.settings import get_credentials


def test_next_run_later_today():
    assert next_run("06:00", datetime(2026, 1, 1, 5, 30)) == datetime(2026, 1, 1, 6, 0)


def test_next_run_tomorrow_if_passed():
    assert next_run("06:00", datetime(2026, 1, 1, 6, 0)) == datetime(2026, 1, 2, 6, 0)


def test_parse_run_time_invalid():
    with pytest.raises(ValueError):
        parse_run_time("25:00")


def test_run_daily_survives_job_error():
    calls = []
    sleeps = []

    def job():
        calls.append(1)
        raise RuntimeError("boom")

    run_daily("06:00", job, run_on_start=True, sleep=sleeps.append,
              now_fn=lambda: datetime(2026, 1, 1, 5, 0), max_runs=2)
    assert len(calls) == 2
    assert sleeps == [3600.0]


def test_credentials_from_ha_options(tmp_path, monkeypatch):
    for var in ("ALIEXPRESS_APP_KEY", "ALIEXPRESS_APP_SECRET", "ALIEXPRESS_TRACKING_ID"):
        monkeypatch.delenv(var, raising=False)
    options = tmp_path / "options.json"
    options.write_text(json.dumps({"app_key": "k", "app_secret": "s", "tracking_id": "t"}))
    assert get_credentials(options) == {"app_key": "k", "app_secret": "s", "tracking_id": "t"}

    monkeypatch.setenv("ALIEXPRESS_APP_KEY", "from_env")
    assert get_credentials(options)["app_key"] == "from_env"


def test_settings_yaml_is_default_and_only_addon_has_config_yaml(monkeypatch):
    # הגדרות האפליקציה ב-settings.yaml; config.yaml יחיד = של ה-add-on (ש-HA סורק)
    from pathlib import Path
    from src.core.settings import load_config

    root = Path(__file__).resolve().parent.parent
    monkeypatch.chdir(root)
    config = load_config()
    assert "aliexpress" in config["sources"]
    found = sorted(p.relative_to(root).as_posix() for p in root.rglob("config.yaml")
                   if not {".venv", ".git"} & set(p.relative_to(root).parts))
    assert found == ["addon/config.yaml"]
