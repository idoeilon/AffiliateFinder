"""בדיקות ל-adapter של AliExpress - בלי רשת (session מזויף)."""

import hashlib
import hmac

import pytest

from src.sources.aliexpress import (
    AliExpressError,
    AliExpressSource,
    build_sign_string,
    parse_product,
    sign_params,
)

CREDS = {"app_key": "12345", "app_secret": "secret", "tracking_id": "my_tracking"}

HOT_RESPONSE = {
    "aliexpress_affiliate_hotproduct_query_response": {
        "resp_result": {
            "resp_code": 200,
            "resp_msg": "Call succeeds",
            "result": {
                "current_page_no": 1,
                "total_page_no": 1,
                "products": {
                    "product": [
                        {
                            "product_id": 1005001234567890,
                            "product_title": "Silicone Spatula Set",
                            "target_sale_price": "7.99",
                            "target_sale_price_currency": "USD",
                            "lastest_volume": 2310,
                            "evaluate_rate": "96.4%",
                            "commission_rate": "7.0%",
                            "hot_product_commission_rate": "9.0%",
                            "product_main_image_url": "https://ae01.example/img.jpg",
                            "product_detail_url": "https://www.aliexpress.com/item/1005001234567890.html",
                            "promotion_link": "https://s.click.aliexpress.com/e/_abc",
                        }
                    ]
                },
            },
        }
    }
}

LINK_RESPONSE = {
    "aliexpress_affiliate_link_generate_response": {
        "resp_result": {
            "resp_code": 200,
            "result": {
                "promotion_links": {
                    "promotion_link": [
                        {"source_value": "x", "promotion_link": "https://s.click.aliexpress.com/e/_new"}
                    ]
                }
            },
        }
    }
}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeSession:
    """מחזיר תשובות מוכנות לפי הסדר ושומר את הפרמטרים שנשלחו."""

    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.calls = []

    def post(self, url, data, timeout):
        self.calls.append(data)
        return FakeResponse(self.payloads.pop(0))


# ---------- חתימה ----------

def test_sign_string_sorted_and_skips_sign_and_empty():
    params = {"b": "2", "a": "1", "sign": "XXX", "empty": "", "c": "3"}
    assert build_sign_string(params) == "a1b2c3"


def test_sign_sha256_is_uppercase_hmac():
    params = {"method": "m", "app_key": "k", "timestamp": "1"}
    expected = hmac.new(b"secret", b"app_keykmethodmtimestamp1", hashlib.sha256).hexdigest().upper()
    assert sign_params(params, "secret", "sha256") == expected
    assert len(expected) == 64


def test_sign_md5_wraps_with_secret():
    params = {"method": "m", "app_key": "k"}
    expected = hashlib.md5(b"secretapp_keykmethodmsecret").hexdigest().upper()
    assert sign_params(params, "secret", "md5") == expected


def test_sign_unknown_method():
    with pytest.raises(ValueError):
        sign_params({}, "s", "sha1")


# ---------- פענוח ----------

def test_parse_product_fields():
    raw = HOT_RESPONSE["aliexpress_affiliate_hotproduct_query_response"]["resp_result"][
        "result"]["products"]["product"][0]
    p = parse_product(raw, "kitchen")
    assert p.id == "1005001234567890"
    assert p.price == 7.99
    assert p.orders == 2310
    assert p.positive_rate == 96.4
    assert p.commission_rate == 9.0  # עמלת hot product עדיפה
    assert p.rating is None
    assert p.category == "kitchen"


def test_parse_product_tolerates_missing_fields():
    p = parse_product({"product_id": 1})
    assert p.price is None and p.orders == 0 and p.commission_rate is None


# ---------- קריאות ----------

def test_missing_credentials_raises():
    with pytest.raises(AliExpressError):
        AliExpressSource({}, credentials={"app_key": "x"})


NO_FALLBACK = {"fallback_min_results": 0}


def product_response(method: str, *products: dict) -> dict:
    """תשובת API עם רשימת מוצרים, למתודה נתונה."""
    return {method.replace(".", "_") + "_response": {"resp_result": {
        "resp_code": 200, "result": {"products": {"product": list(products)}}}}}


def raw(pid, title="Item", price="10.00", volume=1000, commission="7.0%", hot=None):
    item = {"product_id": pid, "product_title": title, "target_sale_price": price,
            "lastest_volume": volume, "evaluate_rate": "95.0%", "commission_rate": commission,
            "product_detail_url": f"https://www.aliexpress.com/item/{pid}.html"}
    if hot is not None:
        item["hot_product_commission_rate"] = hot
    return item


HOT = "aliexpress.affiliate.hotproduct.query"
PRODUCT = "aliexpress.affiliate.product.query"
DETAIL = "aliexpress.affiliate.productdetail.get"


