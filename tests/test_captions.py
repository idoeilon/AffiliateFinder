"""בדיקות לאיכות הווידאו: כתוביות מילה-מילה, חיתוכים בקצב הקריינות, zoom/pan, קריינות mock."""

import shutil
import subprocess
from pathlib import Path

import pytest

from src.content.captions import (
    CAPTION_BAND, Chunk, build_captions, caption_timeline, chunk_words, layout, render_caption,
)
from src.content.video import (
    FPS, HIGHLIGHT, SAFE_BOTTOM, SAFE_TOP, SAFE_X, W, _font, paced_durations, render_overlay,
    scene_filter,
)
from src.voice.base import VoiceResult, Word, load_words
from src.voice.mock import MockVoice, mock_timings

ROOT = Path(__file__).resolve().parents[1]
FONT = ROOT / "assets" / "fonts" / "Heebo.ttf"
SCENES = [{"start_sec": 0, "end_sec": 2}, {"start_sec": 2, "end_sec": 7},
          {"start_sec": 7, "end_sec": 12}, {"start_sec": 12, "end_sec": 17}]
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg לא מותקן")


def words_every(n, step=0.5, length=0.4):
    return [Word(f"מילה{i}", round(i * step, 3), round(i * step + length, 3)) for i in range(n)]


# ---------- חיתוכים בקצב הקריינות ----------

def test_cuts_fall_in_gaps_between_words():
    words = mock_timings("מכירים את הספוג שנשאר רטוב בכיור כל ערב? יש מתקן קטן שמחזיק אותו יבש "
                         "ומסודר. נצמד לכיור בשנייה, לא תופס מקום, ונראה טוב. ורק עשרים וחמישה "
                         "שקלים. כל הפרטים בלינק.")
    durations = paced_durations(SCENES, words)
    assert len(durations) == 4 and all(d >= 1.0 for d in durations)
    edges, t = [], 0.0
    for d in durations[:-1]:
        t += d
        edges.append(t)
    for cut in edges:  # כל חיתוך בין סוף מילה לתחילת הבאה (לא באמצע מילה)
        assert not any(w.start + 1 / FPS < cut < w.end - 1 / FPS for w in words)
        assert abs(cut * FPS - round(cut * FPS)) < 0.05   # על פריים שלם (עיגול ל-3 ספרות)
    assert sum(durations) == pytest.approx(max(17.0, words[-1].end + 0.5), abs=1 / FPS)


def test_short_voice_keeps_script_length_and_long_voice_extends():
    short = paced_durations(SCENES, words_every(10))          # הקול נגמר ב-4.9
    assert sum(short) == pytest.approx(17.0, abs=0.01)
    assert sum(short[:-1]) <= 4.9 + 0.01                       # החיתוכים בתוך הדיבור
    long = paced_durations(SCENES, words_every(44))           # הקול נגמר ב-21.9
    assert sum(long) == pytest.approx(22.4, abs=1 / FPS)
    assert paced_durations(SCENES, []) == [2.0, 5.0, 5.0, 5.0]


def test_cuts_respect_min_scene_length():
    words = [Word("א", 0.0, 0.2), Word("ב", 0.25, 0.4), Word("ג", 2.6, 2.9)]
    durations = paced_durations(SCENES, words)
    assert all(d >= 1.0 - 1e-9 for d in durations)


# ---------- כתוביות ----------

def test_chunks_break_on_max_words_sentence_and_pause_without_orphans():
    words = mock_timings("מכירים את הספוג שנשאר רטוב בכיור כל ערב? יש מתקן")
    chunks = [" ".join(w.text for w in c.words) for c in chunk_words(words, FONT)]
    assert chunks == ["מכירים את הספוג", "שנשאר רטוב בכיור", "כל ערב?", "יש מתקן"]
    paused = [Word("אחת", 0, 0.3), Word("שתיים", 0.35, 0.6), Word("שלוש", 1.5, 1.8)]
    assert [len(c.words) for c in chunk_words(paused, FONT)] == [2, 1]


