"""כתוביות מילה-מילה לריל, לפי התזמונים של ElevenLabs.

- המילים מקובצות לקטעים קצרים (עד MAX_WORDS מילים בשורה אחת; עצירה בסוף משפט או בהפסקה).
- לכל מילה נוצר PNG שקוף: הקטע כולו בלבן, והמילה שמוקראת עכשיו מודגשת בצהוב.
- כל הכתוביות בתוך ה-safe zone: פס בתחתית האזור הבטוח (CAPTION_BAND), ממורכז,
  ברוחב שלא עובר את השוליים בצדדים.
- ffmpeg מקבל את התמונות כרצף (concat demuxer עם duration לכל תמונה) ומניח אותן מעל הסרטון.

עברית מוצגת מימין לשמאל: כל מילה עוברת bidi בנפרד, והמילים מסודרות מימין לשמאל.
רצף של מילים באנגלית (למשל "Air Fryer") נשאר בסדר משמאל לימין בתוך השורה.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from src.content.video import (
    H, HIGHLIGHT, MAX_BOX_WIDTH, SAFE_BOTTOM, W, _font, _visual,
)
from src.voice.base import Word

CAPTION_SIZE = 76
CAPTION_MIN_SIZE = 12       # מילה ארוכה במיוחד מוקטנת עד שהיא נכנסת לרוחב
CAPTION_BAND = 190          # גובה הפס השמור לכתוביות בתחתית ה-safe zone (כולל מרווח)
MAX_WORDS = 4
PAUSE = 0.45                # הפסקה ארוכה מזה בין מילים = קטע חדש
HOLD = 0.35                 # כמה זמן הקטע נשאר אחרי המילה האחרונה שלו
PAD_X, PAD_Y, SPACE = 36, 18, 22
WHITE = (255, 255, 255)
BOX = (0, 0, 0, 165)
SENTENCE_END = re.compile(r"[.?!…:]$")
CLAUSE_END = re.compile(r"[,;،–—]$")
# מילים שמתחברות למה שאחריהן (מילות יחס, קישור, כמות): לא מסיימות שורה של כתוביות,
# כדי ששורה לא תיגמר ב"ארגונית נשלפת עם" או "הזמנות בחודש, ורק"
CONNECTORS = {
    "עם", "של", "את", "על", "אל", "מול", "בלי", "לפני", "אחרי", "בין", "כמו", "עד", "אצל", "לכל",
    "או", "גם", "רק", "אבל", "אם", "כי", "כש", "ש", "אז", "כל", "יותר", "פחות", "הכי", "בתוך", "מתחת",
    "וגם", "ורק", "אפילו", "בערך", "כמעט", "עוד", "זה", "זאת", "יש", "אין", "לא", "ממש",
}
HEBREW = re.compile(r"[֐-׿]")
LATIN = re.compile(r"[A-Za-z]")


@dataclass
class Chunk:
    words: list[Word]

    @property
    def start(self) -> float:
        return self.words[0].start

    @property
    def end(self) -> float:
        return self.words[-1].end


def _connector(word: Word) -> bool:
    """מילה שנשענת על המילה שאחריה (בלי סימני פיסוק אחריה)."""
    text = word.text.strip()
    return not SENTENCE_END.search(text) and not CLAUSE_END.search(text) and text in CONNECTORS


def chunk_words(words: list[Word], font_path: Path, max_words: int | None = None) -> list[Chunk]:
    """קטעים קצרים לפי צירופים, שנכנסים בשורה אחת ברוחב ה-safe zone (עד max_words, ברירת מחדל
    MAX_WORDS). קטע חדש: אחרי סוף משפט, בהפסקה, ואחרי פסיק (כשיש כבר 2 מילים בקטע). כשהשורה
    מתמלאת, מילת קישור בסוף הקטע עוברת לקטע הבא (יחד עם המילה שהיא שייכת אליה)."""
    max_words = MAX_WORDS if max_words is None else max_words
    font = _font(font_path, CAPTION_SIZE, "Black")
    limit = MAX_BOX_WIDTH - 2 * PAD_X
    chunks: list[Chunk] = []
    current: list[Word] = []
    for word in words:
        if current:
            candidate = " ".join(w.text for w in [*current, word])
            prev = current[-1]
            if (word.start - prev.end > PAUSE or SENTENCE_END.search(prev.text)
                    or (CLAUSE_END.search(prev.text) and len(current) >= 2)):
                chunks.append(Chunk(current))
                current = []
            elif len(current) >= max_words or font.getlength(candidate) > limit:
                carry: list[Word] = []
                # מילות קישור בסוף הקטע עוברות לקטע הבא (אבל לא מרוקנים את הקטע)
                while len(current) > 1 and _connector(current[-1]):
                    carry.insert(0, current.pop())
                # בלי מילה יתומה: אם המילה הבאה מסיימת משפט, מעבירים איתה גם את האחרונה
                if not carry and SENTENCE_END.search(word.text) and len(current) >= 3:
                    carry = [current.pop()]
                chunks.append(Chunk(current))
                current = carry
        current.append(word)
    if current:
        chunks.append(Chunk(current))
    return chunks


def _runs(texts: list[str]) -> list[list[int]]:
    """קבוצות של אינדקסים לפי סדר הקריאה. רצף מילים לטיניות (בלי עברית) = רצף LTR אחד."""
    runs: list[list[int]] = []
    for i, text in enumerate(texts):
        if _is_ltr(text) and runs and _is_ltr(texts[runs[-1][-1]]):
            runs[-1].append(i)
        else:
            runs.append([i])
    return runs


def _is_ltr(text: str) -> bool:
    return bool(LATIN.search(text)) and not HEBREW.search(text)


def layout(texts: list[str], font) -> list[tuple[int, str, float]]:
    """מיקום x (משמאל הקטע) לכל מילה: (אינדקס, טקסט בסדר תצוגה, x). הרוחב הכולל ב-[-1]."""
    visual = [_visual(t) for t in texts]
    widths = [font.getlength(v) for v in visual]
    space = font.getlength(" ")
    total = sum(widths) + space * (len(texts) - 1)
    placed = []
    right = total
    for run in _runs(texts):
        run_width = sum(widths[i] for i in run) + space * (len(run) - 1)
        x = right - run_width
        for i in run:  # בתוך רצף LTR: משמאל לימין; מילה עברית בודדת - רצף של אחת
            placed.append((i, visual[i], x))
            x += widths[i] + space
        right -= run_width + space
    return placed


def render_caption(chunk: Chunk, active: int | None, font_path: Path, out: Path,
                   bottom: int = SAFE_BOTTOM, scale: float = 1.0) -> Path:
    """PNG שקוף בגודל המסך: הקטע בפס הכתוביות, המילה ה-active בצהוב (None = בלי הדגשה).

    bottom = תחתית הקופסה (ברירת מחדל: תחתית ה-safe zone, מתחת לסנטר של נועה בפתיחה).
    scale = הקטנת הפונט (תיקון פריסה אחרי בדיקה ויזואלית שנכשלה)."""
    from PIL import Image, ImageDraw
    texts = [w.text for w in chunk.words]
    size = max(CAPTION_MIN_SIZE, round(CAPTION_SIZE * scale))
    while True:
        font = _font(font_path, size, "Black")
        placed = layout(texts, font)
        width = max(x + font.getlength(v) for _, v, x in placed)
        if width <= MAX_BOX_WIDTH - 2 * PAD_X or size <= CAPTION_MIN_SIZE:
            break
        size -= 4
    ascent, descent = font.getmetrics()
    box_w, box_h = int(width) + 2 * PAD_X, ascent + descent + 2 * PAD_Y
    left = (W - box_w) // 2
    top = bottom - box_h
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((left, top, left + box_w - 1, bottom - 1), radius=30, fill=BOX)
    for i, visual, x in placed:
        draw.text((left + PAD_X + x, top + PAD_Y), visual, font=font,
                  fill=HIGHLIGHT if i == active else WHITE, stroke_width=3, stroke_fill=(0, 0, 0, 220))
    img.save(out)
    return out


def caption_timeline(chunks: list[Chunk], total: float) -> list[tuple[int | None, int | None, float, float]]:
    """רצף רציף מ-0 עד total: (קטע, מילה פעילה, התחלה, סוף). None = בלי כתובית."""
    entries: list[tuple[int | None, int | None, float, float]] = []
    cursor = 0.0
    for c, chunk in enumerate(chunks):
        next_start = chunks[c + 1].start if c + 1 < len(chunks) else total
        if chunk.start > cursor:
            entries.append((None, None, cursor, chunk.start))
        for w, word in enumerate(chunk.words):
            begin = max(cursor, word.start)
            if w + 1 < len(chunk.words):
                end = chunk.words[w + 1].start
            else:
                end = min(next_start, word.end + HOLD)
            end = min(max(end, begin), total)
            if end > begin:
                entries.append((c, w, begin, end))
                cursor = end
    if cursor < total:
        entries.append((None, None, cursor, total))
    return entries


def caption_box_height(font_path: Path, scale: float = 1.0) -> int:
    """גובה קופסת כתובית (לחישוב מיקום שלא נכנס לפנים)."""
    ascent, descent = _font(font_path, max(CAPTION_MIN_SIZE, round(CAPTION_SIZE * scale)), "Black").getmetrics()
    return ascent + descent + 2 * PAD_Y


def build_captions(words: list[Word], font_path: Path, folder: Path, total: float,
                   offset: float = 0.0, until: float | None = None, bottom: int = SAFE_BOTTOM,
                   scale: float = 1.0, entries_out: list | None = None) -> Path | None:
    """יוצר את תמונות הכתוביות ורשימת ffconcat. offset = שניות לפני תחילת הקול (פתיחה).

    until = מכאן ועד total בלי כתוביות (כרטיס המחיר: שכבת טקסט אחת בכל רגע).
    entries_out = מתמלא ב-(התחלה, סוף, תמונה) לכל כתובית, לבדיקה הוויזואלית."""
    words = [w for w in words if w.text.strip()]
    if not words or total <= 0:
        return None
    from PIL import Image
    folder.mkdir(parents=True, exist_ok=True)
    blank = folder / "blank.png"
    Image.new("RGBA", (W, H), (0, 0, 0, 0)).save(blank)
    chunks = chunk_words(words, font_path)
    lines = ["ffconcat version 1.0"]
    last = blank
    if offset > 0:
        lines += [f"file '{blank.as_posix()}'", f"duration {offset:.3f}"]
    shown_until = min(total, until) if until is not None else total
    for c, w, start, end in caption_timeline(chunks, max(0.0, shown_until - offset)):
        if c is None:
            path = blank
        else:
            path = folder / f"cap_{c}_{w}.png"
            if not path.exists():
                render_caption(chunks[c], w, font_path, path, bottom, scale)
            if entries_out is not None:
                entries_out.append((start + offset, end + offset, path))
        lines += [f"file '{path.as_posix()}'", f"duration {end - start:.3f}"]
        last = path
    if shown_until < total:   # אחרי until: ריק עד הסוף (ולא חזרה על הכתובית האחרונה)
        lines += [f"file '{blank.as_posix()}'", f"duration {total - shown_until:.3f}"]
        last = blank
    lines.append(f"file '{last.as_posix()}'")  # ffconcat: הקובץ האחרון בלי duration נדרש פעמיים
    listing = folder / "captions.txt"
    listing.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return listing
