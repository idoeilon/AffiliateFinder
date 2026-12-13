"""בדיקות לפרסום בפייסבוק (Meta Graph API) ולזרימת הפרסום בבוט - בלי רשת."""

import json
from types import SimpleNamespace

import pytest
import requests

from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.publish import queue
from src.publish.meta import MetaError, MetaPublisher, absolute_url
from tests.test_approval import SETTINGS, FakeBotSession, a_draft, at, callback

TOKEN, PAGE_TOKEN = "USER-SECRET", "PAGE-SECRET"


class FakeGraph:
    """Graph API מזויף: מחזיר תשובות לפי (method, path) ושומר מה נשלח."""

    def __init__(self, statuses=None, fail=None):
        self.calls = []
        self.statuses = list(statuses or [{"video_status": "ready",
                                           "publishing_phase": {"status": "complete"}}])
        self.fail = fail or {}

    def request(self, method, url, headers=None, timeout=None, params=None, data=None):
        path = url.replace("https://graph.facebook.com/", "")
        body = data if isinstance(data, dict) else ("<file>" if data is not None else None)
        self.calls.append({"method": method, "path": path, "headers": headers, "params": params,
                           "data": body})
        key = (method, path.split("?")[0])
        if key in self.fail:
            return self._resp({"error": {"type": "OAuthException", "code": 100, "message": self.fail[key]}})
        if key == ("GET", "PAGE1"):
            return self._resp({"access_token": PAGE_TOKEN, "id": "PAGE1"})
        if key == ("POST", "PAGE1/video_reels"):
            if body["upload_phase"] == "start":
                return self._resp({"video_id": "V1", "upload_url": "https://rupload.facebook.com/video-upload/v1/V1"})
            return self._resp({"success": True})
        if url.startswith("https://rupload.facebook.com"):
            return self._resp({"success": True})
        if key == ("GET", "V1") and params["fields"] == "status":
            status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            return self._resp({"status": status, "id": "V1"})
        if key == ("GET", "V1"):
            return self._resp({"permalink_url": "/reel/V1", "post_id": "P1", "id": "V1"})
        if key in (("POST", "V1/comments"), ("POST", "PAGE1_P1/comments")):
            return self._resp({"id": "C1"})
        if key == ("GET", "C1"):
            return self._resp({"permalink_url": "https://www.facebook.com/reel/V1?comment_id=C1"})
        raise AssertionError(f"unexpected {method} {url}")

    @staticmethod
    def _resp(payload):
        return SimpleNamespace(status_code=200, json=lambda: payload)


def publisher(graph, **kw):
    return MetaPublisher(TOKEN, "PAGE1", session=graph, sleep=lambda s: None, **kw)


@pytest.fixture
def video(tmp_path):
    path = tmp_path / "reel.mp4"
    path.write_bytes(b"\x00" * 2048)
    return path


# ---------- MetaPublisher ----------

def test_publish_facebook_full_flow(video):
    graph = FakeGraph(statuses=[{"video_status": "processing", "publishing_phase": {"status": "not_started"}},
                                {"video_status": "ready", "publishing_phase": {"status": "complete"}}])
    result = publisher(graph).publish_facebook(str(video), "טקסט הפוסט", "👈 לינק\n#פרסומת")
    assert result == {"video_id": "V1", "post_id": "P1", "url": "https://www.facebook.com/reel/V1",
                      "comment_id": "C1", "comment_url": "https://www.facebook.com/reel/V1?comment_id=C1",
                      "comment_error": ""}
    finish = [c for c in graph.calls if c["path"] == "PAGE1/video_reels"][1]["data"]
    assert finish == {"upload_phase": "finish", "video_id": "V1", "video_state": "PUBLISHED",
                      "description": "טקסט הפוסט", "is_ai_generated": "true"}  # תווית AI info
    upload = next(c for c in graph.calls if c["path"].startswith("https://rupload"))
    assert upload["headers"]["Authorization"] == f"OAuth {PAGE_TOKEN}"
    assert upload["headers"]["file_size"] == "2048" and upload["data"] == "<file>"
    comment = next(c for c in graph.calls if c["path"].endswith("/comments"))
    assert comment["path"] == "PAGE1_P1/comments"  # על פוסט הדף, לא על הווידאו
    assert comment["data"] == {"message": "👈 לינק\n#פרסומת"}


def test_tokens_only_in_headers_never_in_urls(video):
    graph = FakeGraph()
    publisher(graph).publish_facebook(str(video), "x", "y")
    for call in graph.calls:
        flat = json.dumps({k: v for k, v in call.items() if k != "headers"})
        assert TOKEN not in flat and PAGE_TOKEN not in flat
    assert graph.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"  # רק לבקשת page token
    assert all(PAGE_TOKEN in c["headers"]["Authorization"] for c in graph.calls[1:])


