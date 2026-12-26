"""בחירת חלון בלי עיניים עצומות לקליפ מדבר (src/avatar/eyes.py)."""

from src.avatar.eyes import CLOSED_EAR, Frame, best_window, ear, judge

FPS = 24.0


def clip(closed_at=(), identity=0.8, seconds=4.0):
    """קליפ מדומה: EAR 0.28 (פקוחות), 0.05 בפריימים שב-closed_at (טווחי שניות)."""
    frames = []
    for n in range(int(seconds * FPS)):
        t = n / FPS
        shut = any(a <= t < b for a, b in closed_at)
        frames.append(Frame(t, 0.05 if shut else 0.28, identity))
    return frames


def test_ear_open_vs_closed():
    open_eye = [(0, 0), (1, -0.45), (2, -0.45), (3, 0), (2, 0.45), (1, 0.45)]
    shut_eye = [(0, 0), (1, -0.03), (2, -0.03), (3, 0), (2, 0.03), (1, 0.03)]
    assert ear(open_eye) > CLOSED_EAR > ear(shut_eye)


def test_window_skips_start_and_avoids_long_sigh():
    # "אנחה" עם עיניים עצומות ב-0.5-1.5s: החלון הנבחר מתחיל אחריה
    w = best_window(clip(closed_at=[(0.5, 1.5)]), FPS, 1.95, 4.0)
    assert w.ok and w.start >= 1.5 - 1e-6 and w.closed_share == 0


def test_first_half_second_never_used():
    w = best_window(clip(), FPS, 1.95, 4.0)
    assert w.start >= 0.5 - 1e-6


def test_short_blink_ok_long_closure_rejected():
    blink = judge(clip(closed_at=[(1.0, 1.125)]), FPS, 0.5, 2.45)       # 3 פריימים = 0.125s
    assert blink.ok
    long = judge(clip(closed_at=[(1.0, 1.25)]), FPS, 0.5, 2.45)        # 6 פריימים = 0.25s
    assert not long.ok and "ברצף" in long.reasons[0]


def test_too_many_closed_frames_rejected():
    blinks = [(t, t + 0.125) for t in (0.8, 1.2, 1.6, 2.0)]            # 4 מצמוצים קצרים, ~25%
    w = judge(clip(closed_at=blinks), FPS, 0.5, 2.45)
    assert not w.ok and any("מהפריימים" in r for r in w.reasons)


def test_low_identity_rejected_but_best_window_still_returned():
    w = best_window(clip(identity=0.7), FPS, 1.95, 4.0)
    assert w is not None and not w.ok and "זהות" in w.reasons[-1]


def test_clip_too_short_for_hook():
    assert best_window(clip(seconds=2.0), FPS, 1.95, 2.0) is None
