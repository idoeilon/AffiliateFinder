"""קריינות AI: ספק לפי settings, וקול + מודל לכל חשבון/שפה (פרופיל).

settings.yaml:
    voice:
      enabled: true
      provider: elevenlabs
      profiles:
        noa_he: {identity: noa}   # הקול של נועה: מ-assets/avatar/noa_identity.yaml (נעול)
        other: {voice_id: ..., model: ..., language_code: ..., speed: ...}
    content:
      voice_profile: noa_he      # הפרופיל של החשבון הזה
"""

from __future__ import annotations

import logging

from src.voice.base import VoiceError, VoiceProvider, VoiceResult, VoiceUnavailable, Word  # noqa: F401

log = logging.getLogger(__name__)

# ספק -> שם המפתח ב-credentials
PROVIDER_KEYS = {"elevenlabs": "elevenlabs_api_key"}


def build_voice(config: dict, credentials: dict, profile_name: str, session=None):
    """הספק של הפרופיל, או None (עם הסבר בלוג) אם הקריינות כבויה או שחסר מפתח.

    פרופיל שלא קיים או ספק לא מוכר = שגיאת הגדרה (VoiceError).
    """
    cfg = config.get("voice") or {}
    if not cfg.get("enabled", False):
        return None
    provider = cfg.get("provider", "elevenlabs")
    if provider not in PROVIDER_KEYS:
        raise VoiceError(f"ספק קריינות לא מוכר: {provider} (קיימים: {sorted(PROVIDER_KEYS)})")
    profiles = cfg.get("profiles") or {}
    if profile_name not in profiles:
        raise VoiceError(f"פרופיל קול '{profile_name}' לא מוגדר ב-voice.profiles")
    key = credentials.get(PROVIDER_KEYS[provider], "")
    if not key:
        log.info("אין מפתח ל-%s - הריל ייצא בלי קריינות", provider)
        return None
    profile = dict(profiles[profile_name])
    if profile.get("identity"):
        from src.core import noa_identity
        extra = sorted(k for k in profile if k != "identity")
        if extra:
            log.warning("voice.profiles.%s: %s לא בשימוש - הקול נעול ב-noa_identity.yaml", profile_name, extra)
        profile = noa_identity.voice_profile()
    from src.voice.elevenlabs import ElevenLabsVoice
    return ElevenLabsVoice(key, profile.pop("voice_id", ""), profile.pop("model", ""),
                           profile.pop("language_code", "") or "he", settings=profile, session=session,
                           pronunciation=profile.pop("pronunciation", []))


def verify_voice(config: dict, credentials: dict, profile_name: str, session=None) -> str:
    """הקול של הפרופיל קיים וזמין, והמודל לא הוצא משימוש (check_voice). "" = קריינות כבויה / אין מפתח.
    VoiceUnavailable = לעצור את התוכן (בלי קול חלופי); VoiceError = תקלה אחרת."""
    voice = build_voice(config, credentials, profile_name, session=session)
    if voice is None:
        return ""
    from src.voice.elevenlabs import check_voice
    return check_voice(voice._key, voice.voice_id, voice.model, session=session)
