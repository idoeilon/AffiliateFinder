"""לוח השנה העברי: המרה מתאריך עברי לתאריך לועזי, בחישוב (בלי טבלאות ובלי חבילות).

האלגוריתם הסטנדרטי (Calendrical Calculations, Reingold & Dershowitz):
  - מספר החודשים שעברו מהבריאה עד השנה, וזמן המולד בחלקים (1080 חלקים בשעה)
  - דחיות: לא אד"ו ראש (ראש השנה לא בא' / ד' / ו'), ותיקון אורך השנה (353-355 / 383-385)
תאריך לועזי = date.fromordinal, כי "fixed date" של הספר זהה ל-ordinal של Python.
"""

from __future__ import annotations

from datetime import date

HEBREW_EPOCH = -1373427   # א' תשרי שנת 1, בספירת fixed (R.D.)

# שמות החודשים (מתשרי). adar בשנה מעוברת = אדר ב' (פורים); adar1 = אדר א'
MONTHS = ("tishrei", "cheshvan", "kislev", "tevet", "shevat", "adar1", "adar",
          "nisan", "iyar", "sivan", "tammuz", "av", "elul")


def is_leap(year: int) -> bool:
    return (7 * year + 1) % 19 < 7


def _elapsed_days(year: int) -> int:
    """ימים מהאפוך עד המולד של תשרי של השנה, אחרי דחיית מולד זקן / לא אד"ו."""
    months = (235 * year - 234) // 19
    parts = 12084 + 13753 * months
    days = 29 * months + parts // 25920
    return days + 1 if (3 * (days + 1)) % 7 < 3 else days


def _correction(year: int) -> int:
    """דחיות שתלויות באורך השנה (גטר"ד / בטו תקפ"ט), כדי ששנה לא תצא באורך אסור."""
    ny0, ny1, ny2 = _elapsed_days(year - 1), _elapsed_days(year), _elapsed_days(year + 1)
    if ny2 - ny1 == 356:
        return 2
    if ny1 - ny0 == 382:
        return 1
    return 0


def new_year_ordinal(year: int) -> int:
    """ordinal של א' תשרי (ראש השנה) בשנה העברית."""
    return HEBREW_EPOCH + _elapsed_days(year) + _correction(year)


def year_length(year: int) -> int:
    return new_year_ordinal(year + 1) - new_year_ordinal(year)


def month_lengths(year: int) -> dict[str, int]:
    """אורך כל חודש בשנה (בשנה פשוטה adar1 = 0)."""
    length = year_length(year)
    leap = length > 380
    return {
        "tishrei": 30,
        "cheshvan": 30 if length % 10 == 5 else 29,   # שנה שלמה (355 / 385)
        "kislev": 29 if length % 10 == 3 else 30,     # שנה חסרה (353 / 383)
        "tevet": 29, "shevat": 30,
        "adar1": 30 if leap else 0,
        "adar": 29, "nisan": 30, "iyar": 29, "sivan": 30, "tammuz": 29, "av": 30, "elul": 29,
    }


def to_gregorian(year: int, month: str, day: int) -> date:
    """תאריך עברי (שנה, שם חודש מ-MONTHS, יום) -> תאריך לועזי."""
    month = month.lower().strip()
    if month in ("adar2", "adar_ii"):
        month = "adar"
    if month not in MONTHS:
        raise ValueError(f"חודש עברי לא מוכר: {month}")
    lengths = month_lengths(year)
    if month == "adar1" and not lengths["adar1"]:
        month = "adar"   # אדר א' בשנה פשוטה = אדר
    offset = sum(lengths[m] for m in MONTHS[:MONTHS.index(month)])
    return date.fromordinal(new_year_ordinal(year) + offset + day - 1)


def hebrew_year_of(day: date) -> int:
    """השנה העברית שבה נמצא התאריך הלועזי."""
    year = day.year + 3760
    while new_year_ordinal(year + 1) <= day.toordinal():
        year += 1
    while new_year_ordinal(year) > day.toordinal():
        year -= 1
    return year
