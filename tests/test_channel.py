"""ערוץ הטלגרם והעתקה לוואטסאפ: הפניה בפוסטים, פרסום לערוץ אחרי Meta, והגדרות (ריק = כלום)."""

import json

import pytest

from src.content.writer import IG_CAPTION_LIMIT, instagram_reel_caption
from src.core.features import FEATURES
from src.publish import channel, queue
from tests.test_instagram import FakeBothPublisher, setup

URL = "https://t.me/shoppingtime_il"
LINE = "דילים יומיים בטלגרם 👈 @shoppingtime_il"
CFG = {"url": URL, "id": "@shoppingtime_il", "enabled": True, "whatsapp_copy": True}
DATA = {"source": "aliexpress", "short_name": "מתקן לספוג",
        "affiliate_url": "https://s.click.aliexpress.com/e/_abc",
        "reel_caption": "הספוג תמיד נופל לכיור? 🙋‍♀️\nמתקן קטן שעושה סדר.\n\n🔗 הלינק בביו\n\n#מטבח #kitchen\n"
                        "#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI"}


class FakeSender:
    def __init__(self, fail=None):
        self.videos, self.texts, self.blocks, self.fail = [], [], [], fail

    def send_video(self, path, caption):
        if self.fail:
            raise RuntimeError(self.fail)
        self.videos.append((path, caption))

    def send_text(self, text, *a, **k):
        if self.fail:
            raise RuntimeError(self.fail)
        self.texts.append(text)

    def send_block(self, title, text):
        self.blocks.append((title, text))


# ---------- הגדרות ----------

def test_settings_defaults_and_addon_options_override(tmp_path):
    config = {"telegram_channel": {"url": URL, "id": "@shoppingtime_il"}}
    cfg = channel.channel_settings(config, {})
    assert cfg == {"url": URL, "id": "@shoppingtime_il", "enabled": False, "whatsapp_copy": False,
                   "caption_line_enabled": True, "caption_line": LINE}
    cleared = channel.channel_settings(config, {"telegram_channel_url": "", "telegram_channel_id": " ",
                                                "telegram_channel_enabled": True})
    assert cleared["url"] == "" and cleared["id"] == "" and cleared["enabled"] is True


def test_settings_yaml_addon_options_and_features_exist():
    import yaml
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    settings = yaml.safe_load((root / "settings.yaml").read_text(encoding="utf-8"))["telegram_channel"]
    assert settings["url"] == URL and settings["id"] == "@shoppingtime_il"
    assert settings["enabled"] is False and settings["whatsapp_copy"] is False
    addon = yaml.safe_load((root / "addon/config.yaml").read_text(encoding="utf-8"))
    assert addon["options"]["telegram_channel_url"] == URL
    assert addon["options"]["telegram_channel_id"] == "@shoppingtime_il"
    assert addon["options"]["telegram_channel_enabled"] is False and addon["options"]["whatsapp_copy_enabled"] is False
    for name in ("telegram_channel", "whatsapp_copy"):
        assert FEATURES[name][0] in addon["schema"]


# ---------- הפניה לערוץ בפוסטים ----------

def test_facebook_comment_line_right_after_product_link():
    comment = "👈 לפרטים ולהזמנה: https://s.click.aliexpress.com/e/_abc\n#פרסומת | קישור שותפים AliExpress"
    lines = channel.facebook_comment(comment, URL).split("\n")
    assert lines[1] == f"📢 כל המציאות בערוץ הטלגרם: {URL}"
    assert lines[0].endswith("_abc") and lines[2].startswith("#פרסומת")
    assert channel.facebook_comment(channel.facebook_comment(comment, URL), URL).count(URL) == 1
    assert channel.facebook_comment(comment, "") == comment


def test_instagram_caption_line_after_bio_and_kept_when_trimmed():
    caption = instagram_reel_caption(DATA, URL)
    assert "🔗 הלינק בביו\n📢 ערוץ טלגרם – הלינק בביו" in caption
    assert instagram_reel_caption(DATA, "") == instagram_reel_caption(DATA)
    assert "ערוץ טלגרם" not in instagram_reel_caption(DATA)
    long = dict(DATA, reel_caption="א" * 3000 + "\n\n🔗 הלינק בביו\n\n#מטבח")
    trimmed = instagram_reel_caption(long, URL)
    assert len(trimmed) <= IG_CAPTION_LIMIT and "📢 ערוץ טלגרם – הלינק בביו" in trimmed and "דמות AI" in trimmed


