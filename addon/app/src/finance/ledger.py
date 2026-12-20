"""יומן עלויות: הערכה לפי שימוש בפועל, במחירים מההגדרות (finance.prices).

- Claude: טוקנים לפי response.usage בכל קריאה (קלט, פלט, קריאה/כתיבה ל-cache)
- ElevenLabs: מספר התווים שנשלחו לקריינות
- fal: שניות הווידאו שנוצרו בפועל (duration מהתשובה) × fal_per_second; תמונות לפי יחידה
- ידני: /cost בטלגרם (service "manual", הסכום במטבע המקורי ב-units, המטבע ב-unit)

הרישום נעשה דרך "יומן פעיל" ברמת המודול (set_ledger), כדי שהקוד שקורא ל-API
לא יצטרך לקבל את ה-DB כפרמטר. בלי יומן פעיל (בדיקות, dry-run) - לא נרשם כלום.
כשל ברישום לעולם לא מפיל את הקריאה עצמה.
"""

from __future__ import annotations

import logging
import math
import sqlite3
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS costs (
    at TEXT NOT NULL,          -- ISO עם אזור זמן
    service TEXT NOT NULL,     -- claude / elevenlabs / fal
    units REAL NOT NULL,       -- כמות (טוקנים / תווים / קליפים)
    unit TEXT NOT NULL,        -- tokens / chars / clips / images
    amount_usd REAL NOT NULL,  -- העלות המוערכת בדולרים
    detail TEXT,  -- מודל / פרופיל / סוג
    account_id TEXT NOT NULL DEFAULT 'default'   -- חשבון (ריבוי חשבונות)
);
"""

# מחירים בדולרים. Claude: לכל מיליון טוקנים (מחירון Anthropic, דצמבר 2026; כתיבה ל-cache
# = פי 1.25 מהקלט). מודל שאין לו מחיר (למשל אחרי fallback) מחושב לפי DEFAULT_RATES_MODEL.
# ElevenLabs ו-fal תלויים בתוכנית ובמודל - לעדכן בהגדרות לפי החשבון בפועל.
PRICE_DEFAULTS = {
    "claude": {
        "claude-opus-5-5": {"input": 4.0, "output": 20.0, "cache_read": 0.20, "cache_write": 5.0},
        "claude-sonnet-5-5": {"input": 2.0, "output": 10.0, "cache_read": 0.10, "cache_write": 2.5},
        "claude-haiku-5-5": {"input": 0.10, "output": 0.50, "cache_read": 0.01, "cache_write": 0.125},
    },
    "elevenlabs_per_1k_chars": 0.083,   # Starter ($5 ל-30,000 קרדיטים) × 0.5 קרדיט לתו ב-turbo
    "fal_per_clip": 0.20,       # רק כשהתשובה לא מחזירה משך (גיבוי)
    "fal_per_second": 0.0562,   # Kling AI Avatar v2 Standard ב-fal (מחירון fal, דצמבר 2026)
    "fal_per_image": 0.03,
}
MANUAL = "manual"
CURRENCIES = {"ILS": ("ils", "nis", "₪", "שח", 'ש"ח', "שקל", "שקלים"),
              "USD": ("usd", "$", "דולר", "דולרים")}

DEFAULT_RATES_MODEL = "claude-opus-5-5"

_active: "CostLedger | None" = None


def merge_prices(custom: dict | None) -> dict:
    """המחירים מההגדרות דורסים את ברירות המחדל (גם מודל בודד בתוך claude)."""
    custom = custom or {}
    prices = {**PRICE_DEFAULTS, **{k: v for k, v in custom.items() if k != "claude"}}
    prices["claude"] = {**PRICE_DEFAULTS["claude"], **(custom.get("claude") or {})}
    return prices


def claude_cost(usage, rates: dict) -> tuple[int, float]:
    """(סך הטוקנים, עלות בדולרים) מתוך response.usage."""
    def n(name):
        return int(getattr(usage, name, 0) or 0)
    parts = {"input": n("input_tokens"), "output": n("output_tokens"),
             "cache_read": n("cache_read_input_tokens"), "cache_write": n("cache_creation_input_tokens")}
    cost = sum(parts[k] * float(rates.get(k, 0)) for k in parts) / 1_000_000
    return sum(parts.values()), cost


class CostLedger:
    def __init__(self, db_path: Path, prices: dict | None = None, now_fn=None):
        self.db_path = db_path
        self.prices = merge_prices(prices)
        self.now_fn = now_fn or (lambda: datetime.now().astimezone())
        self.totals: dict[str, list[float]] = {}   # service -> [כמות, דולרים] מאז reset_totals

    def reset_totals(self) -> None:
        self.totals = {}

    def totals_text(self) -> str:
        """שורת סיכום ללוג: מה נרשם מאז reset_totals."""
        if not self.totals:
            return "לא נרשם שימוש"
        return ", ".join(f"{service} {units:g} (${usd:.4f})"
                         for service, (units, usd) in sorted(self.totals.items()))

    def record(self, service: str, units: float, unit: str, amount_usd: float, detail: str = "") -> None:
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            # timeout: ב-add-on כמה threads כותבים ל-DB; לא לוותר על רישום בגלל נעילה רגעית
            with sqlite3.connect(self.db_path, timeout=30) as conn:
                conn.executescript(SCHEMA)
                conn.execute("INSERT INTO costs (at, service, units, unit, amount_usd, detail) VALUES (?, ?, ?, ?, ?, ?)",
                             (self.now_fn().isoformat(timespec="seconds"), service, units, unit,
                              round(amount_usd, 6), detail))
            total = self.totals.setdefault(service, [0.0, 0.0])
            total[0] += units
            total[1] += amount_usd
        except sqlite3.Error:
            log.exception("רישום עלות נכשל (%s)", service)

    def claude(self, model: str, usage) -> None:
        rates = self.prices["claude"].get(model)
        if rates is None:
            log.warning("אין מחיר ל-%s ב-finance.prices.claude - מחושב לפי %s", model, DEFAULT_RATES_MODEL)
            rates = self.prices["claude"].get(DEFAULT_RATES_MODEL, {})
        tokens, cost = claude_cost(usage, rates)
        self.record("claude", tokens, "tokens", cost, model)

    def elevenlabs(self, characters: int, detail: str = "") -> None:
        cost = characters / 1000 * float(self.prices["elevenlabs_per_1k_chars"])
        self.record("elevenlabs", characters, "chars", cost, detail)

    def fal(self, kind: str = "clip", count: float = 1, detail: str = "") -> None:
        price = float(self.prices.get(f"fal_per_{kind}", 0))
        self.record("fal", count, f"{kind}s", price * count, detail)


def set_ledger(ledger: CostLedger | None) -> None:
    global _active
    _active = ledger


def get_ledger() -> CostLedger | None:
    return _active


def track_claude(response, model: str) -> None:
    """נקרא אחרי כל תשובה מוצלחת של Claude. response.model = המודל שענה בפועל (גם אחרי fallback)."""
    if _active is None:
        return
    usage = getattr(response, "usage", None)
    if usage is None:
        log.warning("תשובת Claude בלי usage - העלות לא נרשמה (%s)", model)
        return
    served = getattr(response, "model", None)
    _active.claude(served if isinstance(served, str) and served else model, usage)


def track_elevenlabs(characters: int, detail: str = "") -> None:
    if _active is not None and characters:
        _active.elevenlabs(characters, detail)


def track_fal(kind: str = "clip", count: float = 1, detail: str = "") -> None:
    if _active is not None:
        _active.fal(kind, count, detail)


def track_fal_usd(units: float, unit: str, amount_usd: float, detail: str = "") -> None:
    """fal במחיר שחושב מחוץ למחירון (מעבדת התוכן: Veo / lip-sync לפי שנייה)."""
    if _active is not None:
        _active.record("fal", float(units), unit, float(amount_usd), detail)


def started_seconds(seconds: float) -> int:
    """שניות לחיוב לפי שנייה שהתחילה (ceil): 1.6s = 2, 2.0s = 2. עיגול ל-ms קודם, כדי ש-2.0000001 לא יהפוך ל-3."""
    return max(0, math.ceil(round(float(seconds or 0), 3)))


def lipsync_cost(seconds: float, per_second: float) -> tuple[int, float]:
    """fal sync-lipsync מחויב לפי כל שנייה שהתחילה. מחזיר (שניות לחיוב, עלות בדולרים)."""
    billed = started_seconds(seconds)
    return billed, round(billed * float(per_second), 4)


def track_fal_seconds(seconds: float | None, detail: str = "") -> None:
    """קליפ מ-fal לפי המשך בפועל. בלי משך (תשובה ישנה / חסרה) - לפי קליפ (fal_per_clip)."""
    if seconds and seconds > 0:
        track_fal("second", round(float(seconds), 3), detail)
    else:
        track_fal("clip", 1, detail)


def parse_currency(text: str) -> str | None:
    """ILS / USD מתוך מה שנכתב (₪, שח, $, usd...). None = לא מוכר."""
    word = (text or "").strip().lower()
    for code, names in CURRENCIES.items():
        if word == code.lower() or word in names:
            return code
    return None


def to_usd(amount: float, currency: str, usd_to_ils: float) -> float:
    return float(amount) if currency == "USD" else float(amount) / float(usd_to_ils or 1)


def record_manual(db_path: Path, amount: float, currency: str, description: str, usd_to_ils: float,
                  now: datetime) -> float:
    """עלות ידנית (/cost). נשמרת בדולרים כמו שאר העלויות; מחזיר את הסכום בדולרים."""
    usd = to_usd(amount, currency, usd_to_ils)
    CostLedger(db_path, now_fn=lambda: now).record(MANUAL, float(amount), currency, usd, description[:200])
    return usd


def costs_between(db_path: Path, start: datetime, end: datetime) -> dict[str, float]:
    """סך העלות לפי שירות בטווח [start, end)."""
    if not db_path.exists():
        return {}
    totals: dict[str, float] = {}
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA)
        for at, service, amount in conn.execute("SELECT at, service, amount_usd FROM costs"):
            moment = datetime.fromisoformat(at)
            if moment.tzinfo is None:
                moment = moment.astimezone()
            if start <= moment < end:
                totals[service] = totals.get(service, 0.0) + amount
    return totals
