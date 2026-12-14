"""TikTok בטלגרם (tiktok_interactive): שם החשבון, פרטיות בלי ברירת מחדל, אפשרויות כבויות,
תוכן ממותג, שורת הסכמה ובדיקת אורך לפי creator_info."""

import json
import shutil
import subprocess

import pytest

from src.publish import queue, tiktok, tiktok_flow
from tests.test_approval import callback
from tests.test_tiktok import FakeTikTok, published_bot, publisher

CREATOR = {"creator_nickname": "נועה מהמטבח", "creator_username": "noa.kitchen",
           "privacy_level_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
           "duet_disabled": True, "max_video_post_duration_sec": 600}


class CreatorTikTok(FakeTikTok):
    def __init__(self, creator=None, **kw):
        super().__init__(**kw)
        self.creator = creator or CREATOR

    def post(self, url, headers=None, timeout=None, data=None, json=None):
        if url.endswith("creator_info/query/"):
            self.calls.append({"method": "POST", "url": url, "json": json})
            return self._resp({"data": self.creator, "error": {"code": "ok"}})
        return super().post(url, headers, timeout, data, json)


def interactive_bot(tmp_path, creator=None):
    session = CreatorTikTok(creator)
    db, draft_id, tg, bot = published_bot(tmp_path, publisher(session))
    bot.tiktok_cfg = {**tiktok.DEFAULTS, "interactive": True}
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x" * 100)
    with queue._connect(db) as conn:
        conn.execute("UPDATE drafts SET video_path = ? WHERE id = ?", (str(video), draft_id))
    bot.publish_due()
    return db, draft_id, tg, bot, session


def press(bot, draft_id, action, n=[10]):
    n[0] += 1
    bot.handle_update(callback(draft_id, action, update_id=n[0]))
    return bot.sender.session.of("answerCallbackQuery")[-1].get("text", "")


def init_calls(session):
    return [c for c in session.calls if c["url"].endswith("video/init/")]


def test_settings_message_instead_of_publishing(tmp_path):
    db, draft_id, tg, bot, session = interactive_bot(tmp_path)
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["tt_status"] == "awaiting"
    assert not init_calls(session)
    msg = next(m for m in tg.of("sendMessage") if "TikTok · הגדרות" in m["text"])
    assert "נועה מהמטבח (@noa.kitchen)" in msg["text"]
    assert "לא נבחרה (חובה)" in msg["text"]
    assert "Music Usage Confirmation" in msg["text"] and "Branded Content Policy" not in msg["text"]
    labels = [b["text"] for row_ in json.loads(msg["reply_markup"])["inline_keyboard"] for b in row_]
    assert "🌍 כולם" in labels and "🔒 רק אני" in labels                  # בלי ✔️ - אין ברירת מחדל
    assert "⬜ 💬 תגובות" in labels and not any("דואט" in x for x in labels)   # דואט חסום בחשבון
    assert bot.publish_tiktok(row, {}) == ""                                  # לא נשלח פעמיים


def test_choose_and_publish_with_choices(tmp_path):
    db, draft_id, tg, bot, session = interactive_bot(tmp_path)
    assert press(bot, draft_id, "ttgo") == "קודם לבחור רמת פרטיות"
    assert not init_calls(session)
    assert press(bot, draft_id, "ttp0") == "🌍 כולם"
    assert press(bot, draft_id, "ttc") == "💬 תגובות: מותר"
    assert press(bot, draft_id, "ttd") == "החשבון לא מאפשר"   # דואט חסום בחשבון
    assert press(bot, draft_id, "ttb") == "תוכן ממותג: דלוק"
    edited = tg.of("editMessageText")[-1]["text"]
    assert "Paid partnership" in edited and "Branded Content Policy" in edited
    assert press(bot, draft_id, "ttgo") == "📤 נשלח ל-TikTok"
    post = init_calls(session)[0]["json"]["post_info"]
    assert post["privacy_level"] == "PUBLIC_TO_EVERYONE"
    assert (post["disable_comment"], post["disable_duet"], post["disable_stitch"]) == (False, True, True)
    assert post["brand_content_toggle"] is True and post["is_aigc"] is True
    assert queue.get_draft(db, draft_id)["tt_status"] == "published"
    assert tiktok_flow.load(db, draft_id) is None
    assert press(bot, draft_id, "ttgo") == "כבר טופל"


def test_branded_cannot_be_private_and_skip(tmp_path):
    db, draft_id, tg, bot, session = interactive_bot(tmp_path)
    press(bot, draft_id, "ttp2")
    press(bot, draft_id, "ttb")
    assert press(bot, draft_id, "ttgo") == "תוכן ממותג לא יכול להיות פרטי"
    assert press(bot, draft_id, "ttno") == "⏭️ דולג"
    assert queue.get_draft(db, draft_id)["tt_status"] == "skipped" and not init_calls(session)


def test_choice_validation_in_publisher():
    pub = publisher(CreatorTikTok())
    with pytest.raises(tiktok.TikTokError, match="פרטיות"):
        pub.post_info_choice("x", CREATOR, {"privacy": ""})
    with pytest.raises(tiktok.TikTokError, match="לא מותר"):
        pub.post_info_choice("x", CREATOR, {"privacy": "FOLLOWER_OF_CREATOR"})


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="אין ffmpeg")
def test_video_longer_than_creator_limit(tmp_path):
    video = tmp_path / "long.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=3",
                    str(video)], check=True)
    with pytest.raises(tiktok.TikTokError, match="ארוך מהמותר"):
        tiktok.check_duration(video, {"max_video_post_duration_sec": 2})
    tiktok.check_duration(video, {"max_video_post_duration_sec": 10})
    tiktok.check_duration(video, {})                               # בלי מגבלה ידועה - לא חוסמים
    session = CreatorTikTok({**CREATOR, "max_video_post_duration_sec": 2})
    with pytest.raises(tiktok.TikTokError, match="ארוך מהמותר"):
        publisher(session).publish(video, "x")                     # גם בלי interactive
    assert not init_calls(session)


def test_interactive_long_video_fails_before_asking(tmp_path, monkeypatch):
    monkeypatch.setattr(tiktok, "video_seconds", lambda path: 900.0)
    db, draft_id, tg, bot, session = interactive_bot(tmp_path)
    row = queue.get_draft(db, draft_id)
    assert row["tt_status"] == "failed" and "ארוך מהמותר" in row["tt_error"]
    assert not any("TikTok · הגדרות" in m["text"] for m in tg.of("sendMessage"))


def test_interactive_off_by_default():
    assert tiktok.tiktok_settings({})["interactive"] is False
    assert tiktok.tiktok_settings({}, {"tiktok_interactive": True})["interactive"] is True
