"""בדיקות לפרסום Reel באינסטגרם ולפרסום מקביל פייסבוק+אינסטגרם - בלי רשת (mock)."""

import json
from types import SimpleNamespace

import pytest
import requests

from src.content.writer import instagram_reel_caption
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.publish import queue
from src.publish.meta import MetaError, MetaPublisher
from tests.test_approval import SETTINGS, FakeBotSession, a_draft, at, callback
from tests.test_meta import TOKEN, FakeGraph, FakePublisher

IG = "IG1"
UPLOAD_URI = "https://rupload.facebook.com/ig-api-upload/v21.0/CONT1"


class FakeIGGraph(FakeGraph):
    """Graph מזויף שמכיר גם את נקודות הקצה של אינסטגרם."""

    def __init__(self, ig_statuses=("IN_PROGRESS", "IN_PROGRESS", "FINISHED"), reject_ai_label=False,
                 fail_ig=None, **kw):
        super().__init__(**kw)
        self.ig_statuses = list(ig_statuses)
        self.reject_ai_label = reject_ai_label
        self.fail_ig = fail_ig

    def request(self, method, url, headers=None, timeout=None, params=None, data=None):
        path = url.replace("https://graph.facebook.com/", "")
        if path == f"{IG}/media" or path == f"{IG}/media_publish" or path.startswith("CONT1") \
                or path == "M1" or url.startswith(UPLOAD_URI):
            body = data if isinstance(data, dict) else ("<file>" if data is not None else None)
            self.calls.append({"method": method, "path": path, "headers": headers, "params": params,
                               "data": body})
            if self.fail_ig and path == f"{IG}/media":
                return self._resp({"error": {"type": "OAuthException", "code": 10,
                                             "message": self.fail_ig}})
            if path == f"{IG}/media":
                if self.reject_ai_label and "is_ai_generated" in body:
                    return self._resp({"error": {"type": "OAuthException", "code": 100,
                                                 "message": "(#100) Param is_ai_generated is not valid"}})
                return self._resp({"id": "CONT1", "uri": UPLOAD_URI})
            if url.startswith(UPLOAD_URI):
                return self._resp({"success": True, "message": "Upload successful."})
            if path.startswith("CONT1"):
                status = self.ig_statuses.pop(0) if len(self.ig_statuses) > 1 else self.ig_statuses[0]
                return self._resp({"status_code": status, "status": f"{status}: details", "id": "CONT1"})
            if path == f"{IG}/media_publish":
                return self._resp({"id": "M1"})
            if path == "M1":
                return self._resp({"permalink": "https://www.instagram.com/reel/ABC/"})
        return super().request(method, url, headers, timeout, params, data)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"\x00" * 2048)
    return path


def ig_publisher(graph, **kw):
    return MetaPublisher(TOKEN, "PAGE1", session=graph, sleep=lambda s: None, ig_user_id=IG, **kw)


# ---------- MetaPublisher.publish_instagram ----------

def test_instagram_resumable_flow_polls_until_finished(video):
    graph = FakeIGGraph()
    result = ig_publisher(graph).publish_instagram(video, "כיתוב\n🔗 הלינק בביו")
    assert result == {"media_id": "M1", "container_id": "CONT1",
                      "url": "https://www.instagram.com/reel/ABC/", "ai_label": True}
    create = graph.calls[0]
    assert create["path"] == f"{IG}/media"
    assert create["data"]["media_type"] == "REELS" and create["data"]["upload_type"] == "resumable"
    assert create["data"]["is_ai_generated"] == "true" and "הלינק בביו" in create["data"]["caption"]
    upload = graph.calls[1]
    assert upload["headers"]["Authorization"] == f"OAuth {TOKEN}"
    assert upload["headers"]["file_size"] == "2048" and upload["data"] == "<file>"
    polls = [c for c in graph.calls if c["path"].startswith("CONT1")]
    assert len(polls) == 3  # IN_PROGRESS, IN_PROGRESS, FINISHED
    assert graph.calls[-2]["path"] == f"{IG}/media_publish"
    assert graph.calls[-2]["data"] == {"creation_id": "CONT1"}


def test_instagram_video_url_mode_skips_upload(video):
    graph = FakeIGGraph(ig_statuses=["FINISHED"])
    ig_publisher(graph, video_base_url="https://media.example/reels/").publish_instagram(video, "x")
    create = graph.calls[0]["data"]
    assert create["video_url"] == "https://media.example/reels/reel.mp4"
    assert "upload_type" not in create
    assert not any(c["path"].startswith("https://rupload") for c in graph.calls)