# ---------- הטקסטים לערוץ ולוואטסאפ ----------

def test_channel_text_short_caption_link_and_disclosure():
    text = channel.channel_text(DATA)
    assert text.startswith("הספוג תמיד נופל לכיור?")
    assert "👈 לפרטים ולהזמנה: https://s.click.aliexpress.com/e/_abc" in text
    assert text.endswith("נועה היא דמות AI") and "#מטבח" not in text and "הלינק בביו" not in text
    huge = channel.channel_text(dict(DATA, reel_caption="ב" * 5000))
    assert len(huge) <= channel.CAPTION_LIMIT and "_abc" in huge and "דמות AI" in huge


def test_whatsapp_text_ready_to_copy():
    text = channel.whatsapp_text(DATA, URL)
    assert text.startswith("*מתקן לספוג*\n\n")
    assert "👈 https://s.click.aliexpress.com/e/_abc" in text and f"📢 כל המציאות גם בטלגרם: {URL}" in text
    assert text.endswith("דמות AI")
    assert "בטלגרם" not in channel.whatsapp_text(DATA, "")


# ---------- אחרי פרסום ----------

def test_share_posts_video_once_and_whatsapp_copy(tmp_path):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    db, ch, me, notes = tmp_path / "db.sqlite", FakeSender(), FakeSender(), []
    row = {"id": 7, "video_path": str(video)}
    assert channel.share_after_publish(row, DATA, CFG, db, notes.append, ch, me) == ["channel", "whatsapp"]
    assert ch.videos == [(str(video), channel.channel_text(DATA))]
    assert me.blocks[0][0] == "📲 להעתקה לערוץ הוואטסאפ" and "*מתקן לספוג*" in me.blocks[0][1]
    # פרסום חוזר (ניסיון חוזר לפלטפורמה שנכשלה): לא שולחים שוב
    assert channel.share_after_publish(row, DATA, CFG, db, notes.append, ch, me) == []
    assert len(ch.videos) == 1 and len(me.blocks) == 1 and notes == []


@pytest.mark.parametrize("cfg", [dict(CFG, enabled=False, whatsapp_copy=False), dict(CFG, id="", whatsapp_copy=False)])
def test_share_off_or_without_channel_id_does_nothing(tmp_path, cfg):
    ch, me = FakeSender(), FakeSender()
    assert channel.share_after_publish({"id": 1}, DATA, cfg, tmp_path / "db", print, ch, me) == []
    assert ch.videos == ch.texts == me.blocks == []


def test_share_failure_is_reported_and_retried_next_time(tmp_path):
    db, notes = tmp_path / "db.sqlite", []
    bad = FakeSender(fail="Bad Request: chat not found")
    cfg = dict(CFG, whatsapp_copy=False)
    assert channel.share_after_publish({"id": 3}, DATA, cfg, db, notes.append, bad) == []
    assert "ערוץ הטלגרם נכשל" in notes[0] and "chat not found" in notes[0]
    ok = FakeSender()
    assert channel.share_after_publish({"id": 3}, DATA, cfg, db, notes.append, ok) == ["channel"]
    assert ok.texts and "_abc" in ok.texts[0]    # בלי קובץ וידאו: טקסט


# ---------- בבוט: אחרי הצלחה ב-Meta ----------

def test_bot_publish_adds_channel_lines_and_posts_after_meta(tmp_path):
    pub = FakeBothPublisher()
    db, draft_id, session, bot = setup(tmp_path, pub)
    ch = FakeSender()
    bot.channel_cfg, bot.channel_sender = dict(CFG), ch
    assert bot.publish_due() == 1
    comment = pub.calls[0][2]
    assert f"📢 כל המציאות בערוץ הטלגרם: {URL}" in comment
    assert comment.index("http") < comment.index("📢") < comment.index("#פרסומת")
    assert "📢 ערוץ טלגרם – הלינק בביו" in pub.ig_calls[0][1]
    assert len(ch.texts) == 1 and "דמות AI" in ch.texts[0]          # reel.mp4 לא קיים: טקסט
    texts = [c.get("text", "") for c in session.of("sendMessage")]
    assert any("להעתקה לערוץ הוואטסאפ" in t for t in texts)


