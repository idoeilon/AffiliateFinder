"""בדיקות לקריינות (שלב 4a) - בלי רשת: ElevenLabs מזויף, ffmpeg אמיתי אם מותקן."""

import base64
import json
import shutil
import subprocess
from datetime import datetime

import pytest
import requests

from src.content.text import hebrew_number, orders_spoken, price_spoken
from src.content.writer import validate
from src.voice import VoiceError, build_voice
from src.voice.base import VoiceResult, Word, words_from_characters
from src.voice.elevenlabs import ElevenLabsVoice
from tests.test_content import (
    CFG, PROMPT, RATE, ROOT, FakeClient, good_data, product, response, write_draft,
)

KEY = "sk_secret_123"


# ---------- מספרים במילים ----------

@pytest.mark.parametrize("n, words", [
    (29, "עשרים ותשעה"), (15, "חמישה עשר"), (120, "מאה ועשרים"), (105, "מאה וחמישה"),
    (129, "מאה עשרים ותשעה"), (115, "מאה וחמישה עשר"), (300, "שלוש מאות"),
    (1000, "אלף"), (2500, "אלפיים וחמש מאות"), (10000, "עשרת אלפים"), (15000, "חמישה עשר אלף"),
])
def test_hebrew_number(n, words):
    assert hebrew_number(n) == words


def test_price_and_orders_spoken():
    assert price_spoken(29) == "עשרים ותשעה שקלים"
    assert price_spoken(1) == "שקל אחד" and price_spoken(2) == "שני שקלים"
    # אותו עיגול כמו orders_text ("15,000+")
    assert orders_spoken(15448) == "יותר מחמש עשרה אלף הזמנות בחודש"   # נקבה גם לפני "אלף"
    assert orders_spoken(10500) == "יותר מעשר אלף הזמנות בחודש"
    assert orders_spoken(2300) == "יותר מאלפיים הזמנות בחודש"
    assert orders_spoken(650) == "יותר משש מאות הזמנות בחודש"
    assert orders_spoken(85) == "שמונים וחמש הזמנות בחודש"  # נקבה: הזמנות


# ---------- בדיקות הקריינות בטיוטה ----------

def voice_problems(voiceover: str, price: int = 25) -> list[str]:
    data = good_data(price)
    data["voiceover"] = voiceover
    return [p for p in validate(data, price, CFG, ["image_1"], orders=15448) if "voiceover" in p]


def test_good_voiceover_passes():
    assert voice_problems(good_data()["voiceover"]) == []


def test_voiceover_rules():
    base = good_data()["voiceover"]
    assert any("חסרה" in p for p in voice_problems(""))
    assert any("מילים" in p for p in voice_problems("ורק עשרים וחמישה שקלים."))
    assert any("ספרות" in p for p in voice_problems(base.replace("עשרים וחמישה שקלים", "25 ₪")))
    assert any("אנגלית" in p for p in voice_problems(base + " super"))
    assert any("המחיר" in p for p in voice_problems(base.replace("עשרים וחמישה", "שלושים")))
    assert any("הזמנות" in p for p in voice_problems(base + " יותר מאלף הזמנות"))
    assert voice_problems(base.replace("כל הפרטים", "יותר מחמש עשרה אלף הזמנות בחודש. כל הפרטים")) == []


def test_voiceover_banned_phrase_is_caught():
    data = good_data()
    data["voiceover"] = "קניתי " + data["voiceover"]
    assert any(p.startswith("voiceover: ביטוי אסור") for p in validate(data, 25, CFG))


def test_product_payload_gives_spoken_numbers():
    from src.content.writer import product_payload
    payload = product_payload(product(), 25)
    assert payload["price_spoken"] == "עשרים וחמישה שקלים"
    assert payload["orders_spoken"] == "יותר מחמש עשרה אלף הזמנות בחודש"


def test_draft_keeps_voiceover():
    draft = write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    assert draft.voiceover.endswith("כל הפרטים בלינק.")
    assert draft.to_dict()["voiceover"] == draft.voiceover


# ---------- תזמון מילים ----------

