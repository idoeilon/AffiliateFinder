"""Adapter ל-AliExpress Affiliate API (Open Platform).

Endpoints בשימוש:
  aliexpress.affiliate.hotproduct.query   - מוצרים חמים (מקור ראשי)
  aliexpress.affiliate.product.query      - חיפוש כללי (גיבוי כשחוזרות מעט תוצאות)
  aliexpress.affiliate.productdetail.get  - עמלה אמיתית לכל מוצר שנכנס לטופ (get_commissions)
  aliexpress.affiliate.link.generate      - יצירת לינק שותפים
  aliexpress.affiliate.category.get       - רשימת קטגוריות (main.py --list-categories)

חתימה (sign): כל הפרמטרים חוץ מ-sign, ממוינים לפי שם, משורשרים key+value.
  sha256 (ברירת מחדל): HMAC-SHA256 עם ה-secret
  md5 (גיבוי):         MD5 על secret + מחרוזת + secret
  הפלט: hex באותיות גדולות.
אם הקריאה נכשלת בשגיאת חתימה עם sha256, מנסים שוב אוטומטית עם md5.

הערה: שמות שדות התשובה נלקחו מ-SDKs קיימים ולא אומתו מול התיעוד הרשמי,
לכן הפענוח סלחני: שדה חסר הופך ל-None ולא מפיל את הריצה.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time

import requests

from src.core.models import Product
from src.sources.base import AffiliateSource

log = logging.getLogger(__name__)

API_URL = "https://api-sg.aliexpress.com/sync"
SIGN_METHODS = ("sha256", "md5")

DEFAULTS = {
    "sign_method": "sha256",
    "ship_to_country": "IL",
    "target_currency": "USD",
    "target_language": "EN",
    "page_size": 50,
    "pages": 1,
    "endpoint": "hotproduct",
    "fallback_min_results": 20,  # פחות מזה מ-hotproduct -> משלימים מ-product.query
    "sort": "LAST_VOLUME_DESC",
    "timeout": 20,
    # ניסיונות חוזרים ב-timeout / שגיאת רשת: המתנה לפני כל ניסיון חוזר (שניות)
    "retry_delays": [5, 15, 30],
    # מגבלת תדירות (ApiCallLimit, "ban will last 1 seconds"): השהיה בין קריאות רצופות,
    # ועל חסימה - המתנה הולכת וגדלה (2, 4, 6, 8 שניות) ועד 4 ניסיונות חוזרים
    "call_interval": 0.5,
    "rate_limit_delays": [2, 4, 6, 8],
}

ENDPOINT_METHODS = {
    "hotproduct": "aliexpress.affiliate.hotproduct.query",
    "product": "aliexpress.affiliate.product.query",
}

DETAIL_BATCH = 20  # כמה מזהים לשלוח בקריאת productdetail.get אחת

# resp_code שאומר "אין תוצאות" - לא שגיאה
NO_RESULTS_CODE = 405


def is_short_link(url: str) -> bool:
    return "s.click.aliexpress.com/e/" in (url or "")


def clean_product_url(product: Product) -> str:
    """כתובת מוצר בלי פרמטרי מעקב: https://www.aliexpress.com/item/<id>.html"""
    if product.id:
        return f"https://www.aliexpress.com/item/{product.id}.html"
    return (product.product_url or "").split("?")[0]


# ----- לינק שנשלח לבוט (מוצר לפי בקשה) -----

ALIEXPRESS_HOSTS = ("aliexpress.com", "aliexpress.us", "aliexpress.ru")
_URL = re.compile(r"https?://[^\s<>\"']+")
_ITEM_ID = re.compile(r"/item/(?:[^/?#]*/)?(\d{6,})\.html|[?&](?:productId|product_id|itemId)=(\d{6,})")


def is_aliexpress_url(url: str) -> bool:
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "").lower()
    return any(host == h or host.endswith("." + h) for h in ALIEXPRESS_HOSTS)


def find_aliexpress_link(text: str) -> str | None:
    """הלינק הראשון של AliExpress בטקסט (מוצר מלא או לינק מקוצר מהאפליקציה)."""
    for url in _URL.findall(text or ""):
        url = url.rstrip(".,;)")
        if is_aliexpress_url(url):
            return url
    return None


