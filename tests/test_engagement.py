"""בדיקות לסוכן המעורבות (mock בלבד): לייקים, סיווג ב-batch, approve/auto, כפתורים, עריכה,
עיכוב וקצב, תשובה אחת למשתמש, גילוי נאות, רשימת לבבות ודוח."""

import json
import random
from datetime import timedelta
from types import SimpleNamespace

from src.core import events as ev
from src.delivery import report
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.engage import comment_links as cl
from src.engage import engagement as eg
from src.publish.meta import MetaPublisher
from tests.test_approval import SETTINGS, FakeBotSession, at
from tests.test_comment_links import PAGE_TOKEN, TOKEN, published
from tests.test_content import FakeClient, response

NOW = at(13, 10)
CFG = {**eg.DEFAULTS, "enabled": True}


class Graph:
    """Graph מזויף: תגובות לפוסט אחד בפייסבוק ובאינסטגרם, ורישום של כל קריאה."""

    def __init__(self, fb=(), ig=(), deny=(), replies=None):
        self.fb, self.ig, self.deny = list(fb), list(ig), set(deny)
        self.replies = dict(replies or {})   # "<comment>/replies" או "<comment>/comments" -> תשובות קיימות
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
                return self._resp({"error": {"type": "OAuthException", "code": 10, "message": "(#10) no"}})
        if path == "PAGE1":
            return self._resp({"access_token": PAGE_TOKEN})
        if method == "GET" and path == "PAGE1_POST1/comments":
            return self._resp({"data": self.fb})
        if method == "GET" and path == "IGMEDIA1/comments":
            return self._resp({"data": self.ig})
        if method == "GET" and (path.endswith("/replies") or path.endswith("/comments")):
            return self._resp({"data": self.replies.get(path, [])})   # בדיקה לפני שליחה: האם הדף כבר ענה
        if method == "POST":
            return self._resp({"id": f"new_{len(self.calls)}", "success": True})
        raise AssertionError(path)

    def posts(self, suffix=""):
        return [c for c in self.calls if c["method"] == "POST" and c["path"].endswith(suffix)]