def alignment(text: str, step: float = 0.1) -> dict:
    chars = list(text)
    return {"characters": chars,
            "character_start_times_seconds": [i * step for i in range(len(chars))],
            "character_end_times_seconds": [(i + 1) * step for i in range(len(chars))]}


def test_words_from_characters_skips_style_tags():
    al = alignment("[excited] שלום לכם?")
    words = words_from_characters(al["characters"], al["character_start_times_seconds"],
                                  al["character_end_times_seconds"])
    assert [w.text for w in words] == ["שלום", "לכם?"]
    assert words[0].start == pytest.approx(1.0) and words[0].end == pytest.approx(1.4)


# ---------- ElevenLabs ----------

class FakeResponse:
    def __init__(self, status: int, payload: dict | None = None, text: str = ""):
        self.status_code, self._payload, self.text = status, payload or {}, text

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, *outcomes):
        self.outcomes, self.calls = list(outcomes), []

    def post(self, url, params=None, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "params": params, "headers": headers, "json": json})
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def ok(text="שלום לכם"):
    return FakeResponse(200, {"audio_base64": base64.b64encode(b"ID3fake").decode(),
                              "alignment": alignment(text)})


def voice(session, **kw):
    return ElevenLabsVoice(KEY, "VOICE1", "eleven_v4_turbo", "he",
                           settings={"speed": 1.1, "stability": 0.4, "unknown": 5},
                           session=session, sleep=lambda s: None, **kw)


def test_elevenlabs_request_and_result(tmp_path):
    session = FakeSession(ok())
    result = voice(session).synthesize("  שלום   לכם ", tmp_path / "v.mp3")
    call = session.calls[0]
    assert call["url"].endswith("/v1/text-to-speech/VOICE1/with-timestamps")
    assert call["headers"] == {"xi-api-key": KEY}
    assert KEY not in call["url"] and KEY not in json.dumps(call["params"])  # המפתח רק ב-header
    assert call["json"] == {"text": "שלום לכם", "model_id": "eleven_v4_turbo", "language_code": "he",
                            "voice_settings": {"speed": 1.1, "stability": 0.4}}
    assert (tmp_path / "v.mp3").read_bytes() == b"ID3fake"
    assert [w.text for w in result.words] == ["שלום", "לכם"]
    assert result.duration == pytest.approx(0.8) and result.characters == 8
    saved = json.loads(result.save_words().read_text(encoding="utf-8"))
    assert saved[0] == {"text": "שלום", "start": 0.0, "end": 0.4}


def test_elevenlabs_retries_network_and_server_errors(tmp_path, caplog):
    session = FakeSession(requests.ConnectionError("boom"), FakeResponse(503, text="busy"), ok())
    voice(session).synthesize("שלום לכם", tmp_path / "v.mp3")
    assert len(session.calls) == 3
    assert "ConnectionError" in caplog.text and "HTTP 503" in caplog.text


def test_elevenlabs_plan_error_is_not_retried_and_key_is_masked(tmp_path):
    session = FakeSession(FakeResponse(402, text=f'{{"detail": "paid_plan_required {KEY}"}}'))
    with pytest.raises(VoiceError) as err:
        voice(session).synthesize("שלום", tmp_path / "v.mp3")
    assert len(session.calls) == 1
    assert "402" in str(err.value) and KEY not in str(err.value) and "***" in str(err.value)


def test_elevenlabs_gives_up_after_retries(tmp_path):
    session = FakeSession(*[requests.Timeout("slow")] * 3)
    with pytest.raises(VoiceError, match="אחרי 3 ניסיונות"):
        voice(session).synthesize("שלום", tmp_path / "v.mp3")


# ---------- פרופילים ----------

VOICE_CFG = {"voice": {"enabled": True, "provider": "elevenlabs", "profiles": {
    "noa_he": {"voice_id": "V_HE", "model": "eleven_v4_turbo", "language_code": "he", "speed": 1.1},
    "noa_en": {"voice_id": "V_EN", "model": "eleven_v4", "language_code": "en"},
}}}