def test_layout_is_right_to_left_and_keeps_english_runs():
    font = _font(FONT, 76, "Black")
    placed = {i: x for i, _, x in layout(["סיר", "Air", "Fryer", "חדש"], font)}
    assert placed[0] > placed[1]                    # המילה הראשונה בצד ימין
    assert placed[1] < placed[2]                    # "Air Fryer" נשאר משמאל לימין
    assert placed[3] < placed[1]                    # המילה האחרונה הכי שמאלה


def _yellow_pixels(path):
    from PIL import Image
    with Image.open(path) as img:
        rgba = img.convert("RGBA")
        return sum(1 for r, g, b, a in rgba.get_flattened_data()
                   if a > 200 and abs(r - HIGHLIGHT[0]) < 20 and abs(g - HIGHLIGHT[1]) < 20 and b < 120)


def test_caption_png_highlights_active_word_inside_safe_zone(tmp_path):
    from PIL import Image
    chunk = Chunk([Word("מכירים", 0, 0.4), Word("את", 0.5, 0.6), Word("הספוג", 0.7, 1.1)])
    active = render_caption(chunk, 0, FONT, tmp_path / "a.png")
    plain = render_caption(chunk, None, FONT, tmp_path / "b.png")
    assert _yellow_pixels(active) > 200 and _yellow_pixels(plain) == 0
    with Image.open(active) as img:
        left, top, right, bottom = img.getchannel("A").getbbox()
    assert bottom <= SAFE_BOTTOM and top >= SAFE_BOTTOM - CAPTION_BAND
    assert left >= SAFE_X and right <= W - SAFE_X
    # המילה הראשונה (מימין) היא הצהובה
    with Image.open(active) as img:
        yellow_x = [x for (x, y) in ((i % W, i // W) for i, p in enumerate(img.get_flattened_data())
                                     if p[3] > 200 and p[0] > 230 and 190 < p[1] < 230 and p[2] < 120)]
    assert min(yellow_x) > W // 2


def test_long_word_shrinks_to_fit(tmp_path):
    from PIL import Image
    chunk = Chunk([Word("סופרקליפרג'יסטיקאקספיאלידושס" * 2, 0, 1)])
    with Image.open(render_caption(chunk, 0, FONT, tmp_path / "c.png")) as img:
        left, _, right, _ = img.getchannel("A").getbbox()
    assert left >= SAFE_X and right <= W - SAFE_X


def test_timeline_is_continuous_and_builds_ffconcat(tmp_path):
    words = mock_timings("שלום לכם. מה נשמע היום?")
    chunks = chunk_words(words, FONT)
    entries = caption_timeline(chunks, 5.0)
    assert entries[0][2] == 0.0 and entries[-1][3] == 5.0
    assert all(a[3] == pytest.approx(b[2]) for a, b in zip(entries, entries[1:]))
    assert {(c, w) for c, w, _, _ in entries if c is not None} == {(0, 0), (0, 1), (1, 0), (1, 1), (1, 2)}
    listing = build_captions(words, FONT, tmp_path / "caps", 5.0, offset=2.0)
    lines = listing.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "ffconcat version 1.0" and lines[1].endswith("blank.png'") and lines[2] == "duration 2.000"
    total = sum(float(line.split()[1]) for line in lines if line.startswith("duration"))
    assert total == pytest.approx(5.0, abs=0.01)
    assert build_captions([], FONT, tmp_path / "none", 5.0) is None


def test_overlay_with_caption_band_moves_text_to_top(tmp_path):
    from PIL import Image
    out = render_overlay("טקסט ארוך מאוד שצריך להישבר לכמה שורות לפני המחיר הגדול", FONT,
                         tmp_path / "o.png", price="₪1,250", caption_band=CAPTION_BAND)
    with Image.open(out) as img:
        alpha = img.getchannel("A")
        left, top, right, bottom = alpha.getbbox()
        band = alpha.crop((0, SAFE_BOTTOM - CAPTION_BAND, W, SAFE_BOTTOM)).getbbox()
    assert top == SAFE_TOP and bottom <= SAFE_BOTTOM - CAPTION_BAND
    assert band is None                                   # הפס של הכתוביות נשאר ריק
    assert left >= SAFE_X and right <= W - SAFE_X


def test_scene_filter_pans_images_in_both_directions():
    right, left, video = scene_filter(True, 5, pan=1), scene_filter(True, 5, pan=-1), scene_filter(False, 5)
    assert "x='(iw-ow)*(0.5+0.5*n/150)'" in right and "x='(iw-ow)*(0.5+-0.5*n/150)'" in left
    assert "n/150" not in video                           # סרטון מוצר: בלי zoom/pan
    assert "x='(iw-ow)/2'" in scene_filter(True, 5)


# ---------- קריינות mock וטעינת תזמונים ----------

def test_mock_timings_pause_after_punctuation_and_load_words(tmp_path):
    words = mock_timings("שלום. מה נשמע")
    assert words[1].start - words[0].end > 0.3 > words[2].start - words[1].end
    audio = tmp_path / "v.mp3"
    VoiceResult(audio, words, 10).save_words()
    assert load_words(audio) == words
    assert load_words(tmp_path / "missing.mp3") == []


@needs_ffmpeg
def test_mock_voice_creates_audio(tmp_path):
    result = MockVoice().synthesize("שלום לכם, מה נשמע?", tmp_path / "v.mp3")
    assert result.audio_path.exists() and result.characters == len("שלום לכם, מה נשמע?")
    assert [w.text for w in result.words] == ["שלום", "לכם,", "מה", "נשמע?"]


@needs_ffmpeg
def test_render_reel_with_word_captions(tmp_path):
    from PIL import Image
    from src.content.video import render_reel
    from tests.test_content import CFG, PROMPT, RATE, FakeClient, good_data, product, response
    from src.content.writer import write_draft
    voice = MockVoice().synthesize("מכירים את זה? מתקן קטן לספוג.", tmp_path / "v.mp3")
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 1, "on_screen_text": "מכירים?", "media": "image_1"},
                    {"start_sec": 1, "end_sec": 2, "on_screen_text": "הלינק בביו", "media": "image_1"}]
    out = render_reel(draft, tmp_path / "reel.mp4", FONT, voice=voice.audio_path,
                      voice_seconds=voice.duration, words=voice.words)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,pix_fmt:format=duration", "-of", "default=nw=1", str(out)],
                           capture_output=True, text=True).stdout
    assert "codec_type=audio" in probe and "pix_fmt=yuv420p" in probe
    assert float(probe.split("duration=")[1].split()[0]) == pytest.approx(voice.duration + 0.5, abs=0.15)
    frame = tmp_path / "f.png"
    word = voice.words[0]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-ss", f"{(word.start + word.end) / 2:.2f}",
                    "-i", str(out), "-frames:v", "1", str(frame)], check=True)
    with Image.open(frame) as img:
        band = img.convert("RGB").crop((SAFE_X, SAFE_BOTTOM - CAPTION_BAND, W - SAFE_X, SAFE_BOTTOM))
        yellow = sum(1 for r, g, b in band.get_flattened_data() if r > 220 and 180 < g < 235 and b < 120)
    assert yellow > 200                                   # המילה הראשונה מודגשת בצהוב


