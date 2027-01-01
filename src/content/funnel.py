"""משפך התוכן: כמה מוצרים נפלו בכל שלב של run_content ולמה.

ריצה שנגמרת ב-0 טיוטות אף פעם לא שקטה: ההודעה בטלגרם מפרטת כמה נפסלו בכל שלב ואת 3 הסיבות
העיקריות (למשל "14 נפסלו: פורסמו ב-30 הימים האחרונים"), כדי שיהיה ברור מה לתקן.
"""

from __future__ import annotations

import html
from collections import Counter
from dataclasses import dataclass, field

# סדר השלבים בהודעה (כמו הסדר ב-run_content)
STAGES = ["עמלה", "cooldown", "קוביות", "תמונות", "בחירה", "קהל", "כתיבה", "קול"]


@dataclass
class Funnel:
    received: int = 0
    # (שלב, סיבה) -> כמה מוצרים
    drops: Counter = field(default_factory=Counter)
    # עצירה של כל הריצה (לא של מוצר אחד), למשל "אין מפתח ל-Claude"
    stopped: str = ""
    # ההודעה כבר נשלחה בדרך אחרת (למשל עצירת הקול) - לא שולחים שוב
    notified: bool = False
    # כמה מוצרים מתאימים לקהל ועוד לא ב-cooldown (None = סינון הקהל לא רץ)
    fit_pool: int | None = None
    # סרטוני המוכרים בריצה (seller_video.VideoStats; None = בדיקת הווידאו לא רצה)
    videos: object | None = None
    # משפך קוביות הבנייה (blocks.BlocksFunnel; None = לא רץ)
    blocks: object | None = None

    def drop(self, stage: str, reason: str, count: int = 1) -> None:
        if count > 0:
            self.drops[(stage, reason)] += count

    def stop(self, reason: str) -> None:
        self.stopped = self.stopped or reason

    def by_stage(self) -> dict[str, int]:
        totals: Counter = Counter()
        for (stage, _), n in self.drops.items():
            totals[stage] += n
        return {s: totals[s] for s in STAGES if totals[s]} | {s: n for s, n in totals.items() if s not in STAGES}

    def top_reasons(self, n: int = 3) -> list[tuple[int, str]]:
        return [(count, reason) for (_, reason), count in self.drops.most_common(n)]

    def summary(self) -> str:
        """שורה אחת ללוג / ליומן האירועים."""
        stages = " · ".join(f"{s} {n}" for s, n in self.by_stage().items()) or "בלי פסילות"
        stop = f" · נעצר: {self.stopped}" if self.stopped else ""
        return f"0 טיוטות מתוך {self.received} מוצרים ({stages}){stop}"

    def zero_message(self) -> str:
        """הודעת טלגרם (HTML) לריצה שנגמרה בלי טיוטות."""
        lines = ["⚠️ <b>0 טיוטות בריצה הזו</b>",
                 f"מוצרים מהאיתור: {self.received}"]
        if self.stopped:
            lines.append(f"🛑 נעצר: {html.escape(self.stopped)}")
        stages = self.by_stage()
        if stages:
            lines.append("לפי שלב: " + " · ".join(f"{html.escape(s)} {n}" for s, n in stages.items()))
            lines.append("<b>סיבות עיקריות:</b>")
            lines += [f"• {count} נפסלו: {html.escape(reason)}" for count, reason in self.top_reasons()]
        elif not self.stopped:
            lines.append("לא נפסל אף מוצר, אבל גם לא נבחר אף אחד (בדקו את הלוג)")
        return "\n".join(lines)


LOW_SUPPLY_DAYS = 3   # פחות מזה ימי תוכן במאגר = אזהרה (לפני שזה נגמר ב-0 טיוטות)


def low_supply_message(fit_left: int, per_day: int, cooldown_days) -> str:
    days = fit_left // max(1, per_day)
    return (f"⚠️ <b>מאגר התוכן כמעט נגמר</b>\n"
            f"נשארו {fit_left} מוצרים שמתאימים לקהל ולא פורסמו ב-{cooldown_days} הימים האחרונים "
            f"(~{days} ימים ב-{per_day} ביום).\n"
            "כדי שלא יגיע ל-0 טיוטות: להרחיב את האיתור (min_orders / min_price / קטגוריות) "
            "או לקצר את cooldown_days")