def test_instagram_token_only_in_headers(video):
    graph = FakeIGGraph()
    ig_publisher(graph).publish_instagram(video, "x")
    for call in graph.calls:
        assert TOKEN not in call["path"]
        assert TOKEN not in json.dumps(call["params"] or {}) + json.dumps(call["data"] or {})
        assert TOKEN in call["headers"]["Authorization"]


def test_instagram_ai_label_falls_back_when_not_supported(video):
    graph = FakeIGGraph(reject_ai_label=True)
    result = ig_publisher(graph).publish_instagram(video, "x")
    assert result["ai_label"] is False and result["media_id"] == "M1"
    creates = [c for c in graph.calls if c["path"] == f"{IG}/media"]
    assert "is_ai_generated" in creates[0]["data"] and "is_ai_generated" not in creates[1]["data"]


def test_instagram_ai_label_can_be_turned_off(video):
    graph = FakeIGGraph()
    assert ig_publisher(graph, ig_ai_label=False).publish_instagram(video, "x")["ai_label"] is False
    assert "is_ai_generated" not in graph.calls[0]["data"]


@pytest.mark.parametrize("status", ["ERROR", "EXPIRED"])
def test_instagram_processing_error_raises(video, status):
    graph = FakeIGGraph(ig_statuses=[status])
    with pytest.raises(MetaError, match=status):
        ig_publisher(graph).publish_instagram(video, "x")
    assert not any(c["path"] == f"{IG}/media_publish" for c in graph.calls)


def test_instagram_poll_timeout(video):
    graph = FakeIGGraph(ig_statuses=["IN_PROGRESS"])
    with pytest.raises(MetaError, match="עדיין בעיבוד"):
        ig_publisher(graph, poll_timeout=10, poll_interval=5).publish_instagram(video, "x")


def test_instagram_errors_have_no_url_or_token(video):
    graph = FakeIGGraph(fail_ig=f"bad token {TOKEN}")
    with pytest.raises(MetaError) as info:
        ig_publisher(graph).publish_instagram(video, "x")
    assert TOKEN not in str(info.value) and "http" not in str(info.value)

    class Down:
        def request(self, *a, **k):
            raise requests.ConnectionError(f"{UPLOAD_URI}?access_token={TOKEN}")
    with pytest.raises(MetaError) as info:
        ig_publisher(Down()).publish_instagram(video, "x")
    assert TOKEN not in str(info.value) and "http" not in str(info.value)
    assert "ConnectionError" in str(info.value)


def test_instagram_missing_file_and_missing_ig_id(video):
    with pytest.raises(MetaError, match="לא נמצא"):
        ig_publisher(FakeIGGraph()).publish_instagram("/secret/dir/missing.mp4", "x")
    with pytest.raises(MetaError, match="instagram_user_id"):
        MetaPublisher(TOKEN, "PAGE1", session=FakeIGGraph()).publish_instagram(video, "x")


# ---------- כיתוב ----------

def test_ig_caption_has_bio_hashtags_and_disclosure():
    data = a_draft().to_dict()
    caption = instagram_reel_caption(data)
    assert "🔗 הלינק בביו" in caption and "#kitchen" in caption
    assert caption.rstrip().endswith("#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI")
    assert "http" not in caption  # באינסטגרם אין לינק בכיתוב


def test_ig_caption_adds_missing_parts_and_respects_limit():
    caption = instagram_reel_caption({"source": "aliexpress", "reel_caption": "א" * 3000})
    assert len(caption) <= 2200
    assert "הלינק בביו" in caption and caption.endswith("נועה היא דמות AI")


# ---------- build_publisher ----------

def test_build_publisher_takes_ig_user_id_from_settings_and_addon(monkeypatch):
    import src.publish.meta as meta
    monkeypatch.setenv("META_ACCESS_TOKEN", "T")
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})
    pub = meta.build_publisher({"facebook_page_id": "P", "instagram_user_id": "IGS"})
    assert pub.ig_user_id == "IGS" and pub.instagram_enabled and pub.facebook_enabled
    monkeypatch.setattr("src.core.settings.load_ha_options",
                        lambda: {"publish_enabled": True, "meta_ig_user_id": "IGA"})
    assert meta.build_publisher({"facebook_page_id": "P", "instagram_user_id": "IGS"}).ig_user_id == "IGA"
    only_fb = meta.build_publisher({"facebook_page_id": "P", "instagram_user_id": "IGS",
                                    "platforms": ["facebook"]})
    assert not only_fb.instagram_enabled