def test_build_voice_picks_profile():
    he = build_voice(VOICE_CFG, {"elevenlabs_api_key": KEY}, "noa_he")
    en = build_voice(VOICE_CFG, {"elevenlabs_api_key": KEY}, "noa_en")
    assert (he.voice_id, he.model, he.language_code, he.settings) == ("V_HE", "eleven_v4_turbo", "he",
                                                                      {"speed": 1.1})
    assert (en.voice_id, en.language_code) == ("V_EN", "en")


def test_build_voice_off_without_key_or_when_disabled():
    assert build_voice(VOICE_CFG, {}, "noa_he") is None
    assert build_voice({"voice": {**VOICE_CFG["voice"], "enabled": False}},
                       {"elevenlabs_api_key": KEY}, "noa_he") is None
    assert build_voice({}, {"elevenlabs_api_key": KEY}, "noa_he") is None


def test_build_voice_bad_config():
    with pytest.raises(VoiceError, match="noa_fr"):
        build_voice(VOICE_CFG, {"elevenlabs_api_key": KEY}, "noa_fr")
    with pytest.raises(VoiceError, match="ספק"):
        build_voice({"voice": {**VOICE_CFG["voice"], "provider": "nope"}}, {}, "noa_he")


def test_settings_profile_matches_addon_option():
    import yaml
    settings = yaml.safe_load((ROOT / "settings.yaml").read_text(encoding="utf-8"))
    profile = settings["voice"]["profiles"][settings["content"]["voice_profile"]]
    assert profile == {"identity": "noa"}          # הערכים עצמם רק ב-noa_identity.yaml
    addon = yaml.safe_load((ROOT / "addon" / "config.yaml").read_text(encoding="utf-8"))
    assert addon["schema"]["elevenlabs_api_key"] == "password"


# ---------- הרצה: קריינות לכל טיוטה ----------

class FakeVoice:
    name = "fake"

    def __init__(self, fail_for=()):
        self.fail_for, self.texts = set(fail_for), []

    def synthesize(self, text, out_path):
        self.texts.append(text)
        if any(f in str(out_path) for f in self.fail_for):
            raise VoiceError("HTTP 402: paid_plan_required")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"ID3")
        return VoiceResult(out_path, [Word("שלום", 0.1, 0.5), Word("לכם", 0.5, 13.2)], len(text))


def test_synthesize_voices_saves_files_and_warns_on_failure(tmp_path):
    from src.content.runner import CONTENT_DEFAULTS, synthesize_voices
    ok_draft = write_draft(FakeClient(response(good_data())), product(id="ok"), RATE, PROMPT, CFG)
    bad_draft = write_draft(FakeClient(response(good_data())), product(id="bad"), RATE, PROMPT, CFG)
    fake = FakeVoice(fail_for=["_bad"])
    synthesize_voices([ok_draft, bad_draft], fake, CONTENT_DEFAULTS, tmp_path, datetime(2026, 12, 13))
    assert ok_draft.voice_path.endswith("_ok.mp3") and ok_draft.voice_seconds == 13.2
    assert (tmp_path / "content" / "voice" / "20261213_000000_ok.words.json").exists()
    assert bad_draft.voice_path == "" and any("הקריינות נכשלה" in w for w in bad_draft.warnings)
    assert fake.texts[0] == ok_draft.voiceover


# ---------- רינדור עם קול ----------

def test_scene_durations_extend_last_scene_for_long_voice():
    from src.content.video import scene_durations
    scenes = [{"start_sec": 0, "end_sec": 2}, {"start_sec": 2, "end_sec": 15}]
    assert scene_durations(scenes) == [2, 13]
    assert scene_durations(scenes, voice_seconds=14.0) == [2, 13]       # נכנס
    assert scene_durations(scenes, voice_seconds=16.2) == [2, 15]       # 16.7 → 17