def test_render_videos_passes_saved_words(tmp_path, monkeypatch):
    from src.content import runner, video
    from tests.test_approval import a_draft
    audio = tmp_path / "voice.mp3"
    audio.write_bytes(b"ID3")
    VoiceResult(audio, [Word("שלום", 0, 0.5)], 4).save_words()
    draft = a_draft("w1")
    draft.voice_path, draft.voice_seconds = str(audio), 0.5
    seen = {}
    monkeypatch.setattr(video, "render_reel", lambda d, out, *a, **kw: seen.update(kw) or out)
    runner.render_videos([draft], {**runner.CONTENT_DEFAULTS, "music_dir": ""}, tmp_path, at_noon())
    assert seen["words"] == [Word("שלום", 0, 0.5)] and seen["captions"] is True


def at_noon():
    from datetime import datetime
    return datetime(2026, 12, 14, 12, 0)


def test_chunks_follow_phrases_not_word_count():
    text = "ארגונית נשלפת עם שתי קומות, למטבח או לאמבטיה. יותר מששת אלפים הזמנות בחודש, ורק שמונים שקלים."
    chunks = [" ".join(w.text for w in c.words) for c in chunk_words(mock_timings(text), FONT, max_words=3)]
    assert not any(c.split()[-1] in ("עם", "ורק", "או") for c in chunks)     # לא נגמר במילת קישור
    assert "יותר מששת אלפים הזמנות בחודש," in chunks                     # צירוף מספר שלם, פסיק סוגר
    assert "ורק שמונים שקלים." in chunks
    assert any(c.startswith("עם ") for c in chunks) and any(c.startswith("ורק ") for c in chunks)


