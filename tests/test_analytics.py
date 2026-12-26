"""בדיקות לאנליסט: איסוף insights מ-Graph (mock), דילוג על metric חסר, וסיכום בדוח."""

import json
from types import SimpleNamespace

from src.analytics.insights import InsightsCollector, latest_metrics, recent_posts, save_metrics
from src.analytics.summary import averages, performance_lines, post_stats
from src.delivery import report
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.publish import queue
from src.publish.meta import MetaPublisher
from tests.test_approval import SETTINGS, FakeBotSession, a_draft, at

TOKEN, PAGE_TOKEN = "USER-SECRET", "PAGE-SECRET"


class FakeInsightsGraph:
    """Graph מזויף ל-insights. denied = metrics שמחזירים שגיאת הרשאה."""

    def __init__(self, denied=(), views=100):
        self.calls, self.denied, self.views = [], set(denied), views

    @staticmethod
    def _resp(payload):
        return SimpleNamespace(status_code=200, json=lambda: payload)

    def _error(self, message):
        return self._resp({"error": {"type": "OAuthException", "code": 10, "message": message}})

    def request(self, method, url, headers=None, timeout=None, params=None, data=None):
        path = url.replace("https://graph.facebook.com/", "")
        self.calls.append({"path": path, "params": params, "headers": headers})
        if path == "PAGE1":
            return self._resp({"access_token": PAGE_TOKEN})
        if path.endswith("/video_insights"):
            if "fb_views" in self.denied:
                return self._error("(#10) Application does not have permission for this action")
            if params["metric"] == "post_video_avg_time_watched":
                return self._resp({"data": [{"name": "post_video_avg_time_watched", "values": [{"value": 6500}]}]})
            return self._resp({"data": [{"name": "blue_reels_play_count", "values": [{"value": self.views}]}]})
        if params == {"fields": "length"}:
            return self._resp({"length": 20.0, "id": path})
        if path.startswith("PAGE1_"):
            if params["fields"].startswith("reactions"):
                return self._resp({"reactions": {"data": [], "summary": {"total_count": 7}}, "id": path})
            if params["fields"].startswith("comments"):
                return self._resp({"comments": {"data": [], "summary": {"total_count": 4}}, "id": path})
            if "fb_shares" in self.denied:
                return self._error("(#100) Tried accessing nonexisting field (shares)")
            return self._resp({"id": path})  # בלי שיתופים: אין שדה shares
        if path.endswith("/insights"):
            wanted = params["metric"].split(",")
            bad = [m for m in wanted if m in self.denied]
            if bad:
                return self._error(f"(#100) metric[0] must be one of the following values: {bad[0]}")
            values = {"views": self.views * 2, "reach": 150, "likes": 12, "comments": 3, "saved": 5,
                      "shares": 2, "ig_reels_avg_watch_time": 8000}
            return self._resp({"data": [{"name": m, "period": "lifetime", "values": [{"value": values[m]}]}
                                        for m in wanted]})
        raise AssertionError(f"unexpected {path}")


def publisher(graph):
    return MetaPublisher(TOKEN, "PAGE1", session=graph, sleep=lambda s: None, ig_user_id="IG1")


def published(db, pid="1", when=None, music="freepd_funshine.mp3", category="kitchen_storage"):
    draft = a_draft(pid)
    draft.music_track = music
    draft.product.category = category
    when = when or at(12, 9)
    draft_id = queue.add_draft(db, draft, when)
    queue.approve(db, draft_id, when, SETTINGS["slots"])
    queue.start_publishing(db, draft_id, when)
    queue.finish_publishing(db, draft_id, when,
                            fb={"video_id": f"V{pid}", "post_id": f"P{pid}", "url": "u", "comment_id": "C"},
                            ig={"media_id": f"M{pid}", "container_id": "C", "url": "u"})
    return draft_id