# ---------- הבוט: פייסבוק + אינסטגרם, כישלון באחד לא מפיל את השני ----------

class FakeBothPublisher(FakePublisher):
    facebook_enabled = True
    instagram_enabled = True

    def __init__(self, fail=None, ig_fail=None):
        super().__init__(fail=fail)
        self.ig_fail = ig_fail
        self.ig_calls = []

    def publish_instagram(self, video_path, caption):
        self.ig_calls.append((video_path, caption))
        if self.ig_fail:
            raise MetaError(self.ig_fail)
        return {"media_id": "M1", "container_id": "CONT1", "url": "https://www.instagram.com/reel/ABC/",
                "ai_label": True}


def setup(tmp_path, pub):
    db = tmp_path / "db.sqlite"
    draft = a_draft()
    draft.video_path = "reel.mp4"
    draft_id = queue.add_draft(db, draft, at(12, 9))
    queue.set_message_id(db, draft_id, 55)
    session = FakeBotSession()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: at(12, 10), publisher=pub)
    queue.approve(db, draft_id, at(12, 10), SETTINGS["slots"])
    queue.publish_now(db, draft_id, at(12, 10))
    return db, draft_id, session, bot


def test_approved_draft_goes_to_facebook_and_instagram(tmp_path):
    pub = FakeBothPublisher()
    db, draft_id, session, bot = setup(tmp_path, pub)
    assert bot.publish_due() == 1
    assert len(pub.calls) == 1 and len(pub.ig_calls) == 1
    video, caption = pub.ig_calls[0]
    assert video == "reel.mp4" and "הלינק בביו" in caption and "דמות AI" in caption
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["fb_video_id"] == "V1" and row["ig_media_id"] == "M1"
    assert row["ig_url"].startswith("https://www.instagram.com/") and row["ig_published_at"]
    links = session.of("sendMessage")[-1]["text"]
    assert "facebook.com/reel/V1" in links and "instagram.com/reel/ABC" in links


def test_instagram_failure_keeps_facebook_and_retry_only_instagram(tmp_path):
    pub = FakeBothPublisher(ig_fail="OAuthException 10: no permission")
    db, draft_id, session, bot = setup(tmp_path, pub)
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["fb_video_id"] == "V1"
    assert row["ig_media_id"] is None and "no permission" in row["ig_error"]
    edit = session.of("editMessageText")[-1]
    assert f"retryig:{draft_id}" in edit["reply_markup"] and "אינסטגרם: ✗" in edit["text"]
    assert "אינסטגרם נכשל" in session.of("sendMessage")[-1]["text"]

    pub.ig_fail = None
    session.updates = [callback(draft_id, "retryig", update_id=3)]
    bot.poll_once()
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["ig_media_id"] == "M1" and row["ig_error"] is None
    assert len(pub.calls) == 1 and len(pub.ig_calls) == 2  # פייסבוק לא פורסם פעמיים


def test_facebook_failure_still_publishes_instagram(tmp_path):
    pub = FakeBothPublisher(fail="OAuthException 190: token expired")
    db, draft_id, session, bot = setup(tmp_path, pub)
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["ig_media_id"] == "M1"
    assert row["fb_video_id"] is None and "token expired" in row["error"]
    assert f"retryfb:{draft_id}" in session.of("editMessageText")[-1]["reply_markup"]


def test_both_fail_marks_failed_with_both_errors(tmp_path):
    pub = FakeBothPublisher(fail="fb down", ig_fail="ig down")
    db, draft_id, session, bot = setup(tmp_path, pub)
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "failed"
    text = session.of("editMessageText")[-1]["text"]
    assert "fb down" in text and "ig down" in text


def test_interrupted_retry_of_partial_stays_published(tmp_path):
    pub = FakeBothPublisher(ig_fail="x")
    db, draft_id, session, bot = setup(tmp_path, pub)
    bot.publish_due()
    queue.retry_missing(db, draft_id, at(12, 11))
    queue.start_publishing(db, draft_id, at(12, 11))
    queue.recover_interrupted(db, at(12, 12))
    assert queue.get_draft(db, draft_id)["status"] == "published"
