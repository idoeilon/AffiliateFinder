"""הזהות של נועה: מקור אמת אחד (assets/avatar/noa_identity.yaml).

הקול (ElevenLabs: voice_id, מודל והגדרות), התמונה הקנונית, הפרומפט וה-negative של Veo, וספריית הקליפים.
כל הקוד קורא מכאן: build_voice (src/voice), avatar_settings / talk_settings (src/avatar), ה-lab (src/lab/style.py)
והסקריפטים של הספרייה. אין דריסה מ-settings.yaml, lab.yaml או מה-options של ה-add-on.

נעילה: בסוף הקובץ locked_sha256 = טביעת אצבע של כל הערכים, ו-files = sha256 של הקבצים (התמונה, הקליפים,
הקלטת הייחוס). שינוי של ערך או החלפת קובץ בלי עדכון מפורש = tests/test_noa_identity.py נכשל.
עדכון מפורש (אחרי שינוי מכוון בקובץ או בנכסים):
    python -m src.core.noa_identity relock
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
IDENTITY_FILE = ROOT / "assets" / "avatar" / "noa_identity.yaml"
VOICE_SETTING_KEYS = ("speed", "stability", "similarity_boost", "style")


@lru_cache(maxsize=1)
def _load() -> dict:
    return yaml.safe_load(IDENTITY_FILE.read_text(encoding="utf-8")) or {}


def identity() -> dict:
    """עותק של כל הקובץ (שינוי בעותק לא משפיע על הזהות)."""
    return copy.deepcopy(_load())


def voice_profile() -> dict:
    """פרופיל קול בפורמט של voice.profiles: voice_id, model, language_code, הגדרות הקול
    ו-pronunciation (כללי alias של מילון ההגייה: grapheme -> alias)."""
    v = _load()["voice"]
    profile = {"voice_id": v["voice_id"], "model": v["model"], "language_code": v["language_code"]}
    profile.update({k: v[k] for k in VOICE_SETTING_KEYS if k in v})
    profile["pronunciation"] = [{"grapheme": str(r["grapheme"]), "alias": str(r["alias"])}
                                for r in v.get("pronunciation") or []]
    return profile


def canonical_image() -> str:
    """הנתיב של התמונה הקנונית (יחסי לשורש הפרויקט, כמו שאר הנתיבים ב-settings)."""
    return str(_load()["image"]["canonical"])


def talk_library() -> str:
    return str(_load()["talk_library"])


def veo() -> dict:
    """מודל ופרמטרים של Veo (model, duration, resolution, aspect_ratio)."""
    v = _load()["veo"]
    return {k: v[k] for k in ("model", "duration", "resolution", "aspect_ratio")}


def veo_prompt(emotion: str = "") -> str:
    """הפרומפט של Veo בסגנון העדין: זהות + רגש (אם יש) + סגנון. רגש לא מוכר = שגיאה (לא ממציאים)."""
    v = _load()["veo"]
    parts = [v["identity_prompt"]]
    if emotion:
        emotions = v.get("emotions") or {}
        if emotion not in emotions:
            raise KeyError(f"אין פרומפט לרגש '{emotion}' ב-noa_identity.yaml (קיימים: {sorted(emotions)})")
        parts.append(emotions[emotion])
    parts.append(v["style_prompt"])
    return " ".join(p.strip() for p in parts)


def veo_negative() -> str:
    return str(_load()["veo"]["negative_prompt"])


def _fingerprint(data: dict) -> str:
    """sha256 של כל הערכים (בלי locked_sha256 עצמו), בסדר קבוע."""
    body = {k: v for k, v in data.items() if k != "locked_sha256"}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


TEXT_SUFFIXES = (".yaml", ".yml", ".json", ".txt", ".md")


def file_sha256(path: str | Path) -> str:
    """sha256 של הקובץ. בקבצי טקסט סופי השורות מנורמלים (\r\n -> \n): git ב-Windows ממיר אותם,
    וזה לא אמור להיחשב "הקובץ הוחלף" (גם ב-Pi, שמקבל את הקבצים מ-GitHub)."""
    data = (ROOT / path).read_bytes()
    if Path(path).suffix.lower() in TEXT_SUFFIXES:
        data = data.replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def problems() -> list[str]:
    """מה לא תואם את הנעילה: ערכים ששונו בלי relock, קבצים שהוחלפו או חסרים. ריק = הכול נעול."""
    data = _load()
    found = []
    if data.get("locked_sha256") != _fingerprint(data):
        found.append("ערכים ב-noa_identity.yaml השתנו בלי relock")
    for path, digest in (data.get("files") or {}).items():
        if not (ROOT / path).is_file():
            found.append(f"חסר קובץ: {path}")
        elif file_sha256(path) != digest:
            found.append(f"הקובץ הוחלף: {path}")
    return found


def relock() -> str:
    """עדכון מפורש: sha256 של הקבצים ב-files וטביעת האצבע, נכתבים לסוף הקובץ (שאר הטקסט לא משתנה)."""
    text = IDENTITY_FILE.read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    for path in list((data.get("files") or {})):
        new = file_sha256(path)
        old = data["files"][path]
        if old != new:
            text = text.replace(f"{path}: {old}", f"{path}: {new}")
        data["files"][path] = new
    digest = _fingerprint(data)
    lines = [ln for ln in text.rstrip("\n").split("\n") if not ln.startswith("locked_sha256:")]
    IDENTITY_FILE.write_text("\n".join(lines) + f"\nlocked_sha256: {digest}\n", encoding="utf-8")
    _load.cache_clear()
    return digest


if __name__ == "__main__":
    if sys.argv[1:] == ["relock"]:
        print(f"locked_sha256: {relock()}")
    else:
        issues = problems()
        print("\n".join(issues) if issues else "הזהות של נועה נעולה ותואמת")
        raise SystemExit(1 if issues else 0)
