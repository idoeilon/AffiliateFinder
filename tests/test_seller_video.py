"""סרטוני מוכרים: internalPullVideo (video-offline-sg, טווח פנימי של Alibaba) לא נגיש - מורידים מה-play
הציבורי עם אותו videoId, timeout התחברות 8 שניות ומעבר למקור הבא. + /check, ספירה לריצה, ומשפך
הקוביות עם תור wildcard כל 3 ימים."""

from datetime import datetime, timedelta

import pytest
import requests

from src.content import blocks, runner, seller_video as sv, video_check as vc
from src.content.funnel import Funnel
from src.supervisor import health
from tests.test_content import product

INTERNAL = "https://video-offline-sg.aliexpress-media.com/internalPullVideo?appKey=ae_sg@aefeedsg&videoId=4000102026154"
PUBLIC = "https://video.aliexpress-media.com/play/u/ae_sg_item/0/p/1/e/6/t/10301/4000102026154.mp4"
NOW = datetime(2027, 1, 1, 9, 0)


class Resp:
    def __init__(self, body=b"mp4data", status=200):
        self.body, self.status_code = body, status

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(response=self)

    def iter_content(self, size):
        yield self.body


class Session:
    """host -> Resp או Exception. רושם (url, timeout) לכל קריאה."""

    def __init__(self, **by_host):
        self.by_host, self.calls = by_host, []

    def get(self, url, timeout=None, stream=False):
        self.calls.append((url, timeout))
        for host, result in self.by_host.items():
            if host in url:
                if isinstance(result, Exception):
                    raise result
                return result
        raise requests.ConnectionError("unknown host")


PUBLIC_HOST, INTERNAL_HOST = "video.aliexpress-media.com", "video-offline-sg"


# ---------- המקורות ----------

def test_internal_url_becomes_public_play_url_first():
    assert sv.video_id(INTERNAL) == "4000102026154"
    assert sv.sources(INTERNAL) == [PUBLIC, INTERNAL]          # הציבורי קודם, המקורי כגיבוי
    assert sv.public_url(INTERNAL) == PUBLIC
    other = "https://video.aliexpress-media.com/play/u/ae_sg_item/1/p/1/e/6/t/10301/11.mp4"
    assert sv.sources(other) == [other] and sv.video_id(other) == ""
    assert sv.sources("") == [] and sv.public_url("") == ""
    assert sv.video_id("https://x/internalPullVideo?videoId=../../etc") == ""   # רק ספרות


def test_fetch_uses_public_source_with_short_connect_timeout(tmp_path):
    session = Session(**{PUBLIC_HOST: Resp(b"abc")})
    result = sv.fetch(INTERNAL, tmp_path / "v.mp4", 10_000, session)
    assert result.path.read_bytes() == b"abc" and result.used == PUBLIC and result.size == 3
    assert session.calls == [(PUBLIC, (8, 30))]                # timeout התחברות 8 שניות
    assert not result.errors


def test_fetch_falls_back_to_next_source(tmp_path):
    session = Session(**{PUBLIC_HOST: requests.ConnectTimeout("t"), INTERNAL_HOST: Resp(b"ok")})
    result = sv.fetch(INTERNAL, tmp_path / "v.mp4", 10_000, session)
    assert result.used == INTERNAL and result.path.read_bytes() == b"ok"
    assert result.errors == [(PUBLIC_HOST, "timeout (ConnectTimeout)")]


def test_fetch_all_sources_fail_reports_each(tmp_path):
    session = Session(**{PUBLIC_HOST: Resp(status=404), INTERNAL_HOST: requests.ConnectTimeout("t")})
    dest = tmp_path / "v.mp4"
    result = sv.fetch(INTERNAL, dest, 10_000, session)
    assert result.path is None and not dest.exists() and result.timed_out
    assert result.errors == [(PUBLIC_HOST, "HTTP 404"),
                             ("video-offline-sg.aliexpress-media.com", "timeout (ConnectTimeout)")]


def test_fetch_refuses_too_big_and_empty(tmp_path):
    big = sv.fetch(PUBLIC, tmp_path / "a.mp4", 3, Session(**{PUBLIC_HOST: Resp(b"12345")}))
    empty = sv.fetch(PUBLIC, tmp_path / "b.mp4", 100, Session(**{PUBLIC_HOST: Resp(b"")}))
    assert big.path is None and "גדול" in big.errors[0][1]
    assert empty.path is None and empty.errors[0][1] == "קובץ ריק"


def test_catalog_shows_public_video_url(tmp_path, monkeypatch):
    from src.publish import catalog
    from tests import test_bio_page
    from tests.test_approval import at
    original = test_bio_page.a_draft

    def with_video(pid):
        draft = original(pid)
        draft.product.video_url = INTERNAL
        return draft

    monkeypatch.setattr(test_bio_page, "a_draft", with_video)
    db = tmp_path / "db.sqlite"
    test_bio_page.publish(db, "a", at(12, 9))
    items = catalog.catalog_items(db, {**catalog.CATALOG_DEFAULTS, "enabled": True})
    assert items[0]["video"] == PUBLIC                          # לגולשים: הכתובת הציבורית


