"""A/B לפי תגיות (src/analytics/ab.py)."""

import json
from datetime import datetime

from src.analytics import ab


def test_tags_from_draft_data():
    assert ab.tags_for({"noa_opening": "on", "hook_type": "question", "template": "images",
                        "template_variant": "img_parallax"}) == {
        "noa_opening": "on", "hook_type": "question", "media": "images", "template": "img_parallax"}
    assert ab.tags_for({"no_noa": True, "template": "video_first"}) == {
        "noa_opening": "off", "media": "video", "template": "video_first"}
    assert ab.tags_for({}) == {}                       # טיוטה ישנה: בלי תגיות שלא ידועות


def rows(tag, value, pcts):
    return [{"tags": {tag: value}, "watch_pct": p} for p in pcts]


def test_no_winner_without_enough_data():
    data = rows("noa_opening", "on", [60, 62, 58]) + rows("noa_opening", "off", [30, 31, 29])
    got = ab.compare(data)["noa_opening"]
    assert got["winner"] == "" and "צריך עוד" in got["note"]
    assert got["arms"]["on"] == {"n": 3, "mean": 60.0}


def test_winner_with_enough_data_and_clear_gap():
    data = rows("media", "video", [60, 62, 58, 61, 59, 63, 57, 60]) + rows("media", "images", [40, 42, 38, 41, 39, 43, 37, 40])
    got = ab.compare(data)["media"]
    assert got["winner"] == "video" and got["note"].startswith("🏆")


def test_gap_inside_noise_is_not_a_winner():
    data = (rows("hook_type", "a", [20, 80, 30, 70, 25, 75, 35, 65])
            + rows("hook_type", "b", [15, 85, 25, 75, 20, 70, 30, 60]))
    got = ab.compare(data)["hook_type"]
    assert got["winner"] == "" and "בתוך הרעש" in got["note"]


def test_single_value_has_no_comparison_and_missing_watch_is_skipped():
    got = ab.compare(rows("template", "img_parallax", [50] * 9) + [{"tags": {"template": "x"}, "watch_pct": None}])
    assert got["template"]["note"] == "רק ערך אחד - אין השוואה"


def test_report_lines_with_sample_sizes(monkeypatch):
    fake = rows("noa_opening", "on", [70] * 8) + rows("noa_opening", "off", [40] * 8)
    monkeypatch.setattr(ab, "tagged_reels", lambda db, now, days: fake)
    lines = ab.report_lines(None, datetime(2026, 12, 28))
    assert "A/B" in lines[0] and "16 רילס" in lines[0]
    assert "on 70% (n=8)" in lines[1] and "🏆 on" in lines[1]
    monkeypatch.setattr(ab, "tagged_reels", lambda db, now, days: [])
    assert ab.report_lines(None, datetime(2026, 12, 28)) == []


def test_set_video_saves_noa_opening(tmp_path):
    from src.publish import queue
    db = tmp_path / "db.sqlite"
    with queue._connect(db) as conn:
        conn.execute("INSERT INTO drafts (source, product_id, title, price_ils, created_at, status, data)"
                     " VALUES ('aliexpress', '1', 't', 10, '2026-12-28', 'sent', ?)", (json.dumps({"x": 1}),))
    queue.set_video(db, 1, "v.mp4", "", None, "images", "img_parallax", "off")
    data = json.loads(queue.get_draft(db, 1)["data"])
    assert data["noa_opening"] == "off" and ab.tags_for(data)["noa_opening"] == "off"


def test_draft_round_trip_keeps_noa_opening():
    from src.content.render import draft_from_data
    from src.content.writer import Draft
    from src.core.models import Product
    d = Draft(product=Product(source="aliexpress", id="1", title="t", price=1.0), price_ils=5,
              facebook_post="", instagram_caption="", reel_script="", reel_caption="", noa_opening="on")
    assert draft_from_data(d.to_dict()).noa_opening == "on"
