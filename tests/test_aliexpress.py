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


def test_search_sends_signed_request_with_ship_to_il():
    session = FakeSession(HOT_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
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
    source = AliExpressSource({}, credentials=CREDS, session=session)
    products = source.search_products({"name": "kitchen"}, {})

    assert len(products) == 1
    assert session.calls[1]["sign_method"] == "md5"
    assert source.sign_method == "md5"  # נשאר md5 לקריאות הבאות


def test_api_error_raises():
    session = FakeSession({"error_response": {"code": "InvalidApiKey", "msg": "bad key"}})
    source = AliExpressSource({}, credentials=CREDS, session=session)
    with pytest.raises(AliExpressError):
        source.search_products({"name": "kitchen"}, {})


def test_no_results_code_returns_empty():
    payload = {"aliexpress_affiliate_hotproduct_query_response": {
        "resp_result": {"resp_code": 405, "resp_msg": "No results"}}}
    source = AliExpressSource({}, credentials=CREDS, session=FakeSession(payload))
    assert source.search_products({"name": "kitchen"}, {}) == []


def test_generate_link_calls_api_with_ship_to_il():
    session = FakeSession(LINK_RESPONSE)
    source = AliExpressSource({}, credentials=CREDS, session=session)
    product = parse_product({"product_id": 1, "product_detail_url": "https://www.aliexpress.com/item/1.html"})

    assert source.generate_link(product) == "https://s.click.aliexpress.com/e/_new"
    sent = session.calls[0]
    assert sent["method"] == "aliexpress.affiliate.link.generate"
    assert sent["ship_to_country"] == "IL"
    assert sent["source_values"] == "https://www.aliexpress.com/item/1.html"
