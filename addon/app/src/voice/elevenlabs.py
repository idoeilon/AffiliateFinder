"""קריינות עם ElevenLabs (with-timestamps: אודיו + תזמון לכל תו).

- המפתח נשלח רק ב-header (xi-api-key), אף פעם לא ב-URL, ולא נכתב ללוג או להודעות שגיאה.
- ניסיונות חוזרים על ניתוק, עומס (429) ושגיאות שרת; שגיאה אחרת (מפתח, מנוי, קול) - מיד.
- language_code נשלח בכל קריאה (ברירת המחדל "he": eleven_v4_turbo תומך בעברית, ו"he" מחייב אותו
  לקרוא עברית - בלי ניחוש שפה לפי הטקסט).
- מילון הגייה (alias rules כמו ב-pronunciation dictionary של ElevenLabs: grapheme -> alias) מוחל כאן,
  לפני השליחה: למפתח אין הרשאת pronunciation_dictionaries, והתוצאה זהה - המודל מקבל את ה-alias.
  בתזמון המילים (לכתוביות) ה-alias מוחזר למילה המקורית.
- קול שלא נמצא / בלי גישה, או מודל שלא קיים / הוצא משימוש = VoiceUnavailable: התוכן נעצר,
  בלי מעבר לקול אחר ובלי שדרוג מודל אוטומטי. check_voice בודק את זה מראש (/check, לפני תוכן).
"""

from __future__ import annotations

import base64
import logging
import re
import time
from pathlib import Path

import requests

from src.voice.base import VoiceError, VoiceResult, VoiceUnavailable, words_from_characters

log = logging.getLogger(__name__)

API = "https://api.elevenlabs.io"
TIMEOUT = 60
RETRY_DELAYS = (5, 15)
# הגדרות קול: מה שלא מופיע כאן לא נשלח (ברירת המחדל של הקול)
VOICE_SETTING_KEYS = ("stability", "similarity_boost", "style", "use_speaker_boost", "speed")
# קודי שגיאה של ElevenLabs שאומרים שהקול / המודל לא זמינים (ולא תקלה זמנית)
UNAVAILABLE_CODES = ("voice_not_found", "voice_access_denied", "voice_not_available", "voice_disabled",
                     "model_not_found", "invalid_model_id", "model_deprecated", "model_not_available")


def unavailable_reason(status: int, body: str) -> str:
    """הסיבה אם התשובה אומרת שהקול / המודל לא זמינים, אחרת "". body = טקסט התשובה (ממוסך)."""
    text = (body or "").lower()
    for code in UNAVAILABLE_CODES:
        if code in text:
            return code
    if "deprecat" in text:
        return "model_deprecated"
    if status == 404:
        return "not_found"
    return ""