def test_collects_facebook_and_instagram_metrics(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    graph = FakeInsightsGraph()
    saved = InsightsCollector(publisher(graph), db).collect(at(14, 21))
    assert saved == {"facebook": 6, "instagram": 7, "posts": 1}
    metrics = latest_metrics(db)[draft_id]
    assert metrics["facebook"] == {"views": 100, "comments": 4, "shares": 0,
                                   "avg_watch_ms": 6500, "length_s": 20, "likes": 7}
    assert metrics["instagram"] == {"views": 200, "reach": 150, "likes": 12, "comments": 3,
                                    "saves": 5, "shares": 2, "avg_watch_ms": 8000}
    ig_calls = [c for c in graph.calls if c["path"] == "M1/insights"
                and c["params"]["metric"] != "ig_reels_avg_watch_time"]
    assert len(ig_calls) == 1  # בקשה אחת כשהכול עובד (זמן הצפייה בבקשה נפרדת)
    for call in graph.calls:
        assert TOKEN not in call["path"] and PAGE_TOKEN not in json.dumps(call["params"] or {})


def test_missing_or_denied_metrics_are_skipped_and_logged(tmp_path, caplog):
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    collector = InsightsCollector(publisher(FakeInsightsGraph(denied={"fb_views", "saved", "shares"})), db)
    collector.collect(at(14, 21))
    metrics = latest_metrics(db)[draft_id]
    assert "views" not in metrics["facebook"] and metrics["facebook"]["comments"] == 4
    assert metrics["instagram"] == {"views": 200, "reach": 150, "likes": 12, "comments": 3, "avg_watch_ms": 8000}
    assert set(collector.skipped) == {"facebook:views", "facebook:avg_watch", "instagram:saves",
                                      "instagram:shares"}
    assert "דולג" in caplog.text


def test_only_last_14_days_and_daily_snapshot_upsert(tmp_path):
    db = tmp_path / "db.sqlite"
    published(db, "old", when=at(1, 9))
    recent = published(db, "new", when=at(12, 9))
    assert [r["id"] for r in recent_posts(db, at(16, 21))] == [recent]
    save_metrics(db, recent, "instagram", {"views": 10}, at(14, 21))
    save_metrics(db, recent, "instagram", {"views": 20}, at(14, 22))  # אותו יום - מתעדכן
    save_metrics(db, recent, "instagram", {"views": 30}, at(15, 21))
    assert latest_metrics(db)[recent]["instagram"]["views"] == 30


def test_summary_top3_and_averages(tmp_path):
    db = tmp_path / "db.sqlite"
    ids = [published(db, str(i), when=at(12, 6 + i), category=cat, music=music)
           for i, (cat, music) in enumerate([("kitchen_storage", "freepd_funshine.mp3"),
                                             ("cleaning", "freepd_funshine.mp3"),
                                             ("cleaning", "freepd_city_sunshine.mp3"),
                                             ("cookware", "freepd_city_sunshine.mp3")])]
    for draft_id, views in zip(ids, [100, 400, 200, 50]):
        save_metrics(db, draft_id, "instagram", {"views": views, "likes": 1}, at(14, 21))
        save_metrics(db, draft_id, "facebook", {"views": views / 2}, at(14, 21))
    niches = {"kitchen_storage": "kitchen", "cookware": "kitchen", "cleaning": "home"}
    stats = post_stats(db, niches)
    assert dict((k, round(v)) for k, v, _ in averages(stats, "niche")) == {"home": 450, "kitchen": 112}
    assert averages(stats, "music")[0][0] == "Funshine"
    lines = "\n".join(performance_lines(db, niches))
    assert "1. מתקן לספוג לכיור · 600 צפיות (📘 200 · 📸 400)" in lines
    assert lines.count("צפיות (") == 3  # רק 3 מובילים
    assert "ממוצע לפי נישה: בית 450 (2) · מטבח 112 (2)" in lines
    assert "ממוצע לפי סלוט" in lines and "ממוצע לפי מוזיקה: Funshine" in lines


def test_report_without_metrics_has_no_performance_section(tmp_path):
    assert "ביצועים" not in report.build_report(tmp_path / "db.sqlite", at(14, 21))


def test_daily_jobs_run_once_before_report_and_failures_dont_block(tmp_path):
    db = tmp_path / "db.sqlite"
    ran = []

    def boom(now):
        raise RuntimeError("graph down")
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db, SETTINGS,
                      now_fn=lambda: at(14, 21),
                      daily_jobs={"אנליסט": boom, "שני": lambda now: ran.append(now)})
    assert bot.maybe_send_report() is True
    assert len(ran) == 1
    bot.run_daily_jobs(at(14, 22))
    assert len(ran) == 1
    from src.core.events import events
    assert any(e["kind"] == "אנליסט" and "graph down" in e["message"] for e in events(db))