def test_processing_error_raises(video):
    graph = FakeGraph(statuses=[{"video_status": "error",
                                 "processing_phase": {"status": "error", "errors": [{"message": "bad codec"}]}}])
    with pytest.raises(MetaError, match="bad codec"):
        publisher(graph).publish_reel(video, "x")


def test_publish_timeout_raises(video):
    graph = FakeGraph(statuses=[{"video_status": "processing", "publishing_phase": {"status": "in_progress"}}])
    with pytest.raises(MetaError, match="לא פורסם אחרי"):
        publisher(graph, poll_interval=5, poll_timeout=10).publish_reel(video, "x")


def test_comment_falls_back_to_video_object(video):
    graph = FakeGraph(fail={("POST", "PAGE1_P1/comments"): "Unsupported post request"})
    result = publisher(graph).publish_facebook(str(video), "x", "y")
    assert result["comment_id"] == "C1"
    assert [c["path"] for c in graph.calls if c["path"].endswith("/comments")] == \
        ["PAGE1_P1/comments", "V1/comments"]


def test_comment_failure_keeps_published_reel(video):
    graph = FakeGraph(fail={("POST", "V1/comments"): "Permissions error",
                            ("POST", "PAGE1_P1/comments"): "Permissions error"})
    result = publisher(graph).publish_facebook(str(video), "x", "y")
    assert result["url"] and result["comment_id"] == "" and "Permissions error" in result["comment_error"]


def test_graph_error_message_has_no_token(video):
    graph = FakeGraph(fail={("POST", "PAGE1/video_reels"): f"bad token {PAGE_TOKEN}"})
    with pytest.raises(MetaError) as info:
        publisher(graph).publish_reel(video, "x")
    assert PAGE_TOKEN not in str(info.value) and "***" in str(info.value)


def test_network_error_is_meta_error_without_url(video):
    class Down:
        def request(self, *a, **k):
            raise requests.ConnectionError(f"https://graph.facebook.com/x?access_token={TOKEN}")
    with pytest.raises(MetaError) as info:
        publisher(Down()).publish_reel(video, "x")
    assert TOKEN not in str(info.value) and "ConnectionError" in str(info.value)


def test_missing_video_file():
    with pytest.raises(MetaError, match="לא נמצא"):
        publisher(FakeGraph()).publish_reel("missing.mp4", "x")


def test_absolute_url():
    assert absolute_url("/reel/1") == "https://www.facebook.com/reel/1"
    assert absolute_url("https://fb.com/x") == "https://fb.com/x"


# ---------- זרימה בבוט ----------

class FakePublisher:
    def __init__(self, fail=None, comment_error=""):
        self.calls, self.fail, self.comment_error = [], fail, comment_error

    def publish_facebook(self, video_path, post_text, first_comment):
        self.calls.append((video_path, post_text, first_comment))
        if self.fail:
            raise MetaError(self.fail)
        return {"video_id": "V1", "post_id": "P1", "url": "https://www.facebook.com/reel/V1",
                "comment_id": "" if self.comment_error else "C1",
                "comment_url": "" if self.comment_error else "https://www.facebook.com/c/C1",
                "comment_error": self.comment_error}

    def first_comment(self, reel, message):
        self.calls.append(("comment", reel["post_id"], reel["video_id"], message))
        return {"comment_id": "C2", "url": "https://www.facebook.com/c/C2"}


def setup_bot(tmp_path, now, publisher_obj, updates=()):
    db = tmp_path / "db.sqlite"
    draft = a_draft()
    draft.video_path = "reel.mp4"
    draft.music_track = "freepd_funshine.mp3"
    draft_id = queue.add_draft(db, draft, at(12, 9))
    queue.set_message_id(db, draft_id, 55)
    session = FakeBotSession(list(updates))
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: now, publisher=publisher_obj)
    return db, draft_id, session, bot


def test_approve_then_publish_now_publishes_and_sends_links(tmp_path):
    pub = FakePublisher()
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), pub)
    session.updates = [callback(draft_id, "pub", update_id=1), callback(draft_id, "now", update_id=2)]
    bot.poll_once()
    assert bot.publish_due() == 1
    video, text, comment = pub.calls[0]
    assert video == "reel.mp4" and "15,000+ הזמנות בחודש" in text and "s.click.example/1" in comment
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["fb_url"] == "https://www.facebook.com/reel/V1"
    assert row["fb_comment_url"] == "https://www.facebook.com/c/C1" and row["published_at"]
    links = session.of("sendMessage")[-1]["text"]
    assert "reel/V1" in links and "c/C1" in links and "🎵 Funshine" in links
    assert "✅ <b>פורסם</b>" in session.of("editMessageText")[-1]["text"]


def test_slot_not_reached_is_not_published(tmp_path):
    pub = FakePublisher()
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), pub)
    queue.approve(db, draft_id, at(12, 10), SETTINGS["slots"])  # 12:30
    assert bot.publish_due() == 0 and pub.calls == []
    bot.now_fn = lambda: at(12, 12, 31)
    assert bot.publish_due() == 1