def test_scene_filter_fills_screen_without_blurred_background():
    for f in (scene_filter(True, 5), scene_filter(False, 5), scene_filter(True, 5, focus=0.3)):
        assert "boxblur" not in f and "force_original_aspect_ratio=increase" in f
    assert "x='(iw-ow)*0.300'" in scene_filter(True, 5, focus=0.3)


# ---------- צירופים בכתוביות: 3 התסריטים מריצת ה-lab 20261218-231104 ----------

LAB_WORDS = ROOT / "tests" / "fixtures" / "lab_20261218_words.json"


def lab_scripts() -> dict[str, list[Word]]:
    import json
    data = json.loads(LAB_WORDS.read_text(encoding="utf-8"))
    return {pid: [Word(t, s, e) for t, s, e in rows] for pid, rows in data.items()}


@pytest.mark.parametrize("pid", ["1005009719153353", "1005008248127286", "1005006648722487"])
def test_lab_scripts_captions_keep_number_phrases_whole(pid):
    from src.content.captions import caption_problems, completes
    chunks = chunk_words(lab_scripts()[pid], FONT)
    texts = [" ".join(w.text for w in c.words) for c in chunks]
    assert caption_problems(chunks) == [], texts
    for c in texts:                       # אף כתובית לא מתחילה במילה שמשלימה את הקודמת
        assert c.split()[0].strip(".,") not in ("שקלים", "הזמנות", "בחודש", "אלף", "אלפים", "ותשעה",
                                                "ושניים", "ושמונה", "דרגות")
    price = next(c for c in texts if "שקלים" in c)
    assert price.startswith("ורק ")       # "ורק <מספר> שקלים." - כתובית אחת
    orders = next(c for c in texts if "הזמנות" in c)
    assert orders.startswith("יותר מ") and orders.endswith("בחודש,")
    assert all(not completes(a.words[-1].text, b.words[0].text) for a, b in zip(chunks, chunks[1:]))


def test_caption_problems_flag_split_number_and_unit():
    from src.content.captions import Chunk, caption_problems
    w = mock_timings("ורק עשרים ותשעה שקלים. יותר מעשר אלף הזמנות בחודש")
    bad = [Chunk(w[:2]), Chunk(w[2:4]), Chunk(w[4:7]), Chunk(w[7:])]   # "ורק עשרים | ותשעה שקלים." ...
    problems = caption_problems(bad)
    assert len(problems) == 2 and "ותשעה" in problems[0] and "הזמנות" in problems[1]


def test_long_number_phrase_caption_wraps_to_two_lines(tmp_path):
    from PIL import Image

    from src.content.captions import Chunk, caption_lines, render_caption
    texts = "יותר מחמש עשרה אלף הזמנות בחודש,".split()
    font, lines = caption_lines(texts, FONT)
    assert len(lines) == 2 and font.size == 76 and sorted(sum(lines, [])) == list(range(len(texts)))
    short, one = caption_lines("ספוג רטוב".split(), FONT)
    assert one == [[0, 1]]
    out = render_caption(Chunk(mock_timings(" ".join(texts))), 2, FONT, tmp_path / "c.png")
    box = Image.open(out).getchannel("A").getbbox()
    assert box[2] - box[0] <= W and box[3] - box[1] > 2 * 76     # שתי שורות באותה קופסה
