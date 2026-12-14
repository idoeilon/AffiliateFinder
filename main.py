"""נקודת הכניסה של Affiliate Finder.

דוגמאות:
  python main.py --dry-run                 # רק מקור הדמה, בלי רשת
  python main.py                           # כל המקורות הפעילים ב-settings.yaml
  python main.py --source aliexpress       # מקור אחד בלבד
  python main.py --list-categories         # קטגוריות AliExpress (לעדכון config)
  python main.py --schedule                # מצב add-on: ריצה יומית לפי options
  python main.py --content                 # תוכן מהטופ האחרון ב-DB, שליחה לטלגרם
  python main.py --content --dry-run       # טיוטות ממקור הדמה, מודפסות, בלי שליחה
  python main.py --report                  # הדוח היומי עכשיו (מודפס, ונשלח אם יש טלגרם)
"""

from __future__ import annotations

import argparse
import html
import logging
import sys
from pathlib import Path

from src.core.models import Product
from src.core.pipeline import RunResult, run_pipeline
from src.core.scheduler import run_daily
from src.core.settings import (
    get_content_credentials, get_credentials, load_config, load_dotenv, load_ha_options,
)
from src.core.storage import load_latest_top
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
    parser.add_argument("--content", action="store_true",
                        help="מחולל התוכן (עם --dry-run: מה-mock, בלי שליחה)")
    parser.add_argument("--bot", action="store_true",
                        help="בוט האישור בלבד (כפתורי ✅/❌ בטלגרם), עד Ctrl+C")
    parser.add_argument("--report", action="store_true",
                        help="הדוח היומי עכשיו: מודפס, ונשלח לטלגרם אם מוגדר")
    parser.add_argument("--supervisor", action="store_true",
                        help="המפקח בלבד (התראות + גיבוי), עד Ctrl+C")
    parser.add_argument("--once", action="store_true", help="עם --supervisor: סבב אחד ויציאה")
    parser.add_argument("--downgrade-db", action="store_true",
                        help="הכנת ה-DB לחזרה ל-0.9.1 (מסיר account_id, עם גיבוי) ויציאה")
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

    db_path = output_dir / "affiliate_finder.db"
    if args.downgrade_db:
        from src.core.migrations import downgrade
        tables = downgrade(db_path)
        print(f"{db_path}: account_id הוסר מ-{len(tables)} טבלאות" if tables else f"{db_path}: אין מה לשנות")
        return 0
    prepare_accounts(config, db_path)

    if args.content:
        return content_command(args.dry_run, job, config, db_path, output_dir)

    if args.report:
        return report_command(config, db_path)

    if args.supervisor:
        from src.publish.queue import local_now
        from src.supervisor import watchdog
        supervisor = build_supervisor(config, db_path, bool(load_ha_options().get("content_enabled", False)))
        if not supervisor:
            return 1
        timezone = bot_settings(config)["timezone"]
        if args.once:
            print(supervisor.run(local_now(timezone)))
            return 0
        try:
            watchdog.run_forever(supervisor, lambda: local_now(timezone))
        except KeyboardInterrupt:
            pass
        return 0

    if args.bot:
        bot = build_approval_bot(config, db_path)
        if not bot:
            return 1
        start_supervisor(config, db_path, True)
        try:
            bot.run_forever()
        except KeyboardInterrupt:
            pass
        return 0

    if args.schedule:
        options = load_ha_options()
        content_enabled = bool(options.get("content_enabled", False))
        log.info("מחולל התוכן: %s", "פעיל" if content_enabled else "כבוי (content_enabled)")
        start_supervisor(config, db_path, content_enabled)
        if content_enabled:
            from src.delivery.approval_bot import start_in_thread
            bot = build_approval_bot(config, db_path)
            if bot:
                start_in_thread(bot)

        def daily_job() -> RunResult:
            from src.core.events import record_event
            try:
                result = job()
            except Exception as exc:
                record_event(db_path, "איתור", f"נכשל: {exc}")
                raise
            if not result.saved:
                record_event(db_path, "איתור", "הפלט לא נכתב: " + "; ".join(result.problems))
            # התוכן רץ מיד אחרי האיתור, ורק אם נכתב פלט טרי
            if content_enabled and result.saved:
                run_content_safely(result.products, config, db_path, output_dir)
            return result

        run_daily(
            options.get("run_time", "06:00"),
            daily_job,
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


def build_approval_bot(config: dict, db_path: Path):
    """בוט האישור, או None (עם שגיאה בלוג) אם חסרים פרטי טלגרם."""
    from src.delivery.approval_bot import ApprovalBot
    from src.delivery.telegram import TelegramError, TelegramSender
    from src.publish.queue import publish_settings

    credentials = get_content_credentials()
    try:
        sender = TelegramSender(credentials.get("telegram_bot_token", ""),
                                credentials.get("telegram_chat_id", ""))
    except TelegramError as exc:
        log.error("בוט האישור לא הופעל: %s", exc)
        return None
    from src.publish.meta import MetaError, build_publisher
    settings = bot_settings(config)
    try:
        publisher = build_publisher(settings)
    except MetaError as exc:
        log.error("פרסום ב-Meta כבוי: %s", exc)
        publisher = None
    from src.core.niches import niche_map
    from src.finance.summary import finance_settings
    from src.engage.comment_links import settings as comment_settings
    niches = {category: niche for (_, category), niche in niche_map(config).items()}
    from src.publish.tiktok import build_tiktok
    tiktok, tiktok_cfg = build_tiktok(config, sender, db_path=db_path)
    bio_updater = build_bio_updater(config, db_path)
    bot = ApprovalBot(sender, db_path, settings, publisher=publisher, tiktok=tiktok, tiktok_cfg=tiktok_cfg,
                      after_publish=bio_updater,
                      daily_jobs=build_daily_jobs(config, db_path, publisher),
                      report_context={"niches": niches, "finance": finance_settings(config),
                                      "comment_links": comment_settings(config, load_ha_options())},
                      interval_jobs=build_interval_jobs(config, db_path, publisher))
    if bio_updater:
        # גם בלי פרסום חדש: בהפעלה ופעם ביום (הדפים המשפטיים נדרשים לפני שיש פוסטים). hash = בלי דחיפה מיותרת
        bot.interval_jobs["דף ביו"] = (24 * 60, lambda now: bio_updater())
    weekly = build_weekly_summary(config, db_path, bot._notify, niches)
    if weekly:
        bot.daily_jobs["סיכום שבועי"] = weekly
    return bot


def build_weekly_summary(config: dict, db_path: Path, notify, niches: dict | None = None):
    """לולאת הלמידה: סיכום "מה עובד ומה לא" בטלגרם ביום ראשון (לפני הדוח היומי)."""
    from src.analytics.learning import learning_settings, weekly_due, weekly_summary
    cfg = learning_settings(config)
    if not cfg["enabled"]:
        return None

    def job(now):
        if weekly_due(now, cfg):
            notify(weekly_summary(db_path, cfg, niches))
    return job


def prepare_accounts(config: dict, db_path: Path) -> None:
    """מיגרציה בטוחה של ה-DB (account_id) ובדיקת החשבונות. רק default רץ כרגע."""
    from src.core.accounts import AccountError, check_personas, load_accounts
    from src.core.migrations import migrate
    migrate(db_path, db_path.parent / "backups")
    # טוקנים שנשמרו ב-DB ב-0.12.1 עוברים לקובץ הפרטי (/data, הרשאות 600)
    from src.core.secrets_store import migrate_db_secrets
    migrate_db_secrets(db_path)
    try:
        accounts = load_accounts(config)
    except AccountError as exc:
        log.error("הגדרות accounts לא תקינות: %s", exc)
        return
    for problem in check_personas(accounts):
        log.warning(problem)
    extra = [a.id for a in accounts if a.active and not a.is_default]
    if extra:
        log.warning("חשבונות נוספים פעילים (%s), אבל כרגע רץ רק default", ", ".join(extra))


def build_supervisor(config: dict, db_path: Path, content_enabled: bool = True):
    """המפקח: התראות בטלגרם וגיבוי יומי, עצמאי מבוט האישור. None = כבוי (supervisor.enabled)."""
    from src.delivery.telegram import TelegramError, TelegramSender
    from src.publish.meta import MetaError, build_publisher
    from src.supervisor.watchdog import Supervisor, settings as supervisor_settings
    cfg = supervisor_settings(config)
    if not cfg["enabled"]:
        log.info("המפקח: כבוי")
        return None
    cfg["check_drafts"] = bool(cfg["check_drafts"]) and content_enabled
    from src.supervisor.watchdog import drafts_deadline_for
    cfg["drafts_deadline"] = drafts_deadline_for(str(cfg["drafts_deadline"]),
                                                 str(load_ha_options().get("run_time") or ""))
    credentials = get_content_credentials()
    try:
        sender = TelegramSender(credentials.get("telegram_bot_token", ""),
                                credentials.get("telegram_chat_id", ""))
    except TelegramError as exc:
        # בלי טלגרם אין לאן להתריע, אבל הגיבוי היומי עדיין רץ
        log.error("המפקח בלי התראות: %s", exc)
        sender = None

    def notify(text: str) -> None:
        if sender is None:
            log.warning("מפקח (בלי טלגרם): %s", text)
            return
        try:
            sender.send_text(text)
        except Exception as exc:
            log.error("התראת המפקח לא נשלחה: %s", type(exc).__name__)

    try:
        publisher = build_publisher(bot_settings(config))
    except MetaError as exc:
        log.info("המפקח בלי בדיקת טוקן Meta: %s", exc)
        publisher = None
    # בלי מפתח ElevenLabs פשוט לא בודקים מכסה
    return Supervisor(db_path, notify, cfg, publisher=publisher,
                      elevenlabs_key=credentials.get("elevenlabs_api_key", ""))


def start_supervisor(config: dict, db_path: Path, content_enabled: bool):
    """thread נפרד מבוט האישור: רץ גם כשמחולל התוכן כבוי."""
    from src.publish.queue import local_now
    from src.supervisor.watchdog import start_in_thread
    supervisor = build_supervisor(config, db_path, content_enabled)
    if not supervisor:
        return None
    timezone = bot_settings(config)["timezone"]
    return start_in_thread(supervisor, lambda: local_now(timezone))


def build_daily_jobs(config: dict, db_path: Path, publisher) -> dict:
    """עבודות יומיות לפני הדוח: אנליסט (Graph insights) והזמנות (AliExpress order.list)."""
    jobs = {}
    if publisher and (config.get("analytics") or {}).get("enabled", True):
        from src.analytics.insights import InsightsCollector
        days = int((config.get("analytics") or {}).get("lookback_days", 14))
        collector = InsightsCollector(publisher, db_path)
        jobs["אנליסט"] = lambda now: collector.collect(now, days)
    from src.finance.summary import finance_settings
    finance = finance_settings(config)
    if finance["enabled"]:
        source = build_order_source(config)
        if source:
            from src.finance.orders import sync_orders
            jobs["הזמנות"] = lambda now: sync_orders(source, db_path, now, finance["order_lookback_days"],
                                                     finance["order_statuses"])
    return jobs


def build_interval_jobs(config: dict, db_path: Path, publisher) -> dict:
    """עבודות מחזוריות בבוט: תגובה->לינק (כל 15 דקות, אם הופעל)."""
    from src.engage.comment_links import CommentResponder, settings as comment_settings
    jobs = {}
    cfg = comment_settings(config, load_ha_options())
    if cfg["enabled"] and publisher:
        responder = CommentResponder(publisher, db_path, cfg)
        jobs["תגובה->לינק"] = (float(cfg["interval_minutes"]), responder.run)
    elif cfg["enabled"]:
        log.error("תגובה->לינק מופעל, אבל אין חיבור ל-Meta - כבוי")
    return jobs


def build_link_tagger(config: dict):
    """לינק שותפים עם sub ID לכל טיוטה (מעקב הזמנות לפי פוסט). None = כבוי / אין מפתחות."""
    if not ((config.get("finance") or {}).get("sub_id_tracking", True)):
        return None
    source = build_order_source(config)
    if not source:
        return None
    return source.tagged_link   # None = בלי sub ID: הטיוטה לא תסומן, ההזמנות יקושרו לפי זמן


def build_order_source(config: dict):
    """AliExpressSource למשיכת הזמנות, או None אם חסרים מפתחות."""
    from src.sources.aliexpress import AliExpressError
    settings = ((config.get("sources") or {}).get("aliexpress") or {})
    try:
        return AliExpressSource(settings, get_credentials())
    except AliExpressError as exc:
        log.error("משיכת הזמנות כבויה: %s", exc)
        return None


def build_bio_updater(config: dict, db_path: Path):
    """אחרי כל פרסום מוצלח: בונה את דף הלינק בביו ודוחף ל-GitHub. None = כבוי."""
    from src.publish import bio_page
    from src.publish.queue import local_now, publish_settings

    options = load_ha_options()
    cfg = bio_page.bio_settings(config, options)
    if not cfg["enabled"]:
        log.info("דף הלינק בביו: כבוי (bio_enabled)")
        return None
    token = bio_page.get_token(options)
    if not token or not cfg["repo"]:
        log.error("דף הלינק בביו: חסרים bio_repo / bio_github_token - לא יעודכן")
        return None
    from src.engage.comment_links import settings as comment_settings
    from src.publish.legal_pages import legal_settings
    timezone = publish_settings(config)["timezone"]
    retention = int(comment_settings(config)["retention_days"])
    log.info("דף הלינק בביו: פעיל%s", " + דפים משפטיים" if legal_settings(cfg)["enabled"] else "")
    return lambda: bio_page.update_bio_page(db_path, cfg, token, local_now(timezone),
                                            output_dir=db_path.parent, retention_days=retention)


def bot_settings(config: dict) -> dict:
    """הגדרות publish מ-settings.yaml, ו-options של ה-add-on דורסים (report_time)."""
    from src.publish.queue import publish_settings
    return publish_settings(config)


def report_command(config: dict, db_path: Path) -> int:
    """--report: מדפיס את הדוח של היום, ושולח לטלגרם אם יש פרטים."""
    import re
    from src.delivery.report import build_report
    from src.delivery.telegram import TelegramError, TelegramSender
    from src.publish.queue import local_now

    settings = bot_settings(config)
    text = build_report(db_path, local_now(settings["timezone"]))
    print(re.sub(r"</?[a-z]+>", "", text))
    credentials = get_content_credentials()
    try:
        TelegramSender(credentials.get("telegram_bot_token", ""),
                       credentials.get("telegram_chat_id", "")).send_text(text)
    except TelegramError as exc:
        log.warning("הדוח לא נשלח לטלגרם: %s", exc)
    return 0


def run_content_safely(products: list[Product], config: dict, db_path: Path,
                       output_dir: Path) -> None:
    """מצב add-on: כשל בתוכן לא מפיל את המתזמן, ומנסים לדווח עליו בטלגרם."""
    from src.content.runner import run_content
    from src.delivery.telegram import TelegramSender

    credentials = get_content_credentials()
    try:
        run_content(products, config, db_path, output_dir, credentials, send=True,
                    link_tagger=build_link_tagger(config))
    except Exception as exc:
        log.exception("מחולל התוכן נכשל")
        from src.core.events import record_event
        record_event(db_path, "תוכן", f"נכשל: {exc}")
        try:
            TelegramSender(credentials.get("telegram_bot_token", ""),
                           credentials.get("telegram_chat_id", "")).send_text(
                f"❌ מחולל התוכן נכשל: {html.escape(str(exc))[:3000]}")
        except Exception:
            log.exception("גם הדיווח לטלגרם נכשל")


def content_command(dry_run: bool, job, config: dict, db_path: Path, output_dir: Path) -> int:
    """--content: מהטופ האחרון ב-DB ושליחה. עם --dry-run: מריץ את ה-mock ומדפיס בלבד."""
    from src.content.runner import print_drafts, run_content

    if dry_run:
        result = job()  # מקור הדמה, ל-output/dry-run
        products = result.products
    else:
        products = load_latest_top(db_path)
    if not products:
        log.error("אין מוצרים לתוכן (%s). צריך קודם ריצת איתור.", db_path)
        return 1
    drafts = run_content(products, config, db_path, output_dir, get_content_credentials(),
                         send=not dry_run, link_tagger=None if dry_run else build_link_tagger(config))
    if dry_run:
        print_drafts(drafts)
    elif drafts:
        print(f"נשלחו {len(drafts)} טיוטות לטלגרם")
    return 0


if __name__ == "__main__":
    sys.exit(main())
