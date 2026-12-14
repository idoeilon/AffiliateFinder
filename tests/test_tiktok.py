"""בדיקות ל-TikTok: כיתוב עם גילוי נאות, direct post (mock), מצב ידני בטלגרם, ושילוב בבוט."""

import json
from types import SimpleNamespace

import pytest

from src.core.secrets_store import SecretStore

from src.publish import queue, tiktok
from tests.test_approval import at
from tests.test_meta import FakePublisher, setup_bot

KEY, SECRET, REFRESH = "CK", "CLIENT-SECRET", "REFRESH-SECRET"
ACCESS = "ACCESS-SECRET"


def data(caption=None):
    return {"source": "aliexpress", "reel_caption": caption or (
        "כיור מסודר בלי מאמץ 😅\n\n🔗 הלינק בביו\n\n#מטבח #סדר #בית #kitchen #hacks #organization "
        "#cleaning\n#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI")}


def test_caption_tailored_with_disclosure_last():
    text = tiktok.tiktok_caption(data())
    lines = text.split("\n")
    assert lines[0] == "כיור מסודר בלי מאמץ 😅"
    assert tiktok.LINK_NOTE in text and "הלינק בביו" not in text
    assert lines[-1] == "#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI"
    assert lines[-2].split() == ["#מטבח", "#סדר", "#בית", "#kitchen", "#hacks"]   # עד 5


def test_long_caption_cut_but_disclosure_kept():
    text = tiktok.tiktok_caption(data("א" * 5000 + "\n\n#x"))
    assert len(text) <= tiktok.CAPTION_LIMIT and text.endswith("נועה היא דמות AI") and "…" in text


class FakeTikTok:
    def __init__(self, statuses=("PROCESSING_UPLOAD", "PUBLISH_COMPLETE"), privacy=("SELF_ONLY",),
                 token_status=200, init_error=None):
        self.statuses, self.privacy = list(statuses), list(privacy)
        self.token_status, self.init_error = token_status, init_error
        self.calls = []

    def _resp(self, payload, status=200):
        return SimpleNamespace(status_code=status, json=lambda: payload)

    def post(self, url, headers=None, timeout=None, data=None, json=None):
        self.calls.append({"method": "POST", "url": url, "headers": headers, "data": data, "json": json})
        path = url.replace(tiktok.API, "")
        if path == "/v2/oauth/token/":
            if self.token_status != 200:
                return self._resp({"error": "invalid_grant",
                                   "error_description": f"bad token {REFRESH}"}, self.token_status)
            return self._resp({"access_token": ACCESS, "expires_in": 86400, "refresh_token": REFRESH})
        if path.endswith("creator_info/query/"):
            return self._resp({"data": {"privacy_level_options": self.privacy}, "error": {"code": "ok"}})
        if path.endswith("video/init/"):
            if self.init_error:
                return self._resp({"error": {"code": self.init_error, "message": "nope"}}, 403)
            return self._resp({"data": {"publish_id": "PUB1", "upload_url": "https://upload.example/u"},
                               "error": {"code": "ok"}})
        if path.endswith("status/fetch/"):
            status = self.statuses.pop(0)
            return self._resp({"data": {"status": status, "publicaly_available_post_id": [123]},
                               "error": {"code": "ok"}})
        raise AssertionError(path)

    def put(self, url, data=None, headers=None, timeout=None):
        self.calls.append({"method": "PUT", "url": url, "headers": headers, "size": len(data)})
        return self._resp({}, 201)


def publisher(session, **cfg):
    return tiktok.TikTokPublisher(KEY, SECRET, REFRESH, cfg, session=session, sleep=lambda s: None)


def test_direct_post_flow(tmp_path):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x" * 1000)
    session = FakeTikTok()
    result = publisher(session).publish(video, "כיתוב")
    assert result == {"publish_id": "PUB1", "status": "published", "post_id": "123"}
    token_call = session.calls[0]
    assert token_call["data"]["refresh_token"] == REFRESH and REFRESH not in token_call["url"]
    for call in session.calls[1:]:
        assert ACCESS not in call["url"] and SECRET not in call["url"]
        if call["method"] == "POST":
            assert call["headers"]["Authorization"] == f"Bearer {ACCESS}"
    init = next(c for c in session.calls if c["url"].endswith("video/init/"))["json"]
    assert init["source_info"] == {"source": "FILE_UPLOAD", "video_size": 1000, "chunk_size": 1000,
                                   "total_chunk_count": 1}
    post = init["post_info"]
    assert post["privacy_level"] == "SELF_ONLY" and post["is_aigc"] is True
    assert post["brand_content_toggle"] is False      # פרטי: TikTok לא מאפשרת תוכן ממותג
    put = next(c for c in session.calls if c["method"] == "PUT")
    assert put["headers"]["Content-Range"] == "bytes 0-999/1000"