def fb(cid, user, text, minutes_ago=5):
    return {"id": cid, "message": text, "from": {"id": user, "name": f"name{user}"},
            "created_time": (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S%z")}


def ig(cid, user, text, minutes_ago=5):
    return {"id": cid, "text": text, "username": f"u{user}", "from": {"id": user, "username": f"u{user}"},
            "timestamp": (NOW - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%dT%H:%M:%S%z")}


def claude(*items):
    """תשובת Claude אחת: (id, category, reply, answerable)."""
    return response({"items": [{"id": str(i), "category": c, "reply": r, "answerable": a}
                               for i, c, r, a in items]})


def agent(db, graph, client, session=None, rand=None, **cfg):
    pub = MetaPublisher(TOKEN, "PAGE1", session=graph, sleep=lambda s: None, ig_user_id="IG1")
    sender = TelegramSender("TOKEN", "123", session=session or FakeBotSession())
    return eg.EngagementAgent(pub, db, {**CFG, **cfg}, client, sender, rand=rand or random.Random(1))


def rows(db):
    with eg._connect(db) as conn:
        return {r["comment_id"]: dict(r) for r in conn.execute("SELECT * FROM engagement")}


# ---------- הגדרות ----------

def test_off_by_default_and_options_win():
    assert eg.settings({})["enabled"] is False
    assert eg.settings({})["mode"] == "approve"
    cfg = eg.settings({"engagement": {"mode": "auto"}}, {"engagement_enabled": True, "engagement_mode": "approve"})
    assert cfg["enabled"] is True and cfg["mode"] == "approve"
    assert eg.settings({}, {"engagement_mode": "yolo"})["mode"] == "approve"


def test_engagement_is_a_runtime_feature():
    from src.core.features import FEATURES
    assert FEATURES["engagement"][0] == "engagement_enabled"


# ---------- סיווג, לייקים ותשובות ----------

def test_classifies_in_one_batch_likes_non_spam_and_escalates_in_approve_mode(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(fb=[fb("c1", "U1", "מהמם!"), fb("c2", "U2", "קנו עוקבים בזול"),
                      fb("c3", "U3", "זה גרוע, הגיע שבור"), fb("c4", "PAGE1", "תגובה של הדף")])
    client = FakeClient(claude((1, "praise", "תודה 💛", True), (2, "spam_abuse", "", True),
                               (3, "complaint", "אוי, מצטערת לשמוע", True)))
    session = FakeBotSession()
    result = agent(db, graph, client, session, rand=random.Random(0), thanks_ratio=1.0).run(NOW)

    assert len(client.calls) == 1                                    # batch אחד
    assert client.calls[0]["model"] == "claude-haiku-5-5"
    assert result["new"] == 3 and result["classified"] == 3 and result["sent"] == 0
    likes = graph.posts("/likes")
    assert {c["path"] for c in likes} == {"c1/likes", "c3/likes"}     # בלי ספאם ובלי הדף עצמו
    assert all(c["auth"] == f"Bearer {PAGE_TOKEN}" for c in likes)   # בשם הדף
    assert not graph.posts("/comments")                             # approve: עוד לא עונים
    messages = session.of("sendMessage")
    assert len(messages) == 3
    keyboards = [json.loads(m["reply_markup"]) for m in messages]
    labels = [[b["text"] for b in k["inline_keyboard"][0]] for k in keyboards]
    assert ["✅ שלח", "✏️ ערוך", "❌ דלג"] in labels
    assert ["🙈 הסתר", "❌ דלג"] in labels
    saved = rows(db)
    assert saved["c2"]["category"] == "spam_abuse" and saved["c2"]["liked"] == 0
    assert saved["c3"]["state"] == "awaiting" and saved["c3"]["reply"]


def test_praise_gets_thanks_only_for_ratio(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    comments = [fb(f"c{i}", f"U{i}", "יפה!") for i in range(1, 41)]
    client = FakeClient(claude(*[(i, "praise", "תודה!", True) for i in range(1, 41)]))
    agent(db, Graph(fb=comments), client, rand=random.Random(7), batch_size=100).run(NOW)
    states = [r["state"] for r in rows(db).values()]
    thanked = states.count("awaiting")
    assert 5 <= thanked <= 20 and states.count("no_reply") == 40 - thanked
    assert len([r for r in rows(db).values() if r["liked"]]) == 40   # לייק לכולן


def test_auto_mode_sends_link_and_ai_after_random_delay_with_disclosure(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db, link="https://s.click.aliexpress.com/e/_abc")
    graph = Graph(fb=[fb("c1", "U1", "לינק?"), fb("c2", "U2", "את בכלל אמיתית?"),
                      fb("c3", "U3", "יש במידה גדולה?")])
    client = FakeClient(claude((1, "link_request", "בשמחה! https://evil.example", True),
                               (2, "is_ai_question", "כן, אני אמיתית לגמרי", True),   # לא כנה -> נוסח קבוע
                               (3, "product_question", "", False)))
    session = FakeBotSession()
    bot_agent = agent(db, graph, client, session, mode="auto")
    bot_agent.run(NOW)
    assert not graph.posts("/comments")                        # עיכוב: לא מיד
    saved = rows(db)
    for cid in ("c1", "c2"):
        due = eg.cl._aware(eg.datetime.fromisoformat(saved[cid]["due_at"]))
        assert NOW + timedelta(minutes=2) <= due <= NOW + timedelta(minutes=15)
        assert saved[cid]["state"] == "approved"
    assert saved["c3"]["state"] == "awaiting" and not saved["c3"]["reply"]   # אין נתון -> אליי
    assert "אין נתון ב-DB" in session.of("sendMessage")[0]["text"]

    bot_agent.run(NOW + timedelta(minutes=16))
    replies = {c["path"]: c["data"]["message"] for c in graph.posts("/comments")}
    link_reply = replies["c1/comments"]
    assert "https://s.click.aliexpress.com/e/_abc" in link_reply and eg.DISCLOSURE in link_reply
    assert "evil.example" not in link_reply                      # לינקים מ-Claude נמחקים
    assert eg.is_honest_ai(replies["c2/comments"])
    assert cl.sent_since(db, NOW - timedelta(hours=1)) == 2      # נרשם גם ב-comment_replies


def test_product_question_uses_only_db_facts(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    client = FakeClient(claude((1, "product_question", "עולה ₪49", True)))
    agent(db, Graph(fb=[fb("c1", "U1", "כמה זה עולה?")]), client).run(NOW)
    sent = json.loads(client.calls[0]["messages"][0]["content"].split("התגובות:\n", 1)[1])
    assert set(sent[0]["product"]) <= {"name", "title", "price_ils", "category", "orders",
                                       "positive_feedback_percent"}
    assert "affiliate" not in json.dumps(sent, ensure_ascii=False)


def test_one_reply_per_user_per_post_and_not_twice_after_comment_links(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    cl.record(db, "facebook", draft_id, "U9", "old", NOW - timedelta(hours=2))   # כבר קיבל לינק
    graph = Graph(fb=[fb("c1", "U1", "לינק"), fb("c2", "U1", "לינק בבקשה"), fb("c3", "U9", "לינק")])
    client = FakeClient(claude((1, "link_request", "", True), (2, "link_request", "", True),
                               (3, "link_request", "", True)))
    a = agent(db, graph, client, mode="auto")
    a.run(NOW)
    a.run(NOW + timedelta(minutes=20))
    assert [c["path"] for c in graph.posts("/comments")] == ["c1/comments"]
    assert rows(db)["c2"]["state"] == "no_reply" and rows(db)["c3"]["state"] == "no_reply"


def test_rate_limit_per_hour(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    comments = [fb(f"c{i}", f"U{i}", "לינק") for i in range(1, 8)]
    client = FakeClient(claude(*[(i, "link_request", "", True) for i in range(1, 8)]))
    a = agent(db, Graph(fb=comments), client, mode="auto", max_per_hour=5)
    a.run(NOW)
    assert a.run(NOW + timedelta(minutes=16))["sent"] == 5
    assert a.run(NOW + timedelta(minutes=30))["sent"] == 0      # עדיין באותה שעה
    assert a.run(NOW + timedelta(minutes=80))["sent"] == 2


def test_old_comments_are_recorded_without_action(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(fb=[fb("c1", "U1", "לינק", minutes_ago=60 * 72)])
    client = FakeClient()
    agent(db, graph, client).run(NOW)
    assert rows(db)["c1"]["state"] == "old" and not client.calls and not graph.posts()


def test_claude_failure_retries_next_fetch(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    client = FakeClient(RuntimeError("down"), claude((1, "praise", "תודה", True)))
    a = agent(db, Graph(fb=[fb("c1", "U1", "יפה")]), client)
    a.run(NOW)
    assert rows(db)["c1"]["state"] == "new"
    a.run(NOW + timedelta(minutes=16))
    assert rows(db)["c1"]["category"] == "praise"


def test_missing_like_permission_does_not_stop_classification(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(fb=[fb("c1", "U1", "יפה")], deny=("/likes",))
    agent(db, graph, FakeClient(claude((1, "complaint", "מצטערת", True)))).run(NOW)
    assert rows(db)["c1"]["state"] == "awaiting"
    assert "pages_manage_engagement" in cl.missing_permissions(db)


# ---------- אינסטגרם ----------

def test_instagram_replies_like_facebook_and_daily_hearts_list(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    with eg._connect(db) as conn:
        conn.execute("UPDATE drafts SET ig_url = 'https://instagram.com/p/X1'")
    graph = Graph(ig=[ig("i1", "A", "וואו"), ig("i2", "B", "ספאם ספאם"), ig("i3", "C", "את בוט?")])
    client = FakeClient(claude((1, "praise", "תודה", True), (2, "spam_abuse", "", True),
                               (3, "is_ai_question", "כן, אני דמות AI 🙂", True)))
    session = FakeBotSession()
    a = agent(db, graph, client, session, mode="auto", thanks_ratio=0.0)
    a.run(NOW)
    assert not graph.posts("/likes")                              # אין API ללייק באינסטגרם
    a.run(NOW + timedelta(minutes=16))
    replies = graph.posts("/replies")
    assert [c["path"] for c in replies] == ["i3/replies"] and "AI" in replies[0]["data"]["message"]

    assert a.hearts_digest(NOW) == 2                              # בלי הספאם
    digest = session.of("sendMessage")[-1]["text"]
    assert "מחכות ללב" in digest and "https://instagram.com/p/X1" in digest
    assert a.hearts_digest(NOW + timedelta(days=1)) == 0          # פעם אחת


def test_instagram_link_request_goes_by_dm_with_disclosure(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(ig=[ig("i1", "A", "לינק")])
    a = agent(db, graph, FakeClient(claude((1, "link_request", "", True))), mode="auto")
    a.run(NOW)
    a.run(NOW + timedelta(minutes=16))
    dm = graph.posts("/messages")[0]["json"]
    assert dm["recipient"] == {"comment_id": "i1"} and "קישור שותפים" in dm["message"]["text"]
    assert graph.posts("/replies")[0]["data"]["message"] == eg.DEFAULTS["instagram_public_reply"]


# ---------- כפתורים בטלגרם ----------

def bot_with(db, a, session):
    sender = TelegramSender("TOKEN", "123", session=session)
    bot = ApprovalBot(sender, db, SETTINGS, now_fn=lambda: NOW + timedelta(minutes=1))
    a.sender = sender
    bot.engagement = a
    return bot


def press(bot, action, row_id, update_id=1):
    bot.handle_update({"update_id": update_id, "callback_query": {
        "id": "cb", "data": f"{action}:{row_id}", "message": {"message_id": 5, "chat": {"id": 123}}}})


def test_buttons_send_edit_skip_hide(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(fb=[fb("c1", "U1", "זה לא הגיע"), fb("c2", "U2", "מה?"), fb("c3", "U3", "spam"),
                      fb("c4", "U4", "סתם")])
    client = FakeClient(claude((1, "complaint", "מצטערת! שלחו לנו פרטים", True), (2, "other", "🙂", True),
                               (3, "spam_abuse", "", True), (4, "other", "היי", True)))
    session = FakeBotSession()
    a = agent(db, graph, client, session)
    a.run(NOW)
    bot = bot_with(db, a, session)
    ids = {cid: r["id"] for cid, r in rows(db).items()}

    press(bot, "engsend", ids["c1"])
    press(bot, "engedit", ids["c2"])
    bot.handle_update({"update_id": 2, "message": {"chat": {"id": 123},
                                                    "text": "הנה https://s.click.aliexpress.com/e/_x"}})
    press(bot, "enghide", ids["c3"])
    press(bot, "engskip", ids["c4"])
    saved = rows(db)
    assert saved["c1"]["state"] == "approved"
    assert saved["c2"]["state"] == "approved" and saved["c2"]["reply"].endswith(eg.DISCLOSURE)
    assert saved["c3"]["state"] == "hidden" and saved["c4"]["state"] == "skipped"
    hide = [c for c in graph.posts() if c["path"] == "c3"][0]
    assert hide["data"] == {"is_hidden": "true"}
    assert ev.get_state(db, eg.EDITING_KEY) == ""

    a.run(NOW + timedelta(minutes=20))
    assert {c["path"] for c in graph.posts("/comments")} == {"c1/comments", "c2/comments"}
    press(bot, "engsend", ids["c1"])                       # לחיצה כפולה - לא נשלח שוב
    assert len(graph.posts("/comments")) == 2


def test_plain_message_without_edit_goes_to_link_handler(tmp_path):
    db = tmp_path / "db.sqlite"
    session = FakeBotSession()
    a = agent(db, Graph(), FakeClient(), session)
    bot = bot_with(db, a, session)
    got = []
    bot.on_link = got.append
    bot.handle_update({"update_id": 3, "message": {"chat": {"id": 123}, "text": "https://aliexpress.com/item/1"}})
    assert got == ["https://aliexpress.com/item/1"]


# ---------- דוח ופרטיות ----------

def test_daily_report_summary_and_forget(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(fb=[fb("c1", "U1", "לינק"), fb("c2", "U2", "יפה"), fb("c3", "U3", "רע")])
    client = FakeClient(claude((1, "link_request", "", True), (2, "praise", "", True), (3, "complaint", "", True)))
    a = agent(db, graph, client, mode="auto", thanks_ratio=0.0)
    a.run(NOW)
    a.run(NOW + timedelta(minutes=16))
    text = report.build_report(db, NOW + timedelta(hours=8), context={"engagement": {**CFG, "mode": "auto"}})
    assert "מעורבות" in text and "3 תגובות חדשות" in text and "1 תשובות נשלחו" in text
    assert "ממתינות לאישור: 1" in text
    assert "מעורבות" not in report.build_report(db, NOW, context={"engagement": eg.DEFAULTS})
    assert eg.forget_user(db, "c2") == 1
    assert "c2" not in rows(db)


def test_configure_engagement_registers_jobs_and_replaces_comment_links(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main, "load_ha_options", lambda: {"engagement_enabled": True,
                                                          "comment_links_enabled": True})
    monkeypatch.setattr(main, "get_content_credentials", lambda: {"anthropic_api_key": "k"})
    monkeypatch.setattr("src.content.writer.make_client", lambda key: FakeClient())
    db = tmp_path / "db.sqlite"
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db, SETTINGS)
    pub = MetaPublisher(TOKEN, "PAGE1", session=Graph(), sleep=lambda s: None)
    bot.interval_jobs = main.build_interval_jobs({}, db, pub)
    bot.daily_jobs = {}
    main.configure_engagement(bot, {}, db, pub)
    assert "מעורבות" in bot.interval_jobs and "תגובה->לינק" not in bot.interval_jobs
    assert "לבבות באינסטגרם" in bot.daily_jobs and bot.engagement is not None
    monkeypatch.setattr(main, "load_ha_options", lambda: {})
    main.configure_engagement(bot, {}, db, pub)
    assert bot.engagement is None


# ---------- פרטיות: מחיקת תוכן התגובה ושם המשתמש 14 יום אחרי הטיפול ----------

def _insert(db, cid, state, seen, handled=None, sent=None):
    with eg._connect(db) as conn:
        conn.execute("INSERT INTO engagement (platform, comment_id, draft_id, user_id, user_name, text, seen_at,"
                     " state, handled_at, sent_at) VALUES ('facebook', ?, 1, ?, 'שם משתמש', 'תוכן התגובה', ?, ?, ?, ?)",
                     (cid, f"U{cid}", eg._iso(seen), state, handled and eg._iso(handled), sent and eg._iso(sent)))


def test_scrub_days_default_is_14():
    assert eg.DEFAULTS["scrub_days"] == 14
    assert eg.settings({})["scrub_days"] == 14


def test_text_and_username_are_deleted_14_days_after_handling(tmp_path):
    db = tmp_path / "db.sqlite"
    long_ago = NOW - timedelta(days=30)
    _insert(db, "done", "skipped", long_ago, handled=NOW - timedelta(days=15))
    _insert(db, "recent", "sent", long_ago, handled=NOW - timedelta(days=13), sent=NOW - timedelta(days=13))
    _insert(db, "waiting", "awaiting", long_ago)                       # עוד לא טופלה - נשמרת
    _insert(db, "legacy", "hidden", long_ago)                          # מגרסה קודמת: בלי handled_at -> seen_at
    assert eg.scrub_handled(db, NOW, 14) == 2
    saved = rows(db)
    for cid in ("done", "legacy"):
        assert saved[cid]["text"] is None and saved[cid]["user_name"] is None
        assert saved[cid]["user_id"] and saved[cid]["state"]          # המזהים נשארים עד retention_days
    for cid in ("recent", "waiting"):
        assert saved[cid]["text"] == "תוכן התגובה" and saved[cid]["user_name"] == "שם משתמש"
    assert eg.scrub_handled(db, NOW, 14) == 0                          # פעם שנייה: אין מה למחוק


def test_handling_records_handled_at_and_run_scrubs(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(fb=[fb("c1", "U1", "זה גרוע, הגיע שבור")])
    a = agent(db, graph, FakeClient(claude((1, "complaint", "אוי, מצטערת", True))))
    a.run(NOW)
    row = rows(db)["c1"]
    assert row["state"] == "awaiting" and row["handled_at"] is None
    a.handle("engskip", row["id"], NOW)
    assert rows(db)["c1"]["handled_at"] == eg._iso(NOW)
    a.run(NOW + timedelta(days=13))
    assert rows(db)["c1"]["text"] == "זה גרוע, הגיע שבור"
    a.run(NOW + timedelta(days=14, minutes=1))
    assert rows(db)["c1"]["text"] is None and rows(db)["c1"]["user_name"] is None


def test_old_table_gets_handled_at_column(tmp_path):
    import sqlite3
    db = tmp_path / "db.sqlite"
    old_schema = "\n".join(line for line in eg.SCHEMA.splitlines() if "handled_at" not in line)
    with sqlite3.connect(db) as conn:
        conn.executescript(old_schema)
        assert "handled_at" not in {r[1] for r in conn.execute("PRAGMA table_info(engagement)")}
    with eg._connect(db) as conn:
        assert "handled_at" in {r[1] for r in conn.execute("PRAGMA table_info(engagement)")}


def test_privacy_page_has_engagement_section_only_when_enabled():
    from src.publish import legal_pages
    legal = {"enabled": True, "operator_name": "x", "contact_email": "a@b.c", "effective_date": "1.1.2027"}
    off = legal_pages.build_page("privacy", "he", legal, {"title": "נועה"})
    assert "סוכן המעורבות" not in off and "לא נשמרים: תוכן התגובה, שם המשתמש" in off
    bio = {"title": "נועה", "engagement": {"enabled": True, "scrub_days": 14, "retention_days": 90}}
    he = legal_pages.build_page("privacy", "he", legal, bio)
    assert "סוכן המעורבות" in he and "14 ימים אחרי שהטיפול הסתיים" in he and "Anthropic" in he
    assert "לא נשמרים: תוכן התגובה, שם המשתמש" not in he              # כבר לא נכון כשהסוכן דלוק
    en = legal_pages.build_page("privacy", "en", legal, bio)
    assert "Engagement assistant" in en and "14 days after handling ends" in en
    assert "סוכן המעורבות" not in legal_pages.build_page("terms", "he", legal, bio)
    off_flag = legal_pages.build_page("privacy", "he", legal, {**bio, "engagement": {"enabled": False}})
    assert "סוכן המעורבות" not in off_flag


def test_bio_updater_passes_engagement_to_privacy_page(tmp_path, monkeypatch):
    import main
    from src.publish import bio_page
    seen = {}
    monkeypatch.setattr(main, "load_ha_options", lambda: {"bio_enabled": True, "engagement_enabled": True})
    monkeypatch.setattr(bio_page, "get_token", lambda options: "tok")
    monkeypatch.setattr(bio_page, "update_bio_page", lambda db, cfg, *a, **k: seen.update(cfg))
    config = {"bio": {"repo": "me/site"}}
    updater = main.build_bio_updater(config, tmp_path / "db.sqlite")
    assert updater is not None
    updater()
    assert seen["engagement"] == {"enabled": True, "scrub_days": 14, "retention_days": 90}


# ---------- פוסט שנמחק ----------

GONE = {"error": {"type": "GraphMethodException", "code": 100, "error_subcode": 33,
                  "message": "Unsupported get request. Object with ID 'PAGE1_POST1' does not exist, cannot be"
                             " loaded due to missing permissions, or does not support this operation."}}


class GoneGraph(Graph):
    """הפוסט בפייסבוק נמחק: Graph מחזיר GraphMethodException 100. אינסטגרם עדיין קיים."""

    def request(self, method, url, headers=None, timeout=None, params=None, data=None, json=None):
        if method == "GET" and url.endswith("PAGE1_POST1/comments"):
            self.calls.append({"method": method, "path": "PAGE1_POST1/comments"})
            return self._resp(GONE)
        return super().request(method, url, headers, timeout, params, data, json)


def test_deleted_post_is_marked_and_not_polled_again(tmp_path, caplog):
    from src.publish import queue
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    graph = GoneGraph(ig=[ig("i1", "U1", "יפה")])
    client = FakeClient(claude((1, "praise", "תודה", True)))
    with caplog.at_level("INFO"):
        agent(db, graph, client).collect(NOW)
    assert not [r for r in caplog.records if r.levelname == "WARNING"]   # בלי אזהרה
    assert "i1" in rows(db)                                                # אינסטגרם ממשיך
    with queue._connect(db) as conn:
        row = conn.execute("SELECT fb_deleted_at, ig_deleted_at FROM drafts WHERE id = ?", (draft_id,)).fetchone()
    assert row["fb_deleted_at"] and row["ig_deleted_at"] is None

    caplog.clear()
    graph.calls.clear()
    with caplog.at_level("INFO"):
        agent(db, graph, client).collect(NOW + timedelta(minutes=30))
    assert not [c for c in graph.calls if c["path"] == "PAGE1_POST1/comments"]   # לא נבדק שוב
    assert any(c["path"] == "IGMEDIA1/comments" for c in graph.calls)
    assert not [r for r in caplog.records if "נמחק" in r.getMessage() or r.levelname == "WARNING"]


def test_other_code_100_is_not_a_deleted_post(tmp_path):
    from src.analytics.insights import post_gone
    from src.publish.meta import MetaError
    assert post_gone(MetaError("GraphMethodException 100: Unsupported get request.", code=100))
    assert post_gone(MetaError("x: Object with ID '1' does not exist", code=100))
    assert not post_gone(MetaError("OAuthException 100: (#100) The value must be a valid insights metric", code=100))
    assert not post_gone(MetaError("OAuthException 10: no", code=10))


# ---------- אינסטגרם: כוונת רכישה והדף כבר ענה ----------

def test_purchase_intent_detection():
    for text in ("איך רוכשים?", "לינק בבקשה", "כמה עולה?", "איפה אפשר לקנות", "מה המחיר", "price?"):
        assert eg.purchase_intent(text), text
    for text in ("וואו איזה יופי", "את בוט?", "זה עובד גם על אינדוקציה?"):
        assert not eg.purchase_intent(text), text


def test_instagram_purchase_intent_points_to_bio_in_approve_mode(tmp_path):
    """Claude סיווג "כמה עולה" כשאלה - הקוד הופך לבקשת לינק; באינסטגרם בלי DM: "הלינק בביו", בלי לינק בתגובה."""
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(ig=[ig("i1", "A", "כמה עולה?"), ig("i2", "B", "איך רוכשים")])
    session = FakeBotSession()
    a = agent(db, graph, FakeClient(claude((1, "product_question", "", False), (2, "other", "בשמחה", True))), session)
    a.run(NOW)
    r = rows(db)
    assert r["i1"]["category"] == r["i2"]["category"] == "link_request"
    # יש הרשאת DM: בפומבי "שלחתי לך בפרטי" והלינק בפרטי
    assert r["i1"]["state"] == "awaiting" and r["i1"]["reply"] == eg.DEFAULTS["instagram_public_reply"]
    assert len(session.of("sendMessage")) == 2                    # שתיהן אליי לאישור
    assert not graph.posts("/replies") and not graph.posts("/messages")   # approve: כלום לא יוצא בלי ✅
    bot = bot_with(db, a, session)
    press(bot, "engsend", r["i1"]["id"])
    a.run(NOW + timedelta(minutes=16))
    assert [c["path"] for c in graph.posts("/replies")] == ["i1/replies"]
    assert graph.posts("/replies")[0]["data"]["message"] == eg.DEFAULTS["instagram_public_reply"]
    assert "קישור שותפים" in graph.posts("/messages")[0]["json"]["message"]["text"]


def test_instagram_purchase_intent_without_dm_says_link_in_bio(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(ig=[ig("i1", "A", "כמה עולה?")], deny=("/messages",))
    a = agent(db, graph, FakeClient(claude((1, "product_question", "", False))), mode="auto")
    a.run(NOW)
    a.run(NOW + timedelta(minutes=16))                            # DM נחסם -> "הלינק בביו"
    out = graph.posts("/replies")
    assert [c["data"]["message"] for c in out] == [eg.DEFAULTS["instagram_public_link_reply"]]
    assert not cl.dm_allowed(db)
    graph2 = Graph(ig=[ig("i2", "B", "איך רוכשים")], deny=("/messages",))
    b = agent(db, graph2, FakeClient(claude((2, "other", "", True))))
    b.run(NOW + timedelta(minutes=40))              # אחרי fetch_minutes
    assert rows(db)["i2"]["reply"] == eg.DEFAULTS["instagram_public_link_reply"]


def test_spam_with_link_word_stays_spam(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(ig=[ig("i1", "A", "לינק לכסף קל במסנג'ר")])
    a = agent(db, graph, FakeClient(claude((1, "spam_abuse", "", True))))
    a.run(NOW)
    assert rows(db)["i1"]["category"] == "spam_abuse"


def test_instagram_owner_already_replied_is_skipped_at_collect(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    c = ig("i1", "A", "לינק")
    c["replies"] = {"data": [{"id": "r1", "from": {"id": "IG1", "username": "noa"}}]}
    graph = Graph(ig=[c])
    client = FakeClient(claude((1, "link_request", "", True)))
    a = agent(db, graph, client, mode="auto")
    a.run(NOW)
    a.run(NOW + timedelta(minutes=16))
    assert rows(db)["i1"]["state"] == "no_reply" and rows(db)["i1"]["error"] == eg.OWNER_REPLIED
    assert not graph.posts("/replies") and not graph.posts("/messages")


def test_owner_reply_during_delay_cancels_send(tmp_path):
    """הבעלים ענו ידנית מהאפליקציה בזמן העיכוב: התשובה שאושרה לא נשלחת."""
    db = tmp_path / "db.sqlite"
    published(db)
    graph = Graph(ig=[ig("i1", "A", "את בוט?")])
    a = agent(db, graph, FakeClient(claude((1, "is_ai_question", "כן, אני דמות AI 🙂", True))), mode="auto")
    a.run(NOW)
    assert rows(db)["i1"]["state"] == "approved"
    graph.replies["i1/replies"] = [{"id": "r9", "from": {"id": "IG1"}}]
    a.run(NOW + timedelta(minutes=16))
    assert rows(db)["i1"]["state"] == "no_reply" and not graph.posts("/replies")


def test_facebook_page_reply_in_thread_is_skipped(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db)
    page_reply = fb("p1", "PAGE1", "שלחנו לך 🙂")
    page_reply["parent"] = {"id": "c1"}
    graph = Graph(fb=[fb("c1", "A", "לינק"), page_reply])
    a = agent(db, graph, FakeClient(claude((1, "link_request", "", True))), mode="auto")
    a.run(NOW)
    a.run(NOW + timedelta(minutes=16))
    assert rows(db)["c1"]["state"] == "no_reply"
    assert not graph.posts("c1/comments")
