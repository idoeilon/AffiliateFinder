"""קריינות עם ElevenLabs (with-timestamps: אודיו + תזמון לכל תו).

- המפתח נשלח רק ב-header (xi-api-key), אף פעם לא ב-URL, ולא נכתב ללוג או להודעות שגיאה.
- ניסיונות חוזרים על ניתוק, עומס (429) ושגיאות שרת; שגיאה אחרת (מפתח, מנוי, קול) - מיד.
"""

from __future__ import annotations

import base64
import logging
import time
from pathlib import Path

import requests

from src.voice.base import VoiceError, VoiceResult, words_from_characters

log = logging.getLogger(__name__)

API = "https://api.elevenlabs.io"
TIMEOUT = 60
RETRY_DELAYS = (5, 15)
# הגדרות קול: מה שלא מופיע כאן לא נשלח (ברירת המחדל של הקול)
VOICE_SETTING_KEYS = ("stability", "similarity_boost", "style", "use_speaker_boost", "speed")


class ElevenLabsVoice:
    name = "elevenlabs"

    def __init__(self, api_key: str, voice_id: str, model: str, language_code: str = "",
                 settings: dict | None = None, session=None, sleep=time.sleep,
                 retry_delays=RETRY_DELAYS, output_format: str = "mp3_44100_128"):
        if not api_key:
            raise VoiceError("חסר מפתח ל-ElevenLabs (ELEVENLABS_API_KEY / elevenlabs_api_key)")
        if not voice_id or not model:
            raise VoiceError("חסרים voice_id או model בפרופיל הקול")
        self._key = api_key
        self.voice_id, self.model, self.language_code = voice_id, model, language_code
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
        body = {"text": text, "model_id": self.model}
        if self.settings:
            body["voice_settings"] = self.settings
        if self.language_code:
            body["language_code"] = self.language_code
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
        result = VoiceResult(out_path, words, characters=len(text))
        log.info("קריינות %s (%s): %d תווים, %.1f שניות דיבור, %.1f שניות יצירה",
                 out_path.name, self.model, len(text), result.duration, time.monotonic() - started)
        return result