def test_public_post_is_branded():
    post = publisher(FakeTikTok(), privacy_level="PUBLIC_TO_EVERYONE").post_info(
        "x", {"privacy_level_options": ["PUBLIC_TO_EVERYONE", "SELF_ONLY"]})
    assert post["brand_content_toggle"] is True


def test_privacy_not_allowed_and_errors_masked(tmp_path):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    with pytest.raises(tiktok.TikTokError, match="privacy_level"):
        publisher(FakeTikTok(privacy=("SELF_ONLY",)), privacy_level="PUBLIC_TO_EVERYONE").publish(video, "x")
    with pytest.raises(tiktok.TikTokError) as exc:
        publisher(FakeTikTok(token_status=400)).publish(video, "x")
    assert REFRESH not in str(exc.value) and "https" not in str(exc.value)
    with pytest.raises(tiktok.TikTokError, match="unaudited_client"):
        publisher(FakeTikTok(init_error="unaudited_client_can_only_post_to_private_accounts")).publish(video, "x")


def test_chunk_plan():
    assert tiktok.chunk_plan(1000) == (1000, 1)
    size = 130 * 1024 * 1024
    chunk, count = tiktok.chunk_plan(size)
    assert chunk == 10 * 1024 * 1024 and count == 13


def test_still_processing_after_checks(tmp_path):
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    result = publisher(FakeTikTok(statuses=["PROCESSING_UPLOAD"] * 3), status_checks=3).publish(video, "x")
    assert result["status"] == "processing"


def test_disabled_by_default():
    assert tiktok.build_tiktok({}, sender=None, options={}) == (None, tiktok.tiktok_settings({}))
    pub, cfg = tiktok.build_tiktok({}, sender="S", options={"tiktok_manual": True})
    assert isinstance(pub, tiktok.ManualTikTok)


# ---------- בבוט ----------

def published_bot(tmp_path, tt):
    db, draft_id, session, bot = setup_bot(tmp_path, at(12, 10), FakePublisher())
    bot.tiktok = tt
    queue.approve(db, draft_id, at(12, 10), ["12:30"])
    queue.publish_now(db, draft_id, at(12, 10))
    return db, draft_id, session, bot


def test_manual_mode_sends_video_and_caption_once(tmp_path):
    db, draft_id, session, bot = published_bot(tmp_path, None)
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"x")
    with queue._connect(db) as conn:
        conn.execute("UPDATE drafts SET video_path = ? WHERE id = ?", (str(video), draft_id))
    bot.tiktok = tiktok.ManualTikTok(bot.sender)
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["tt_status"] == "manual_sent"
    assert session.of("sendVideo")
    text = session.of("sendMessage")[-1]["text"]
    assert "<code>" in text and "#פרסומת" in text and "דמות AI" in text
    # פעם אחת לכל טיוטה
    assert bot.publish_tiktok(row, json.loads(row["data"])) == ""


def test_tiktok_failure_does_not_touch_meta(tmp_path):
    class Broken:
        def publish(self, video, caption):
            raise tiktok.TikTokError("video/init: HTTP 403 spam_risk")
    db, draft_id, session, bot = published_bot(tmp_path, Broken())
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["status"] == "published" and row["tt_status"] == "failed" and "spam_risk" in row["tt_error"]
    assert "TikTok נכשל" in session.of("sendMessage")[-1]["text"]


def test_direct_post_in_bot(tmp_path):
    class Ok:
        def __init__(self):
            self.captions = []

        def publish(self, video, caption):
            self.captions.append(caption)
            return {"status": "published", "publish_id": "PUB1", "post_id": "9"}
    ok = Ok()
    db, draft_id, session, bot = published_bot(tmp_path, ok)
    bot.publish_due()
    row = queue.get_draft(db, draft_id)
    assert row["tt_status"] == "published" and row["tt_publish_id"] == "PUB1" and row["tt_post_id"] == "9"
    assert ok.captions[0].rstrip().endswith("נועה היא דמות AI")
    assert "פורסם ב-TikTok" in session.of("sendMessage")[-1]["text"]


# ---------- refresh token מתחלף (שמור ב-DB) ----------

class RotatingTokens(FakeTikTok):
    """כל רענון מחזיר refresh token חדש; טוקנים ב-rejected נדחים."""

    def __init__(self, rejected=()):
        super().__init__()
        self.rejected, self.sent, self.n = set(rejected), [], 0

    def post(self, url, headers=None, timeout=None, data=None, json=None):
        if url.endswith("/v2/oauth/token/"):
            self.sent.append(data["refresh_token"])
            if data["refresh_token"] in self.rejected:
                return self._resp({"error": "invalid_grant", "error_description": "expired"}, 400)
            self.n += 1
            return self._resp({"access_token": f"A{self.n}", "expires_in": 86400,
                               "refresh_token": f"R{self.n}"})
        return super().post(url, headers, timeout, data, json)


