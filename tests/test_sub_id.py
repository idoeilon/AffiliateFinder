import pytest
"""בדיקות למעקב הזמנות לפי פוסט: sub ID בלינק, קישור הזמנה לטיוטה, לולאת הלמידה והדוח."""

import json
import sqlite3

from src.analytics import learning
from src.content.runner import run_content, sub_id_for, tag_links
from src.finance import orders
from src.finance.summary import finance_lines, finance_settings
from src.publish import queue
from src.sources.aliexpress import AliExpressSource, parse_product
from tests.test_aliexpress import CREDS, LINK_RESPONSE, FakeSession
from tests.test_approval import TZ, a_draft, at
from tests.test_content import BOI_OK, CFG, FakeClient, good_data, product, response

ERROR = {"error_response": {"code": "InvalidParameter", "msg": "custom_parameters"}}


def test_generate_link_sends_sub_id_as_custom_parameters():
    session = FakeSession(LINK_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    item = parse_product({"product_id": 7, "promotion_link": "https://s.click.aliexpress.com/e/_have"})
    assert source.generate_link(item, "af2612147") == "https://s.click.aliexpress.com/e/_new"
    assert json.loads(session.calls[0]["custom_parameters"]) == {"sub_id": "af2612147"}


def test_generate_link_without_sub_id_support_falls_back():
    # ה-API דוחה את הפרמטר: לינק רגיל בלי sub ID
    session = FakeSession(ERROR, LINK_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    item = parse_product({"product_id": 7, "product_detail_url": "https://www.aliexpress.com/item/7.html"})
    assert source.generate_link(item, "af1") == "https://s.click.aliexpress.com/e/_new"
    assert "custom_parameters" not in session.calls[1]
    # יש כבר לינק קצר: לא קוראים שוב
    session = FakeSession(ERROR)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    item = parse_product({"product_id": 7, "promotion_link": "https://s.click.aliexpress.com/e/_have"})
    assert source.generate_link(item, "af1") == "https://s.click.aliexpress.com/e/_have"
    assert len(session.calls) == 1


def test_sub_id_parsing_formats():
    assert orders.sub_id_of({"custom_parameters": '{"sub_id":"af1"}'}) == "af1"
    assert orders.sub_id_of({"customer_parameters": '{"sub_id": "af2"}'}) == "af2"
    assert orders.sub_id_of({"custom_parameters": "sub_id=af3&x=1"}) == "af3"
    assert orders.sub_id_of({"custom_parameters": {"sub_id": "af4"}}) == "af4"
    assert orders.sub_id_of({"custom_parameters": ""}) == ""
    assert orders.sub_id_of({}) == ""


def test_tag_links_on_copies_and_failures():
    items = [product(id="1"), product(id="2")]

    def tagger(p, sub_id):
        if p.id == "2":
            raise RuntimeError("boom")
        return f"https://s.click.aliexpress.com/e/_{sub_id}"
    tagged, sub_ids = tag_links(items, at(14, 6), tagger)
    assert sub_ids == {("aliexpress", "1"): "af2612141"}
    assert tagged[0].affiliate_url.endswith("_af2612141")
    assert items[0].affiliate_url == "https://s.click.example/1"   # המקור לא השתנה
    assert tagged[1].affiliate_url == "https://s.click.example/1"
    assert sub_id_for(product(id="9"), at(14, 6)) == "af2612149"


def test_run_content_puts_sub_id_in_draft_and_link(tmp_path):
    drafts = run_content([product()], {"content": {**CFG, "video_enabled": False,
                                                   "editor": {"enabled": False}},
                                       "voice": {"enabled": False}},
                         tmp_path / "a.db", tmp_path, {"anthropic_api_key": "x"}, send=False,
                         now=at(14, 6), client=FakeClient(response(good_data())),
                         fx_session=BOI_OK, link_tagger=lambda p, s: f"https://s.click.aliexpress.com/e/_{s}")
    assert drafts[0].sub_id == "af2612141"
    assert "_af2612141" in drafts[0].facebook_first_comment
    draft_id = queue.add_draft(tmp_path / "a.db", drafts[0], at(14, 7))
    assert queue.get_draft(tmp_path / "a.db", draft_id)["sub_id"] == "af2612141"


def published(db, pid, sub_id, when):
    draft = a_draft(pid)
    draft.sub_id = sub_id
    draft_id = queue.add_draft(db, draft, when)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET status='published', published_at=?, fb_video_id='V' WHERE id=?",
                     (when.isoformat(), draft_id))
    return draft_id


def order(sub, pid="1", paid=None, custom=""):
    return {"sub_order_id": sub, "order_id": "o" + sub, "product_id": pid,
            "paid_time": (paid or at(13, 10)).isoformat(), "status": "Payment Completed",
            "paid_amount": 10.0, "commission": 1.0, "currency": "USD", "sub_id": custom}


def test_order_matched_by_sub_id_over_time(tmp_path):
    db = tmp_path / "a.db"
    old = published(db, "1", "af2612101", at(10, 12))
    new = published(db, "1", "af2612121", at(12, 12))
    # הזמנה מהלינק של הפוסט הישן: לפי זמן היה נבחר החדש, לפי sub ID - הישן
    orders.save_orders(db, [order("s1", custom="af2612101"), order("s2")], at(13, 21))
    with sqlite3.connect(db) as conn:
        rows = dict(conn.execute("SELECT sub_order_id, draft_id || ':' || matched_by FROM orders"))
    assert rows == {"s1": f"{old}:sub_id", "s2": f"{new}:time"}
    # רק ההזמנות המדויקות נספרות ללמידה כשיש כאלה
    assert orders.orders_by_draft(db) == {old: 1}
    assert learning.clicks_by_draft(db) == {old: 1}


def test_sync_upgrades_time_match_to_sub_id(tmp_path):
    db = tmp_path / "a.db"
    first = published(db, "1", "af1", at(10, 12))
    second = published(db, "1", "af2", at(12, 12))
    orders.save_orders(db, [order("s1")], at(13, 21))
    orders.save_orders(db, [order("s1", custom="af1")], at(14, 21))
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT draft_id, matched_by, sub_id FROM orders").fetchone() == (first, "sub_id", "af1")
    assert second


def test_report_shows_sub_id_matches(tmp_path):
    db = tmp_path / "a.db"
    published(db, "1", "af1", at(10, 12))
    orders.save_orders(db, [order("s1", custom="af1", paid=at(13, 10)), order("s2", pid="x", paid=at(13, 11))],
                       at(13, 21))
    text = "\n".join(finance_lines(db, at(13, 21), finance_settings({})))
    assert "1 מתוך 2 הזמנות קושרו לפוסט לפי sub ID" in text


def test_old_orders_table_gets_new_columns(tmp_path):
    db = tmp_path / "a.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE orders (sub_order_id TEXT PRIMARY KEY, order_id TEXT, product_id TEXT, "
                     "draft_id INTEGER, paid_time TEXT, status TEXT, paid_amount REAL, commission REAL, "
                     "currency TEXT, synced_at TEXT)")
    orders.save_orders(db, [order("s1", custom="af1")], at(13, 21))
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT sub_id FROM orders").fetchone() == ("af1",)