def test_search_sends_signed_request_with_ship_to_il():
    session = FakeSession(HOT_RESPONSE)
    source = AliExpressSource(NO_FALLBACK, credentials=CREDS, session=session)
    products = source.search_products({"name": "kitchen", "category_ids": "15"}, {})

    assert len(products) == 1
    sent = session.calls[0]
    assert sent["method"] == "aliexpress.affiliate.hotproduct.query"
    assert sent["ship_to_country"] == "IL"
    assert sent["sign_method"] == "sha256"
    assert sent["tracking_id"] == "my_tracking"
    assert sent["sign"] == sign_params(sent, "secret", "sha256")


def test_falls_back_to_md5_on_signature_error():
    error = {"error_response": {"code": "IncompleteSignature", "msg": "The request signature does not conform"}}
    session = FakeSession(error, HOT_RESPONSE)
    source = AliExpressSource(NO_FALLBACK, credentials=CREDS, session=session)
    products = source.search_products({"name": "kitchen"}, {})

    assert len(products) == 1
    assert session.calls[1]["sign_method"] == "md5"
    assert source.sign_method == "md5"  # נשאר md5 לקריאות הבאות


def test_api_error_raises():
    session = FakeSession({"error_response": {"code": "InvalidApiKey", "msg": "bad key"}})
    source = AliExpressSource({"endpoint": "product"}, credentials=CREDS, session=session)
    with pytest.raises(AliExpressError):
        source.search_products({"name": "kitchen"}, {})


def test_no_results_code_returns_empty():
    payload = {"aliexpress_affiliate_hotproduct_query_response": {
        "resp_result": {"resp_code": 405, "resp_msg": "No results"}}}
    source = AliExpressSource(NO_FALLBACK, credentials=CREDS, session=FakeSession(payload))
    assert source.search_products({"name": "kitchen"}, {}) == []


# ---------- hotproduct ראשי, product.query גיבוי ----------

def test_hotproduct_enough_results_no_fallback():
    session = FakeSession(product_response(HOT, raw(1), raw(2)))
    source = AliExpressSource({"fallback_min_results": 2}, credentials=CREDS, session=session)
    assert [p.id for p in source.search_products({"name": "k"}, {})] == ["1", "2"]
    assert len(session.calls) == 1


def test_hotproduct_few_results_fills_from_product_query():
    session = FakeSession(product_response(HOT, raw(1)), product_response(PRODUCT, raw(1), raw(2)))
    source = AliExpressSource({"fallback_min_results": 5}, credentials=CREDS, session=session)
    products = source.search_products({"name": "k"}, {})

    assert [p.id for p in products] == ["1", "2"]  # מזהה 1 לא כפול
    assert [c["method"] for c in session.calls] == [HOT, PRODUCT]
    assert session.calls[1]["ship_to_country"] == "IL"


def test_hotproduct_permission_denied_skips_it_for_next_categories():
    denied = {"error_response": {"code": "InsufficientPermission",
                                 "msg": "App does not have permission to access this api"}}
    session = FakeSession(denied, product_response(PRODUCT, raw(1)), product_response(PRODUCT, raw(2)))
    source = AliExpressSource({}, credentials=CREDS, session=session)

    assert [p.id for p in source.search_products({"name": "a"}, {})] == ["1"]
    assert [p.id for p in source.search_products({"name": "b"}, {})] == ["2"]
    assert [c["method"] for c in session.calls] == [HOT, PRODUCT, PRODUCT]


def test_pagination_fetches_next_page_when_full():
    session = FakeSession(product_response(PRODUCT, raw(1)), product_response(PRODUCT, raw(2)))
    source = AliExpressSource({"endpoint": "product", "page_size": 1, "pages": 2},
                              credentials=CREDS, session=session)
    assert [p.id for p in source.search_products({"name": "k"}, {})] == ["1", "2"]
    assert [c["page_no"] for c in session.calls] == ["1", "2"]


def test_pagination_stops_on_partial_page():
    session = FakeSession(product_response(PRODUCT, raw(1)))
    source = AliExpressSource({"endpoint": "product", "page_size": 50, "pages": 3},
                              credentials=CREDS, session=session)
    assert len(source.search_products({"name": "k"}, {})) == 1
    assert len(session.calls) == 1


def test_keywords_list_runs_query_per_phrase_and_dedupes():
    session = FakeSession(product_response(PRODUCT, raw(1), raw(2)),
                          product_response(PRODUCT, raw(2), raw(3)))
    source = AliExpressSource({"endpoint": "product"}, credentials=CREDS, session=session)
    products = source.search_products({"name": "k", "keywords": ["cake pan", "muffin"]}, {})

    assert [p.id for p in products] == ["1", "2", "3"]  # 2 לא כפול
    assert [c["keywords"] for c in session.calls] == ["cake pan", "muffin"]


