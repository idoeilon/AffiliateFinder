"""בדיקות לתגובה -> לינק: פייסבוק (תשובה), אינסטגרם (DM + תגובה ציבורית), פעם אחת, קצב, הרשאות."""

import sqlite3
from types import SimpleNamespace

from src.core import events as ev
from src.delivery import report
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.engage import comment_links as cl
from src.publish import queue
from src.publish.meta import MetaPublisher
from tests.test_approval import SETTINGS, FakeBotSession, a_draft, at

TOKEN, PAGE_TOKEN = "USER-SECRET", "PAGE-SECRET"
CFG = {**cl.DEFAULTS, "enabled": True}


class FakeCommentsGraph:
    def __init__(self, fb_comments=(), ig_comments=(), deny=()):
        self.fb, self.ig, self.deny = list(fb_comments), list(ig_comments), set(deny)
        self.calls = []

    @staticmethod
    def _resp(payload):
        return SimpleNamespace(status_code=200, json=lambda: payload)

    def request(self, method, url, headers=None, timeout=None, params=None, data=None, json=None):
        path = url.replace("https://graph.facebook.com/", "")
        self.calls.append({"method": method, "path": path, "data": data, "json": json,
                           "auth": (headers or {}).get("Authorization")})
        for denied in self.deny:
            if denied in path:
                return self._resp({"error": {"type": "OAuthException", "code": 10,
                                             "message": "(#10) Application does not have permission"}})
        if path == "PAGE1":
            return self._resp({"access_token": PAGE_TOKEN})
        if method == "GET" and path == "PAGE1_POST1/comments":
            return self._resp({"data": self.fb})
        if method == "GET" and path == "IGMEDIA1/comments":
            return self._resp({"data": self.ig})
        if method == "POST":
            return self._resp({"id": f"new_{len(self.calls)}"})
        raise AssertionError(path)

    def posts(self, suffix):
        return [c for c in self.calls if c["method"] == "POST" and c["path"].endswith(suffix)]


def published(db, pid="1", link="https://s.click.aliexpress.com/e/_abc"):
    draft = a_draft(pid)
    draft.product.affiliate_url = link
    draft_id = queue.add_draft(db, draft, at(12, 9))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET status='published', published_at=?, fb_video_id='V1', "
                     "fb_post_id='POST1', ig_media_id='IGMEDIA1' WHERE id=?",
                     (at(12, 12).isoformat(), draft_id))
    return draft_id


def fb(cid, user, text):
    return {"id": cid, "message": text, "from": {"id": user, "name": "x"}}


def ig(cid, user, text):
    return {"id": cid, "text": text, "username": f"u{user}", "from": {"id": user, "username": f"u{user}"}}


def responder(graph, db, **cfg):
    pub = MetaPublisher(TOKEN, "PAGE1", session=graph, sleep=lambda s: None, ig_user_id="IG1")
    return cl.CommentResponder(pub, db, {**CFG, **cfg}, sleep=lambda s: None)


def test_keywords_match_case_and_spacing():
    assert cl.has_keyword("אפשר  לינק בבקשה?", CFG["keywords"])
    assert cl.has_keyword("איפה   קונים את זה", CFG["keywords"])
    assert not cl.has_keyword("מהמם!", CFG["keywords"])
    assert cl.has_keyword("LINK pls", ["link"])