# ---------- הבדיקה וספירת הריצה ----------

def test_check_product_downloads_from_public_source_and_counts(tmp_path, monkeypatch):
    session = Session(**{PUBLIC_HOST: Resp(b"x")})
    analyzed = []

    def analyze(path, cfg, ffmpeg):
        analyzed.append(path)
        return vc.VideoCheck(usable_seconds=8, ranges=[(0.0, 8.0)], width=720, height=720, duration=8)

    stats = sv.VideoStats()
    p = product(id="9", video_url=INTERNAL)
    db = tmp_path / "a.db"
    first = vc.check_product(p, db, vc.CHECK_DEFAULTS, tmp_path / "cache", session=session, analyzer=analyze,
                             stats=stats)
    vc.check_product(p, db, vc.CHECK_DEFAULTS, tmp_path / "cache", session=session, analyzer=analyze, stats=stats)
    dead = product(id="8", video_url=INTERNAL.replace("4000102026154", "1"))
    gone = vc.check_product(dead, db, vc.CHECK_DEFAULTS, tmp_path / "cache", analyzer=analyze, stats=stats,
                            session=Session(**{PUBLIC_HOST: Resp(status=404),
                                               INTERNAL_HOST: requests.ConnectTimeout("t")}))
    assert first.usable() and gone is None and len(analyzed) == 1
    assert (stats.checked, stats.downloaded, stats.cached, stats.failed) == (3, 1, 1, 1)
    assert session.calls[0][0] == PUBLIC


def test_video_bonus_logs_candidates_with_video_and_downloads(tmp_path, monkeypatch):
    monkeypatch.setattr(vc, "check_product", lambda p, *a, stats=None, **k: (
        setattr(stats, "checked", stats.checked + 1), setattr(stats, "downloaded", stats.downloaded + 1),
        vc.VideoCheck(usable_seconds=8, ranges=[(0.0, 8.0)]))[-1])
    products = [product(id="a", video_url=INTERNAL), product(id="b", video_url=INTERNAL),
                product(id="c"), product(id="d", video_url=INTERNAL)]
    stats = sv.VideoStats()
    bonus = runner.video_bonus(products, {**runner.CONTENT_DEFAULTS}, tmp_path / "db", tmp_path,
                               {("aliexpress", "d")}, stats)
    assert stats.with_video == 2 and stats.downloaded == 2 and len(bonus) == 2
    assert stats.line() == "וידאו מוכרים: 2 מועמדים עם וידאו · נבדקו 2 · הורדו 2 · מה-cache 0 · נכשלו 0"


def test_check_line_ok_and_timeout(monkeypatch):
    ok = health.check_seller_video(Session(**{PUBLIC_HOST: Resp(b"x" * 2048)}))
    assert ok[0] == health.OK and ok[1].startswith("OK") and PUBLIC_HOST in ok[1]
    dead = health.check_seller_video(Session(**{PUBLIC_HOST: requests.ConnectTimeout("t"),
                                                INTERNAL_HOST: requests.ConnectTimeout("t")}))
    assert dead[0] == health.FAIL and dead[1].startswith("timeout") and "video-offline-sg" in dead[1]
    refused = health.check_seller_video(Session(**{PUBLIC_HOST: Resp(status=403),
                                                   INTERNAL_HOST: Resp(status=403)}))
    assert refused[0] == health.FAIL and refused[1].startswith("נכשל") and "HTTP 403" in refused[1]


def test_check_text_has_seller_video_line(monkeypatch):
    import main
    monkeypatch.setattr(main, "load_ha_options", lambda: {})
    monkeypatch.setattr(main, "get_credentials", lambda: {})
    monkeypatch.setattr(main, "get_content_credentials", lambda: {})
    monkeypatch.setattr(main, "build_order_source", lambda config: None)
    monkeypatch.setattr(sv, "_get", lambda url, dest, limit, session, timeout: dest.write_bytes(b"1") or 1)
    text = main.check_text({})
    assert "✅ <b>וידאו מוכרים</b>: OK" in text


# ---------- משפך הקוביות ----------

def block(**kw):
    return product(**{"category": blocks.CATEGORY, "title": "Eternal Flower Bouquet Building Blocks Desk Decor",
                      "image_url": "https://img.example/b1.jpg", **kw})


def test_blocks_funnel_counts_every_stage(tmp_path):
    db = tmp_path / "db.sqlite"
    items = [block(id="ok"), block(id="bad"), block(id="lego", title="LEGO Flower Bouquet"),
             block(id="cool"), block(id="wait1"), block(id="wait2"), product(id="pan", category="cookware")]
    for i, p in enumerate(items):
        p.orders = 1000 - i
    checks = {"ok": (True, "flowers"), "bad": (False, "דמויות מוכרות")}
    stats = blocks.BlocksFunnel()
    kept, _ = blocks.gate(items, db, {("aliexpress", "cool")}, None, NOW, max_new=2,
                          checker=lambda p: checks[p.id], stats=stats)
    assert (stats.found, stats.cooldown, stats.title, stats.vision, stats.pending, stats.passed) == (6, 1, 1, 1, 2, 1)
    assert {p.id for p in kept} == {"ok", "cool", "pan"}
    assert stats.line().startswith("קוביות בנייה - משפך: 6 מהאיתור · 1 ב-cooldown · 1 נפסלו בכותרת")