def rotating_publisher(db, session, options_token="OPT"):
    store = tiktok.TokenStore(db, options_token)
    return tiktok.TikTokPublisher(KEY, SECRET, options_token, {}, session=session, sleep=lambda s: None,
                                  token_store=store)


def test_new_refresh_token_saved_and_used_after_restart(tmp_path):
    db = SecretStore(tmp_path / "data")
    session = RotatingTokens()
    rotating_publisher(db, session).access_token()
    assert session.sent == ["OPT"] and db.get(tiktok.STATE_TOKEN) == "R1"
    # הפעלה מחדש: קודם מהקובץ הפרטי
    session2 = RotatingTokens()
    rotating_publisher(db, session2).access_token()
    assert session2.sent == ["R1"] and db.get(tiktok.STATE_TOKEN) == "R1"


def test_options_token_replaced_manually_wins(tmp_path):
    db = SecretStore(tmp_path / "data")
    rotating_publisher(db, RotatingTokens()).access_token()        # שמור: R1 (מ-OPT)
    session = RotatingTokens()
    rotating_publisher(db, session, options_token="NEW-OPT").access_token()
    assert session.sent == ["NEW-OPT"]


def test_saved_token_without_options(tmp_path):
    db = SecretStore(tmp_path / "data")
    rotating_publisher(db, RotatingTokens()).access_token()
    session = RotatingTokens()
    store = tiktok.TokenStore(db, "")
    tiktok.TikTokPublisher(KEY, SECRET, "", {}, session=session, token_store=store).access_token()
    assert session.sent == ["R1"]


def test_rejected_saved_token_falls_back_to_options(tmp_path):
    db = SecretStore(tmp_path / "data")
    db.set(tiktok.STATE_TOKEN, "STALE")
    db.set(tiktok.STATE_ORIGIN, tiktok._fingerprint("OPT"))
    session = RotatingTokens(rejected={"STALE"})
    rotating_publisher(db, session).access_token()
    assert session.sent == ["STALE", "OPT"]


def test_refresh_error_never_contains_tokens(tmp_path):
    db = SecretStore(tmp_path / "data")
    session = RotatingTokens(rejected={"OPT"})
    with pytest.raises(tiktok.TikTokError) as exc:
        rotating_publisher(db, session).access_token()
    assert "OPT" not in str(exc.value) and SECRET not in str(exc.value)


def test_network_error_hides_upload_token(tmp_path):
    """שגיאת רשת בהעלאה לא חושפת את ה-upload_url (שמכיל upload_token)."""
    import requests as rq

    class Broken(FakeTikTok):
        def put(self, url, **kw):
            raise rq.ConnectionError(f"Max retries exceeded with url: {url}?upload_token=SECRETUP")

    video = tmp_path / "v.mp4"
    video.write_bytes(b"x" * 100)
    with pytest.raises(tiktok.TikTokError) as err:
        publisher(Broken()).publish(video, "כיתוב")
    assert "SECRETUP" not in str(err.value) and "ConnectionError" in str(err.value)


def test_token_file_is_private_and_db_token_migrated(tmp_path):
    """הטוקן בקובץ עם הרשאות 600, והטוקן הישן מה-DB (0.12.1) עובר לקובץ ונמחק מה-DB ומהגיבויים."""
    import os
    import sqlite3
    import stat
    from src.core.events import get_state, set_state
    from src.core.secrets_store import migrate_db_secrets
    db = tmp_path / "share" / "affiliate_finder.db"
    set_state(db, tiktok.STATE_TOKEN, "OLD-DB")
    set_state(db, tiktok.STATE_ORIGIN, tiktok._fingerprint("OPT"))
    set_state(db, "publishing_paused", "0")
    (db.parent / "backups").mkdir()
    backup = db.parent / "backups" / "affiliate_finder-2026-12-13.db"
    backup.write_bytes(db.read_bytes())
    store = SecretStore(tmp_path / "data")
    assert migrate_db_secrets(db, store) == [tiktok.STATE_ORIGIN, tiktok.STATE_TOKEN]
    assert store.get(tiktok.STATE_TOKEN) == "OLD-DB"
    assert get_state(db, tiktok.STATE_TOKEN) == "" and get_state(db, "publishing_paused") == "0"
    assert get_state(backup, tiktok.STATE_TOKEN) == ""
    assert b"OLD-DB" not in db.read_bytes() and b"OLD-DB" not in backup.read_bytes()
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    # הטוקן שהועבר ממשיך לעבוד: OPT לא הוחלף, אז משתמשים בשמור
    session = RotatingTokens()
    rotating_publisher(store, session).access_token()
    assert session.sent == ["OLD-DB"] and store.get(tiktok.STATE_TOKEN) == "R1"
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    # ריצה שנייה: אין מה להעביר, ולא דורסים את הקובץ
    assert migrate_db_secrets(db, store) == [] and store.get(tiktok.STATE_TOKEN) == "R1"