def test_facebook_reply_once_per_user_skips_page_and_non_keywords(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    graph = FakeCommentsGraph(fb_comments=[
        fb("c1", "U1", "לינק?"), fb("c2", "U1", "לינק בבקשה"),        # אותו משתמש פעמיים
        fb("c3", "PAGE1", "לינק בתגובה הראשונה"),                     # הדף עצמו
        fb("c4", "U2", "יפה מאוד"), fb("c5", "U3", "קישור?")])
    result = responder(graph, db).run(at(13, 10))
    replies = graph.posts("/comments")
    assert result == {"sent": 2, "blocked": []}
    assert [r["path"] for r in replies] == ["c1/comments", "c5/comments"]
    assert "https://s.click.aliexpress.com/e/_abc" in replies[0]["data"]["message"]
    assert "קישור שותפים" in replies[0]["data"]["message"]                 # גילוי נאות
    assert replies[0]["auth"] == f"Bearer {PAGE_TOKEN}"
    # סבב נוסף: לא עונים שוב
    graph2 = FakeCommentsGraph(fb_comments=[fb("c6", "U1", "לינק!!")])
    assert responder(graph2, db).run(at(13, 10, 15))["sent"] == 0
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM comment_replies WHERE draft_id=?", (draft_id,)).fetchone()[0] == 2


def test_instagram_sends_dm_and_public_reply(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = FakeCommentsGraph(ig_comments=[ig("i1", "A", "איפה קונים?"), ig("i2", "IG1", "לינק"),
                                           ig("i3", "B", "וואו")])
    assert responder(graph, db).run(at(13, 10))["sent"] == 1
    dm = graph.posts("/messages")
    assert len(dm) == 1 and dm[0]["path"] == "PAGE1/messages"
    assert dm[0]["json"]["recipient"] == {"comment_id": "i1"}
    assert "https://s.click.aliexpress.com/e/_abc" in dm[0]["json"]["message"]["text"]
    public = graph.posts("/replies")
    assert public[0]["path"] == "i1/replies" and public[0]["data"]["message"] == "שלחתי לך בפרטי 💌"
    assert "s.click" not in public[0]["data"]["message"]                    # הלינק לא בציבור


def test_rate_limits_per_run_and_per_hour(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    many = [fb(f"c{i}", f"U{i}", "לינק") for i in range(8)]
    assert responder(FakeCommentsGraph(fb_comments=many), db, max_per_run=3).run(at(13, 10))["sent"] == 3
    assert responder(FakeCommentsGraph(fb_comments=many), db, max_per_hour=5).run(at(13, 10, 15))["sent"] == 2
    assert responder(FakeCommentsGraph(fb_comments=many), db).run(at(13, 11, 20))["sent"] == 3  # שעה עברה


def test_permission_error_blocks_platform_records_missing_and_retries_later(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = FakeCommentsGraph(fb_comments=[fb("c1", "U1", "לינק")],
                              ig_comments=[ig("i1", "A", "לינק")], deny=("IGMEDIA1/comments",))
    result = responder(graph, db).run(at(13, 10))
    assert result == {"sent": 1, "blocked": ["instagram"]}
    assert "instagram_manage_comments" in cl.missing_permissions(db)
    text = report.build_report(db, at(13, 21), context={"comment_links": CFG})
    assert "💬 <b>תגובה → לינק</b>: נשלחו היום 1" in text and "instagram_manage_comments" in text
    # אחרי שההרשאה נוספה: המשתמש מאינסטגרם מקבל תשובה
    assert responder(FakeCommentsGraph(ig_comments=[ig("i1", "A", "לינק")]), db).run(at(13, 10, 30))["sent"] == 1


def test_instagram_without_dm_permission_public_link_reply(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    # DM נדחה בשגיאת הרשאה: באותה תגובה עונים ציבורית "הלינק בביו", בלי לעצור את אינסטגרם
    graph = FakeCommentsGraph(ig_comments=[ig("i1", "A", "לינק"), ig("i2", "B", "קישור")],
                              deny=("/messages",))
    assert responder(graph, db).run(at(13, 10)) == {"sent": 2, "blocked": []}
    assert len([c for c in graph.calls if c["path"].endswith("/messages")]) == 1   # DM נוסה פעם אחת
    replies = graph.posts("/replies")
    assert [r["data"]["message"] for r in replies] == ["הלינק בביו 🔗", "הלינק בביו 🔗"]
    assert "instagram_manage_messages" in cl.missing_permissions(db)
    assert "בלי DM" in "\n".join(cl.report_lines(db, at(13, 21), CFG))
    # סבב הבא: לא מנסים DM בכלל
    graph2 = FakeCommentsGraph(ig_comments=[ig("i3", "C", "לינק")])
    responder(graph2, db).run(at(13, 10, 30))
    assert not graph2.posts("/messages") and graph2.posts("/replies")[0]["data"]["message"] == "הלינק בביו 🔗"


def test_dm_decided_by_token_scopes(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    ev.set_state(db, cl.SCOPES_KEY, "instagram_basic,instagram_manage_comments")
    graph = FakeCommentsGraph(ig_comments=[ig("i1", "A", "לינק")])
    responder(graph, db).run(at(13, 10))
    assert not graph.posts("/messages")                    # ידוע מראש: אין הרשאת DM
    # ההרשאה נוספה (המפקח שמר scopes חדשים): חוזרים ל-DM, גם אם DM נדחה בעבר
    ev.set_state(db, cl.DM_DENIED_KEY, "2026-12-13T10:00:00")
    ev.set_state(db, cl.SCOPES_KEY, "instagram_basic,instagram_manage_comments,instagram_manage_messages")
    graph2 = FakeCommentsGraph(ig_comments=[ig("i2", "B", "לינק")])
    responder(graph2, db).run(at(13, 11))
    assert graph2.posts("/messages") and graph2.posts("/replies")[0]["data"]["message"] == "שלחתי לך בפרטי 💌"


def test_missing_permissions_from_token_scopes(tmp_path):
    db = tmp_path / "db.sqlite"
    ev.set_state(db, cl.SCOPES_KEY, "pages_read_engagement,pages_manage_engagement,instagram_basic")
    missing = cl.missing_permissions(db)
    assert "instagram_manage_comments" in missing and "pages_read_engagement" not in missing
    assert cl.report_lines(db, at(13, 21), {"enabled": False}) == []


def test_old_posts_and_disabled_by_default(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = FakeCommentsGraph(fb_comments=[fb("c1", "U1", "לינק")])
    assert responder(graph, db).run(at(12, 12).replace(day=25))["sent"] == 0   # יותר מ-7 ימים
    assert cl.settings({})["enabled"] is False


def test_bot_runs_interval_job_every_15_minutes(tmp_path):
    db = tmp_path / "db.sqlite"
    clock = {"now": at(13, 10)}
    calls = []
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db, SETTINGS,
                      now_fn=lambda: clock["now"], interval_jobs={"x": (15, calls.append)})
    bot.run_interval_jobs()
    clock["now"] = at(13, 10, 10)
    bot.run_interval_jobs()
    clock["now"] = at(13, 10, 15)
    bot.run_interval_jobs()
    assert calls == [at(13, 10), at(13, 10, 15)]

    def boom(now):
        raise RuntimeError("נפל")
    bot.interval_jobs = {"y": (15, boom)}
    bot.run_interval_jobs()
    assert any(e["kind"] == "y" for e in ev.events(db, "error"))


def test_addon_option_overrides_settings():
    from src.engage.comment_links import settings
    assert settings({"comment_links": {"enabled": False}}, {"comment_links_enabled": True})["enabled"] is True
    assert settings({"comment_links": {"enabled": True}}, {})["enabled"] is True


def test_round_log_counts_posts_and_only_new_comments(tmp_path, caplog):
    import logging
    caplog.set_level(logging.INFO)
    db = tmp_path / "db.sqlite"
    published(db)
    old = {**fb("c1", "U1", "יפה"), "created_time": "2026-12-13T07:00:00+0000"}
    graph = FakeCommentsGraph(fb_comments=[old], ig_comments=[])
    responder(graph, db).run(at(13, 10))
    assert "תגובות: נבדקו 1 פוסטים, 1 תגובות חדשות" in caplog.text        # סבב ראשון: הכל חדש
    caplog.clear()
    graph.fb.append({**fb("c2", "U2", "מהמם"), "created_time": "2026-12-13T09:00:00+0000"})  # 11:00 בישראל
    responder(graph, db).run(at(13, 12))
    assert "תגובות: נבדקו 1 פוסטים, 1 תגובות חדשות" in caplog.text        # רק c2 נכתבה מאז


def test_deleted_post_is_marked_and_skipped(tmp_path, caplog):
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    graph = FakeCommentsGraph(ig_comments=[ig("i1", "U1", "יפה")])
    gone = {"error": {"type": "GraphMethodException", "code": 100,
                      "message": "Object with ID 'IGMEDIA1' does not exist"}}
    original = graph.request

    def request(method, url, **kw):
        if method == "GET" and url.endswith("IGMEDIA1/comments"):
            graph.calls.append({"method": method, "path": "IGMEDIA1/comments"})
            return graph._resp(gone)
        return original(method, url, **kw)

    graph.request = request
    with caplog.at_level("INFO"):
        responder(graph, db).run(at(12, 13))
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT ig_deleted_at FROM drafts WHERE id = ?", (draft_id,)).fetchone()[0]
    graph.calls.clear()
    responder(graph, db).run(at(12, 14))
    assert [c["path"] for c in graph.calls if c["method"] == "GET" and "comments" in c["path"]] == \
        ["PAGE1_POST1/comments"]