def test_runner_blocks_gate_fills_funnel(tmp_path, monkeypatch):
    funnel = Funnel(received=2)
    monkeypatch.setattr(blocks, "vision_check", lambda client, p, model: (True, "flowers"))
    runner.blocks_gate([block(id="b"), product(id="k")], {}, tmp_path / "db", set(), {}, object(), NOW, funnel)
    assert funnel.blocks.found == 1 and funnel.blocks.passed == 1


# ---------- wildcard של קוביות כל 3 ימים ----------

CONFIG = {"content": {"blocks": {"wildcard_every_days": 3}}}


def test_due_day_takes_one_set_even_without_a_wildcard_slot(tmp_path):
    pool = [block(id="b1", orders=100), block(id="b2", orders=900), product(id="w", orders=5000)]
    funnel = Funnel()
    funnel.blocks = blocks.BlocksFunnel()
    wild, fill = runner.blocks_wildcards(pool, 0, CONFIG, tmp_path / "db", NOW, funnel)
    assert [p.id for p in wild] == ["b2"]                      # אחד בדיוק, הנמכר ביותר
    assert [p.id for p in fill] == ["w"]                       # ההשלמה בלי קוביות
    assert funnel.blocks.due and funnel.blocks.picked == "b2" and funnel.blocks.fit == 2


def test_no_sets_between_turns_and_turn_comes_back_after_3_days(tmp_path):
    db = tmp_path / "db"
    pool = [block(id="b1", orders=9000), product(id="w1", orders=100), product(id="w2", orders=50)]
    blocks.mark_wildcard(db, NOW)
    for days in (0, 1, 2):
        funnel = Funnel()
        funnel.blocks = blocks.BlocksFunnel()
        wild, _ = runner.blocks_wildcards(pool, 1, CONFIG, db, NOW + timedelta(days=days), funnel)
        assert [p.id for p in wild] == ["w1"]
        assert funnel.blocks.due is False and funnel.blocks.next_due == "04.01"
    wild, _ = runner.blocks_wildcards(pool, 1, CONFIG, db, NOW + timedelta(days=3, hours=-8))
    assert [p.id for p in wild] == ["b1"]                      # לפי תאריך, לא לפי שעות


def test_cadence_off_keeps_plain_best_sellers(tmp_path):
    pool = [block(id="b1", orders=9000), product(id="w1", orders=100)]
    wild, fill = runner.blocks_wildcards(pool, 1, {"content": {"blocks": {"wildcard_every_days": 0}}},
                                         tmp_path / "db", NOW)
    assert [p.id for p in wild] == ["b1"] and fill == pool


def test_sent_block_wildcard_marks_the_turn(tmp_path, monkeypatch):
    from pathlib import Path

    from src.content.runner import run_content
    from src.core.events import get_state
    from tests.test_audience import verdicts
    from tests.test_content import BOI_OK, CFG, FakeClient, good_data, response
    root = Path(__file__).resolve().parents[1]

    class Sender:
        def send_text(self, *a, **k):
            return None

        def send_draft(self, *a, **k):
            return None

    monkeypatch.setattr(blocks, "cached", lambda db_path, p: (True, "flowers"))   # ה-vision כבר אישר
    monkeypatch.setattr(runner, "send_approval", lambda *a, **k: None)
    config = {"content": {**CFG, "prompt_file": str(root / "prompts" / "noa.md"), "video_enabled": False,
                          "editor": {"enabled": False}, "audience": {"enabled": True},
                          "blocks": {"wildcard_every_days": 3}}}
    items = [block(id="b1", orders=15100), product(id="k1", category="a", orders=15900),
             product(id="k2", category="b", orders=15800), product(id="k3", category="c", orders=15700)]
    client = FakeClient(verdicts(("b1", True, False), ("k1", True, True), ("k2", True, True), ("k3", True, True)),
                        *[response(good_data()) for _ in range(3)])
    db = tmp_path / "db.sqlite"
    drafts = run_content(items, config, db, tmp_path, {"anthropic_api_key": "x"}, send=True, now=NOW,
                         client=client, fx_session=BOI_OK, sender=Sender())
    slots = {d.product.id: d.slot_type for d in drafts}
    assert slots.get("b1") == "wildcard" and len(drafts) == 3
    assert get_state(db, blocks.STATE_KEY).startswith("2027-01-01")
    assert not blocks.wildcard_due(db, NOW + timedelta(days=2)) and blocks.wildcard_due(db, NOW + timedelta(days=3))
