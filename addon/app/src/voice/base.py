"""ממשק אחיד לספקי קריינות (TTS).

כל ספק מקבל טקסט ומחזיר קובץ אודיו + תזמון לכל מילה (לכתוביות מילה-מילה),
כך שאפשר להחליף ספק בלי לגעת בשאר הקוד.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol


class VoiceError(RuntimeError):
    """הקריינות נכשלה (שגיאת ספק, רשת, או תשובה בלי אודיו)."""


class VoiceUnavailable(VoiceError):
    """הקול או המודל של נועה לא זמינים יותר (לא נמצא, אין גישה, הוצא משימוש).
    התוכן נעצר עם הודעה בטלגרם - אסור לעבור לקול או למודל אחר."""


@dataclass
class Word:
    text: str      # המילה כפי שנכתבה בתסריט, כולל פיסוק ("בכוסות?")
    start: float   # שניות מתחילת הקובץ
    end: float


@dataclass
class VoiceResult:
    audio_path: Path
    words: list[Word] = field(default_factory=list)
    characters: int = 0   # תווים שנשלחו (לפיהם הספק מחייב)

    @property
    def duration(self) -> float:
        """אורך הדיבור עד סוף המילה האחרונה."""
        return self.words[-1].end if self.words else 0.0

    def save_words(self) -> Path:
        """שומר את התזמונים ליד קובץ האודיו (x.mp3 → x.words.json)."""
        path = self.audio_path.with_suffix(".words.json")
        path.write_text(json.dumps([asdict(w) for w in self.words], ensure_ascii=False),
                        encoding="utf-8")
        return path


def load_words(audio_path: str | Path) -> list[Word]:
    """התזמונים שנשמרו ליד קובץ האודיו (save_words). קובץ חסר או פגום = רשימה ריקה."""
    path = Path(audio_path).with_suffix(".words.json")
    try:
        return [Word(**w) for w in json.loads(path.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return []


class VoiceProvider(Protocol):
    name: str

    def synthesize(self, text: str, out_path: Path) -> VoiceResult:
        """ממיר טקסט לקובץ אודיו ב-out_path. זורק VoiceError בכישלון."""
        ...


def words_from_characters(chars: list[str], starts: list[float], ends: list[float]) -> list[Word]:
    """מתזמון לכל תו (כמו שספקים מחזירים) לתזמון לכל מילה. מילים מופרדות ברווח.

    מילה בסוגריים מרובעים ("[excited]") היא תגית סגנון ולא נאמרת - מדלגים עליה.
    """
    words: list[Word] = []
    text, start, end = "", None, 0.0
    for c, s, e in zip([*chars, " "], [*starts, 0.0], [*ends, 0.0]):
        if c.isspace():
            if text and not (text.startswith("[") and text.endswith("]")):
                words.append(Word(text, round(start, 3), round(end, 3)))
            text, start = "", None
            continue
        if start is None:
            start = s
        text += c
        end = e
    return words