def test_voice_mix_filter_ducks_music_under_voice():
    from src.content.video import voice_mix_filter
    mixed = voice_mix_filter(7, 17, has_music=True)
    assert "sidechaincompress" in mixed and "[2:a]loudnorm=I=-14" in mixed and "atrim=start=7.00" in mixed
    assert "sidechaincompress" not in voice_mix_filter(0, 17, has_music=False)


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg לא מותקן")
@pytest.mark.parametrize("with_music", [True, False])
def test_render_reel_with_voice(tmp_path, with_music):
    from src.content.video import render_reel
    voice_file = tmp_path / "voice.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=300:duration=3.2",
                    str(voice_file)], check=True)
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 1, "on_screen_text": "מכירים?", "media": "image_1"},
                    {"start_sec": 1, "end_sec": 2, "on_screen_text": "הלינק בביו", "media": "image_1"}]
    music = ROOT / "assets" / "music" / "freepd_funshine.mp3" if with_music else None
    out = render_reel(draft, tmp_path / "reel.mp4", ROOT / "assets" / "fonts" / "Heebo.ttf",
                      music=music, voice=voice_file, voice_seconds=3.2)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type:format=duration", "-of", "default=nw=1", str(out)],
                           capture_output=True, text=True).stdout
    assert "codec_type=audio" in probe
    # הקול (3.2 שנ') ארוך מהסצנות (2 שנ'): הסצנה האחרונה מתארכת ל-4 שנ' בסך הכול
    assert 3.9 <= float(probe.split("duration=")[1].split()[0]) <= 4.2


def test_voiceover_feminine_thousands_period_and_fillers():
    base = good_data()["voiceover"]
    masc = voice_problems(base.replace("כל הפרטים", "יותר מחמישה עשר אלף הזמנות בחודש. כל הפרטים"))
    assert any("בנקבה" in p for p in masc)
    filler = voice_problems("אולי זה הקמח בערך. " + base)
    assert any('"בערך"' in p for p in filler)
    assert not any('"בערך"' in p for p in voice_problems(base.replace("שקלים", "שקלים בערך")))
    data = good_data()
    data["facebook_post"] += " 15,000+ הזמנות בשבוע"
    assert any("הזמנות בשבוע" in p for p in validate(data, 25, CFG, ["image_1"], orders=15448))
    # סך כל ההזמנות (מקור אחר): בלי "בחודש"
    total = [p for p in validate(good_data(), 25, CFG, ["image_1"], orders=15448, period="total")
             if "הזמנות בחודש" in p]
    assert total and orders_spoken(15448, "total") == "יותר מחמש עשרה אלף הזמנות"


def test_orders_period_by_source():
    from src.content.text import orders_period, orders_text
    assert orders_period("aliexpress") == "month" and orders_period("iherb") == "total"
    assert orders_text(15448) == "15,000+ הזמנות בחודש" and orders_text(15448, "total") == "15,000+ הזמנות"


# ---------- language_code ומילון ההגייה ----------

def test_language_code_is_always_sent(tmp_path):
    session = FakeSession(ok())
    ElevenLabsVoice(KEY, "VOICE1", "eleven_v4_turbo", "", session=session,
                    sleep=lambda s: None).synthesize("שלום לכם", tmp_path / "v.mp3")
    assert session.calls[0]["json"]["language_code"] == "he"


def test_alias_rules_apply_with_prefixes_only_to_whole_words():
    from src.voice.elevenlabs import apply_aliases
    rules = [{"grapheme": "מקרר", "alias": "מְקָרֵר"}]
    assert apply_aliases("מקרר, במקרר והמקרר.", rules) == "מְקָרֵר, במְקָרֵר והמְקָרֵר."
    assert apply_aliases("מקררים ומקררון", rules) == "מקררים ומקררון"     # מילה אחרת - לא נוגעים
    assert apply_aliases("שלום", None) == "שלום"


def test_alias_is_sent_and_words_keep_the_plain_spelling(tmp_path):
    spoken = "ביצים במְקָרֵר"
    session = FakeSession(FakeResponse(200, {"audio_base64": base64.b64encode(b"ID3fake").decode(),
                                             "alignment": alignment(spoken)}))
    v = ElevenLabsVoice(KEY, "VOICE1", "eleven_v4_turbo", "he", session=session, sleep=lambda s: None,
                        pronunciation=[{"grapheme": "מקרר", "alias": "מְקָרֵר"}])
    result = v.synthesize("ביצים במקרר", tmp_path / "v.mp3")
    assert session.calls[0]["json"]["text"] == spoken
    assert [w.text for w in result.words] == ["ביצים", "במקרר"]