def test_daily_jobs_run_even_when_report_is_off(tmp_path):
    """report_time ריק מכבה רק את הדוח: האנליסט וההזמנות עדיין רצים פעם ביום (גם אחרי הפעלה מחדש)."""
    db = tmp_path / "db.sqlite"
    ran = []
    clock = [at(14, 20)]

    def make_bot():
        return ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db,
                           {**SETTINGS, "report_time": ""}, now_fn=lambda: clock[0],
                           daily_jobs={"הזמנות": lambda now: ran.append(now)})
    bot = make_bot()
    assert bot.maybe_send_report() is False and ran == []        # לפני 21:00
    clock[0] = at(14, 21, 5)
    assert bot.maybe_send_report() is False and len(ran) == 1
    make_bot().maybe_send_report()                                # הפעלה מחדש באותו יום
    assert len(ran) == 1
    clock[0] = at(15, 21, 5)
    make_bot().maybe_send_report()
    assert len(ran) == 2


class ReelsGraph(FakeInsightsGraph):
    """הבקשה המשותפת לשני ה-metrics נכשלת; כל אחד לבד מחזיר ערך. post_id נשלף מהווידאו."""

    def request(self, method, url, headers=None, timeout=None, params=None, data=None):
        path = url.replace("https://graph.facebook.com/", "")
        if path.endswith("/video_insights"):
            self.calls.append({"path": path, "params": params, "headers": headers})
            metric = params["metric"]
            if "," in metric:
                return self._error("(#100) Invalid metric combination")
            value = {"blue_reels_play_count": 40, "fb_reels_total_plays": 57,
                     "post_video_avg_time_watched": 5000}[metric]
            return self._resp({"data": [{"name": metric, "values": [{"value": value}]}]})
        if path == "V1" and params == {"fields": "post_id"}:
            self.calls.append({"path": path, "params": params, "headers": headers})
            return self._resp({"post_id": "P9", "id": "V1"})
        return super().request(method, url, headers, timeout, params, data)


