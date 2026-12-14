"""לוח עונתי ישראלי: לפי seasons.yaml, אירועים קרובים מעלים משקל לקטגוריות, מוסיפים מילות
חיפוש לאיתור ונותנים לנועה הקשר לכתיבה ("מתכוננים לפסח?").

כבוי כברירת מחדל (seasonal.enabled ב-settings.yaml, או seasonal_enabled ב-add-on). כשכבוי,
אין שום שינוי: לא במשקלים, לא בחיפוש ולא בהנחיות לנועה.
התאריכים העבריים מחושבים בקוד (src/core/hebcal.py) לכל שנה, לא מוקלדים בטבלה.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import yaml

from src.core import hebcal

log = logging.getLogger(__name__)

DEFAULTS = {
    "enabled": False,
    "file": "seasons.yaml",
    "max_weight": 2.0,        # תקרה למשקל עונתי של קטגוריה (אחרי מכפלה של כמה אירועים)
    "max_keywords": 3,        # כמה ביטויים עונתיים לכל קטגוריה לכל היותר
}
DEFAULT_LEAD = 28


@dataclass
class ActiveEvent:
    name: str
    day: date                 # תאריך האירוע (השנה הרלוונטית)
    days_until: int           # שלילי = האירוע כבר התחיל
    categories: dict[str, float] = field(default_factory=dict)
    keywords: dict[str, list[str]] = field(default_factory=dict)
    context: str = ""


def seasonal_settings(config: dict, options: dict | None = None) -> dict:
    cfg = {**DEFAULTS, **((config or {}).get("seasonal") or {})}
    if options and options.get("seasonal_enabled") is not None:
        cfg["enabled"] = bool(options["seasonal_enabled"])
    cfg["enabled"] = bool(cfg["enabled"])
    return cfg


def load_events(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        log.warning("לוח עונתי: הקובץ %s לא נמצא", path)
        return []
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return [e for e in data.get("events") or [] if isinstance(e, dict) and e.get("name")]


def black_friday(year: int) -> date:
    """יום שישי הרביעי בנובמבר (היום שאחרי Thanksgiving)."""
    first = date(year, 11, 1)
    first_friday = first + timedelta(days=(4 - first.weekday()) % 7)
    return first_friday + timedelta(weeks=3)


def occurrences(event: dict, around: date) -> list[date]:
    """תאריכי האירוע בשנים שסביב around (שנה קודמת, נוכחית והבאה)."""
    if event.get("hebrew"):
        h = event["hebrew"]
        year = hebcal.hebrew_year_of(around)
        return [hebcal.to_gregorian(y, str(h["month"]), int(h["day"])) for y in (year - 1, year, year + 1)]
    if event.get("date"):
        month, day = (int(x) for x in str(event["date"]).split("-"))
        return [date(y, month, day) for y in (around.year - 1, around.year, around.year + 1)]
    if event.get("rule") == "black_friday":
        return [black_friday(y) for y in (around.year - 1, around.year, around.year + 1)]
    raise ValueError(f"אירוע בלי תאריך: {event.get('name')}")


def active_events(events: list[dict], today: date) -> list[ActiveEvent]:
    """אירועים שהיום נמצא בחלון שלהם: lead_days לפני התאריך עד after_days אחריו."""
    active = []
    for event in events:
        lead, after = int(event.get("lead_days", DEFAULT_LEAD)), int(event.get("after_days", 0))
        try:
            days = occurrences(event, today)
        except (ValueError, KeyError, TypeError) as exc:
            log.warning("לוח עונתי: אירוע לא תקין (%s): %s", event.get("name"), exc)
            continue
        for day in days:
            if day - timedelta(days=lead) <= today <= day + timedelta(days=after):
                active.append(ActiveEvent(
                    name=str(event["name"]), day=day, days_until=(day - today).days,
                    categories={str(k): float(v) for k, v in (event.get("categories") or {}).items()},
                    keywords={str(k): [str(x) for x in (v if isinstance(v, list) else [v])]
                              for k, v in (event.get("keywords") or {}).items()},
                    context=str(event.get("context") or "")))
                break
    return sorted(active, key=lambda e: e.days_until)


@dataclass
class Season:
    events: list[ActiveEvent] = field(default_factory=list)
    weights: dict[str, float] = field(default_factory=dict)
    keywords: dict[str, list[str]] = field(default_factory=dict)

    @property
    def names(self) -> list[str]:
        return [e.name for e in self.events]

    def context(self) -> str:
        """ההקשר לנועה (תוספת להודעה לקופירייטר). ריק כשאין אירוע."""
        lines = []
        for e in self.events:
            when = (f"בעוד {e.days_until} ימים" if e.days_until > 0
                    else "היום" if e.days_until == 0 else "עכשיו")
            lines.append(f"- {e.name} ({when})" + (f": {e.context}" if e.context else ""))
        if not lines:
            return ""
        return ("הקשר עונתי (לשימוש רק אם המוצר באמת מתאים, בלי להמציא מבצעים או תאריכים):\n"
                + "\n".join(lines))


def current_season(config: dict, today: date, options: dict | None = None,
                   base_dir: Path | None = None) -> Season:
    """העונה של היום. כבוי / אין אירועים = Season ריקה (שום שינוי)."""
    cfg = seasonal_settings(config, options)
    if not cfg["enabled"]:
        return Season()
    path = Path(cfg["file"])
    if not path.is_absolute() and base_dir:
        path = base_dir / path
    events = active_events(load_events(path), today)
    weights: dict[str, float] = {}
    keywords: dict[str, list[str]] = {}
    for e in events:
        for cat, w in e.categories.items():
            weights[cat] = min(float(cfg["max_weight"]), round(weights.get(cat, 1.0) * w, 2))
        for cat, words in e.keywords.items():
            merged = keywords.setdefault(cat, [])
            merged += [w for w in words if w not in merged]
    keywords = {k: v[:int(cfg["max_keywords"])] for k, v in keywords.items()}
    if events:
        log.info("לוח עונתי: %s · משקלים: %s", ", ".join(f"{e.name} ({e.days_until:+d})" for e in events),
                 ", ".join(f"{k} ×{v}" for k, v in sorted(weights.items())) or "-")
    return Season(events, weights, keywords)


def combine_weights(learning: dict[str, float], season: dict[str, float]) -> dict[str, float]:
    """משקלי הלמידה כפול המשקלים העונתיים (קטגוריה בלי משקל = 1.0)."""
    if not season:
        return dict(learning)
    names = set(learning) | set(season)
    return {n: round(learning.get(n, 1.0) * season.get(n, 1.0), 2) for n in names}


def with_keywords(config: dict, keywords: dict[str, list[str]]) -> dict:
    """עותק של ההגדרות שבו לכל קטגוריה עם ביטויים עונתיים נוספים הביטויים לחיפוש.

    קטגוריה בלי keywords (חיפוש לפי מזהה קטגוריה בלבד) מקבלת רק את הביטויים העונתיים
    כחיפוש נוסף, לצד החיפוש הכללי (None = בלי keywords)."""
    if not keywords:
        return config
    result = copy.deepcopy(config)
    for source_cfg in (result.get("sources") or {}).values():
        for category in (source_cfg or {}).get("categories") or []:
            extra = keywords.get(str(category.get("name")))
            if not extra:
                continue
            current = category.get("keywords")
            if current is None or current == "":
                base = [None]   # החיפוש הכללי של הקטגוריה (בלי מילות מפתח) נשאר
            elif isinstance(current, list):
                base = list(current)
            else:
                base = [current]
            category["keywords"] = base + [w for w in extra if w not in base]
    return result