def test_publish_failure_marks_failed_and_retry_works(tmp_path):
    pub = FakePublisher(fail="OAuthException 190: token expired")
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), pub)
    queue.approve(db, draft_id, at(12, 10), SETTINGS["slots"])
    queue.publish_now(db, draft_id, at(12, 10))
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "failed" and "token expired" in row["error"]
    edit = session.of("editMessageText")[-1]
    assert "נכשל" in edit["text"] and f"retry:{draft_id}" in edit["reply_markup"]
    pub.fail = None
    session.updates = [callback(draft_id, "retry", update_id=5)]
    bot.poll_once()
    bot.publish_due()
    assert queue.get_draft(db, draft_id)["status"] == "published"


def test_comment_error_offers_recomment(tmp_path):
    pub = FakePublisher(comment_error="(#200) Permissions error")
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), pub)
    queue.approve(db, draft_id, at(12, 10), SETTINGS["slots"])
    queue.publish_now(db, draft_id, at(12, 10))
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and "Permissions" in row["error"]
    assert f"recomment:{draft_id}" in session.of("editMessageText")[-1]["reply_markup"]
    session.updates = [callback(draft_id, "recomment", update_id=9)]
    bot.poll_once()
    row = queue.get_draft(db, draft_id)
    assert row["fb_comment_id"] == "C2" and row["error"] is None
    assert pub.calls[-1][:3] == ("comment", "P1", "V1")


def test_no_publisher_keeps_queue(tmp_path):
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), None)
    session.updates = [callback(draft_id, "pub", update_id=1), callback(draft_id, "now", update_id=2)]
    bot.poll_once()
    assert bot.publish_due() == 0
    assert queue.get_draft(db, draft_id)["status"] == "queued"
    assert "אין חיבור ל-Meta" in session.of("answerCallbackQuery")[-1]["text"]


def test_now_only_from_queued(tmp_path):
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), FakePublisher())
    assert "רק טיוטה שבתור" in bot.handle_action("now", draft_id)


def test_publish_now_frees_slot(tmp_path):
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), FakePublisher())
    queue.approve(db, draft_id, at(12, 10), SETTINGS["slots"])
    queue.publish_now(db, draft_id, at(12, 10))
    assert queue.next_free_slot(at(12, 10), SETTINGS["slots"], queue.taken_slots(db)) == at(12, 12, 30)


def test_interrupted_publishing_becomes_failed(tmp_path):
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), FakePublisher())
    queue.approve(db, draft_id, at(12, 10), SETTINGS["slots"])
    queue.start_publishing(db, draft_id, at(12, 10))
    rows = queue.recover_interrupted(db, at(12, 11))
    assert [r["id"] for r in rows] == [draft_id]
    assert "נקטע" in queue.get_draft(db, draft_id)["error"]


# ---------- ניסיונות חוזרים על שגיאות רשת ----------

class FlakyGraph(FakeGraph):
    """ה-upload נכשל בשגיאת רשת בניסיונות הראשונים (כמו מחשב שנגמרו לו הפורטים)."""

    def __init__(self, upload_failures=2):
        super().__init__()
        self.upload_failures = upload_failures
        self.upload_positions = []

    def request(self, method, url, headers=None, timeout=None, params=None, data=None):
        if url.startswith("https://rupload"):
            self.upload_positions.append(data.tell())
            if self.upload_failures:
                self.upload_failures -= 1
                raise requests.ConnectionError("[WinError 10048] Only one usage of each socket address")
        return super().request(method, url, headers, timeout, params, data)


def test_upload_retries_network_error_and_rewinds_file(video, caplog):
    graph = FlakyGraph(upload_failures=2)
    result = publisher(graph).publish_reel(video, "x")
    assert result["video_id"] == "V1"
    assert graph.upload_positions == [0, 0, 0]  # כל ניסיון שולח את הקובץ מההתחלה
    assert "ניסיון 1/4 נכשל" in caplog.text and "WinError 10048" in caplog.text


def test_upload_gives_up_after_all_attempts(video):
    graph = FlakyGraph(upload_failures=10)
    with pytest.raises(MetaError, match="אחרי 4 ניסיונות"):
        publisher(graph).publish_reel(video, "x")


def test_build_publisher_respects_addon_options(tmp_path, monkeypatch):
    import src.publish.meta as meta
    monkeypatch.setenv("META_ACCESS_TOKEN", "T")
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {"publish_enabled": False})
    assert meta.build_publisher({"facebook_page_id": "P"}) is None
    monkeypatch.setattr("src.core.settings.load_ha_options",
                        lambda: {"publish_enabled": True, "meta_page_id": "FROM_ADDON"})
    assert meta.build_publisher({"facebook_page_id": "P"}).page_id == "FROM_ADDON"
    monkeypatch.setattr("src.core.settings.load_ha_options", lambda: {})  # מקומי, בלי add-on
    assert meta.build_publisher({"facebook_page_id": "P"}).page_id == "P"