def test_facebook_views_fall_back_per_metric_and_take_highest(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    InsightsCollector(publisher(ReelsGraph()), db).collect(at(14, 21))
    assert latest_metrics(db)[draft_id]["facebook"]["views"] == 57     # fb_reels_total_plays (כולל חוזרות)


def test_missing_post_id_is_backfilled_and_saved(tmp_path):
    import sqlite3
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET fb_post_id = NULL WHERE id = ?", (draft_id,))
    graph = ReelsGraph()
    InsightsCollector(publisher(graph), db).collect(at(14, 21))
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT fb_post_id FROM drafts WHERE id = ?", (draft_id,)).fetchone()[0] == "P9"
    assert latest_metrics(db)[draft_id]["facebook"]["comments"] == 4  # התגובות נאספו מהפוסט שנמצא


def test_report_marks_uncollected_views_and_lists_posts_without_data(tmp_path):
    db = tmp_path / "db.sqlite"
    first = published(db, "1")
    published(db, "2", when=at(13, 9))
    save_metrics(db, first, "facebook", {"comments": 2}, at(14, 21))   # הצפיות לא נאספו
    save_metrics(db, first, "instagram", {"views": 30}, at(14, 21))
    text = "\n".join(performance_lines(db, now=at(14, 21)))
    assert "📘 —" in text and "📸 30" in text
    assert "⏳ עוד בלי נתונים:" in text                                  # הפוסט השני לא נעלם


class DeletedIgGraph(FakeInsightsGraph):
    """הריל באינסטגרם נמחק: כל בקשה ל-M1 מחזירה GraphMethodException 100."""

    def request(self, method, url, headers=None, timeout=None, params=None, data=None):
        path = url.replace("https://graph.facebook.com/", "")
        if path.startswith("M1"):
            self.calls.append({"path": path, "params": params, "headers": headers})
            return self._resp({"error": {"type": "GraphMethodException", "code": 100, "error_subcode": 33,
                                         "message": "Unsupported get request. Object with ID 'M1' does not exist"}})
        return super().request(method, url, headers, timeout, params, data)


def test_deleted_post_is_marked_and_not_polled_again(tmp_path, caplog):
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    graph = DeletedIgGraph()
    with caplog.at_level("INFO"):
        saved = InsightsCollector(publisher(graph), db).collect(at(14, 21))
    assert saved["facebook"] == 6 and saved["instagram"] == 0
    assert not [r for r in caplog.records if r.levelname == "WARNING"]
    assert len([c for c in graph.calls if c["path"].startswith("M1")]) == 1   # בלי ניסיון metric-metric
    with queue._connect(db) as conn:
        row = dict(conn.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone())
    assert row["ig_deleted_at"] and not row["fb_deleted_at"]

    graph.calls.clear()
    InsightsCollector(publisher(graph), db).collect(at(15, 21))
    assert not [c for c in graph.calls if c["path"].startswith("M1")]
    assert any(c["path"] == "V1/video_insights" for c in graph.calls)   # פייסבוק ממשיך


# ---------- רילס השבוע בדוח היומי ----------

def test_weekly_reels_with_watch_percent_and_top_bottom(tmp_path):
    from src.analytics.summary import reel_lines, reel_week
    db = tmp_path / "db.sqlite"
    ids = [published(db, str(i), when=at(12, 6 + i)) for i in range(3)]
    old = published(db, "9", when=at(1, 9))                      # מחוץ לשבוע
    for draft_id, views in zip(ids, [300, 1200, 40]):
        save_metrics(db, draft_id, "facebook", {"views": views / 2, "avg_watch_ms": 10000, "length_s": 20,
                                                "likes": 2, "comments": 1}, at(14, 21))
        save_metrics(db, draft_id, "instagram", {"views": views / 2, "avg_watch_ms": 5000, "likes": 3,
                                                 "saves": 4, "comments": 1}, at(14, 21))
    save_metrics(db, old, "instagram", {"views": 99999}, at(14, 21))
    reels = reel_week(db, at(14, 21))
    assert [r["id"] for r in reels] == [ids[1], ids[0], ids[2]]
    assert round(reels[0]["watch_s"], 1) == 7.5 and round(reels[0]["watch_pct"]) == 38   # משוקלל: (10+5)/2 מתוך 20
    assert reels[0]["likes"] == 5 and reels[0]["saves"] == 4 and reels[0]["comments"] == 2
    text = "\n".join(reel_lines(db, at(14, 21)))
    assert "רילס ב-7 ימים" in text and text.count("• ") == 3
    assert "⏱️ 38% (7.5ש')" in text and "🔖 4" in text and "🔗 0" in text
    assert "🏆 הכי טוב:" in text and "🐢 הכי חלש:" in text and "(40)" in text


def test_weekly_reels_without_length_show_seconds_and_no_data_no_section(tmp_path):
    from src.analytics.summary import reel_lines
    db = tmp_path / "db.sqlite"
    assert reel_lines(db, at(14, 21)) == []
    draft_id = published(db)
    save_metrics(db, draft_id, "instagram", {"views": 50, "avg_watch_ms": 4200}, at(14, 21))
    text = "\n".join(reel_lines(db, at(14, 21)))
    assert "⏱️ 4.2ש'" in text and "🏆" not in text               # ריל אחד: בלי טוב / חלש


def test_daily_report_includes_weekly_reels(tmp_path):
    from src.delivery.report import build_report
    db = tmp_path / "db.sqlite"
    draft_id = published(db)
    save_metrics(db, draft_id, "instagram", {"views": 50, "saves": 2}, at(14, 21))
    assert "רילס ב-7 ימים" in build_report(db, at(14, 21))