def test_sync_orders_network_error_without_url(tmp_path):
    """שגיאת רשת במשיכת הזמנות לא מגיעה לאירועים/טלגרם עם ה-URL."""
    import requests as rq
    from datetime import datetime
    from src.finance.orders import sync_orders
    from src.sources.aliexpress import AliExpressError

    class Down:
        def call(self, method, params):
            raise rq.ConnectionError("Max retries exceeded with url: /sync")

    with pytest.raises(AliExpressError) as err:
        sync_orders(Down(), tmp_path / "a.db", datetime(2026, 12, 14))
    assert "/sync" not in str(err.value)


def test_rejected_sub_id_is_not_recorded_on_draft():
    """ה-API דחה את custom_parameters: tagged_link מחזיר None והטיוטה לא נרשמת עם sub ID."""
    from datetime import datetime
    from src.content.runner import tag_links
    source = AliExpressSource({}, credentials=CREDS, session=FakeSession(ERROR))
    item = parse_product({"product_id": 7, "promotion_link": "https://s.click.aliexpress.com/e/_have",
                          "product_detail_url": "https://www.aliexpress.com/item/7.html"})
    assert source.tagged_link(item, "af1") is None
    copies, tagged = tag_links([item], datetime(2026, 12, 14), source.tagged_link)
    assert tagged == {} and copies[0].affiliate_url == "https://s.click.aliexpress.com/e/_have"
    ok = AliExpressSource({}, credentials=CREDS, session=FakeSession(LINK_RESPONSE))
    copies, tagged = tag_links([item], datetime(2026, 12, 14), ok.tagged_link)
    assert list(tagged.values()) == ["af2612147"]
