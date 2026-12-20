"""מדד הסנכרון פה-קול (src/avatar/mouth.py) ובחירת חלון עם פה שקט (src/avatar/eyes.py)."""

import math

from src.avatar import mouth
from src.avatar.eyes import Frame, best_window

FPS = 24


def test_sync_corr_follows_the_audio():
    env = [abs(math.sin(i / 3)) for i in range(48)]
    assert mouth.sync_corr([0.05 + 0.2 * e for e in env], env) > 0.95
    late = [0.05] * 2 + [0.05 + 0.2 * e for e in env[:-2]]          # הפה מאחר בשני פריימים
    assert mouth.sync_corr(late, env) > 0.95
    assert mouth.sync_corr(late, env, max_lag=0) < 0.9
    against = [0.25 - 0.2 * e for e in env]                          # פה נסגר כשיש קול
    assert mouth.sync_corr(against, env) < 0


def test_sync_corr_without_data_is_none():
    assert mouth.sync_corr([None] * 30, [0.1] * 30) is None
    assert mouth.sync_corr([0.1] * 30, [0.2] * 30) is None           # פה שלא זז - אין קורלציה
    assert mouth.sync_corr([0.1, 0.2], [0.1, 0.2]) is None           # קצר מדי


def test_motion_and_open_share():
    moves, opened = mouth.motion([0.0, 0.2, 0.0, 0.2, None])
    assert abs(moves - 0.2) < 1e-9 and opened == 0.5
    assert mouth.motion([None]) == (0.0, 0.0)


def _clip(still_from: float) -> list[Frame]:
    """4 שניות, עיניים פקוחות וזהות טובה; הפה זז עד still_from ואז סגור ושקט."""
    frames = []
    for n in range(4 * FPS):
        t = n / FPS
        m = (0.2 if n % 2 else 0.02) if t < still_from else 0.02
        frames.append(Frame(t, 0.28, 0.8, m))
    return frames


def test_best_window_prefers_still_mouth():
    w = best_window(_clip(still_from=1.8), FPS, 1.9, 4.0)
    assert w.ok and w.start >= 1.75 and w.mouth_motion < 0.01 and w.mouth_open == 0
    # בלי מדידת פה - כמו קודם: החלון המוקדם ביותר שעובר
    plain = [Frame(f.t, f.ear, f.identity) for f in _clip(still_from=1.8)]
    assert best_window(plain, FPS, 1.9, 4.0).start == 0.5


def test_eyes_still_beat_a_quiet_mouth():
    frames = _clip(still_from=1.8)
    for f in frames:
        if 2.4 <= f.t < 2.8:
            f.ear = 0.05                     # עיניים עצומות בחלק השקט
    w = best_window(frames, FPS, 1.9, 4.0)
    # החלונות השקטים (מ-1.8) מכילים את כל העצימה (0.4s) - נפסלים; נבחר חלון שעובר את כללי העיניים
    assert w.ok and w.start < 1.75 and w.closed_run <= 0.15
