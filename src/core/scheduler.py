"""מתזמן יומי פשוט: מחכה לשעה הקבועה, מריץ, וחוזר חלילה. משמש את ה-add-on."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from typing import Callable

log = logging.getLogger(__name__)


def parse_run_time(run_time: str) -> tuple[int, int]:
    hour, minute = (int(part) for part in run_time.strip().split(":"))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"שעת ריצה לא תקינה: {run_time}")
    return hour, minute


def next_run(run_time: str, now: datetime) -> datetime:
    """המועד הבא של run_time (היום אם עוד לא עבר, אחרת מחר)."""
    hour, minute = parse_run_time(run_time)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def run_daily(run_time: str, job: Callable[[], object], run_on_start: bool = False,
              sleep: Callable[[float], None] = time.sleep,
              now_fn: Callable[[], datetime] = datetime.now,
              max_runs: int | None = None) -> None:
    """לולאה אינסופית (max_runs רק לבדיקות). שגיאה בריצה לא עוצרת את המתזמן."""
    runs = 0

    def safe_job() -> None:
        try:
            job()
        except Exception:
            log.exception("הריצה נכשלה, ננסה שוב בפעם הבאה")

    if run_on_start:
        safe_job()
        runs += 1
    while max_runs is None or runs < max_runs:
        target = next_run(run_time, now_fn())
        log.info("הריצה הבאה: %s", target.strftime("%Y-%m-%d %H:%M"))
        sleep(max(0.0, (target - now_fn()).total_seconds()))
        safe_job()
        runs += 1