def check_voice(api_key: str, voice_id: str, model: str, session=None) -> str:
    """הקול קיים וזמין בחשבון, והמודל קיים ולא הוצא משימוש. מחזיר פירוט קצר.
    VoiceUnavailable = לא זמין (עוצרים); VoiceError = תקלה אחרת (מפתח, רשת)."""
    session = session or requests.Session()
    headers = {"xi-api-key": api_key}
    try:
        r = session.get(f"{API}/v1/voices/{voice_id}", headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:     # הטקסט של requests כולל URL - רק שם הסוג
        raise VoiceError(f"ElevenLabs voices: {type(exc).__name__}") from None
    body = r.text.replace(api_key, "***")[:300]
    if r.status_code in (401, 403) and not unavailable_reason(r.status_code, body):
        raise VoiceError(f"ElevenLabs: המפתח נדחה (HTTP {r.status_code})")
    if r.status_code >= 400:
        reason = unavailable_reason(r.status_code, body) or f"HTTP {r.status_code}"
        if r.status_code >= 500 or r.status_code == 429:
            raise VoiceError(f"ElevenLabs voices: HTTP {r.status_code}")
        raise VoiceUnavailable(f"הקול {voice_id} לא זמין בחשבון ({reason})")
    voice = r.json()
    name = voice.get("name") or voice_id
    sharing = voice.get("sharing") or {}
    if sharing.get("disable_at_unix"):
        from datetime import datetime, timezone
        when = datetime.fromtimestamp(int(sharing["disable_at_unix"]), timezone.utc).date().isoformat()
        name += f" (⚠️ הבעלים הסירה אותו מהספרייה, זמין עד {when})"
    try:
        m = session.get(f"{API}/v1/models", headers=headers, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise VoiceError(f"ElevenLabs models: {type(exc).__name__}") from None
    if m.status_code >= 400:
        raise VoiceError(f"ElevenLabs models: HTTP {m.status_code}")
    models = {x.get("model_id"): x for x in m.json() if isinstance(x, dict)}
    found = models.get(model)
    if found is None:
        raise VoiceUnavailable(f"המודל {model} לא קיים יותר ב-ElevenLabs (הוצא משימוש?) - אין שדרוג אוטומטי")
    flags = {k: v for k, v in found.items() if "deprecat" in str(k).lower() and v}
    if flags or "deprecat" in str(found.get("description", "")).lower() or not found.get("can_do_text_to_speech", True):
        raise VoiceUnavailable(f"המודל {model} הוצא משימוש - אין שדרוג אוטומטי")
    return f"{name} · {model}"


# אותיות שימוש שנצמדות לתחילת מילה בעברית (ו, ה, ב, ל, מ, ש, כ): "במקרר" = ב + מקרר
HE_PREFIXES = "והבלמשכ"


def _rule_pattern(grapheme: str) -> re.Pattern:
    """המילה כמילה שלמה, גם עם אותיות שימוש לפניה (לא בתוך מילה אחרת)."""
    return re.compile(rf"(?<!\w)([{HE_PREFIXES}]{{0,3}}){re.escape(grapheme)}(?!\w)")


def apply_aliases(text: str, rules: list[dict] | None) -> str:
    """מחליף כל grapheme ב-alias שלו (כללי alias של מילון הגייה). אותיות שימוש לפני המילה נשמרות."""
    for rule in rules or []:
        grapheme, alias = str(rule.get("grapheme") or ""), str(rule.get("alias") or "")
        if grapheme and alias:
            text = _rule_pattern(grapheme).sub(lambda m: m.group(1) + alias, text)
    return text


def restore_words(words: list, rules: list[dict] | None) -> list:
    """בתזמון המילים: ה-alias חוזר למילה המקורית (הכתוביות מציגות את הכתיב הרגיל)."""
    for w in words:
        for rule in rules or []:
            grapheme, alias = str(rule.get("grapheme") or ""), str(rule.get("alias") or "")
            if grapheme and alias and alias in w.text:
                w.text = w.text.replace(alias, grapheme)
    return words


class ElevenLabsVoice:
    name = "elevenlabs"

    def __init__(self, api_key: str, voice_id: str, model: str, language_code: str = "he",
                 settings: dict | None = None, session=None, sleep=time.sleep,
                 retry_delays=RETRY_DELAYS, output_format: str = "mp3_44100_128",
                 pronunciation: list[dict] | None = None):
        if not api_key:
            raise VoiceError("חסר מפתח ל-ElevenLabs (ELEVENLABS_API_KEY / elevenlabs_api_key)")
        if not voice_id or not model:
            raise VoiceError("חסרים voice_id או model בפרופיל הקול")
        self._key = api_key
        self.voice_id, self.model = voice_id, model
        self.language_code = language_code or "he"     # תמיד נשלח: ריק = עברית (נועה)
        self.pronunciation = list(pronunciation or [])
        self.settings = {k: v for k, v in (settings or {}).items() if k in VOICE_SETTING_KEYS}
        self.session = session or requests.Session()
        self.sleep, self.retry_delays, self.output_format = sleep, tuple(retry_delays), output_format

    def _masked(self, text: str) -> str:
        return text.replace(self._key, "***")

    def _post(self, body: dict) -> dict:
        url = f"{API}/v1/text-to-speech/{self.voice_id}/with-timestamps"
        attempts = len(self.retry_delays) + 1
        for attempt in range(1, attempts + 1):
            reason = ""
            try:
                r = self.session.post(url, params={"output_format": self.output_format},
                                      headers={"xi-api-key": self._key}, json=body, timeout=TIMEOUT)
            except requests.RequestException as exc:
                reason = f"{type(exc).__name__} (רשת)"
            else:
                if r.status_code < 400:
                    return r.json()
                detail = self._masked(r.text[:300])
                if r.status_code != 429 and r.status_code < 500:
                    if unavailable_reason(r.status_code, detail):
                        raise VoiceUnavailable(f"ElevenLabs: הקול או המודל לא זמינים (HTTP {r.status_code}): {detail}")
                    raise VoiceError(f"ElevenLabs HTTP {r.status_code}: {detail}")
                reason = f"HTTP {r.status_code}"
            if attempt == attempts:
                raise VoiceError(f"ElevenLabs: {reason} (אחרי {attempts} ניסיונות)")
            delay = self.retry_delays[attempt - 1]
            log.warning("ElevenLabs: ניסיון %d/%d נכשל (%s), מנסים שוב בעוד %d שניות",
                        attempt, attempts, reason, delay)
            self.sleep(delay)
        raise VoiceError("ElevenLabs: לא הגיעה תשובה")  # לא אמור לקרות

    def synthesize(self, text: str, out_path: Path) -> VoiceResult:
        text = " ".join(text.split())
        if not text:
            raise VoiceError("אין טקסט לקריינות")
        spoken = apply_aliases(text, self.pronunciation)
        body = {"text": spoken, "model_id": self.model, "language_code": self.language_code}
        if self.settings:
            body["voice_settings"] = self.settings
        started = time.monotonic()
        data = self._post(body)
        audio = data.get("audio_base64")
        if not audio:
            raise VoiceError("ElevenLabs: התשובה בלי אודיו")
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(base64.b64decode(audio))
        align = data.get("alignment") or data.get("normalized_alignment") or {}
        words = words_from_characters(align.get("characters") or [],
                                      align.get("character_start_times_seconds") or [],
                                      align.get("character_end_times_seconds") or [])
        restore_words(words, self.pronunciation)
        result = VoiceResult(out_path, words, characters=len(spoken))
        log.info("קריינות %s (%s): %d תווים, %.1f שניות דיבור, %.1f שניות יצירה",
                 out_path.name, self.model, len(text), result.duration, time.monotonic() - started)
        return result