def product_id_from_url(url: str) -> str | None:
    match = _ITEM_ID.search(url or "")
    return (match.group(1) or match.group(2)) if match else None


def resolve_product_id(url: str, session=None, timeout: float = 15) -> str | None:
    """מזהה המוצר. לינק מקוצר (a.aliexpress.com/_x, s.click.aliexpress.com/e/_x) נפתח עם
    הפניות - רק לשרתים של AliExpress, ובלי שום מפתח בבקשה."""
    pid = product_id_from_url(url)
    if pid or not is_aliexpress_url(url):
        return pid
    session = session or requests.Session()
    try:
        resp = session.get(url, allow_redirects=True, timeout=timeout,
                           headers={"User-Agent": "Mozilla/5.0"})
    except requests.RequestException as exc:
        log.warning("פתיחת לינק מקוצר נכשלה: %s", type(exc).__name__)
        return None
    for hop in [*(getattr(resp, "history", None) or []), resp]:
        hop_url = str(getattr(hop, "url", "") or "")
        if is_aliexpress_url(hop_url) and product_id_from_url(hop_url):
            return product_id_from_url(hop_url)
    return None


# מעקב הזמנות לפי פוסט: הפרמטר שנשלח ל-link.generate והמפתח שבתוכו (order.list מחזיר custom_parameters)
SUB_ID_PARAM = "custom_parameters"
SUB_ID_KEY = "sub_id"


class AliExpressError(Exception):
    pass


class CommissionCheckFailed(AliExpressError):
    """אימות העמלה נכשל (הקריאה עצמה, לא "המוצר לא הוחזר"). המצב של המוצרים לא ידוע.

    rates = מה שכן אומת (מקבוצות שהצליחו), failed_ids = מוצרים שלא ידוע אם יש להם עמלה."""

    def __init__(self, message: str, rates: dict, failed_ids: set[str]):
        super().__init__(message)
        self.rates = rates
        self.failed_ids = failed_ids


# ---------- חתימה ----------

def build_sign_string(params: dict) -> str:
    """מחרוזת החתימה: key1value1key2value2... ממוין, בלי sign ובלי ערכים ריקים."""
    return "".join(
        f"{key}{value}"
        for key, value in sorted(params.items())
        if key != "sign" and value is not None and value != ""
    )


def sign_params(params: dict, secret: str, method: str = "sha256") -> str:
    base = build_sign_string(params)
    if method == "sha256":
        digest = hmac.new(secret.encode("utf-8"), base.encode("utf-8"), hashlib.sha256)
        return digest.hexdigest().upper()
    if method == "md5":
        return hashlib.md5(f"{secret}{base}{secret}".encode("utf-8")).hexdigest().upper()
    raise ValueError(f"sign_method לא נתמך: {method}")


def _is_signature_error(code: str, msg: str) -> bool:
    text = f"{code} {msg}".lower()
    return "sign" in text  # למשל IncompleteSignature / InvalidSignature


# ---------- עזרי פענוח ----------

def _to_float(value) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("%", "").replace(",", "").strip())
    except ValueError:
        return None


def _to_int(value) -> int:
    number = _to_float(value)
    return int(number) if number is not None else 0


