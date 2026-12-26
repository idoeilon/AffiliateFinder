"""רעננות האיתור: כל יום תוכנית חיפוש אחרת, כדי שיגיעו מועמדים חדשים ולא אותם נמכרים מובילים.

הבעיה: החיפוש ממוין לפי מכירות, אז הטופ כמעט לא משתנה (25 מתוך 28 זהים אחרי 12 יום), ועם cooldown
של 30 יום המאגר מתרוקן. הפתרון - סבב יומי (דטרמיניסטי לפי התאריך), בלי לשנות את ה-cooldown:
  - ביטויי חיפוש: keywords של הקטגוריה כל יום, ועוד חלון מתחלף של keywords_per_day ביטויים מ-keyword_pool
    (נמדד: סבב גם על הקבועים הוריד את המועמדים ביום "מכירות" מ-144 ל-52).
    הביטויים העונתיים (src/content/seasonal.py) מתווספים אחרי הסבב - תמיד נכנסים.
  - מזהי קטגוריה: category_ids + category_id_pool, כל יום מזהה אחר (למשל Home Decor במקום Home & Garden).
  - מיון / ערוץ: סבב על sorts - sales (החיפוש הרגיל, לפי מכירות), hot (רשימת הנמכרים המובילים של
    AliExpress לבית ולמטבח) ו-newest (New Arrivals). ל-API אין מיון "חדש" (ערך לא מוכר = רלוונטיות),
    לכן hot / newest הם featuredpromo.products.get, עם חלון עמודים שזז מיום ליום.
כבוי (discovery.enabled: false) = ההגדרות בדיוק כמו קודם.
"""

from __future__ import annotations

import copy
from datetime import date

DEFAULTS = {
    "enabled": False,
    "keywords_per_day": 3,        # כמה ביטויים מ-keyword_pool נוספים לכל קטגוריה ביום
    "sorts": ["sales", "hot", "newest"],
    "feed_pages": 2,              # עמודים לכל מזהה בערוץ hot / newest
    "feed_depth": 20,             # עד איזה עמוד החלון זז (ואז חוזר להתחלה)
    "feeds": {},                  # sort -> {promotion_name, category_ids}
    "category_map": {},           # מזהה קטגוריה (רמה 2 או 1) של מוצר מהערוץ -> הקטגוריה שלנו
}


def settings(config: dict) -> dict:
    return {**DEFAULTS, **((config.get("discovery") or {}))}


def _as_list(value) -> list:
    if value is None or value == "":
        return []
    return list(value) if isinstance(value, list) else [value]


def window(items: list, size: int, index: int) -> list:
    """חלון מעגלי של size פריטים, שזז ב-size כל יום (index). פחות פריטים מ-size = כולם."""
    if size <= 0 or len(items) <= size:
        return list(items)
    start = (index * size) % len(items)
    return [items[(start + i) % len(items)] for i in range(size)]


def day_plan(config: dict, day: date) -> dict:
    """{sort, cycle}: הערוץ של היום ומספר הסבב (לחלון הביטויים והעמודים)."""
    cfg = settings(config)
    sorts = list(cfg["sorts"]) or ["sales"]
    index = day.toordinal()
    return {"sort": sorts[index % len(sorts)], "cycle": index // len(sorts), "index": index}


def feed_pages(cfg: dict, cycle: int, feed: dict | None = None) -> list[int]:
    """חלון העמודים של היום. depth של הערוץ גובר (New Arrivals קצר בהרבה מהנמכרים)."""
    pages = max(1, int(cfg["feed_pages"]))
    depth = max(pages, int((feed or {}).get("depth") or cfg["feed_depth"]))
    start = (cycle * pages) % depth
    return [start + i + 1 for i in range(pages)]


def apply(config: dict, day: date) -> dict:
    """עותק של ההגדרות עם התוכנית של היום: ביטויים ומזהים בסבב, ו-feeds לערוץ hot / newest."""
    cfg = settings(config)
    if not cfg["enabled"]:
        return config
    plan = day_plan(config, day)
    result = copy.deepcopy(config)
    per_day = int(cfg["keywords_per_day"])
    for source_cfg in (result.get("sources") or {}).values():
        categories = (source_cfg or {}).get("categories") or []
        for n, category in enumerate(categories):
            # הביטויים הקבועים נשארים כל יום (המאגר היומי של התוכן לא מצטמק), ומעליהם חלון מתחלף
            # מ-keyword_pool. כל קטגוריה מתחילה במקום אחר בסבב, כדי שלא כולן יחליפו ביחד
            base = _as_list(category.get("keywords"))
            pool = [w for w in _as_list(category.pop("keyword_pool", None)) if w not in base]
            if pool:
                category["keywords"] = (base or [None]) + window(pool, per_day, plan["index"] + n)
            ids = _as_list(category.get("category_ids")) + _as_list(category.pop("category_id_pool", None))
            if len(ids) > 1:
                category["category_ids"] = ids[(plan["index"] + n) % len(ids)]
        feed = (cfg["feeds"] or {}).get(plan["sort"])
        if feed and categories:
            source_cfg["feeds"] = [{
                "name": f"{plan['sort']}:{feed['promotion_name']}",
                "promotion_name": feed["promotion_name"],
                "category_ids": [str(c) for c in _as_list(feed.get("category_ids"))],
                "pages": feed_pages(cfg, plan["cycle"], feed),
                "category_map": {str(k): v for k, v in (cfg["category_map"] or {}).items()},
            }]
    result["_discovery_plan"] = {**plan, "keywords_per_day": per_day}
    return result


def describe(config: dict) -> str:
    """שורה ללוג / ל-/run: הערוץ של היום."""
    plan = config.get("_discovery_plan")
    if not plan:
        return ""
    names = {"sales": "מכירות", "hot": "נמכרים מובילים (hot)", "newest": "חדשים (New Arrivals)"}
    return f"ערוץ היום: {names.get(plan['sort'], plan['sort'])}"
