"""טעינת הגדרות: settings.yaml, ומפתחות מ-.env / משתני סביבה / options של ה-add-on.

מפתחות לעולם לא נשמרים בקוד או ב-settings.yaml.
סדר עדיפויות למפתחות: משתנה סביבה > .env מקומי > /data/options.json (Home Assistant).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import yaml

# ב-Home Assistant ה-Supervisor כותב את ה-options של ה-add-on לקובץ הזה
HA_OPTIONS_PATH = Path("/data/options.json")

# שם המפתח ב-options של ה-add-on -> שם משתנה הסביבה המקביל
CREDENTIAL_KEYS = {
    "app_key": "ALIEXPRESS_APP_KEY",
    "app_secret": "ALIEXPRESS_APP_SECRET",
    "tracking_id": "ALIEXPRESS_TRACKING_ID",
}


def load_config(path: str | Path = "settings.yaml") -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_dotenv(path: str | Path = ".env") -> None:
    """טוען KEY=VALUE מקובץ .env למשתני הסביבה (בלי לדרוס ערכים קיימים)."""
    path = Path(path)
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


# DB שממנו נקראים ערכים ששונו מטלגרם (/enable /disable /mode). None = בלי (בדיקות, כלים)
_OVERRIDES_DB: Path | None = None


def register_overrides(db_path: Path | None) -> None:
    global _OVERRIDES_DB
    _OVERRIDES_DB = db_path


def runtime_overrides() -> dict:
    """הערכים ששונו מטלגרם ונשמרו ב-DB (option -> ערך). ריק אם לא נרשם DB."""
    if _OVERRIDES_DB is None:
        return {}
    from src.core.features import overrides
    return overrides(_OVERRIDES_DB)


def load_ha_options(path: Path = HA_OPTIONS_PATH) -> dict:
    """קורא את ה-options של ה-add-on, אם רצים בתוך Home Assistant.

    ערכים ששונו מטלגרם (ונשמרו ב-DB) גוברים על ה-options, עד /reset."""
    options = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if path == HA_OPTIONS_PATH:
        options = {**options, **runtime_overrides()}
    return options


# מפתחות מחולל התוכן. המפתח ל-Claude נקרא NOA_ANTHROPIC_KEY בכוונה (ולא בשם
# הסטנדרטי של ה-SDK), כדי לא להתנגש בהתחברות של Claude Code על אותו מחשב.
# הקוד מעביר אותו ישירות ל-Anthropic(api_key=...) ולא מגדיר שום משתנה סביבה.
CONTENT_CREDENTIAL_KEYS = {
    "anthropic_api_key": "NOA_ANTHROPIC_KEY",
    "telegram_bot_token": "TELEGRAM_BOT_TOKEN",
    "telegram_chat_id": "TELEGRAM_CHAT_ID",
    "elevenlabs_api_key": "ELEVENLABS_API_KEY",   # קריינות (שלב 4a)
    "fal_key": "FAL_KEY",                         # פתיחה עם נועה (talking-head)
}


def get_credentials(options_path: Path = HA_OPTIONS_PATH,
                    keys: dict[str, str] = CREDENTIAL_KEYS) -> dict:
    options = load_ha_options(options_path)
    return {
        key: os.environ.get(env_name) or str(options.get(key) or "")
        for key, env_name in keys.items()
    }


def get_content_credentials(options_path: Path = HA_OPTIONS_PATH) -> dict:
    return get_credentials(options_path, CONTENT_CREDENTIAL_KEYS)
