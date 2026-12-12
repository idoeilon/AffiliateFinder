"""נקודת הכניסה של Affiliate Finder.

דוגמאות:
  python main.py --dry-run                 # רק מקור הדמה, בלי רשת
  python main.py                           # כל המקורות הפעילים ב-settings.yaml
  python main.py --source aliexpress       # מקור אחד בלבד
  python main.py --list-categories         # קטגוריות AliExpress (לעדכון config)
  python main.py --schedule                # מצב add-on: ריצה יומית לפי options
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from src.core.models import Product
from src.core.pipeline import RunResult, run_pipeline
from src.core.scheduler import run_daily
from src.core.settings import get_credentials, load_config, load_dotenv, load_ha_options
from src.sources import SOURCE_REGISTRY
from src.sources.aliexpress import AliExpressSource
from src.sources.base import AffiliateSource

log = logging.getLogger("affiliate_finder")


def build_sources(names: list[str], config: dict) -> dict[str, AffiliateSource]:
    sources: dict[str, AffiliateSource] = {}
    credentials = get_credentials()
    for name in names:
        cls = SOURCE_REGISTRY[name]
        cfg = config.get("sources", {}).get(name, {})
        settings = {k: v for k, v in cfg.items() if k not in ("enabled", "filters", "categories")}
        if cls is AliExpressSource:
            sources[name] = cls(settings, credentials=credentials)
        else:
            sources[name] = cls(settings)
    return sources


def print_table(products: list[Product], limit: int) -> None:
    print(f"\nTop {min(limit, len(products))} (score = orders x price x commission = est. $ earned):")
    header = (f"{'#':>2}  {'title':<38} {'price':>7} {'orders':>7} {'rating':>7} {'comm%':>7} "
              f"{'$/sale':>7} {'score $':>9}")
    print(header)
    print("-" * len(header))
    for i, p in enumerate(products[:limit], start=1):
        quality = f"{p.rating}" if p.rating is not None else f"{p.positive_rate}%"
        mark = " " if p.commission_verified else "*"
        print(f"{i:>2}  {p.title[:38]:<38} {p.price:>7.2f} {p.orders:>7} {quality:>7} "
              f"{p.commission_rate:>6.1f}{mark} {p.est_commission_per_sale:>7.3f} {p.score:>9,.2f}")
    if any(not p.commission_verified for p in products[:limit]):
        print("* = commission from search results, not verified via product details")
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Affiliate Finder")
    parser.add_argument("--dry-run", action="store_true", help="רק מקור הדמה (mock)")
    parser.add_argument("--source", choices=sorted(SOURCE_REGISTRY), help="להריץ מקור אחד בלבד")
    parser.add_argument("--config", default="settings.yaml")
    parser.add_argument("--output", help="תיקיית פלט (דורס את settings.yaml)")
    parser.add_argument("--top", type=int, default=5, help="כמה מוצרים להציג בסוף")
    parser.add_argument("--schedule", action="store_true", help="מצב add-on: ריצה יומית")
    parser.add_argument("--list-categories", action="store_true")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    # שיהיה אפשר להדפיס עברית גם כשהפלט מנותב (Windows)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    load_dotenv()
    config = load_config(args.config)
    output_dir = Path(args.output or config.get("output", {}).get("dir", "output"))
    top_n = int(config.get("output", {}).get("top_n", 50))

    if args.list_categories:
        source = build_sources(["aliexpress"], config)["aliexpress"]
        for cat in source.list_categories():
            print(cat.get("category_id"), cat.get("parent_category_id", "-"), cat.get("category_name"))
        return 0

    if args.dry_run:
        names = ["mock"]
        output_dir = output_dir / "dry-run"
    elif args.source:
        names = [args.source]
    else:
        names = [n for n, cfg in config.get("sources", {}).items() if cfg.get("enabled")]
    if not names:
        log.error("אין מקורות פעילים ב-settings.yaml")
        return 1

    def job() -> RunResult:
        # בונים מקורות מחדש בכל ריצה, כדי לקלוט שינויי מפתחות
        sources = build_sources(names, config)
        return run_pipeline(sources, config, output_dir, top_n)

    if args.schedule:
        options = load_ha_options()
        run_daily(
            options.get("run_time", "06:00"),
            job,
            run_on_start=bool(options.get("run_on_start", False)),
        )
        return 0

    result = job()
    if result.products:
        print_table(result.products, args.top)
    if not result.saved:
        print("=" * 70)
        print("WARNING: no output written - previous results in", output_dir.resolve(), "kept.")
        for problem in result.problems:
            print("  -", problem)
        print("=" * 70)
        return 1
    print(f"Output: {output_dir.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