def _as_list(value) -> list:
    """ה-API מחזיר לפעמים רשימה ולפעמים אובייקט בודד."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def parse_product(raw: dict, category: str = "") -> Product:
    """ממיר מוצר גולמי מה-API ל-Product אחיד."""
    commission = _to_float(raw.get("hot_product_commission_rate")) or _to_float(
        raw.get("commission_rate")
    )
    return Product(
        source=AliExpressSource.name,
        id=str(raw.get("product_id", "")),
        title=raw.get("product_title", "") or "",
        price=_to_float(raw.get("target_sale_price") or raw.get("sale_price")),
        currency=raw.get("target_sale_price_currency") or raw.get("sale_price_currency") or "USD",
        orders=_to_int(raw.get("lastest_volume")),  # כך זה מאוית ב-API
        rating=None,  # ה-API לא מחזיר דירוג כוכבים
        commission_rate=commission,
        image_url=raw.get("product_main_image_url", "") or "",
        product_url=raw.get("product_detail_url", "") or "",
        affiliate_url=raw.get("promotion_link", "") or "",
        category=category,
        positive_rate=_to_float(raw.get("evaluate_rate")),
        video_url=raw.get("product_video_url", "") or "",
        image_urls=_image_list(raw.get("product_small_image_urls")),
    )


def _image_list(value) -> list[str]:
    """product_small_image_urls מגיע כ-{"string": [...]} או כרשימה."""
    if isinstance(value, dict):
        value = value.get("string")
    return [str(url) for url in _as_list(value) if url]


# ---------- המקור ----------

class AliExpressSource(AffiliateSource):
    name = "aliexpress"

    def __init__(self, settings: dict | None = None, credentials: dict | None = None,
                 session: requests.Session | None = None):
        super().__init__(settings)
        self.opts = {**DEFAULTS, **{k: v for k, v in self.settings.items() if v is not None}}
        creds = credentials or {}
        self.app_key = creds.get("app_key", "")
        self.app_secret = creds.get("app_secret", "")
        self.tracking_id = creds.get("tracking_id", "")
        missing = [k for k in ("app_key", "app_secret", "tracking_id") if not creds.get(k)]
        if missing:
            raise AliExpressError(
                f"חסרים מפתחות AliExpress: {', '.join(missing)}. "
                "הגדר אותם ב-.env (מקומי) או ב-options של ה-add-on."
            )
        if self.opts["sign_method"] not in SIGN_METHODS:
            raise AliExpressError(f"sign_method חייב להיות אחד מ-{SIGN_METHODS}")
        if self.opts["endpoint"] not in ENDPOINT_METHODS:
            raise AliExpressError(f"endpoint חייב להיות אחד מ-{tuple(ENDPOINT_METHODS)}")
        self.sign_method = self.opts["sign_method"]
        self.session = session or requests.Session()
        self._hotproduct_denied = False
        self.sleep = time.sleep  # מוחלף בבדיקות
        self.clock = time.monotonic  # מוחלף בבדיקות
        self._last_call: float | None = None

    # ----- קריאה בסיסית ל-API -----

    def _request(self, method: str, params: dict, sign_method: str) -> dict:
        """קריאה אחת ל-API, עם ניסיונות חוזרים ב-timeout או בשגיאת רשת.

        המתנה הולכת וגדלה (retry_delays, ברירת מחדל 5, 15, 30 שניות) ולוג לכל ניסיון.
        שגיאות API (תשובה תקינה עם error_response) ו-HTTP 4xx/5xx לא חוזרות כאן.
        """
        delays = [float(d) for d in self.opts["retry_delays"]]
        attempts = len(delays) + 1
        for attempt in range(1, attempts + 1):
            # חתימה וחותמת זמן חדשות בכל ניסיון (חותמת ישנה עלולה להידחות)
            all_params = {
                "app_key": self.app_key,
                "method": method,
                "timestamp": str(int(time.time() * 1000)),
                "sign_method": sign_method,
                "format": "json",
                "v": "2.0",
                **{k: str(v) for k, v in params.items() if v is not None and v != ""},
            }
            all_params["sign"] = sign_params(all_params, self.app_secret, sign_method)
            try:
                response = self.session.post(API_URL, data=all_params, timeout=self.opts["timeout"])
            except (requests.Timeout, requests.ConnectionError) as exc:
                if attempt == attempts:
                    log.error("AliExpress %s נכשל בכל %d הניסיונות: %s", method, attempts, exc)
                    raise
                delay = delays[attempt - 1]
                log.warning("AliExpress %s: ניסיון %d/%d נכשל (%s: %s). מנסים שוב בעוד %g שניות",
                            method, attempt, attempts, type(exc).__name__, exc, delay)
                self.sleep(delay)
                continue
            if attempt > 1:
                log.info("AliExpress %s: הצליח בניסיון %d/%d", method, attempt, attempts)
            response.raise_for_status()
            return response.json()
        raise AssertionError("לא אמור להגיע לכאן")

    def _throttle(self) -> None:
        """השהיה בין קריאות רצופות (call_interval), כדי לא להיחסם ב-ApiCallLimit."""
        interval = float(self.opts["call_interval"] or 0)
        if interval > 0 and self._last_call is not None:
            wait = interval - (self.clock() - self._last_call)
            if wait > 0:
                self.sleep(round(wait, 3))
        self._last_call = self.clock()

    def call(self, method: str, params: dict) -> dict:
        """קורא ל-API ומחזיר את ה-result. על ApiCallLimit מחכה ומנסה שוב (rate_limit_delays)."""
        delays = [float(d) for d in self.opts["rate_limit_delays"]]
        for attempt in range(len(delays) + 1):
            self._throttle()
            try:
                return self._call_once(method, params)
            except AliExpressError as exc:
                if "ApiCallLimit" not in str(exc) or attempt == len(delays):
                    raise
                log.warning("AliExpress %s: חסימת תדירות (ApiCallLimit), ניסיון חוזר %d/%d בעוד %g שניות",
                            method, attempt + 1, len(delays), delays[attempt])
                self.sleep(delays[attempt])
        raise AssertionError("לא אמור להגיע לכאן")

    def _call_once(self, method: str, params: dict) -> dict:
        """קריאה אחת ל-API ומחזיר את ה-result. מנסה md5 אם sha256 נדחה בשגיאת חתימה."""
        data = self._request(method, params, self.sign_method)
        error = data.get("error_response")
        if error and self.sign_method == "sha256" and _is_signature_error(
            str(error.get("code", "")), str(error.get("msg", ""))
        ):
            log.warning("חתימת sha256 נדחתה, עובר ל-md5")
            self.sign_method = "md5"
            data = self._request(method, params, self.sign_method)
            error = data.get("error_response")
        if error:
            raise AliExpressError(f"{method}: {error.get('code')} {error.get('msg')}")

        wrapper = data.get(method.replace(".", "_") + "_response", {})
        resp = wrapper.get("resp_result", {})
        code = _to_int(resp.get("resp_code"))
        if code == NO_RESULTS_CODE:
            return {}
        if code and code != 200:
            raise AliExpressError(f"{method}: {code} {resp.get('resp_msg')}")
        return resp.get("result") or {}

    def _common_params(self) -> dict:
        # ship_to_country נשלח בכל קריאה (ברירת מחדל IL)
        return {
            "tracking_id": self.tracking_id,
            "target_currency": self.opts["target_currency"],
            "target_language": self.opts["target_language"],
            "ship_to_country": self.opts["ship_to_country"],
        }

    # ----- הממשק האחיד -----

    def _search_endpoint(self, endpoint: str, category: dict) -> list[Product]:
        """שולף עמודים מ-endpoint אחד (hotproduct / product).

        keywords יכול להיות מחרוזת אחת או רשימה. ברשימה כל ביטוי הוא חיפוש נפרד
        (ביטוי אחד ארוך היה מצמצם את התוצאות במקום להרחיב), והתוצאות מאוחדות לפי id.
        """
        method = ENDPOINT_METHODS[endpoint]
        page_size = int(self.opts["page_size"])
        keywords = category.get("keywords")
        phrases = keywords if isinstance(keywords, list) else [keywords]
        products: list[Product] = []
        seen: set[str] = set()
        for phrase in phrases:
            for page in range(1, int(self.opts["pages"]) + 1):
                params = {
                    **self._common_params(),
                    "category_ids": category.get("category_ids"),
                    "keywords": phrase,
                    "sort": category.get("sort", self.opts["sort"]),
                    "page_no": page,
                    "page_size": page_size,
                }
                result = self.call(method, params)
                raw_items = _as_list((result.get("products") or {}).get("product"))
                for raw in raw_items:
                    product = parse_product(raw, category.get("name", ""))
                    if product.id not in seen:
                        seen.add(product.id)
                        products.append(product)
                if len(raw_items) < page_size:  # עמוד חלקי = אין עוד
                    break
        return products

    def search_products(self, category: dict, filters: dict) -> list[Product]:
        """hotproduct כמקור ראשי; product.query כגיבוי אם חזרו פחות מ-fallback_min_results."""
        name = category.get("name", "")
        primary = category.get("endpoint", self.opts["endpoint"])
        products: list[Product] = []

        if primary == "hotproduct" and not self._hotproduct_denied:
            try:
                products = self._search_endpoint("hotproduct", category)
            except AliExpressError as exc:
                if "InsufficientPermission" in str(exc):
                    # אין טעם לנסות שוב בקטגוריות הבאות באותה ריצה
                    self._hotproduct_denied = True
                log.warning("hotproduct.query נכשל ל-%s: %s", name, exc)
        elif primary == "product":
            products = self._search_endpoint("product", category)

        min_results = int(self.opts["fallback_min_results"])
        if primary == "hotproduct" and len(products) < min_results:
            log.warning("aliexpress/%s: hotproduct החזיר %d (< %d), משלים מ-product.query",
                        name, len(products), min_results)
            known = {p.id for p in products}
            products += [p for p in self._search_endpoint("product", category) if p.id not in known]

        log.info("aliexpress/%s: %d מוצרים", name, len(products))
        return products

    def search_feed(self, feed: dict) -> list[Product]:
        """ערוץ hot / newest (src/core/discovery.py): featuredpromo.products.get לכל מזהה ועמוד.

        המוצר משויך לקטגוריה שלנו לפי category_map (מזהה רמה 2, ואם אין - רמה 1). מוצר בלי מיפוי
        לא נכנס (לא בנישה). כשל בערוץ לא מפיל את הריצה - נרשם ללוג וחוזר מה שכבר נשלף."""
        mapping = {str(k): v for k, v in (feed.get("category_map") or {}).items()}
        page_size = int(self.opts["page_size"])
        products: list[Product] = []
        seen: set[str] = set()
        skipped = 0
        for category_id in feed.get("category_ids") or [None]:
            for page in feed.get("pages") or [1]:
                params = {**self._common_params(), "promotion_name": feed["promotion_name"],
                          "sort": self.opts["sort"], "page_no": page, "page_size": page_size}
                if category_id:
                    params["category_id"] = category_id
                try:
                    result = self.call("aliexpress.affiliate.featuredpromo.products.get", params)
                except AliExpressError as exc:
                    log.warning("ערוץ %s (%s, עמוד %s) נכשל: %s", feed.get("name"), category_id, page, exc)
                    break
                raw_items = _as_list((result.get("products") or {}).get("product"))
                for raw in raw_items:
                    ours = (mapping.get(str(raw.get("second_level_category_id")))
                            or mapping.get(str(raw.get("first_level_category_id"))))
                    if not ours:
                        skipped += 1
                        continue
                    product = parse_product(raw, ours)
                    if product.id and product.id not in seen:
                        seen.add(product.id)
                        products.append(product)
                if len(raw_items) < page_size:
                    break
        log.info("aliexpress/%s: %d מוצרים (%d מחוץ לנישות שלנו)", feed.get("name"), len(products), skipped)
        return products

    def get_commissions(self, products: list[Product]) -> dict[str, float | None]:
        """עמלה אמיתית מ-productdetail.get, בקריאה אחת לכל קבוצה של עד 20 מוצרים.

        מוצר שלא הוחזר = לא בתוכנית השותפים (חסר במילון). קריאה שנכשלה (גם אחרי הניסיונות
        החוזרים) = לא ידוע: CommissionCheckFailed עם מה שכן אומת ועם המוצרים שלא נבדקו."""
        rates: dict[str, float | None] = {}
        failed: set[str] = set()
        errors: list[str] = []
        for start in range(0, len(products), DETAIL_BATCH):
            batch = products[start:start + DETAIL_BATCH]
            params = {**self._common_params(), "product_ids": ",".join(p.id for p in batch)}
            try:
                try:
                    result = self.call("aliexpress.affiliate.productdetail.get", params)
                except (AliExpressError, requests.RequestException) as exc:
                    # ניסיון חוזר לכל הקבוצה אחרי הפסקה, לפני שמוותרים
                    log.warning("productdetail.get נכשל לקבוצה של %d מוצרים (%s), מנסים שוב",
                                len(batch), exc)
                    self.sleep(float(self.opts["rate_limit_delays"][-1]))
                    result = self.call("aliexpress.affiliate.productdetail.get", params)
            except (AliExpressError, requests.RequestException) as exc:
                # קבוצה שנכשלה לא מפילה את השאר; המוצרים שבה במצב "לא ידוע", לא "בלי עמלה"
                log.warning("productdetail.get נכשל שוב לקבוצה של %d מוצרים: %s", len(batch), exc)
                failed.update(p.id for p in batch)
                errors.append(str(exc)[:200])
                continue
            for raw in _as_list((result.get("products") or {}).get("product")):
                # parse_product מעדיף hot_product_commission_rate אם קיים
                rates[str(raw.get("product_id"))] = parse_product(raw).commission_rate
        if failed:
            raise CommissionCheckFailed(
                f"אימות העמלות נכשל ל-{len(failed)} מתוך {len(products)} מוצרים: {errors[0]}",
                rates, failed)
        return rates

    def get_product(self, product_id: str) -> Product | None:
        """מוצר אחד מ-productdetail.get (מחיר, תמונות, עמלה). None = לא בתוכנית השותפים."""
        result = self.call("aliexpress.affiliate.productdetail.get",
                           {**self._common_params(), "product_ids": str(product_id)})
        items = _as_list((result.get("products") or {}).get("product"))
        return parse_product(items[0], "לפי בקשה") if items else None

    def get_commission(self, product: Product) -> float | None:
        try:
            return self.get_commissions([product]).get(product.id)
        except CommissionCheckFailed:
            return None   # לא ידוע; האימות המלא בהמשך הריצה יחליט

    def generate_link(self, product: Product, sub_id: str = "") -> str | None:
        """לינק שותפים קצר (s.click.aliexpress.com/e/_xxx).

        ה-promotion_link שמגיע מחיפוש המוצרים הוא בפורמט הארוך (/s/..., מאות תווים).
        link.generate מחזיר את הקצר כשמעבירים לו כתובת מוצר נקייה, בלי פרמטרים.
        אם הקריאה נכשלת או לא מחזירה לינק - נשארים עם הלינק הארוך.

        sub_id = מזהה ייחודי לטיוטה, נשלח כ-custom_parameters (JSON). order.list מחזיר
        אותו בהזמנה, וכך ההזמנה מקושרת לפוסט. אם ה-API דוחה את הפרמטר - לינק רגיל בלי sub ID.
        """
        if is_short_link(product.affiliate_url) and not sub_id:
            return product.affiliate_url
        source_url = clean_product_url(product)
        if not source_url:
            return product.affiliate_url or None
        params = {
            "promotion_link_type": 0,  # 0 = לינק רגיל
            "source_values": source_url,
            "tracking_id": self.tracking_id,
            "ship_to_country": self.opts["ship_to_country"],
        }
        if sub_id:
            link = self.tagged_link(product, sub_id)
            if link:
                return link
            if is_short_link(product.affiliate_url):
                return product.affiliate_url
        try:
            result = self._call_with_rate_limit("aliexpress.affiliate.link.generate", params)
        except (AliExpressError, requests.RequestException) as exc:
            if not product.affiliate_url:
                raise
            log.warning("לינק קצר נכשל ל-%s (%s), משתמשים בלינק הארוך", product.id, exc)
            return product.affiliate_url
        links = _as_list((result.get("promotion_links") or {}).get("promotion_link"))
        link = links[0].get("promotion_link") if links else None
        return link or product.affiliate_url or None

    def tagged_link(self, product: Product, sub_id: str) -> str | None:
        """לינק עם sub ID בלבד. None אם ה-API לא החזיר לינק כזה (ואז אין לרשום sub ID לטיוטה)."""
        source_url = clean_product_url(product)
        if not source_url or not sub_id:
            return None
        params = {
            "promotion_link_type": 0,
            "source_values": source_url,
            "tracking_id": self.tracking_id,
            "ship_to_country": self.opts["ship_to_country"],
            SUB_ID_PARAM: json.dumps({SUB_ID_KEY: sub_id}),
        }
        try:
            result = self._call_with_rate_limit("aliexpress.affiliate.link.generate", params)
        except (AliExpressError, requests.RequestException) as exc:
            log.warning("לינק עם sub ID נכשל ל-%s (%s)", product.id, type(exc).__name__)
            return None
        links = _as_list((result.get("promotion_links") or {}).get("promotion_link"))
        return (links[0].get("promotion_link") if links else None) or None

    def _call_with_rate_limit(self, method: str, params: dict) -> dict:
        """ההמתנה על ApiCallLimit נעשית עכשיו ב-call לכל הקריאות."""
        return self.call(method, params)

    def list_categories(self) -> list[dict]:
        result = self.call("aliexpress.affiliate.category.get", {})
        return _as_list((result.get("categories") or {}).get("category"))
