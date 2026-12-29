"""מעבדה בלבד (feature/greenscreen): ביטים של שיר הרקע ואפקטי סאונד ל-img_beat.

- beats(): זמני הביט של השיר בזמן הריל (השיר מתחיל ב-offset). onset envelope (שינוי אנרגיה),
  טמפו לפי autocorrelation (70-180 BPM) ופאזה לפי סכום ה-onset על הרשת. numpy - רק במחשב הפיתוח.
- ensure_sfx(): whoosh ו-pop שנוצרים כאן עם ffmpeg (רעש ורוד מסונן / גל סינוס קצר), כך שאין
  שאלת רישיון: יצירה עצמית, CC0. הקובץ LICENSE.txt נכתב ליד.
- mix_sfx(): מוסיף את האפקטים לאודיו של ריל קיים (whoosh בכל חיתוך, pop בתחילת ה-callout).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

SFX_DIR = Path("output/lab/sfx")
RATE = 11025
HOP = 256
LICENSE = ("whoosh.wav, pop.wav - נוצרו במחשב הזה עם ffmpeg (anoisesrc / sine), בלי דגימות של אחרים.\n"
           "יצירה עצמית, משוחררת כ-CC0 1.0 (Public Domain): https://creativecommons.org/publicdomain/zero/1.0/\n")


def _pcm(audio: Path, offset: float, seconds: float, ffmpeg: str = "ffmpeg"):
    import numpy as np
    raw = subprocess.run([ffmpeg, "-v", "error", "-ss", f"{offset:.3f}", "-t", f"{seconds:.3f}", "-i", str(audio),
                          "-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"], capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32)


def beats(music: Path, offset: float, seconds: float, ffmpeg: str = "ffmpeg") -> list[float]:
    """זמני ביט בזמן הריל (0 = תחילת הריל, השיר מ-offset). רשימה ריקה = לא נמצא ביט."""
    import numpy as np
    x = _pcm(music, offset, seconds + 1.0, ffmpeg)
    if len(x) < RATE:
        return []
    frames = len(x) // HOP
    energy = np.array([float(np.sum(x[i * HOP:(i + 1) * HOP] ** 2)) for i in range(frames)])
    onset = np.maximum(0.0, np.diff(np.log1p(energy * 1000.0), prepend=0.0))
    onset -= onset.mean()
    fps = RATE / HOP
    lags = range(int(fps * 60 / 180), int(fps * 60 / 70) + 1)
    ac = [float(np.dot(onset[:-lag], onset[lag:])) for lag in lags]
    period = list(lags)[int(np.argmax(ac))]
    phase = max(range(period), key=lambda p: float(onset[p::period].sum()))
    return [round((phase + k * period) / fps, 3) for k in range(int((frames - phase) / period) + 1)
            if (phase + k * period) / fps <= seconds]


def ensure_sfx(folder: Path = SFX_DIR, ffmpeg: str = "ffmpeg") -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    whoosh, pop = folder / "whoosh.wav", folder / "pop.wav"
    if not whoosh.exists():
        subprocess.run([ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "anoisesrc=d=0.32:c=pink:a=0.6",
                        "-af", "highpass=f=400,lowpass=f=5000,afade=t=in:d=0.18,afade=t=out:st=0.18:d=0.14",
                        "-ar", "44100", str(whoosh)], check=True)
    if not pop.exists():
        subprocess.run([ffmpeg, "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=880:d=0.09",
                        "-af", "afade=t=in:d=0.005,afade=t=out:st=0.02:d=0.07,volume=0.8",
                        "-ar", "44100", str(pop)], check=True)
    (folder / "LICENSE.txt").write_text(LICENSE, encoding="utf-8")
    return {"whoosh": whoosh, "pop": pop}


def sfx_times(shots: list[dict]) -> tuple[list[float], list[float]]:
    """(whoosh, pop) מתוך manifest["shots"]: whoosh בכל חיתוך בגוף, pop בתחילת ה-callout."""
    whoosh = [s["start"] for s in shots[1:] if s["kind"] not in ("card",) and not s.get("callout")]
    pop = [s["start"] for s in shots if s.get("callout")]
    return whoosh, pop


def mix_sfx(video: Path, out: Path, whoosh: list[float], pop: list[float], sfx: dict[str, Path],
            ffmpeg: str = "ffmpeg") -> Path:
    """האודיו של הריל + אפקטים (whoosh 35%, pop 60%), הווידאו מועתק כמו שהוא."""
    inputs, labels, parts = ["-i", str(video)], [], []
    n = 1
    for name, times, volume in (("whoosh", whoosh, 0.35), ("pop", pop, 0.6)):
        for t in times:
            inputs += ["-i", str(sfx[name])]
            ms = max(0, int(round((t - 0.08) * 1000)))   # מעט לפני החיתוך: ה-whoosh "מוביל" אליו
            parts.append(f"[{n}:a]adelay={ms}|{ms},volume={volume}[s{n}]")
            labels.append(f"[s{n}]")
            n += 1
    if not labels:
        video.replace(out) if video != out else None
        return out
    graph = ";".join(parts) + f";[0:a]{''.join(labels)}amix=inputs={len(labels) + 1}:normalize=0:duration=first," \
                              "alimiter=limit=0.95[a]"
    subprocess.run([ffmpeg, "-y", "-v", "error", *inputs, "-filter_complex", graph, "-map", "0:v", "-map", "[a]",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", str(out)], check=True)
    return out
