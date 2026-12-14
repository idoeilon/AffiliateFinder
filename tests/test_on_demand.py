"""משימה 24: מוצר לפי בקשה - לינק של AliExpress לבוט -> טיוטה + ריל לאישור רגיל."""

from types import SimpleNamespace

import pytest

from src.content import on_demand
from src.content.runner import run_content
from src.core.storage import record_posts
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.sources.aliexpress import (
    AliExpressSource, find_aliexpress_link, product_id_from_url, resolve_product_id,
)
from tests.test_aliexpress import CREDS, LINK_RESPONSE, FakeSession
from tests.test_approval import SETTINGS, FakeBotSession, at
from tests.test_content import BOI_OK, CFG, FakeClient, good_data, product, response

PID = "1005006123456789"


def detail(**extra):
    raw = {"product_id": int(PID), "product_title": "Sink Rack", "target_sale_price": "6.59",
           "target_sale_price_currency": "USD", "commission_rate": "7.0%",
           "product_main_image_url": "https://img.example/1.jpg",
           "product_detail_url": f"https://www.aliexpress.com/item/{PID}.html", **extra}
    return {"aliexpress_affiliate_productdetail_get_response": {"resp_result": {
        "resp_code": 200, "result": {"products": {"product": [raw]}}}}}


EMPTY = {"aliexpress_affiliate_productdetail_get_response": {"resp_result": {
    "resp_code": 200, "result": {"products": {}}}}}


def test_link_parsing():
    assert find_aliexpress_link(f"תראי https://he.aliexpress.com/item/{PID}.html?spm=x !") == \
        f"https://he.aliexpress.com/item/{PID}.html?spm=x"
    assert find_aliexpress_link("https://evil.example/aliexpress.com/item/1.html") is None
    assert product_id_from_url(f"https://m.aliexpress.com/p?productId={PID}") == PID
    assert product_id_from_url("https://a.aliexpress.com/_mKx1Ab") is None


def test_short_link_followed_only_on_aliexpress():
    hops = [SimpleNamespace(url="https://s.click.aliexpress.com/e/_x")]
    session = SimpleNamespace(get=lambda url, **kw: SimpleNamespace(
        url=f"https://www.aliexpress.com/item/{PID}.html?aff=1", history=hops))
    assert resolve_product_id("https://a.aliexpress.com/_mKx1Ab", session) == PID
    elsewhere = SimpleNamespace(get=lambda url, **kw: SimpleNamespace(
        url=f"https://evil.example/item/{PID}.html", history=[]))
    assert resolve_product_id("https://a.aliexpress.com/_mKx1Ab", elsewhere) is None


def test_fetch_product_checks_commission():
    source = AliExpressSource({}, credentials=CREDS, session=FakeSession(detail()))
    p = on_demand.fetch_product(f"https://www.aliexpress.com/item/{PID}.html", source)
    assert p.id == PID and p.commission_rate == 7.0 and p.price == 6.59
    for payload, error in ((EMPTY, "לא נמצא בתוכנית השותפים"),
                           (detail(commission_rate=""), "אין עמלה")):
        source = AliExpressSource({}, credentials=CREDS, session=FakeSession(payload))
        with pytest.raises(on_demand.OnDemandError, match=error):
            on_demand.fetch_product(f"https://www.aliexpress.com/item/{PID}.html", source)
    with pytest.raises(on_demand.OnDemandError, match="לא מצאתי"):
        on_demand.fetch_product("שלום", source)


def test_draft_from_link_runs_normal_content_flow(tmp_path):
    source = AliExpressSource({}, credentials=CREDS, session=FakeSession(detail(), LINK_RESPONSE))
    calls = []

    def fake_run(products, config, db, out, creds, **kw):
        calls.append((products, kw))
        return ["draft"]
    record_posts(tmp_path / "a.db", [product(id=PID)], at(13, 9).replace(tzinfo=None))
    msg = on_demand.draft_from_link(f"https://www.aliexpress.com/item/{PID}.html", source, {},
                                    tmp_path / "a.db", tmp_path, {}, now=at(14, 9).replace(tzinfo=None),
                                    link_tagger="TAG", run=fake_run)
    (products, kw), = calls
    assert kw["requested"] is True and kw["send"] is True and kw["link_tagger"] == "TAG"
    assert products[0].affiliate_url == "https://s.click.aliexpress.com/e/_new"
    assert "נשלחה לאישור" in msg and "כבר נשלח כטיוטה" in msg


def test_requested_skips_cooldown_but_keeps_checks(tmp_path):
    db = tmp_path / "a.db"
    record_posts(db, [product()], at(13, 9).replace(tzinfo=None))
    config = {"content": {**CFG, "video_enabled": False, "editor": {"enabled": False}},
              "voice": {"enabled": False}}
    kwargs = dict(send=False, now=at(14, 6).replace(tzinfo=None), fx_session=BOI_OK)
    assert run_content([product()], config, db, tmp_path, {"anthropic_api_key": "x"},
                       client=FakeClient(response(good_data())), **kwargs) == []     # cooldown
    drafts = run_content([product()], config, db, tmp_path, {"anthropic_api_key": "x"},
                         client=FakeClient(response(good_data())), requested=True, **kwargs)
    assert len(drafts) == 1 and "#פרסומת" in drafts[0].facebook_post     # גילוי נאות נשאר


def test_bot_routes_links_to_handler(tmp_path):
    seen = []
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), tmp_path / "a.db", SETTINGS,
                      now_fn=lambda: at(14, 10))
    bot.on_link = seen.append
    bot.handle_update({"update_id": 1, "message": {"chat": {"id": "123"}, "text": "https://a.aliexpress.com/_x"}})
    bot.handle_update({"update_id": 2, "message": {"chat": {"id": "999"}, "text": "https://a.aliexpress.com/_y"}})
    assert seen == ["https://a.aliexpress.com/_x"]                      # רק מהצ'אט המורשה


def test_link_handler_off_by_default(tmp_path, monkeypatch):
    import main
    monkeypatch.setattr(main, "load_ha_options", lambda: {})
    notes = []
    handler = main.build_link_handler({}, tmp_path / "a.db", notes.append)
    handler("סתם טקסט")
    assert notes == []
    handler(f"https://www.aliexpress.com/item/{PID}.html")
    assert "כבוי" in notes[0] and "/enable product_links" in notes[0]