def test_bot_meta_failure_sends_nothing_to_channel(tmp_path):
    pub = FakeBothPublisher(fail="boom", ig_fail="boom")
    db, draft_id, session, bot = setup(tmp_path, pub)
    ch = FakeSender()
    bot.channel_cfg, bot.channel_sender = dict(CFG), ch
    bot.publish_due()
    assert queue.get_draft(db, draft_id)["status"] == "failed"
    assert ch.texts == ch.videos == []
    assert not any("וואטסאפ" in c.get("text", "") for c in session.of("sendMessage"))


def test_bot_without_channel_url_leaves_posts_unchanged(tmp_path):
    pub = FakeBothPublisher()
    db, draft_id, session, bot = setup(tmp_path, pub)
    bot.channel_cfg = channel.channel_settings({}, {"telegram_channel_url": ""})
    bot.publish_due()
    data = json.loads(queue.get_draft(db, draft_id)["data"])
    assert pub.calls[0][2] == data["facebook_first_comment"]
    assert "ערוץ טלגרם" not in pub.ig_calls[0][1]


# ---------- השורה האחרונה בכל כיתוב ----------

def published_captions(tmp_path, cfg):
    pub = FakeBothPublisher()
    db, draft_id, _, bot = setup(tmp_path, pub)
    bot.channel_cfg = cfg
    assert bot.publish_due() == 1
    return pub.calls[0][1], pub.ig_calls[0][1], json.loads(queue.get_draft(db, draft_id)["data"])


def test_facebook_and_instagram_captions_end_with_channel_line(tmp_path):
    import yaml
    from pathlib import Path
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    fb, ig, data = published_captions(tmp_path, channel.channel_settings(config, {}))
    for caption in (fb, ig):
        assert caption.split("\n")[-1] == LINE and caption.count(LINE) == 1
        assert "#פרסומת" in caption and "דמות AI" in caption
    assert fb == f"{data['facebook_post']}\n\n{LINE}"


def test_channel_line_text_is_configurable(tmp_path):
    config = {"telegram_channel": {"url": URL, "caption_line": "בואו לערוץ @other"}}
    fb, ig, _ = published_captions(tmp_path, channel.channel_settings(config, {}))
    assert fb.endswith("\nבואו לערוץ @other") and ig.endswith("\nבואו לערוץ @other")


@pytest.mark.parametrize("section, options", [
    ({"url": URL, "caption_line_enabled": False}, {}),
    ({"url": URL}, {"telegram_caption_line_enabled": False}),
    ({"url": URL, "caption_line": ""}, {}),
    ({"url": URL}, {"telegram_channel_url": ""}),
])
def test_channel_line_off(tmp_path, section, options):
    fb, ig, data = published_captions(tmp_path, channel.channel_settings({"telegram_channel": section}, options))
    assert fb == data["facebook_post"] and "דילים יומיים" not in ig


def test_channel_line_survives_instagram_trim_and_is_not_doubled():
    long = dict(DATA, reel_caption="א" * 3000 + "\n\n🔗 הלינק בביו\n\n#מטבח")
    caption = instagram_reel_caption(long, URL, LINE)
    assert len(caption) <= IG_CAPTION_LIMIT and caption.endswith(f"\n{LINE}")
    assert "דמות AI" in caption and "הלינק בביו" in caption
    assert channel.end_with_line(caption, LINE) == caption


def test_channel_line_addon_option():
    import yaml
    from pathlib import Path
    addon = yaml.safe_load(Path("addon/config.yaml").read_text(encoding="utf-8"))
    assert addon["options"]["telegram_caption_line_enabled"] is True
    assert addon["schema"]["telegram_caption_line_enabled"] == "bool"
