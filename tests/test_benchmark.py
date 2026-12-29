"""חוכמת ההמונים (src/research/benchmark.py) - עם Graph ו-Claude מזויפים."""

import json
import os
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.publish.meta import MetaError
from src.research import benchmark

NOW = datetime(2026, 12, 27, 10, 0)


def media(i, likes, comments, product="REELS", days_ago=2, url=""):
    return {"id": f"m{i}", "caption": f"כיתוב {i}", "like_count": likes, "comments_count": comments,
            "media_type": "VIDEO" if product == "REELS" else "IMAGE", "media_product_type": product,
            "media_url": url, "thumbnail_url": "", "permalink": f"https://instagram.com/reel/m{i}",
            "timestamp": (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S+0000")}


class FakePublisher:
    ig_user_id = "17841"
    token = "SECRET"

    def __init__(self, accounts, error_code=None, no_views=False):
        self.accounts, self.error_code, self.no_views = accounts, error_code, no_views
        self.calls = []

    def _request(self, method, path, token, params=None, **kw):
        self.calls.append(params["fields"])
        if self.error_code:
            raise MetaError("OAuthException: (#10) Application does not have permission", code=self.error_code)
        if self.no_views and "view_count" in params["fields"]:
            raise MetaError("(#100) Tried accessing nonexisting field (view_count)", code=100)
        name = params["fields"].split("username(")[1].split(")")[0]
        if name not in self.accounts:
            raise MetaError("(#110) Invalid user id", code=110)
        followers, items = self.accounts[name]
        return {"business_discovery": {"username": name, "followers_count": followers, "media_count": len(items),
                                       "media": {"data": items}}}


def test_engagement_rate():
    assert benchmark.engagement_rate(90, 10, 1000) == 0.1
    assert benchmark.engagement_rate(5, 0, 0) is None


def test_collect_stores_only_reels_and_ranks_by_engagement(tmp_path):
    db = tmp_path / "db.sqlite"
    pub = FakePublisher({"big": (100_000, [media(1, 1000, 100), media(2, 5000, 0, product="FEED")]),
                         "small": (1_000, [media(3, 200, 50), media(4, 10, 0)])})
    got = benchmark.collect(pub, db, ["big", "small", "missing"], NOW)
    assert got["ok"] == {"big": 1, "small": 2}
    assert "missing" in got["failed"] and not got["blocked"]
    top = benchmark.top_reels(db, NOW, 30, 10, 3)
    assert [r["media_id"] for r in top] == ["m3", "m1", "m4"]      # 25% > 1.1% > 1% (לפי עוקבים, לא לייקים)
    assert top[0]["engagement_rate"] == 0.25
    assert all("SECRET" not in c for c in pub.calls)               # הטוקן לא בשדות / ב-URL


def test_top_reels_caps_per_account_and_drops_old(tmp_path):
    db = tmp_path / "db.sqlite"
    pub = FakePublisher({"a": (1000, [media(i, 100 - i, 0) for i in range(5)] + [media(9, 999, 0, days_ago=60)])})
    benchmark.collect(pub, db, ["a"], NOW)
    top = benchmark.top_reels(db, NOW, days=30, n=10, per_account=3)
    assert [r["media_id"] for r in top] == ["m0", "m1", "m2"]      # m9 ישן, ורק 3 מכל חשבון


def test_blocked_app_stops_with_the_reason(tmp_path):
    pub = FakePublisher({}, error_code=10)
    got = benchmark.collect(pub, tmp_path / "db.sqlite", ["a", "b"], NOW)
    assert "ads_read" in got["blocked"] and "App Review" in got["blocked"]
    assert len(pub.calls) == 1                                    # לא ממשיכים לנסות את כל הרשימה
    assert "_blocked" in benchmark.verify(pub, ["a", "b"])


def test_view_count_unavailable_falls_back(tmp_path):
    pub = FakePublisher({"a": (1000, [media(1, 10, 1)])}, no_views=True)
    acc = benchmark.fetch_account(pub, "a")
    assert acc["followers"] == 1000 and len(acc["media"]) == 1
    assert "view_count" not in pub.calls[-1]


def test_verify_reports_each_account():
    pub = FakePublisher({"a": (1234, [media(1, 1, 1), media(2, 1, 1, product="FEED")])})
    got = benchmark.verify(pub, ["a", "nope"])
    assert got["a"].startswith("ok · 1,234") and "1 רילס" in got["a"]
    assert "Invalid" in got["nope"]


def test_frames_from_thumbnail_when_no_media_url(tmp_path):
    class Session:
        def get(self, url, timeout):
            return SimpleNamespace(content=b"\xff\xd8jpeg", raise_for_status=lambda: None)
    reel = {"media_id": "m1", "media_url": "", "thumbnail_url": "https://cdn/x.jpg"}
    got = benchmark.frames_for(reel, tmp_path, count=2, session=Session())
    assert got["source"] == "thumbnail" and got["frames"][0][0] == "תמונת שער"
    assert benchmark.frames_for({"media_id": "m2"}, tmp_path)["source"] == "none"


class FakeClient:
    def __init__(self, payload):
        self.payload, self.calls = payload, []
        self.messages = self
        self.beta = SimpleNamespace(messages=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(stop_reason="end_turn", model=kwargs["model"],
                               content=[SimpleNamespace(type="text", text=json.dumps(self.payload))],
                               usage=SimpleNamespace(input_tokens=5000, output_tokens=800))


ANALYSIS = {"reels": [{"n": 1, "hook_type": "בעיה", "first_second": "יד שופכת קפה", "length": "12s",
                       "structure": "בעיה -> מוצר -> תוצאה", "cta": "שמרו"}],
            "patterns": ["פותחים בבעיה שרואים בשנייה הראשונה", "מחיר על המסך עד שנייה 5"],
            "avoid": ["פתיחה בלוגו"], "summary": "בעיה ויזואלית מנצחת."}


def test_analyze_respects_cost_cap_before_calling(tmp_path):
    client = FakeClient(ANALYSIS)
    reels = [{"media_id": "m1", "username": "a", "followers": 1000, "like_count": 10, "comments_count": 1,
              "engagement_rate": 0.011, "caption": "x" * 400}]
    cfg = {**benchmark.DEFAULTS, "cost_cap_usd": 0.0001}
    with pytest.raises(benchmark.BenchmarkError, match="מעל התקרה"):
        benchmark.analyze(client, reels, {}, cfg)
    assert client.calls == []
    got = benchmark.analyze(client, reels, {}, {**benchmark.DEFAULTS})
    assert got["patterns"] == ANALYSIS["patterns"]
    assert got["cost_usd"] == pytest.approx((5000 * 4 + 800 * 20) / 1e6)
    assert got["cost_estimate"] <= 1.0
    assert client.calls[0]["output_config"]["format"]["type"] == "json_schema"


def test_run_writes_report_patterns_and_notifies(tmp_path):
    db = tmp_path / "db.sqlite"
    pub = FakePublisher({"a": (1000, [media(1, 100, 10), media(2, 50, 5)])})
    sent = []
    cfg = {**benchmark.DEFAULTS, "accounts": ["a"], "enabled": True}
    text = benchmark.run(pub, FakeClient(ANALYSIS), db, cfg, NOW, tmp_path / "w", notify=sent.append)
    assert "מה עובד השבוע" in text and "פותחים בבעיה" in text and "@a" in text
    assert sent == [text]
    patterns = (tmp_path / cfg["patterns_file"]).read_text(encoding="utf-8")
    assert "מחיר על המסך" in patterns and "כיתוב 1" not in patterns   # דפוסים, בלי כיתובים


def test_run_blocked_reports_reason_without_claude(tmp_path):
    client = FakeClient(ANALYSIS)
    cfg = {**benchmark.DEFAULTS, "accounts": ["a"]}
    text = benchmark.run(FakePublisher({}, error_code=10), client, tmp_path / "db.sqlite", cfg, NOW, tmp_path)
    assert "⛔" in text and client.calls == []


def test_writer_context_only_when_enabled_and_fresh(tmp_path):
    db = tmp_path / "db.sqlite"
    path = tmp_path / "benchmark_patterns.md"
    path.write_text("# מה עובד\n- פותחים בבעיה\n", encoding="utf-8")
    on = {"research": {"benchmark": {"enabled": True}}}
    now = datetime.now()
    assert "פותחים בבעיה" in benchmark.writer_context(on, db, now)
    assert benchmark.writer_context({}, db, now) == ""                          # כבוי כברירת מחדל
    assert benchmark.writer_context(on, db, now, {"benchmark_enabled": False}) == ""
    old = time.time() - 20 * 86400
    os.utime(path, (old, old))
    assert benchmark.writer_context(on, db, now) == ""                          # ישן מ-14 ימים


def test_with_benchmark_appends_to_extra_context(tmp_path, monkeypatch):
    from src.content import runner
    monkeypatch.setattr(benchmark, "writer_context", lambda *a, **k: "השראה: פותחים בבעיה")
    cfg = runner.with_benchmark({"extra_context": "חג"}, {}, tmp_path / "db", NOW)
    assert cfg["extra_context"] == "חג\n\nהשראה: פותחים בבעיה"
    monkeypatch.setattr(benchmark, "writer_context", lambda *a, **k: "")
    assert runner.with_benchmark({"x": 1}, {}, tmp_path / "db", NOW) == {"x": 1}


def test_feature_registered_and_off_by_default():
    from src.core.features import FEATURES
    assert FEATURES["benchmark"][0] == "benchmark_enabled"
    text = Path("addon/config.yaml").read_text(encoding="utf-8")
    assert "benchmark_enabled: false" in text and "benchmark_enabled: bool" in text
    assert benchmark.settings({})["enabled"] is False
    assert benchmark.weekly_due(datetime(2026, 12, 27), benchmark.DEFAULTS)      # ראשון
