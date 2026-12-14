"""חיישנים ב-Home Assistant דרך Supervisor API (כבוי כברירת מחדל: ha_sensors_enabled).

כל 15 דקות נכתבים 5 חיישנים (POST /core/api/states/<entity_id>):
  sensor.affiliate_finder_posts_today      פרסומים היום (פייסבוק + אינסטגרם)
  sensor.affiliate_finder_income_month     הכנסה מתחילת החודש, בש"ח (הערכה)
  sensor.affiliate_finder_pending_drafts   טיוטות שממתינות לאישור
  sensor.affiliate_finder_mode             auto / approve / paused
  sensor.affiliate_finder_last_error       השגיאה האחרונה ביומן (עד 255 תווים)

דורש homeassistant_api: true ב-config.yaml של ה-add-on. ה-Supervisor מכניס למכולה
SUPERVISOR_TOKEN - נשלח רק ב-header, לא נכתב ללוג ולא לשגיאות.
החיישנים לא נשמרים ב-HA אחרי הפעלה מחדש של HA; הם חוזרים בסבב הבא (עד 15 דקות).
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

API = "http://supervisor/core/api"
PREFIX = "sensor.affiliate_finder_"
INTERVAL_MINUTES = 15
STATE_LIMIT = 255   # אורך מקסימלי של state ב-HA


def collect_states(db_path: Path, now: datetime, mode: str, paused: bool, usd_to_ils: float) -> dict:
    """entity_id -> (state, attributes). now עם אזור זמן."""
    from src.core import events as ev
    from src.delivery.report import _rows, local_day
    from src.finance.orders import income_between
    tz = now.tzinfo
    today = now.date()
    drafts = _rows(db_path, "SELECT * FROM drafts") if db_path.exists() else []
    facebook = sum(1 for d in drafts if local_day(d.get("fb_published_at"), tz) == today)
    instagram = sum(1 for d in drafts if local_day(d.get("ig_published_at"), tz) == today)
    pending = sum(1 for d in drafts if d["status"] == "pending")
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    income = income_between(db_path, month_start, now + timedelta(seconds=1))
    errors = ev.events(db_path, "error")
    last = errors[-1] if errors else None
    return {
        PREFIX + "posts_today": (facebook + instagram, {
            "friendly_name": "Affiliate Finder · פרסומים היום", "icon": "mdi:post",
            "facebook": facebook, "instagram": instagram, "state_class": "measurement"}),
        PREFIX + "income_month": (round(income["commission"] * usd_to_ils, 2), {
            "friendly_name": "Affiliate Finder · הכנסה מתחילת החודש", "icon": "mdi:cash",
            "unit_of_measurement": "ILS", "device_class": "monetary",
            "orders": income["orders"], "usd": round(income["commission"], 2),
            "usd_to_ils": usd_to_ils}),
        PREFIX + "pending_drafts": (pending, {
            "friendly_name": "Affiliate Finder · טיוטות ממתינות", "icon": "mdi:file-clock",
            "state_class": "measurement"}),
        PREFIX + "mode": ("paused" if paused else mode, {
            "friendly_name": "Affiliate Finder · מצב", "icon": "mdi:robot"}),
        PREFIX + "last_error": ((f"{last['kind']}: {last['message'] or ''}"[:STATE_LIMIT] if last else "none"), {
            "friendly_name": "Affiliate Finder · שגיאה אחרונה", "icon": "mdi:alert-circle",
            "at": last["at"] if last else None}),
    }


class SensorPublisher:
    def __init__(self, token: str, session=None, api: str = API):
        import requests
        if not token:
            raise ValueError("אין SUPERVISOR_TOKEN (צריך homeassistant_api: true ב-add-on)")
        self.token = token
        self.api = api.rstrip("/")
        self.session = session or requests.Session()

    def push(self, states: dict) -> int:
        """מחזיר כמה חיישנים נכתבו. כשל בחיישן אחד לא עוצר את השאר; בלוג רק סוג השגיאה / קוד."""
        import requests
        written = 0
        for entity_id, (state, attributes) in states.items():
            try:
                resp = self.session.post(f"{self.api}/states/{entity_id}", timeout=15,
                                         json={"state": state, "attributes": attributes},
                                         headers={"Authorization": f"Bearer {self.token}"})
            except requests.RequestException as exc:
                log.warning("חיישן %s: שגיאת רשת (%s)", entity_id, type(exc).__name__)
                continue
            if resp.status_code in (200, 201):
                written += 1
            else:
                log.warning("חיישן %s: HTTP %s", entity_id, resp.status_code)
        return written


def run_once(publisher: SensorPublisher, collect: Callable[[], dict]) -> int:
    written = publisher.push(collect())
    log.debug("חיישני HA עודכנו: %d", written)
    return written


def run_forever(enabled: Callable[[], bool], make_publisher: Callable[[], SensorPublisher],
                collect: Callable[[], dict], stop: threading.Event | None = None,
                minutes: float = INTERVAL_MINUTES) -> None:
    """כל 15 דקות. enabled נבדק בכל סבב (גם /enable ha_sensors מטלגרם)."""
    stop = stop or threading.Event()
    publisher = None
    warned = False
    while not stop.is_set():
        try:
            if enabled():
                publisher = publisher or make_publisher()
                run_once(publisher, collect)
        except ValueError as exc:      # אין טוקן - פעם אחת בלוג
            if not warned:
                log.error("חיישני HA: %s", exc)
                warned = True
        except Exception:
            log.exception("עדכון חיישני HA נכשל")
        stop.wait(minutes * 60)


CONTAINER_ENV = Path("/run/s6/container_environment")


def supervisor_token(env_dir: Path = CONTAINER_ENV) -> str:
    """הטוקן מהסביבה, ואם חסר - מהקובץ ש-s6-overlay שומר (תהליך שלא עלה דרך with-contenv)."""
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        try:
            token = (env_dir / "SUPERVISOR_TOKEN").read_text(encoding="utf-8").strip()
        except OSError:
            token = ""
    return token


def start_in_thread(enabled, make_publisher, collect, stop: threading.Event | None = None) -> threading.Thread:
    thread = threading.Thread(target=run_forever, args=(enabled, make_publisher, collect, stop),
                              name="ha-sensors", daemon=True)
    thread.start()
    return thread
