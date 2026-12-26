"""ה-pipeline: מריץ מקורות, מסנן, מאחד כפילויות, מאמת עמלה למובילים, מדרג, יוצר לינקים ושומר.

שלבים:
  1. שליפה מכל מקור + סינון ראשוני (ספים + exclude_keywords)
  2. איחוד כפילויות (כותרת דומה + מחיר דומה) - נשאר זה עם הכי הרבה הזמנות
  3. אימות עמלה מול המקור לכל המוצרים (או ל-verify_commission_top המובילים, אם > 0).
     מוצר שהמקור לא מחזיר באימות, או מחזיר בלי עמלה, לא נכנס (require_verified_commission)
  4. סינון חוזר (עמלה מאומתת יכולה לרדת מתחת לסף) ודירוג סופי
  5. בחירת top_n לגיוון: חלוקה בין הנישות (niche_split, למשל 50/50 בית/מטבח), ובתוך
     כל נישה לפחות min_per_category ועד max_per_category מכל קטגוריה
  6. לינקים ושמירה - רק אם כל המקורות הצליחו והחזירו מוצרים
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from pathlib import Path

from src.core.models import Product
from src.core.niches import niche_map, niche_of, quotas
from src.core.storage import save_csv, save_sqlite
from src.sources.base import AffiliateSource

log = logging.getLogger(__name__)

PIPELINE_DEFAULTS = {
    "verify_commission_top": 0,      # לכמה מובילים (מכל מקור) לאמת עמלה. 0 = לכולם
    "require_verified_commission": True,  # מוצר בלי עמלה מאומתת לא נכנס לטופ (ולא לטיוטות)
    "dedupe_title_similarity": 0.9,  # דמיון כותרות מנורמלות (0-1) שנחשב כפילות
    "dedupe_price_tolerance": 0.10,  # הפרש מחיר יחסי מקסימלי לכפילות (10%)
    "max_per_category": 12,          # תקרה לכל קטגוריה ב-top_n (0 = בלי תקרה)
    "min_per_category": 0,           # רצפה: מקומות שמורים לכל קטגוריה ב-top_n (0 = בלי)
    "niche_split": {},               # חלוקת top_n בין נישות, למשל {kitchen: 50, home: 50} ({} = בלי)
}


@dataclass
class RunResult:
    products: list[Product]                         # המובילים, מדורגים
    saved: bool = False                             # האם נכתב פלט
    problems: list[str] = field(default_factory=list)  # מקורות שנכשלו / ריקים
    freshness: dict = field(default_factory=dict)   # מקור -> {"new": n, "seen": n} (מועמדים שעברו סינון)
    plan: str = ""                                  # ערוץ האיתור של היום (src/core/discovery.py)


# ---------- סינון ----------

def _keyword_pattern(keywords: list[str]) -> re.Pattern | None:
    words = [re.escape(k.strip().lower()) for k in keywords or [] if k.strip()]
    # גבולות מילה: "car" לא יפסול "carbon", "auto" לא יפסול "automatic"
    return re.compile(r"\b(" + "|".join(words) + r")\b") if words else None


def check_filters(product: Product, filters: dict) -> str | None:
    """מחזיר את סיבת הפסילה, או None אם המוצר עבר. סף שלא הוגדר = לא נבדק."""
    pattern = _keyword_pattern(filters.get("exclude_keywords"))
    if pattern:
        match = pattern.search(product.title.lower())
        if match:
            return f"מילה חסומה: {match.group(1)}"

    min_price, max_price = filters.get("min_price"), filters.get("max_price")
    if product.price is None:
        return "אין מחיר"
    if min_price is not None and product.price < min_price:
        return f"מחיר {product.price} < {min_price}"
    if max_price is not None and product.price > max_price:
        return f"מחיר {product.price} > {max_price}"

    min_orders = filters.get("min_orders")
    if min_orders is not None and product.orders < min_orders:
        return f"הזמנות {product.orders} < {min_orders}"

    min_commission = filters.get("min_commission")
    if min_commission is not None and (
        product.commission_rate is None or product.commission_rate < min_commission
    ):
        return f"עמלה {product.commission_rate} < {min_commission}"

    # איכות: דירוג כוכבים (min_rating) ו/או אחוז פידבק חיובי (min_positive_rate).
    # כל סף נבדק רק אם למוצר יש את הנתון; מוצר בלי אף נתון איכות נפסל.
    min_rating, min_positive = filters.get("min_rating"), filters.get("min_positive_rate")
    if min_rating is None and min_positive is None:
        return None
    if product.rating is None and product.positive_rate is None:
        return "אין נתוני דירוג"
    if min_rating is not None and product.rating is not None and product.rating < min_rating:
        return f"דירוג {product.rating} < {min_rating}"
    if (min_positive is not None and product.positive_rate is not None
            and product.positive_rate < min_positive):
        return f"פידבק חיובי {product.positive_rate}% < {min_positive}%"
    return None


# ---------- כפילויות ----------

def normalize_title(title: str) -> str:
    """אותיות קטנות, רק אותיות/ספרות, רווח אחד בין מילים."""
    return re.sub(r"[^a-z0-9]+", " ", title.lower()).strip()


def is_duplicate(a: Product, b: Product, similarity: float, price_tolerance: float) -> bool:
    if a.price is None or b.price is None:
        return False
    if abs(a.price - b.price) > price_tolerance * max(a.price, b.price):
        return False
    ratio = SequenceMatcher(None, normalize_title(a.title), normalize_title(b.title)).ratio()
    return ratio >= similarity


def dedupe(products: list[Product], similarity: float = 0.9,
           price_tolerance: float = 0.10) -> list[Product]:
    """מאחד כפילויות; מכל קבוצה נשאר המוצר עם הכי הרבה הזמנות."""
    kept: list[Product] = []
    for product in sorted(products, key=lambda p: p.orders, reverse=True):
        duplicate_of = next(
            (k for k in kept if is_duplicate(product, k, similarity, price_tolerance)), None
        )
        if duplicate_of:
            log.debug("כפילות: %s/%s (%d הזמנות, $%s) '%s' -> נשאר %s (%d הזמנות, $%s) '%s'",
                      product.source, product.id, product.orders, product.price,
                      product.title[:60], duplicate_of.id, duplicate_of.orders,
                      duplicate_of.price, duplicate_of.title[:60])
            continue
        kept.append(product)
    return kept


# ---------- דירוג ועמלות ----------

def rank_products(products: list[Product]) -> list[Product]:
    """מיון לפי רווח משוער (orders × price × commission), מהגבוה לנמוך."""
    return sorted(products, key=lambda p: p.score, reverse=True)


def select_top(products: list[Product], top_n: int, max_per_category: int = 0,
               min_per_category: int = 0) -> list[Product]:
    """המובילים לפי score, עם רצפה ותקרה לכל קטגוריה (של כל מקור).

    1. שמירת מקום: ה-min_per_category המובילים מכל קטגוריה נכנסים קודם
       (אם יש בה פחות מוצרים - כמה שיש).
    2. השלמה לפי score, עד max_per_category מכל קטגוריה.
    0 = בלי רצפה / בלי תקרה. אם אין מספיק מוצרים, חוזרים פחות מ-top_n.
    """
    if max_per_category:
        min_per_category = min(min_per_category, max_per_category)
    ranked = rank_products(products)
    counts: dict[tuple[str, str], int] = {}
    chosen: list[Product] = []

    def key(product: Product) -> tuple[str, str]:
        return (product.source, product.category)

    if min_per_category:
        for product in ranked:
            if counts.get(key(product), 0) < min_per_category:
                counts[key(product)] = counts.get(key(product), 0) + 1
                chosen.append(product)
        # יותר קטגוריות × רצפה מ-top_n: נשארים החזקים מבין השמורים
        chosen = chosen[:top_n]

    chosen_ids = {id(p) for p in chosen}
    for product in ranked:
        if len(chosen) >= top_n:
            break
        if id(product) in chosen_ids:
            continue
        if max_per_category and counts.get(key(product), 0) >= max_per_category:
            continue
        counts[key(product)] = counts.get(key(product), 0) + 1
        chosen.append(product)
    return rank_products(chosen)


def select_balanced(products: list[Product], top_n: int, max_per_category: int = 0,
                    min_per_category: int = 0, niche_for=None,
                    split: dict | None = None) -> list[Product]:
    """כמו select_top, אבל top_n מתחלק בין נישות לפי split (למשל 50/50 בית/מטבח).

    כל נישה מקבלת מכסה ובוחרת בתוכה לפי select_top (רצפה ותקרה לקטגוריה).
    נישה שאין בה מספיק מוצרים - המקומות שנשארו מתמלאים מהשאר לפי score,
    עדיין עד max_per_category לקטגוריה. בלי split או niche_for = select_top רגיל.
    """
    shares = quotas(top_n, split or {})
    if not shares or niche_for is None:
        return select_top(products, top_n, max_per_category, min_per_category)
    chosen: list[Product] = []
    for niche, quota in shares.items():
        members = [p for p in products if niche_for(p) == niche]
        chosen += select_top(members, quota, max_per_category, min_per_category)

    # השלמה: נישה חסרה (או מוצרים מנישה שלא ב-split) ממלאים את המקומות שנשארו
    counts: dict[tuple[str, str], int] = {}
    for product in chosen:
        counts[(product.source, product.category)] = counts.get((product.source, product.category), 0) + 1
    chosen_ids = {id(p) for p in chosen}
    for product in rank_products(products):
        if len(chosen) >= top_n:
            break
        key = (product.source, product.category)
        if id(product) in chosen_ids or (max_per_category and counts.get(key, 0) >= max_per_category):
            continue
        counts[key] = counts.get(key, 0) + 1
        chosen.append(product)
    return rank_products(chosen)


def verify_commissions(source: AffiliateSource, products: list[Product]) -> set[str]:
    """מעדכן commission_rate לערך האמיתי מהמקור, ומחזיר את המוצרים שמצבם לא ידוע.

    מוצר שלא הוחזר = לא בתוכנית (נשאר commission_verified=False ונפסל בהמשך).
    קריאה שנכשלה = לא ידוע: המזהים חוזרים לקורא, שלא פוסל אותם כ"בלי עמלה" אבל גם לא מפרסם."""
    if not products:
        return set()
    unknown: set[str] = set()
    try:
        rates = source.get_commissions(products)
    except Exception as exc:
        # CommissionCheckFailed נושא את מה שכן אומת ואת מה שלא נבדק; שגיאה אחרת = הכול לא ידוע
        rates = getattr(exc, "rates", None) or {}
        unknown = set(getattr(exc, "failed_ids", None) or {p.id for p in products})
        log.warning("אימות עמלות נכשל ב-%s ל-%d מוצרים: %s", source.name, len(unknown), exc)
    for product in products:
        rate = rates.get(product.id)
        if not rate:   # לא הוחזר, או הוחזר בלי עמלה (None / 0) - לא מאומת
            continue
        if rate != product.commission_rate:
            log.debug("עמלה %s/%s: %s -> %s", product.source, product.id,
                      product.commission_rate, rate)
        product.commission_rate = rate
        product.commission_verified = True
    return unknown


# ---------- ריצה ----------

def category_filters(filters: dict, category: dict) -> dict:
    """הסינון לקטגוריה: allow_keywords מוציא מילים מ-exclude_keywords רק בה (למשל toy בקוביות בנייה)."""
    allow = {str(w).lower() for w in (category.get("allow_keywords") or [])}
    if not allow:
        return filters
    return {**filters, "exclude_keywords": [w for w in filters.get("exclude_keywords") or []
                                            if str(w).lower() not in allow]}


def blocks_reason(product: Product) -> str | None:
    """LEGO / לגו בכותרת = נפסל בכל קטגוריה; סט קוביות - כללי הכותרת של src/content/blocks.py."""
    from src.content import blocks
    if blocks.mentions_lego(product.title):
        return "LEGO / לגו בכותרת"
    if blocks.is_blocks(product):
        return blocks.title_violation(product.title) or None
    return None


def collect_from_source(source: AffiliateSource, source_cfg: dict) -> tuple[list[Product], int]:
    """מושך את כל הקטגוריות של מקור אחד ומסנן. מחזיר (עברו, כמה נשלפו)."""
    filters = source_cfg.get("filters", {})
    seen: set[str] = set()
    passed: list[Product] = []
    for category in source_cfg.get("categories", [{}]):
        cat_filters = category_filters(filters, category)
        for product in source.search_products(category, cat_filters):
            if product.id in seen:  # אותו מוצר בשתי קטגוריות
                continue
            seen.add(product.id)
            if product.commission_rate is None:
                product.commission_rate = source.get_commission(product)
            reason = check_filters(product, cat_filters) or blocks_reason(product)
            if reason:
                log.debug("נפסל %s/%s: %s | %s", source.name, product.id, reason, product.title[:60])
                continue
            passed.append(product)
    # ערוץ hot / newest של היום (src/core/discovery.py) - אותו סינון כמו החיפוש הרגיל
    by_name = {c.get("name"): c for c in source_cfg.get("categories") or []}
    for feed in source_cfg.get("feeds") or []:
        if not hasattr(source, "search_feed"):
            break
        try:
            found = source.search_feed(feed)
        except Exception as exc:   # ערוץ שנכשל לא מפיל את האיתור
            log.warning("%s: ערוץ %s נכשל: %s", source.name, feed.get("name"), exc, exc_info=True)
            continue
        for product in found:
            if product.id in seen:
                continue
            seen.add(product.id)
            if product.commission_rate is None:
                product.commission_rate = source.get_commission(product)
            # הקטגוריה שהערוץ מיפה אליה קובעת את הסינון, ו-LEGO / קוביות בנייה נבדקים תמיד (fail closed)
            reason = (check_filters(product, category_filters(filters, by_name.get(product.category) or {}))
                      or blocks_reason(product))
            if reason:
                log.debug("נפסל %s/%s: %s | %s", source.name, product.id, reason, product.title[:60])
                continue
            passed.append(product)
    log.info("%s: %d מוצרים נשלפו, %d עברו סינון", source.name, len(seen), len(passed))
    return passed, len(seen)


def run_pipeline(sources: dict[str, AffiliateSource], config: dict, output_dir: Path,
                 top_n: int = 50) -> RunResult:
    """מריץ את המקורות שקיבל ושומר את top_n המובילים ל-SQLite ול-CSV.

    sources: שם מקור -> מופע מוכן (הבנייה נעשית ב-main כדי שיהיה קל להחליף בבדיקות).
    לא נכתב פלט אם מקור כלשהו נכשל או החזיר 0 מוצרים, כדי לא לדרוס תוצאות טובות.
    """
    opts = {**PIPELINE_DEFAULTS, **(config.get("pipeline") or {})}
    problems: list[str] = []
    ranked_all: list[Product] = []
    freshness: dict = {}
    candidates: dict[str, list[Product]] = {}   # מקור -> מועמדים שעברו סינון (לרעננות)
    from src.core.discovery import describe
    plan = describe(config)

    for name, source in sources.items():
        source_cfg = config.get("sources", {}).get(name, {})
        filters = source_cfg.get("filters", {})
        try:
            passed, fetched = collect_from_source(source, source_cfg)
        except Exception as exc:
            log.exception("המקור %s נכשל", name)
            problems.append(f"{name}: נכשל ({exc})")
            continue
        candidates[name] = passed
        if fetched == 0:
            problems.append(f"{name}: החזיר 0 מוצרים")
            continue

        unique = dedupe(passed, opts["dedupe_title_similarity"], opts["dedupe_price_tolerance"])
        if len(unique) < len(passed):
            log.info("%s: אוחדו %d כפילויות", name, len(passed) - len(unique))

        # אימות עמלה (לכולם, או למובילים), ואז סינון חוזר: עמלה אמיתית עלולה לרדת מתחת לסף
        limit = int(opts["verify_commission_top"] or 0)
        to_verify = rank_products(unique)[:limit] if limit > 0 else list(unique)
        unknown = verify_commissions(source, to_verify)
        if unknown:
            # לא פוסלים כ"בלי עמלה" ולא מפרסמים: הריצה לא כותבת פלט ומדווחת בטלגרם
            problems.append(f"{name}: אימות העמלות לא זמין ({len(unknown)} מתוך {len(to_verify)} "
                            "מוצרים לא נבדקו, AliExpress חסם או לא ענה). הטופ הקודם נשמר")
            continue
        verified_ids = {p.id for p in to_verify}
        by_category = {c.get("name"): c for c in source_cfg.get("categories") or []}
        final = [p for p in unique if p.id not in verified_ids
                 or not check_filters(p, category_filters(filters, by_category.get(p.category) or {}))]
        if len(final) < len(unique):
            log.info("%s: %d נפסלו אחרי אימות עמלה", name, len(unique) - len(final))
        if opts["require_verified_commission"]:
            # המקור לא החזיר את המוצר באימות (או החזיר בלי עמלה) = לא בתוכנית השותפים
            unverified = [p for p in final if not p.commission_verified]
            if unverified:
                log.info("%s: %d בלי עמלה מאומתת, לא נכנסים: %s", name, len(unverified),
                         ", ".join(p.id for p in unverified[:10]))
            final = [p for p in final if p.commission_verified]
        ranked_all.extend(final)

    mapping = niche_map(config)
    top = select_balanced(ranked_all, top_n, int(opts["max_per_category"] or 0),
                          int(opts["min_per_category"] or 0),
                          niche_for=lambda p: niche_of(p, mapping),
                          split=opts.get("niche_split") or {})
    result = RunResult(products=top, problems=problems, freshness=freshness, plan=plan)

    if problems or not top:
        if not top and not problems:
            problems.append("אף מוצר לא עבר את הסינון")
        log.warning("הפלט לא נכתב (התוצאות הקודמות נשמרו): %s", "; ".join(problems))
        return result

    # לינקי שותפים רק למובילים, כדי לחסוך קריאות API.
    # גם למוצר שכבר הגיע עם לינק: המקור יכול להחליף אותו בלינק קצר.
    for product in top:
        try:
            product.affiliate_url = sources[product.source].generate_link(product) or ""
        except Exception as exc:
            log.warning("יצירת לינק נכשלה ל-%s/%s: %s", product.source, product.id, exc)

    run_at = datetime.now().replace(microsecond=0).isoformat()
    # רעננות: רק בריצה שנשמרת (כמו שאר הפלט), ולפני save_sqlite - כדי שהטופ של היום לא ייספר כ"נראה"
    for name, passed in candidates.items():
        try:
            from src.core.storage import record_candidates
            new, old = record_candidates(passed, output_dir / "affiliate_finder.db", run_at)
            freshness[name] = {"new": new, "seen": old}
            log.info("%s: רעננות - %d מועמדים חדשים, %d נראו כבר%s", name, new, old,
                     f" ({plan})" if plan else "")
        except Exception:
            log.exception("רישום המועמדים נכשל")
    save_sqlite(top, output_dir / "affiliate_finder.db", run_at)
    csv_path = save_csv(top, output_dir, run_at)
    log.info("נשמרו %d מוצרים: %s", len(top), csv_path)
    result.saved = True
    return result
