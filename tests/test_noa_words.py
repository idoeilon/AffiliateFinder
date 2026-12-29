"""רק מילים תקניות בעברית: הרשימה הנעולה (noa_words.yaml), הבדיקה בקוד, והסימון של העורך. הכול mock."""

import pytest

from src.content import editor
from src.content.writer import write_draft
from src.core import noa_words
from tests.test_content import CFG, PROMPT, RATE, FakeClient, good_data, product, response
from tests.test_editor import EDITOR_PROMPT, run_edit, verdict

MADE_UP = "להזנגף"      # לא ברשימה הנעולה - רק העורך יכול לתפוס


def with_word(word, field="reel_caption"):
    data = good_data()
    data[field] += f" {word}"
    return data


# ---------- הקובץ הנעול ----------

@pytest.fixture
def words_copy(tmp_path, monkeypatch):
    path = tmp_path / "noa_words.yaml"
    path.write_bytes(noa_words.WORDS_FILE.read_bytes())
    monkeypatch.setattr(noa_words, "WORDS_FILE", path)
    noa_words._load.cache_clear()
    yield path
    noa_words._load.cache_clear()


def test_list_is_locked_and_starts_with_the_three_words():
    assert noa_words.problems() == []
    assert [r["word"] for r in noa_words.banned_words()][:3] == ["להקריס", "לקרספס", "לסקרב"]
    assert all(r["instead"] for r in noa_words.banned_words())


def test_change_without_relock_fails(words_copy):
    words_copy.write_text(words_copy.read_text(encoding="utf-8").replace("word: לסקרב", "word: לשפשף"),
                          encoding="utf-8")
    noa_words._load.cache_clear()
    assert noa_words.problems()
    noa_words.relock()
    assert noa_words.problems() == [] and "# scrub" in words_copy.read_text(encoding="utf-8")


def test_prompt_tells_noa_about_every_banned_word():
    assert "רק מילים אמיתיות בעברית" in PROMPT
    assert [r["word"] for r in noa_words.banned_words() if r["word"] not in PROMPT] == []
    assert "non_standard_words" in EDITOR_PROMPT


# ---------- הבדיקה בקוד ----------

@pytest.mark.parametrize("text", ["רוצים להקריס ירקות?", "סיר שמקריס הכול", "כשלהקריס זה קל",
                                  "#להקריס_ירקות", "לְהַקְרִיס", "לקרספס!", "לסקרב את הכיור", "מברשת שמסקרבת"])
def test_banned_words_found(text):
    assert len(noa_words.find_banned(text)) == 1


@pytest.mark.parametrize("text", ["להשחים, ויוצא פריך", "לשפשף ולקרצף", "המדף קרס", "קריספי", "סקר בקרב הקונים", ""])
def test_standard_words_pass(text):
    assert noa_words.find_banned(text) == []


@pytest.mark.parametrize("field", ["facebook_post", "instagram_caption", "reel_caption", "voiceover", "short_name"])
def test_writer_rewrites_a_banned_word_in_every_text(field):
    client = FakeClient(response(with_word("להקריס", field)), response(good_data()))
    draft = write_draft(client, product(), RATE, PROMPT, CFG)
    assert not draft.warnings and len(client.calls) == 2
    sent = client.calls[1]["messages"][0]["content"]
    assert f'{field}: "להקריס"' in sent and "להשחים / יוצא פריך" in sent


def test_banned_word_in_hooks_scenes_and_hashtags():
    data = good_data()
    data["alt_hook"]["text"] = "רוצים להקריס?"
    data["reel_scenes"][1]["on_screen_text"] = "לסקרב בקלות"
    data["instagram_hashtags"][0] = "#לקרספס"
    client = FakeClient(response(data), response(good_data()))
    write_draft(client, product(), RATE, PROMPT, CFG)
    sent = client.calls[1]["messages"][0]["content"]
    for part in ('alt_hook: "להקריס"', 'reel_scenes: "לסקרב"', 'instagram_hashtags: "לקרספס"'):
        assert part in sent


# ---------- העורך ----------

def flag(word, instead="להשחים"):
    return {"non_standard_words": [{"word": word, "instead": instead}]}


def test_editor_schema_requires_the_check():
    client = FakeClient(response(good_data()), verdict(8))
    run_edit(client)
    schema = client.calls[1]["output_config"]["format"]["schema"]
    assert "non_standard_words" in schema["properties"] and "non_standard_words" in schema["required"]


def test_flagged_word_forces_rewrite_even_with_high_score():
    client = FakeClient(response(with_word(MADE_UP)), verdict(9, **flag(MADE_UP)),
                        response(good_data()), verdict(8))
    draft = run_edit(client)
    assert draft.editor_rewritten and draft.editor_score == 8 and MADE_UP not in draft.reel_caption
    sent = client.calls[2]["messages"][0]["content"]
    assert f'"{MADE_UP}" היא לא מילה תקנית' in sent and "להשחים" in sent
    assert len(client.calls) == 4


def test_word_that_survives_the_rewrite_blocks_auto_publish():
    bad = with_word(MADE_UP)
    client = FakeClient(response(bad), verdict(9, **flag(MADE_UP)), response(bad), verdict(9, **flag(MADE_UP)))
    draft = run_edit(client)
    assert draft.editor_score == 4 and draft.editor_scores["noa_rules"] == 4      # מתחת ל-auto_min_score
    assert MADE_UP in draft.editor_reason


@pytest.mark.parametrize("word", ["להזנגף", "crispy", "", "איירפרייר", "ספו"])
def test_editor_false_flags_are_ignored(word):
    """מילה שלא בטיוטה, באנגלית, מהמילון של נועה, או חלק ממילה - לא גוררת שכתוב."""
    client = FakeClient(response(with_word("איירפרייר crispy")), verdict(8, **flag(word)))
    draft = run_edit(client)
    assert draft.editor_score == 8 and len(client.calls) == 2


def test_malformed_flags_do_not_break_the_review():
    client = FakeClient(response(good_data()), verdict(8, non_standard_words=["x", None]))
    assert run_edit(client).editor_score == 8
    assert editor.flagged_words(None, run_edit(FakeClient(response(good_data()), verdict(8)))) == []