def test_keywords_string_is_single_query():
    session = FakeSession(product_response(PRODUCT, raw(1)))
    source = AliExpressSource({"endpoint": "product"}, credentials=CREDS, session=session)
    source.search_products({"name": "k", "keywords": "coffee tea"}, {})
    assert [c["keywords"] for c in session.calls] == ["coffee tea"]


# ---------- אימות עמלה ----------

def test_get_commissions_batch_prefers_hot_rate():
    session = FakeSession(product_response(DETAIL, raw(1, hot="12.0%"), raw(2, commission="4.5%")))
    source = AliExpressSource({}, credentials=CREDS, session=session)
    products = [parse_product(raw(1)), parse_product(raw(2))]

    assert source.get_commissions(products) == {"1": 12.0, "2": 4.5}
    assert len(session.calls) == 1
    assert session.calls[0]["product_ids"] == "1,2"
    assert session.calls[0]["ship_to_country"] == "IL"


def test_generate_link_calls_api_with_ship_to_il():
    session = FakeSession(LINK_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    product = parse_product({"product_id": 1, "product_detail_url": "https://www.aliexpress.com/item/1.html"})

    assert source.generate_link(product) == "https://s.click.aliexpress.com/e/_new"
    sent = session.calls[0]
    assert sent["method"] == "aliexpress.affiliate.link.generate"
    assert sent["ship_to_country"] == "IL"
    assert sent["source_values"] == "https://www.aliexpress.com/item/1.html"


def test_generate_link_replaces_long_link_with_short():
    session = FakeSession(LINK_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    product = parse_product({"product_id": 7, "promotion_link": "https://s.click.aliexpress.com/s/LONG",
                             "product_detail_url": "https://www.aliexpress.com/item/7.html?pdp_npi=x"})
    assert source.generate_link(product) == "https://s.click.aliexpress.com/e/_new"
    assert session.calls[0]["source_values"] == "https://www.aliexpress.com/item/7.html"  # בלי פרמטרים


def test_generate_link_keeps_short_link_without_call():
    session = FakeSession(LINK_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    product = parse_product({"product_id": 7, "promotion_link": "https://s.click.aliexpress.com/e/_have"})
    assert source.generate_link(product) == "https://s.click.aliexpress.com/e/_have"
    assert session.calls == []


def test_generate_link_falls_back_to_long_link_on_error():
    session = FakeSession({"error_response": {"code": "Boom", "msg": "fail"}})
    source = AliExpressSource({}, credentials=CREDS, session=session)
    product = parse_product({"product_id": 7, "promotion_link": "https://s.click.aliexpress.com/s/LONG"})
    assert source.generate_link(product) == "https://s.click.aliexpress.com/s/LONG"


def test_generate_link_waits_on_rate_limit():
    limit = {"error_response": {"code": "ApiCallLimit", "msg": "ban will last 1 seconds"}}
    session = FakeSession(limit, LINK_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    waits = []
    source.sleep = waits.append
    product = parse_product({"product_id": 7, "promotion_link": "https://s.click.aliexpress.com/s/LONG"})
    assert source.generate_link(product) == "https://s.click.aliexpress.com/e/_new"
    assert waits == [2] and len(session.calls) == 2


def test_parse_product_video_and_small_images():
    p = parse_product({"product_id": 1, "product_main_image_url": "https://img/main.jpg",
                       "product_video_url": "https://video/1.mp4",
                       "product_small_image_urls": {"string": ["https://img/a.jpg", "https://img/b.jpg"]}})
    assert p.video_url == "https://video/1.mp4"
    assert p.image_urls == ["https://img/a.jpg", "https://img/b.jpg"]
    assert parse_product({"product_id": 2, "product_small_image_urls": {"string": "https://img/c.jpg"}}
                         ).image_urls == ["https://img/c.jpg"]


# ---------- ניסיונות חוזרים ----------

class FlakySession:
    """נכשל ב-errors הראשונים (לפי הסדר), ואז מחזיר את התשובות."""

    def __init__(self, errors, *payloads):
        self.errors = list(errors)
        self.payloads = list(payloads)
        self.calls = []

    def post(self, url, data, timeout):
        self.calls.append(data)
        if self.errors:
            raise self.errors.pop(0)
        return FakeResponse(self.payloads.pop(0))


def flaky_source(session):
    source = AliExpressSource({"endpoint": "product"}, credentials=CREDS, session=session)
    source.waits = []
    source.sleep = source.waits.append
    return source


def test_retries_timeout_then_succeeds_with_growing_waits(caplog):
    import logging
    import requests
    caplog.set_level(logging.INFO)
    session = FlakySession([requests.ReadTimeout("slow"), requests.ConnectionError("reset")],
                           product_response(PRODUCT, raw(1)))
    source = flaky_source(session)
    assert [p.id for p in source.search_products({"name": "k"}, {})] == ["1"]
    assert source.waits == [5, 15]
    assert len(session.calls) == 3
    assert "ניסיון 1/4" in caplog.text and "ניסיון 2/4" in caplog.text and "הצליח בניסיון 3/4" in caplog.text


def test_gives_up_after_three_retries():
    import requests
    errors = [requests.ConnectTimeout("t")] * 4
    source = flaky_source(FlakySession(errors))
    with pytest.raises(requests.ConnectTimeout):
        source.search_products({"name": "k"}, {})
    assert source.waits == [5, 15, 30]


def test_api_error_is_not_retried():
    session = FlakySession([], {"error_response": {"code": "InvalidApiKey", "msg": "bad key"}})
    source = flaky_source(session)
    with pytest.raises(AliExpressError):
        source.search_products({"name": "k"}, {})
    assert source.waits == [] and len(session.calls) == 1


def test_each_retry_is_freshly_signed():
    import requests
    session = FlakySession([requests.ReadTimeout("slow")], product_response(PRODUCT, raw(1)))
    flaky_source(session).search_products({"name": "k"}, {})
    for sent in session.calls:
        assert sent["sign"] == sign_params(sent, "secret", "sha256")


# ---------- מגבלת תדירות ואימות עמלה שנכשל ----------

LIMIT = {"error_response": {"code": "ApiCallLimit", "msg": "Api access frequency exceeds the limit. "
                                                         "this ban will last 1 seconds"}}


def test_any_call_retries_api_call_limit_with_backoff():
    session = FakeSession(LIMIT, LIMIT, LIMIT, product_response(DETAIL, raw(1, commission="7.0%")))
    source = AliExpressSource({}, credentials=CREDS, session=session)
    waits = []
    source.sleep = waits.append
    assert source.get_commissions([parse_product(raw(1))]) == {"1": 7.0}
    assert waits == [2, 4, 6] and len(session.calls) == 4


def test_api_call_limit_gives_up_after_four_retries():
    session = FakeSession(*[LIMIT] * 5)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    waits = []
    source.sleep = waits.append
    with pytest.raises(AliExpressError, match="ApiCallLimit"):
        source.call(DETAIL, {})
    assert waits == [2, 4, 6, 8] and len(session.calls) == 5


def test_half_second_between_consecutive_calls():
    session = FakeSession(LINK_RESPONSE, LINK_RESPONSE, LINK_RESPONSE)
    source = AliExpressSource({"call_interval": 0.5}, credentials=CREDS, session=session)
    now = [100.0]
    source.clock = lambda: now[0]
    waits = []
    source.sleep = waits.append
    source.call("x", {})                 # ראשונה: בלי המתנה
    now[0] += 0.1
    source.call("x", {})                 # 0.1 שניות אחרי: מחכים את השאר
    now[0] += 2
    source.call("x", {})                 # מספיק זמן עבר: בלי המתנה
    assert waits == [0.4]


def test_product_not_returned_vs_call_failed():
    """לא הוחזר = לא בתוכנית (חסר במילון). הקריאה נכשלה = CommissionCheckFailed, לא "בלי עמלה"."""
    from src.sources.aliexpress import CommissionCheckFailed
    ok = FakeSession(product_response(DETAIL, raw(1, commission="7.0%")))
    source = AliExpressSource({}, credentials=CREDS, session=ok)
    assert source.get_commissions([parse_product(raw(1)), parse_product(raw(2))]) == {"1": 7.0}

    down = FakeSession(*[LIMIT] * 10)
    source = AliExpressSource({}, credentials=CREDS, session=down)
    source.sleep = lambda s: None
    with pytest.raises(CommissionCheckFailed) as info:
        source.get_commissions([parse_product(raw(1)), parse_product(raw(2))])
    assert info.value.failed_ids == {"1", "2"} and info.value.rates == {}
    assert len(down.calls) == 10      # 5 ניסיונות לקריאה, ועוד סבב שלם לקבוצה


def test_failed_batch_retried_once_then_succeeds():
    session = FakeSession(*[LIMIT] * 5, product_response(DETAIL, raw(1, commission="7.0%")))
    source = AliExpressSource({}, credentials=CREDS, session=session)
    source.sleep = lambda s: None
    assert source.get_commissions([parse_product(raw(1))]) == {"1": 7.0}
