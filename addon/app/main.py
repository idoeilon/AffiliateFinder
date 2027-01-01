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
  python main.py --lab                     # מעבדת תוכן: ריל לכל מוצר × וריאנט עם נועה מדברת, בלי שליחה (output/lab/)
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
    parser.add_argument("--lab", action="store_true",
                        help="מעבדת תוכן: כל השרשרת בלי טלגרם ובלי פרסום, פלט ב-output/lab/")
    parser.add_argument("--products", help="עם --lab: מזהי מוצרים מופרדים בפסיק (בלי = בחירה רגילה)")
    parser.add_argument("--count", type=int, help="עם --lab: כמה מוצרים לבחור (ברירת מחדל ב-lab.yaml)")
    parser.add_argument("--variants", help="עם --lab: all או video_first,img_parallax,img_problem,img_details")
    parser.add_argument("--talk", type=int, nargs="?", const=1, default=None,
                        help="עם --lab: (ברירת המחדל) פתיחת 'נועה מדברת' בכל סרטון - נשאר לתאימות")
    parser.add_argument("--no-talk", action="store_true",
                        help="עם --lab: בלי 'נועה מדברת' (הסרטונים יסומנו ❌ בחוק הפתיחה)")
    parser.add_argument("--talk-clip",
                        help="עם --lab: קליפ מסוים מהספרייה לפתיחה, מוצר=קליפ מופרדים בפסיק (למשל ID=problem_2)")
    parser.add_argument("--reuse", action="store_true",
                        help="עם --lab: התסריט והקריינות מהריצה הקודמת, רינדור בלבד")
    parser.add_argument("--benchmark", action="store_true",
                        help="חוכמת ההמונים: ריצה אחת של benchmark (מדפיס את \"מה עובד השבוע\", בלי טלגרם)")
    parser.add_argument("--benchmark-verify", action="store_true",
                        help="בדיקת חשבונות ה-benchmark ב-business_discovery (קריאה בלבד, בלי Claude)")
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
        # בונים מקורות מחדש בכל ריצה, כדי לקלוט שינויי מפתחות. קודם תוכנית היום (סבב ביטויים /
        # מזהים / ערוץ, src/core/discovery.py) ואחריה הביטויים העונתיים - שתמיד נכנסים
        from datetime import date
        from src.core import discovery
        run_config = seasonal_config(discovery.apply(config, date.today()))
        sources = build_sources(names, run_config)
        return run_pipeline(sources, run_config, output_dir, top_n)

    db_path = output_dir / "affiliate_finder.db"
    if args.benchmark or args.benchmark_verify:
        return run_benchmark_cli(config, db_path, verify_only=args.benchmark_verify)
    if args.lab:   # לפני כל מה שכותב ל-DB של הייצור: המעבדה רק קוראת ממנו
        return lab_command(args, config, db_path, output_dir)
    if args.downgrade_db:
        from src.core.migrations import downgrade
        tables = downgrade(db_path)
        print(f"{db_path}: account_id הוסר מ-{len(tables)} טבלאות" if tables else f"{db_path}: אין מה לשנות")
        return 0
    prepare_accounts(config, db_path)
    from src.core.settings import register_overrides
    register_overrides(db_path)   # /enable /disable /mode מטלגרם גוברים על options עד /reset
    # יומן עלויות קבוע לתהליך: כל קריאה בתשלום (Claude / ElevenLabs / fal) נרשמת, גם מחוץ
    # למחולל התוכן ומכל thread (בוט, רינדור מראש). run_content מחליף אותו זמנית ומחזיר.
    from src.finance.ledger import CostLedger, set_ledger
    set_ledger(CostLedger(db_path, (config.get("finance") or {}).get("prices")))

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

    def cycle_text() -> str:
        """/run: מחזור איתור + תוכן עכשיו, וסיכום להודעה."""
        result, drafts = run_cycle(job, config, db_path, output_dir)
        content = (f"{drafts} טיוטות נשלחו" if drafts is not None else
                   "כבוי (content)" if not content_on() else "לא רץ (אין פלט טרי)")
        status = "✅" if result.saved else "⚠️"
        problems = "".join(f"\n• {html.escape(p)}" for p in result.problems[:5])
        fresh = sum(f["new"] for f in result.freshness.values())
        seen = sum(f["seen"] for f in result.freshness.values())
        freshness = (f"\nמועמדים: {fresh} חדשים · {seen} נראו כבר" if result.freshness else "")
        plan = f" · {html.escape(result.plan)}" if result.plan else ""
        return (f"{status} <b>/run הסתיים</b>\nאיתור: {len(result.products)} מוצרים · תוכן: {content}"
                f"{freshness}{plan}{problems}")

    if args.bot:
        bot = build_approval_bot(config, db_path, cycle=cycle_text)
        if not bot:
            return 1
        start_supervisor(config, db_path, True)
        start_sensors(config, db_path)
        try:
            bot.run_forever()
        except KeyboardInterrupt:
            pass
        return 0

    if args.schedule:
        options = load_ha_options()
        log.info("מחולל התוכן: %s", "פעיל" if content_on() else "כבוי (content_enabled)")
        start_supervisor(config, db_path, content_on())
        start_sensors(config, db_path)
        # הבוט רץ כשיש תוכן (אישורים) או שליטה מטלגרם, כדי שאפשר יהיה להדליק פיצ'רים בלי SSH
        if content_on() or telegram_control_enabled():
            from src.delivery.approval_bot import start_in_thread
            bot = build_approval_bot(config, db_path, cycle=cycle_text)
            if bot:
                start_in_thread(bot)

        run_daily(
            options.get("run_time", "06:00"),
            lambda: run_cycle(job, config, db_path, output_dir, notify=True)[0],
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


def build_approval_bot(config: dict, db_path: Path, cycle=None):
    """בוט האישור, או None (עם שגיאה בלוג) אם חסרים פרטי טלגרם.

    cycle = מחזור איתור + תוכן (ל-/run). שליטה מטלגרם רק אם telegram_control פעיל."""
    from src.delivery.approval_bot import ApprovalBot
    from src.delivery.telegram import TelegramError, TelegramSender

    credentials = get_content_credentials()
    try:
        sender = TelegramSender(credentials.get("telegram_bot_token", ""),
                                credentials.get("telegram_chat_id", ""))
    except TelegramError as exc:
        log.error("בוט האישור לא הופעל: %s", exc)
        return None
    bot = ApprovalBot(sender, db_path, bot_settings(config))
    configure_bot(bot, config, db_path)
    if telegram_control_enabled():
        bot.control = build_control(bot, config, db_path, cycle)
        log.info("שליטה מטלגרם: פעילה (/help)")
    return bot


def configure_bot(bot, config: dict, db_path: Path) -> None:
    """מחבר לבוט את כל מה שתלוי בהגדרות. נקרא גם אחרי /enable /disable /mode /reset,
    כך ששינוי מטלגרם חל מיד, בלי הפעלה מחדש."""
    from src.core.niches import niche_map
    from src.engage.comment_links import settings as comment_settings
    from src.finance.summary import finance_settings
    from src.publish.meta import MetaError, build_publisher
    from src.publish.tiktok import build_tiktok

    settings = bot_settings(config)
    try:
        publisher = build_publisher(settings)
    except MetaError as exc:
        log.error("פרסום ב-Meta כבוי: %s", exc)
        publisher = None
    niches = {category: niche for (_, category), niche in niche_map(config).items()}
    tiktok, tiktok_cfg = build_tiktok(config, bot.sender, db_path=db_path)
    bio_updater = build_bio_updater(config, db_path)
    bot.settings = settings
    bot.publisher = publisher
    bot.tiktok, bot.tiktok_cfg = tiktok, tiktok_cfg or {}
    bot.after_publish = bio_updater
    bot.daily_jobs = build_daily_jobs(config, db_path, publisher)
    from src.engage.engagement import settings as engagement_settings
    bot.report_context = {"niches": niches, "finance": finance_settings(config),
                          "comment_links": comment_settings(config, load_ha_options()),
                          "engagement": engagement_settings(config, load_ha_options())}
    bot.interval_jobs = build_interval_jobs(config, db_path, publisher)
    configure_engagement(bot, config, db_path, publisher)
    if bio_updater:
        # גם בלי פרסום חדש: בהפעלה ופעם ביום (הדפים המשפטיים נדרשים לפני שיש פוסטים). hash = בלי דחיפה מיותרת
        bot.interval_jobs["דף ביו"] = (24 * 60, lambda now: bio_updater())
    catalog_check = build_catalog_check(config, db_path, publisher, bio_updater, bot._notify)
    if catalog_check:
        bot.daily_jobs["בדיקת הקטלוג"] = catalog_check
    weekly = build_weekly_summary(config, db_path, bot._notify, niches)
    if weekly:
        bot.daily_jobs["סיכום שבועי"] = weekly
    bench = build_benchmark(config, db_path, publisher, bot._notify)
    if bench:
        bot.daily_jobs["מה עובד השבוע"] = bench
    bot.on_link = build_link_handler(config, db_path, bot._notify)
    configure_channel(bot, config)
    configure_render(bot, config, db_path)


def configure_engagement(bot, config: dict, db_path: Path, publisher) -> None:
    """סוכן המעורבות (src/engage/engagement.py): עבודה מחזורית, רשימת לבבות יומית וכפתורים בבוט."""
    from src.engage.engagement import EngagementAgent, settings as engagement_settings
    bot.engagement = None
    cfg = engagement_settings(config, load_ha_options())
    if not cfg["enabled"]:
        return
    if not publisher:
        log.error("סוכן המעורבות מופעל, אבל אין חיבור ל-Meta - כבוי")
        return
    try:
        from src.content.writer import make_client
        client = make_client(get_content_credentials().get("anthropic_api_key", ""))
    except Exception as exc:
        log.error("סוכן המעורבות כבוי: %s", exc)
        return
    agent = EngagementAgent(publisher, db_path, cfg, client, bot.sender, notify=bot._notify)
    bot.engagement = agent
    bot.interval_jobs["מעורבות"] = (float(cfg["interval_minutes"]), agent.run)
    bot.daily_jobs["לבבות באינסטגרם"] = agent.hearts_digest
    log.info("סוכן המעורבות: פעיל (מצב %s)", cfg["mode"])


def configure_channel(bot, config: dict) -> None:
    """ערוץ הטלגרם והעתקה לוואטסאפ (src/publish/channel.py). הבוט מפרסם לערוץ רק כשהפיצ'ר
    telegram_channel דלוק ויש telegram_channel_id."""
    from src.delivery.telegram import TelegramSender
    from src.publish.channel import channel_settings
    cfg = channel_settings(config, load_ha_options())
    bot.channel_cfg = cfg
    bot.channel_sender = None
    if cfg["enabled"] and cfg["id"]:
        token = get_content_credentials().get("telegram_bot_token", "")
        if token:
            bot.channel_sender = TelegramSender(token, cfg["id"])
        else:
            log.error("ערוץ הטלגרם: אין telegram_bot_token")


_PRERENDER_RUNNING = None


def configure_render(bot, config: dict, db_path: Path) -> None:
    """רינדור מראש (כבוי כברירת מחדל): עבודת לילה לטיוטות שאושרו, ורינדור רגע לפני הפרסום
    לטיוטה שאין לה ריל. /status מציג את זמני הרינדור האחרון."""
    import threading

    from src.content import render as render_mod
    from src.content.runner import CONTENT_DEFAULTS, render_one
    from src.content.seasonal import current_season
    global _PRERENDER_RUNNING
    _PRERENDER_RUNNING = _PRERENDER_RUNNING or threading.Event()
    options = load_ha_options()
    rcfg = render_mod.render_settings(config, options)

    def status_lines() -> list[str]:
        lines = [render_mod.last_render_line(db_path)]
        try:
            season = current_season(config, bot.now_fn().date(), load_ha_options())
            if season.events:
                lines.append("🗓️ עונה: " + ", ".join(f"{e.name} ({e.days_until:+d})" for e in season.events))
        except Exception:
            pass
        return [line for line in lines if line]

    bot.status_lines = status_lines

    def render_quiet(draft) -> str:
        """"🔇 בלי נועה": אותה קריינות ואותו שיר, בלי פתיחה של נועה - בלי fal (avatar / talk = None)."""
        from src.content.video import pick_music
        cfg = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
        now = bot.now_fn()
        music_dir = Path(cfg["music_dir"]) if cfg.get("music_dir") else None
        same = music_dir / draft.music_track if music_dir and draft.music_track else None
        track = same if same and same.exists() else (pick_music(music_dir, 1, now) or [None])[0]
        return render_one(draft, cfg, db_path.parent, now, None, track, float((now.toordinal() * 7) % 20),
                          rcfg, db_path, bot._notify, talk=None, noa=False)

    bot.rerender_without_noa = lambda row: render_mod.render_without_noa(row, render_quiet, db_path)
    if not rcfg["prerender"]:
        bot.prepare_video = None
        return

    def render(draft) -> str:
        from src.avatar.fal import build_avatar
        from src.content.video import pick_music
        cfg = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
        now = bot.now_fn()
        tracks = pick_music(Path(cfg["music_dir"]) if cfg.get("music_dir") else None, 1, now)
        from src.avatar.talk import build_talk
        credentials, options = get_content_credentials(), load_ha_options()
        avatar = build_avatar(config, credentials, db_path.parent / "content" / "avatar", options)
        talk = build_talk(config, credentials, db_path.parent / "content" / "avatar", options, cfg["ffmpeg"])
        path = render_one(draft, cfg, db_path.parent, now, avatar, tracks[0] if tracks else None,
                          float((now.toordinal() * 7) % 20), rcfg, db_path, bot._notify, talk=talk)
        if path and draft.visual_qa and not draft.visual_qa.get("ok"):
            # הטיוטה כבר נשלחה (רינדור מראש): הבדיקה שנכשלה מגיעה כהודעה נפרדת
            from src.content.reel_qa import qa_line
            bot._notify(f"⚠️ <b>ריל לבדיקה</b> · {html.escape(draft.short_name or draft.product.id)}\n"
                        + html.escape(qa_line(draft.visual_qa)))
        return path

    def night(now) -> None:
        if not render_mod.in_window(now, rcfg["window"]) or _PRERENDER_RUNNING.is_set():
            return

        def work() -> None:
            _PRERENDER_RUNNING.set()
            try:
                done = render_mod.render_queued(db_path, render, now.date().isoformat())
                if done:
                    log.info("רינדור מראש: %d ריל מוכנים לפרסום", done)
            except Exception:
                log.exception("רינדור מראש נכשל")
            finally:
                _PRERENDER_RUNNING.clear()

        threading.Thread(target=work, name="prerender", daemon=True).start()

    # עבודת הלילה רק ב-auto (ב-approve הריל מרונדר לפני האישור). הרינדור לפני הפרסום נשאר
    # גם ב-approve: טיוטות ששובצו בלי ריל לפני מעבר ל-/mode approve עדיין צריכות ריל.
    if render_mod.prerender_active(rcfg, bot.settings.get("mode", "")):
        bot.interval_jobs["רינדור מראש"] = (15, night)
    bot.prepare_video = lambda row: render_mod.render_row(row, render, db_path)
    bot.render_lead_minutes = float(rcfg.get("lead_minutes") or 90)


_LINK_LOCK = None


def build_link_handler(config: dict, db_path: Path, notify):
    """מוצר לפי בקשה: לינק של AliExpress בהודעה -> טיוטה + ריל לאישור (ברקע).

    product_links_enabled נבדק בכל הודעה, כך ש-/enable product_links חל מיד."""
    import threading
    from src.sources.aliexpress import find_aliexpress_link
    global _LINK_LOCK
    _LINK_LOCK = _LINK_LOCK or threading.Lock()

    def handle(text: str) -> None:
        if not find_aliexpress_link(text):
            return
        if not load_ha_options().get("product_links_enabled", False):
            notify("🔗 מוצר לפי לינק כבוי. להדלקה: /enable product_links (או product_links_enabled ב-add-on)")
            return
        if not _LINK_LOCK.acquire(blocking=False):
            notify("⏳ כבר יוצרת טיוטה ללינק קודם. לשלוח שוב כשתסתיים")
            return
        notify("🔗 קיבלתי! מושכת את המוצר ויוצרת טיוטה + ריל...")
        threading.Thread(target=_link_work, args=(text, config, db_path, notify),
                         name="product-link", daemon=True).start()
    return handle


def _link_work(text: str, config: dict, db_path: Path, notify) -> None:
    from src.content.on_demand import OnDemandError, draft_from_link
    from src.core.events import record_event
    try:
        source = build_order_source(config)
        if not source:
            raise OnDemandError("AliExpress לא מוגדר (app_key / app_secret / tracking_id)")
        # now=None כמו בריצה הרגילה של התוכן (run_content_safely)
        notify(draft_from_link(text, source, config, db_path, db_path.parent,
                               get_content_credentials(), link_tagger=build_link_tagger(config)))
        record_event(db_path, "לפי בקשה", "טיוטה נוצרה מלינק", level="info")
    except OnDemandError as exc:
        notify(f"❌ {html.escape(str(exc))}")
    except Exception as exc:
        log.exception("טיוטה מלינק נכשלה")
        record_event(db_path, "לפי בקשה", f"נכשל: {type(exc).__name__}")
        notify(f"❌ יצירת הטיוטה נכשלה: {type(exc).__name__}")
    finally:
        _LINK_LOCK.release()


def telegram_control_enabled() -> bool:
    """telegram_control ב-add-on, או TELEGRAM_CONTROL=1 ב-.env. כבוי כברירת מחדל."""
    import os
    return bool(load_ha_options().get("telegram_control")) or os.environ.get("TELEGRAM_CONTROL") == "1"


def feature_states(config: dict) -> dict:
    """/features: שם -> (פעיל, הערך מטלגרם). הערך האפקטיבי, כולל settings.yaml."""
    from src.avatar.fal import avatar_settings
    from src.core.features import FEATURES
    from src.core.settings import runtime_overrides
    from src.engage.comment_links import settings as comment_settings
    from src.engage.engagement import settings as engagement_settings
    from src.publish import bio_page
    from src.content.examples import settings as examples_settings
    from src.content.render import prerender_active, render_settings
    from src.content.seasonal import seasonal_settings
    from src.publish.tiktok import tiktok_settings
    options = load_ha_options()
    from_db = runtime_overrides()
    values = {
        "content": bool(options.get("content_enabled", False)),
        "publish": bool(options.get("publish_enabled", not options)),
        "comment_links": comment_settings(config, options)["enabled"],
        "engagement": engagement_settings(config, options)["enabled"],
        "bio": bio_page.bio_settings(config, options)["enabled"],
        "avatar": avatar_settings(config, options)["enabled"],
        "tiktok": tiktok_settings(config, options)["enabled"],
        "tiktok_manual": tiktok_settings(config, options)["manual"],
        "tiktok_interactive": tiktok_settings(config, options)["interactive"],
        "product_links": bool(options.get("product_links_enabled", False)),
        "ha_sensors": bool(options.get("ha_sensors_enabled", False)),
        "seasonal": seasonal_settings(config, options)["enabled"],
        "bio_extras": bio_page.bio_settings(config, options)["extras"],
        "catalog": bio_page.bio_settings(config, options)["catalog"]["enabled"],
        # רינדור מראש פועל רק ב-auto (ב-approve מרונדרים לפני האישור)
        "prerender": prerender_active(render_settings(config, options), _mode(config)),
        "render_alerts": render_settings(config, options)["alerts"],
        "self_learning": examples_settings(config, options)["enabled"],
        "legal": bool((bio_page.bio_settings(config, options).get("legal") or {}).get("enabled")),
    }
    return {name: (bool(values.get(name)), option in from_db) for name, (option, _) in FEATURES.items()}


def _mode(config: dict) -> str:
    from src.publish.queue import publish_settings
    try:
        return publish_settings(config)["mode"]
    except ValueError:
        return "approve"


def build_control(bot, config: dict, db_path: Path, cycle=None):
    """הפקודות מטלגרם: /mode /features /enable /disable /reset /run /report /categories /check /supervisor."""
    from src.delivery.control import Control

    def report() -> str:
        from src.delivery import report as daily
        return daily.build_report(db_path, bot.now_fn(), paused=bot.paused(),
                                  mode=str(bot.settings.get("mode", "")), context=bot.report_context)

    actions = {"categories": lambda: categories_text(config),
               "check": lambda: check_text(config),
               "supervisor": lambda: supervisor_text(config, db_path)}
    if cycle:
        actions["run"] = cycle
    from src.finance.summary import finance_settings
    # site_update: גם /site - None כשהאתר כבוי (ההודעה אומרת למה)
    return Control(db_path, bot._notify, bot.now_fn, actions=actions,
                   feature_states=lambda: feature_states(config),
                   reconfigure=lambda: configure_bot(bot, config, db_path), report=report,
                   site_update=lambda: bot.after_publish() if bot.after_publish else "כבוי (bio_enabled / bio_repo)",
                   finance=lambda: bot.report_context.get("finance") or finance_settings(config),
                   services=lambda: (bot.publisher, bot.channel_sender),
                   send=bot.sender.send_text, edit=bot.sender.edit_text)


def categories_text(config: dict) -> str:
    source = build_order_source(config)
    if not source:
        return "⚪ AliExpress לא מוגדר (app_key / app_secret / tracking_id)"
    cats = source.list_categories()
    lines = [f"🗂️ <b>קטגוריות AliExpress</b> ({len(cats)})"]
    lines += [f"<code>{html.escape(str(c.get('category_id')))}</code> "
              f"{'↳ ' if c.get('parent_category_id') else ''}{html.escape(str(c.get('category_name') or ''))}"
              for c in cats]
    return "\n".join(lines)


def check_text(config: dict) -> str:
    """/check: כל החיבורים. הסודות רק לבדיקה ולמיסוך - לא נכנסים להודעה."""
    from src.content.runner import content_settings
    from src.publish.bio_page import get_token as github_token
    from src.publish.meta import build_publisher
    from src.publish.queue import local_now
    from src.supervisor import health
    from src.supervisor.watchdog import settings as supervisor_settings
    creds = {**get_credentials(), **get_content_credentials()}
    github = github_token(load_ha_options())
    import os
    meta_token = os.environ.get("META_ACCESS_TOKEN") or str(load_ha_options().get("meta_access_token") or "")
    secrets = [str(v) for v in creds.values() if v] + [meta_token, github]
    checks = {
        "Meta": lambda: health.check_meta(build_publisher(bot_settings(config), ignore_switch=True)),
        "AliExpress": lambda: health.check_aliexpress(build_order_source(config)),
        "ElevenLabs": lambda: health.check_elevenlabs(creds.get("elevenlabs_api_key", "")),
        "קול נועה": lambda: health.check_noa_voice(config, creds, content_settings(config)["voice_profile"]),
        "זהות נועה": health.check_noa_identity,
        "וידאו מוכרים": health.check_seller_video,
        "fal": lambda: health.check_fal(creds.get("fal_key", "")),
        "Claude": lambda: health.check_claude(creds.get("anthropic_api_key", "")),
        "GitHub (דף ביו)": lambda: health.check_github(
            github, now=local_now(bot_settings(config)["timezone"]),
            warn_days=int(supervisor_settings(config)["github_warn_days"])),
        "Telegram": lambda: (health.OK, "ההודעה הזאת הגיעה"),
    }
    return health.run_checks(checks, secrets)


def supervisor_text(config: dict, db_path: Path) -> str:
    """/supervisor: כל הבדיקות של המפקח עכשיו, בלי השתקה של 6 שעות."""
    from src.publish.queue import local_now
    supervisor = build_supervisor(config, db_path, bool(load_ha_options().get("content_enabled", False)))
    if not supervisor:
        return "⚪ המפקח כבוי (supervisor.enabled)"
    found = {k: v for k, v in supervisor.checks(local_now(bot_settings(config)["timezone"])).items() if v}
    if not found:
        return "🛡️ המפקח: ✅ אין ממצאים"
    return "🛡️ <b>המפקח</b>\n" + "\n".join(found.values())


def build_benchmark(config: dict, db_path: Path, publisher, notify):
    """חוכמת ההמונים (src/research/benchmark.py): ביום weekly_day, לפני הדוח. None = אין חיבור ל-Meta.
    הפיצ'ר נבדק בכל הרצה (/enable benchmark בלי restart)."""
    if not publisher:
        return None
    from src.research import benchmark

    def job(now):
        cfg = benchmark.settings(config, load_ha_options())
        if not cfg["enabled"] or not benchmark.weekly_due(now, cfg):
            return None
        from src.content.runner import CONTENT_DEFAULTS
        from src.content.writer import make_client
        content = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
        client = make_client(get_content_credentials().get("anthropic_api_key", ""))
        return benchmark.run(publisher, client, db_path, cfg, now, db_path.parent / "benchmark",
                             content.get("ffmpeg", "ffmpeg"), notify)
    return job


def run_benchmark_cli(config: dict, db_path: Path, verify_only: bool = False) -> int:
    """python main.py --benchmark / --benchmark-verify: מדפיס בלבד (בלי טלגרם). הריצה המלאה קוראת
    ל-Claude בתוך cost_cap_usd ונרשמת ביומן העלויות."""
    from datetime import datetime as _dt

    from src.finance.ledger import CostLedger, set_ledger
    from src.publish.meta import MetaError, build_publisher
    from src.research import benchmark
    cfg = benchmark.settings(config)
    try:
        publisher = build_publisher(bot_settings(config), ignore_switch=True)
    except MetaError as exc:
        print(f"אין חיבור ל-Meta: {exc}")
        return 1
    if not publisher:
        print("אין טוקן / instagram_user_id ל-Meta")
        return 1
    if verify_only:
        for username, status in benchmark.verify(publisher, cfg["accounts"]).items():
            print(f"{username}: {status}")
        return 0
    from src.content.runner import CONTENT_DEFAULTS
    from src.content.writer import make_client
    content = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
    set_ledger(CostLedger(db_path, (config.get("finance") or {}).get("prices")))
    client = make_client(get_content_credentials().get("anthropic_api_key", ""))
    print(benchmark.run(publisher, client, db_path, cfg, _dt.now().astimezone(), db_path.parent / "benchmark",
                        content.get("ffmpeg", "ffmpeg")))
    return 0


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
    # בלי מפתח ElevenLabs פשוט לא בודקים מכסה; בלי טוקן GitHub (דף הביו) לא בודקים תפוגה
    from src.publish.bio_page import get_token as github_token
    supervisor = Supervisor(db_path, notify, cfg, publisher=publisher,
                            elevenlabs_key=credentials.get("elevenlabs_api_key", ""),
                            github_token=github_token(load_ha_options()))
    # בלי מחולל תוכן אין טיוטות לצפות להן. start_supervisor מחליף בבדיקה דינמית
    supervisor.content_on = lambda: content_enabled
    return supervisor


def sensors_on() -> bool:
    """ha_sensors_enabled - נבדק בכל סבב, כך ש-/enable ha_sensors חל מיד."""
    return bool(load_ha_options().get("ha_sensors_enabled", False))


def start_sensors(config: dict, db_path: Path):
    """חיישנים ב-Home Assistant (thread משלו, כל 15 דקות). רץ רק כשהפיצ'ר פעיל."""
    from src.core.events import get_state
    from src.delivery.approval_bot import PAUSED_KEY
    from src.finance.summary import finance_settings
    from src.ha import sensors
    from src.publish.queue import local_now

    def collect() -> dict:
        settings = bot_settings(config)
        return sensors.collect_states(db_path, local_now(settings["timezone"]), settings["mode"],
                                      get_state(db_path, PAUSED_KEY) == "1",
                                      finance_settings(config)["usd_to_ils"])
    return sensors.start_in_thread(sensors_on, lambda: sensors.SensorPublisher(sensors.supervisor_token()),
                                   collect)


def start_supervisor(config: dict, db_path: Path, content_enabled: bool):
    """thread נפרד מבוט האישור: רץ גם כשמחולל התוכן כבוי."""
    from src.publish.queue import local_now
    from src.supervisor.watchdog import start_in_thread
    supervisor = build_supervisor(config, db_path, content_enabled)
    if not supervisor:
        return None
    supervisor.content_on = content_on   # /enable content מטלגרם: בדיקת "אין טיוטות" מתעדכנת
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
    """עבודות מחזוריות בבוט: תגובה->לינק (כל 15 דקות, אם הופעל).

    כשסוכן המעורבות פועל הוא מטפל גם בבקשות לינק, ולכן תגובה->לינק לא נרשמת (בלי תשובה כפולה)."""
    from src.engage.comment_links import CommentResponder, settings as comment_settings
    from src.engage.engagement import settings as engagement_settings
    jobs = {}
    options = load_ha_options()
    cfg = comment_settings(config, options)
    if cfg["enabled"] and publisher and engagement_settings(config, options)["enabled"]:
        log.info("תגובה->לינק: סוכן המעורבות מטפל בבקשות לינק")
    elif cfg["enabled"] and publisher:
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


def build_catalog_check(config: dict, db_path: Path, publisher, bio_updater, notify):
    """פעם ביום, כשאתר הקטלוג פעיל: אימות העמלה של כל מה שפורסם ובדיקה שהפוסטים קיימים.
    מוצר שנכשל / שהפוסטים שלו נמחקו יוצא מהקטלוג, והאתר נבנה מחדש מיד. None = כבוי."""
    from src.publish import bio_page
    if not bio_updater or not bio_page.bio_settings(config, load_ha_options())["catalog"]["enabled"]:
        return None
    from src.publish.catalog_status import check_catalog, check_text
    source = build_order_source(config)   # AliExpressSource, או None בלי מפתחות (אז רק בדיקת הפוסטים)

    def job(now):
        result = check_catalog(db_path, source, publisher, now)
        text = check_text(result)
        if text:
            notify("🛍️ <b>הקטלוג</b>\n" + text)
            bio_updater()
        return result
    return job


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
    # סעיף סוכן המעורבות בדף הפרטיות - רק כשהסוכן דלוק (configure_bot נבנה מחדש ב-/enable)
    from src.engage.engagement import settings as engagement_settings
    eng = engagement_settings(config, options)
    cfg["engagement"] = {"enabled": bool(eng["enabled"]), "scrub_days": int(eng["scrub_days"]),
                         "retention_days": int(eng["retention_days"])}
    if cfg["catalog"]["enabled"]:
        log.info("אתר הקטלוג: פעיל (דף בית, דפי מוצר, מועדפים ודפים משפטיים)%s",
                 "" if cfg.get("site_url") else " - בלי bio_site_url אין og:url ו-sitemap.xml")
    else:
        log.info("דף הלינק בביו: פעיל%s", " + דפים משפטיים" if legal_settings(cfg)["enabled"] else "")
    from src.core.niches import niche_map
    niches = {category: niche for (_, category), niche in niche_map(config).items()}
    return lambda: bio_page.update_bio_page(db_path, cfg, token, local_now(timezone),
                                            output_dir=db_path.parent, retention_days=retention,
                                            niches=niches)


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


def seasonal_config(config: dict) -> dict:
    """לוח עונתי: מילות חיפוש עונתיות נוספות לקטגוריות. כבוי / אין אירוע = אותן הגדרות בדיוק."""
    from datetime import date

    from src.content.seasonal import current_season, with_keywords
    try:
        season = current_season(config, date.today(), load_ha_options())
    except Exception as exc:
        log.warning("לוח עונתי: %s - איתור בלי תוספות", exc)
        return config
    return with_keywords(config, season.keywords)


def content_on() -> bool:
    """content_enabled - נקרא בכל ריצה, כך ש-/enable content חל מהמחזור הבא."""
    return bool(load_ha_options().get("content_enabled", False))


_CYCLE_LOCK = None


def run_cycle(job, config: dict, db_path: Path, output_dir: Path,
              notify: bool = False) -> tuple[RunResult, int | None]:
    """מחזור יומי: איתור, ואז תוכן (אם פעיל ונכתב פלט טרי). אחד בכל פעם (המתזמן / /run).

    notify = ריצה מתוזמנת: בעיית "אימות העמלות לא זמין" נשלחת לטלגרם (ב-/run היא בהודעת הסיכום).

    מחזיר (תוצאת האיתור, מספר טיוטות או None אם התוכן לא רץ)."""
    import threading
    from src.core.events import record_event
    global _CYCLE_LOCK
    _CYCLE_LOCK = _CYCLE_LOCK or threading.Lock()
    with _CYCLE_LOCK:
        try:
            result = job()
        except Exception as exc:
            record_event(db_path, "איתור", f"נכשל: {exc}")
            raise
        if not result.saved:
            record_event(db_path, "איתור", "הפלט לא נכתב: " + "; ".join(result.problems))
            if notify:
                notify_commission_unavailable(result.problems)
        drafts = None
        # התוכן רץ מיד אחרי האיתור, ורק אם נכתב פלט טרי
        if content_on() and result.saved:
            drafts = run_content_safely(result.products, config, db_path, output_dir)
        return result, drafts


def notify_commission_unavailable(problems: list[str]) -> bool:
    """התראה בטלגרם כשאימות העמלות לא היה זמין (המוצרים לא נפסלו, אבל גם לא פורסמו)."""
    from src.delivery.telegram import TelegramSender
    found = [p for p in problems if "אימות העמלות לא זמין" in p]
    if not found:
        return False
    credentials = get_content_credentials()
    try:
        TelegramSender(credentials.get("telegram_bot_token", ""),
                       credentials.get("telegram_chat_id", "")).send_text(
            "⚠️ <b>אימות העמלות לא זמין</b>\n" + "\n".join(f"• {html.escape(p)}" for p in found)
            + "\nלא נוצרו טיוטות בריצה הזו. אפשר לנסות שוב עם /run")
        return True
    except Exception:
        log.exception("ההתראה על אימות העמלות לא נשלחה")
        return False


def run_content_safely(products: list[Product], config: dict, db_path: Path,
                       output_dir: Path) -> int:
    """מצב add-on: כשל בתוכן לא מפיל את המתזמן, ומנסים לדווח עליו בטלגרם."""
    from src.content.runner import run_content
    from src.delivery.telegram import TelegramSender

    credentials = get_content_credentials()
    try:
        return len(run_content(products, config, db_path, output_dir, credentials, send=True,
                               link_tagger=build_link_tagger(config)) or [])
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
        return 0


def lab_command(args, config: dict, db_path: Path, output_dir: Path) -> int:
    """--lab: מעבדת התוכן (src/lab/runner.py). שום דבר לא נשלח ולא נכתב ל-DB של הייצור."""
    from src.lab.runner import LabError, LabOptions, parse_products, parse_talk_clips, parse_variants, run_lab
    try:
        opts = LabOptions(products=parse_products(args.products), count=args.count,
                          variants=parse_variants(args.variants), talk=not args.no_talk,
                          reuse=args.reuse, talk_clips=parse_talk_clips(args.talk_clip))
        index = run_lab(opts, config, db_path, output_dir, get_content_credentials())
    except (LabError, ValueError) as exc:
        log.error("מעבדה: %s", exc)
        return 1
    print(f"מעבדת תוכן: {index.resolve()}")
    return 0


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
