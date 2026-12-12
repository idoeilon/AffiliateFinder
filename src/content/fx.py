"""שער דולר-שקל: השער היציג של בנק ישראל, עם גיבוי מ-settings."""

from __future__ import annotations

import logging

import requests

log = logging.getLogger(__name__)

BOI_URL = "https://boi.org.il/PublicApi/GetExchangeRate?key=USD"
# טווח סביר לשער. ערך מחוץ לטווח = תשובה משובשת, עוברים לגיבוי
SANE_RANGE = (2.0, 6.0)


def get_usd_to_ils(fallback: float, session=None, timeout: float = 15) -> tuple[float, str]:
    """מחזיר (שער, מקור). לא זורק: כל כשל = שער הגיבוי."""
    session = session or requests
    try:
        resp = session.get(BOI_URL, timeout=timeout, headers={"Accept": "application/json"})
        resp.raise_for_status()
        data = resp.json()
        rate = float(data["currentExchangeRate"]) / float(data.get("unit") or 1)
        if not SANE_RANGE[0] <= rate <= SANE_RANGE[1]:
            raise ValueError(f"שער לא סביר: {rate}")
        updated = str(data.get("lastUpdate", ""))[:10]
        source = f"בנק ישראל, שער יציג מ-{updated}" if updated else "בנק ישראל"
        log.info("שער דולר: %.4f (%s)", rate, source)
        return rate, source
    except Exception as exc:
        log.warning("משיכת השער מבנק ישראל נכשלה (%s). משתמשים בגיבוי מ-settings: %.4f",
                    exc, fallback)
        return float(fallback), "גיבוי מ-settings.yaml (content.usd_to_ils)"


def to_ils(price_usd: float | None, rate: float) -> int:
    """מחיר בש"ח מעוגל לשקל שלם (לפחות 1)."""
    return max(1, round((price_usd or 0) * rate))
