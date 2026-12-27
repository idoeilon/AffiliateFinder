"""מילים אסורות בטקסטים של נועה (assets/avatar/noa_words.yaml): מילים מומצאות ופעלים מאנגלית.

קובץ נעול כמו noa_identity.yaml: locked_sha256 = טביעת אצבע של הערכים, ושינוי בלי relock מכשיל את
tests/test_noa_words.py. עדכון מפורש אחרי עריכה:
    python -m src.core.noa_words relock
"""

from __future__ import annotations

import re
import sys
from functools import lru_cache
from pathlib import Path

import yaml

from src.core.noa_identity import _fingerprint

ROOT = Path(__file__).resolve().parents[2]
WORDS_FILE = ROOT / "assets" / "avatar" / "noa_words.yaml"
_NIQQUD = re.compile(r"[\u0591-\u05c7]")


@lru_cache(maxsize=1)
def _load() -> dict:
    return yaml.safe_load(WORDS_FILE.read_text(encoding="utf-8")) or {}


def banned_words() -> list[dict]:
    """[{"word", "forms", "instead"}] מהקובץ הנעול."""
    return [{"word": str(r["word"]), "forms": [str(f) for f in r.get("forms") or []],
             "instead": str(r["instead"])} for r in _load().get("banned") or []]


def find_banned(text: str) -> list[tuple[str, str]]:
    """[(המילה כמו שנכתבה בקובץ, מה לכתוב במקום)]. מילה שלמה, עם אותיות שימוש לפניה (ש/ו/ה/כש...),
    בלי תלות בניקוד, וגם בתוך האשטג (#להקריס_ירקות)."""
    plain = _NIQQUD.sub("", text or "").replace("_", " ")
    found = []
    for row in banned_words():
        for form in (row["word"], *row["forms"]):
            if re.search(rf"(?<![א-ת])[ובהלמשכ]{{0,3}}{re.escape(form)}(?![א-ת])", plain):
                found.append((form, row["instead"]))
    return found


def problems() -> list[str]:
    data = _load()
    return [] if data.get("locked_sha256") == _fingerprint(data) else ["noa_words.yaml השתנה בלי relock"]


def relock() -> str:
    """עדכון מפורש של טביעת האצבע בסוף הקובץ (שאר הטקסט לא משתנה)."""
    text = WORDS_FILE.read_text(encoding="utf-8")
    digest = _fingerprint(yaml.safe_load(text))
    lines = [ln for ln in text.rstrip("\n").split("\n") if not ln.startswith("locked_sha256:")]
    WORDS_FILE.write_bytes(("\n".join(lines) + f"\nlocked_sha256: {digest}\n").encode("utf-8"))
    _load.cache_clear()
    return digest


if __name__ == "__main__":
    if sys.argv[1:] == ["relock"]:
        print(f"locked_sha256: {relock()}")
    else:
        issues = problems()
        print("\n".join(issues) if issues else "רשימת המילים נעולה ותואמת")
        raise SystemExit(1 if issues else 0)
