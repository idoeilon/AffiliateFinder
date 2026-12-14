"""קריינות מדומה (בלי API): צליל קצר לכל מילה + תזמון מילים אמין.

משמש ל-demo ולבדיקות של הכתוביות והחיתוכים, בלי ElevenLabs ובלי מפתח.
הקצב מחקה דיבור: מילה ארוכה נמשכת יותר, ואחרי פיסוק יש הפסקה.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import wave
from array import array
from pathlib import Path

from src.voice.base import VoiceError, VoiceResult, Word

RATE = 22050


def mock_timings(text: str, start: float = 0.15) -> list[Word]:
    words, t = [], start
    for token in text.split():
        length = 0.16 + 0.05 * len(token.strip(".,?!…:"))
        words.append(Word(token, round(t, 3), round(t + length, 3)))
        t += length + (0.38 if token[-1] in ".?!…:" else 0.2 if token[-1] == "," else 0.07)
    return words


def _tones(words: list[Word], total: float) -> array:
    samples = array("h", bytes(2 * int(total * RATE)))
    for i, w in enumerate(words):
        freq = 190 + 35 * (i % 4)
        first, last = int(w.start * RATE), min(len(samples), int(w.end * RATE))
        for n in range(first, last):
            fade = min(1.0, (n - first) / 400, (last - n) / 400)
            samples[n] = int(6000 * fade * math.sin(2 * math.pi * freq * n / RATE))
    return samples


class MockVoice:
    name = "mock"

    def __init__(self, ffmpeg: str = "ffmpeg"):
        self.ffmpeg = ffmpeg

    def synthesize(self, text: str, out_path: Path) -> VoiceResult:
        words = mock_timings(text)
        if not words:
            raise VoiceError("אין טקסט לקריינות")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        wav = out_path.with_suffix(".wav")
        with wave.open(str(wav), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(RATE)
            f.writeframes(_tones(words, words[-1].end + 0.3).tobytes())
        ffmpeg = shutil.which(self.ffmpeg)
        if not ffmpeg:
            raise VoiceError("ffmpeg לא מותקן")
        subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(wav), str(out_path)], check=True)
        wav.unlink()
        return VoiceResult(out_path, words, len(text))
