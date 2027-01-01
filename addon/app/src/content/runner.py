"""תזמור מחולל התוכן: בחירה → שער → כתיבה → קריינות → ריל → שמירה → טלגרם → רישום ב-posts."""

from __future__ import annotations

import dataclasses
import html
import json
import logging
import random
import time
from datetime import datetime
from pathlib import Path

from src.content.fx import get_usd_to_ils, to_ils
from src.content.selector import select_for_content
from src.content.writer import (
    LIMITED_PHRASES, POST_STRUCTURES, ContentError, Draft, make_client, user_message, write_draft,
)
from src.core.models import Product
from src.core.storage import record_posts, recently_posted
from src.delivery.telegram import TelegramSender

log = logging.getLogger(__name__)

CONTENT_DEFAULTS = {
    "posts_per_day": 3,
    "cooldown_days": 30,
    "usd_to_ils": 3.3,
    "prompt_file": "prompts/noa.md",
    "post_structures": POST_STRUCTURES,
    "limited_phrases": LIMITED_PHRASES,
    "video_enabled": True,
    "font_file": "assets/fonts/Heebo.ttf",
    "ffmpeg": "ffmpeg",
    "video_keep_days": 14,
    "music_dir": "assets/music",   # ריק/חסר = ריל בלי אודיו
    "word_captions": True,         # כתוביות מילה-מילה כשיש קריינות עם תזמון
    "voice_profile": "noa_he",     # קול ומודל מ-voice.profiles ב-settings.yaml
    "editor": {},                  # העורך השיווקי (ברירות מחדל ב-src/content/editor.py)
}


def structures_for_day(count: int, structures: list[str], day: datetime) -> list[str]:
    """מבנה שונה לכל מוצר ביום, ונקודת ההתחלה זזה מיום ליום."""
    start = day.toordinal() % len(structures)
    return [structures[(start + i) % len(structures)] for i in range(count)]


def wildcard_niches(config: dict) -> list[str]:
    """נישות שנכנסות רק כ-wildcard ("מציאה חמה"), לא לסבב הנישות היומי (למשל gift - קוביות בנייה)."""
    return list(((config.get("content") or {}).get("audience") or {}).get("wildcard_niches") or [])


def blocks_gate(products: list[Product], config: dict, db_path: Path, exclude: set, credentials: dict,
                client, now: datetime, funnel=None) -> list[Product]:
    """סטי קוביות בנייה: כותרת + vision (src/content/blocks.py). כל ספק = לא נכנס (fail closed)."""
    from src.content import blocks
    bcfg = (config.get("content") or {}).get("blocks") or {}

    def factory():
        if client is not None:
            return client
        key = credentials.get("anthropic_api_key")
        return make_client(key) if key else None

    stats = blocks.BlocksFunnel()
    kept, blocked = blocks.gate(products, db_path, exclude, factory, now,
                                max_new=int(bcfg.get("vision_max_per_run", blocks.VISION_MAX_PER_RUN)),
                                model=str(bcfg.get("vision_model", blocks.VISION_MODEL)), stats=stats)
    if funnel is not None:
        funnel.blocks = stats
    for product_id, reason in blocked:
        log.info("קוביות בנייה: %s נפסל - %s", product_id, reason)
        if funnel is not None:
            funnel.drop("קוביות", reason)
    return kept


def niche_rotation(config: dict, day: datetime) -> dict:
    """לסירוגין בין הנישות של niche_split, והנישה הראשונה מתחלפת מיום ליום (50/50 לאורך זמן)."""
    from src.core.niches import niche_map, niche_of

    wildcard_only = set(wildcard_niches(config))
    niches = [k for k, v in ((config.get("pipeline") or {}).get("niche_split") or {}).items()
              if float(v) > 0 and k not in wildcard_only]
    if len(niches) < 2:
        return {}
    mapping = niche_map(config)
    start = day.toordinal() % len(niches)
    return {"niche_for": lambda p: niche_of(p, mapping),
            "niche_order": niches[start:] + niches[:start]}


def learning_for(config: dict, db_path: Path, rng: random.Random | None = None) -> dict:
    """משקלים לבחירה ורמז ל-hook מלולאת הלמידה. בלי נתונים = בחירה רגילה (בלי אקראיות)."""
    from src.analytics.learning import category_weights, hook_hint, learning_settings
    cfg = learning_settings(config)
    if not cfg["enabled"]:
        return {"selection": {}, "hook_hint": ""}
    rng = rng or random.Random()
    weights = category_weights(db_path, cfg)
    if weights:
        log.info("משקלי קטגוריות: %s", ", ".join(f"{k} ×{v}" for k, v in sorted(weights.items())))
    selection = {"weights": weights, "explore": float(cfg["explore"]), "rng": rng} if weights else {}
    return {"selection": selection, "hook_hint": hook_hint(db_path, cfg, rng)}


def season_for(config: dict, now: datetime):
    """הלוח העונתי של היום (ריק כשכבוי). כשל בקובץ = בלי עונה, לא מפיל את התוכן."""
    from src.content.seasonal import Season, current_season
    from src.core.settings import load_ha_options
    try:
        return current_season(config, now.date(), load_ha_options())
    except Exception as exc:
        log.warning("לוח עונתי: %s - ממשיכים בלי", exc)
        return Season()


def self_learning_for(config: dict, db_path: Path, now: datetime) -> dict | None:
    """ספריית הדוגמאות (נועה לומדת מעצמה): נבנית מחדש לפני הכתיבה. None = כבוי / אין מספיק נתונים."""
    from src.content import examples
    from src.core.settings import load_ha_options
    cfg = examples.settings(config, load_ha_options())
    if not cfg["enabled"]:
        return None
    try:
        posts = examples.refresh_library(db_path, cfg, now)
    except Exception as exc:
        log.warning("ספריית דוגמאות: %s - ממשיכים בלי", exc)
        return None
    if not posts:
        log.info("ספריית דוגמאות: עוד אין %s פוסטים עם נתונים - בלי דוגמאות", cfg["min_posts"])
        return None
    return cfg


def with_benchmark(cfg: dict, config: dict, db_path: Path, now: datetime) -> dict:
    """"מה עובד השבוע" אצל עמודים אחרים (src/research/benchmark.py) - בתוך extra_context של הקופירייטר.
    כבוי / אין קובץ / קובץ ישן = בלי שינוי. כשל בקריאה לא מפיל את התוכן."""
    from src.core.settings import load_ha_options
    from src.research import benchmark
    try:
        text = benchmark.writer_context(config, db_path, now, load_ha_options())
    except Exception as exc:
        log.warning("benchmark: %s - ממשיכים בלי", exc)
        return cfg
    if not text:
        return cfg
    return {**cfg, "extra_context": "\n\n".join(x for x in (cfg.get("extra_context", ""), text) if x)}


def with_examples(cfg: dict, examples_cfg: dict | None, db_path: Path, product: Product) -> dict:
    """הגדרות הכתיבה למוצר: + few-shot לקופירייטר ודוגמאות כיול לעורך (אם הספרייה פעילה)."""
    if not examples_cfg:
        return cfg
    from src.content import examples
    shots = examples.writer_examples(db_path, product.category, examples_cfg)
    extra = "\n\n".join(x for x in (cfg.get("extra_context", ""), shots) if x)
    return {**cfg, "extra_context": extra, "editor_examples": examples.editor_examples(db_path, examples_cfg)}


def _phrases_in(draft: Draft, phrases: list[str]) -> list[str]:
    text = " ".join([draft.facebook_post, draft.instagram_caption, draft.reel_caption,
                     draft.reel_script])
    return [p for p in phrases if p in text]


def synthesize_voices(drafts: list[Draft], voice, cfg: dict, output_dir: Path, now: datetime) -> None:
    """קריינות לכל טיוטה. כשל לא עוצר את התוכן: הריל ייצא בלי קול, עם אזהרה בטלגרם."""
    from src.content.video import cleanup_videos
    from src.voice import VoiceError, VoiceUnavailable

    folder = output_dir / "content" / "voice"
    for pattern in ("*.mp3", "*.words.json"):
        cleanup_videos(folder, int(cfg["video_keep_days"]), pattern=pattern)
    for draft in drafts:
        if not draft.voiceover:
            continue
        out = folder / f"{now.strftime('%Y%m%d_%H%M%S')}_{draft.product.id}.mp3"
        started = time.monotonic()
        try:
            result = voice.synthesize(draft.voiceover, out)
            result.save_words()
            from src.finance.ledger import track_elevenlabs
            track_elevenlabs(result.characters, draft.product.id)
            draft.voice_path, draft.voice_seconds = str(result.audio_path), result.duration
            draft.render_timings = {"voice": round(time.monotonic() - started, 1)}
        except VoiceUnavailable:
            raise    # הקול / המודל של נועה לא זמינים: עוצרים את התוכן, לא ריל בלי קול ולא קול אחר
        except (VoiceError, OSError) as exc:
            log.warning("הקריינות נכשלה ל-%s: %s", draft.product.id, exc)
            draft.warnings.append(f"הקריינות נכשלה, הריל בלי קול: {exc}")


def intro_for(draft: Draft, avatar, words: list, voice: Path | None, workdir: Path) -> dict:
    """פרמטרי הפתיחה עם נועה ל-render_reel. כשל = ריל בלי פתיחה, עם אזהרה בטלגרם."""
    if not avatar or not voice or not words:
        return {}
    from src.avatar.fal import AvatarError
    try:
        found = avatar.clip_for(words, voice, workdir)
    except (AvatarError, OSError) as exc:
        log.warning("הפתיחה עם נועה נכשלה ל-%s: %s", draft.product.id, exc)
        draft.warnings.append(f"הפתיחה עם נועה נכשלה, הריל בלי פתיחה: {exc}")
        return {}
    if not found:
        return {}
    clip, seconds = found
    return {"intro": clip, "intro_seconds": seconds, "crossfade": float(avatar.cfg["crossfade"])}


IMAGE_TEMPLATE_DEFAULTS = {
    "enabled": True,     # תבנית התמונות בקצב של יוצרת תוכן (כבוי = הסצנות הרגילות)
    "ocr": True,         # rapidocr / tesseract: תמונה עם טקסט גדול - רק crop של אזור נקי
}


def image_params(draft: Draft, cfg: dict, db_path: Path | None, vcfg: dict) -> dict:
    """פרמטרים לתבנית התמונות: תבנית המשנה (בסבב; טיוטה שכבר נבחרה לה - אותה), ו-OCR.
    גם ל"וידאו קודם" (ההשלמה כשהסרטון קצר מהקריינות) - שם רק ה-OCR."""
    from src.content import image_prep, image_template
    icfg = {**IMAGE_TEMPLATE_DEFAULTS, **(cfg.get("image_template") or {})}
    if not icfg["enabled"]:
        return {}
    params: dict = {}
    if icfg["ocr"]:
        ocr = image_prep.make_ocr_boxes(vcfg.get("ocr_langs", "eng+chi_sim"), vcfg.get("ocr_engine", "auto"))
        if ocr:
            params["ocr"] = ocr
        else:
            log.info("tesseract לא מותקן: תמונות עם טקסט לא מסוננות")
    if draft.template == "images":
        # LAB_VARIANTS (img_beat): רק המעבדה קובעת אותם במפורש; הייצור לא מגיע לכאן איתם
        if draft.template_variant not in {**image_template.VARIANTS, **image_template.LAB_VARIANTS}:
            draft.template_variant = image_template.next_variant(db_path, draft.product.id)
        params["image_variant"] = draft.template_variant
        log.info("ריל %s: תבנית תמונות %s", draft.product.id, draft.template_variant)
    return params


def choose_template(draft: Draft, cfg: dict, output_dir: Path, db_path: Path | None, alert=None) -> dict:
    """"וידאו קודם" כשלמוצר יש וידאו שמיש (בדיקת הווידאו), אחרת תבנית התמונות.

    מחזיר פרמטרים ל-render_reel. סרטון שנראה לקוח מפרסומת - לא בשימוש, ומסמנים בטלגרם."""
    from src.content import video_check
    vcfg = {**video_check.CHECK_DEFAULTS, **(cfg.get("video_check") or {})}
    params = _choose_template(draft, cfg, output_dir, db_path, alert, vcfg)
    if draft.template != "images":
        draft.template_variant = ""
    return {**params, **image_params(draft, cfg, db_path, vcfg)}


def _choose_template(draft: Draft, cfg: dict, output_dir: Path, db_path: Path | None, alert,
                     vcfg: dict) -> dict:
    from src.content import video_check
    product = draft.product
    if not product.video_url or not vcfg["enabled"]:
        draft.template = "images"
        return {}
    check = video_check.check_product(product, db_path, vcfg, output_dir / "content" / "video_cache",
                                      cfg.get("ffmpeg", "ffmpeg"))
    if check and check.usable(float(vcfg["min_usable_seconds"])):
        draft.template = "video_first"
        log.info("ריל %s: וידאו קודם (%.1f שניות שמישות)", product.id, check.usable_seconds)
        return {"video_ranges": check.ranges, "video_file": Path(check.path) if check.path else None}
    draft.template = "images"
    if check and check.ad_like:
        text = (f"🚫 <b>סרטון שנראה לקוח מפרסומת</b> · {html.escape(draft.short_name or product.id)}\n"
                f"{html.escape(check.reason)}\nלא משתמשים בו: הריל עם תמונות.")
        log.warning("וידאו %s נראה כמו פרסומת: %s", product.id, check.reason)
        if alert:
            try:
                alert(text)
            except Exception as exc:  # התראה שלא נשלחה לא עוצרת את הרינדור
                log.warning("התראת וידאו לא נשלחה: %s", exc)
    elif check:
        log.info("ריל %s: תבנית תמונות (%s)", product.id, check.reason or "מעט וידאו שמיש")
    return {"use_video": False}


def talk_for(draft: Draft, talk, words: list, voice: Path | None, workdir: Path) -> dict:
    """פתיחת "נועה מדברת" (src/avatar/talk.py). נכשל = {} ואזהרה, והריל בלי פנים של נועה
    (אין קליפ תגובה: הוא יצא משימוש, archive/reactions)."""
    if not talk or not voice or not words:
        return {}
    from src.avatar.talk import TalkError
    try:
        intro = talk.opening(words, voice, workdir, getattr(draft, "hook_type", ""))
    except (TalkError, OSError, ValueError) as exc:
        log.warning("נועה מדברת נכשלה ל-%s: %s", draft.product.id, exc)
        draft.warnings.append(f"נועה מדברת נכשלה, הריל בלי פתיחה של נועה: {exc}")
        return {}
    info = intro.pop("talk", None)
    if info:
        log.info("נועה מדברת ל-%s: \"%s\" (%s/%s, $%.2f)", draft.product.id, info["text"], info["emotion"],
                 info["clip"], info["cost_usd"])
    return intro


def video_bonus(products: list[Product], cfg: dict, db_path: Path, output_dir: Path,
                exclude: set, stats=None) -> dict[tuple[str, str], float]:
    """בונוס בציון (×1.3) למוצרים עם וידאו שמיש. נבדקים רק check_top המועמדים הטובים (עם cache).
    stats = VideoStats של הריצה: כמה מועמדים עם וידאו / כמה סרטונים ירדו (ללוג)."""
    from src.content import video_check
    vcfg = {**video_check.CHECK_DEFAULTS, **(cfg.get("video_check") or {})}
    with_video = [p for p in products if p.video_url and (p.source, p.id) not in exclude]
    if stats is not None:
        stats.with_video = len(with_video)
    if not vcfg["enabled"] or float(vcfg["bonus"]) == 1.0:
        return {}
    candidates = sorted(with_video, key=lambda p: p.score, reverse=True)[:int(vcfg["check_top"])]
    bonus = {}
    for product in candidates:
        check = video_check.check_product(product, db_path, vcfg, output_dir / "content" / "video_cache",
                                          cfg.get("ffmpeg", "ffmpeg"), stats=stats)
        if check and check.usable(float(vcfg["min_usable_seconds"])):
            bonus[(product.source, product.id)] = float(vcfg["bonus"])
    if candidates:
        log.info("וידאו שמיש: %d מתוך %d מועמדים עם וידאו (בונוס ×%g)", len(bonus), len(candidates),
                 float(vcfg["bonus"]))
    return bonus


def media_penalty(products: list[Product], cfg: dict, db_path: Path, exclude: set,
                  video_bonus_map: dict) -> tuple[dict, set]:
    """מכפילי ציון ומוצרים שנפסלו לפי התמונות השמישות (src/content/image_check.py).

    וידאו שמיש = מה שקיבל בונוס וידאו. כשבדיקת הווידאו כבויה (או בלי בונוס) לא יודעים -
    מוצר עם סרטון נחשב כבעל וידאו ולא נבדק."""
    from src.content import image_check, image_prep, video_check
    icfg = image_check.check_settings(cfg)
    if not icfg["enabled"]:
        return {}, set()
    vcfg = {**video_check.CHECK_DEFAULTS, **(cfg.get("video_check") or {})}
    if vcfg["enabled"] and float(vcfg["bonus"]) != 1.0:
        has_video = set(video_bonus_map)
    else:
        has_video = {(p.source, p.id) for p in products if p.video_url}
    ocr = image_prep.make_ocr_boxes(vcfg.get("ocr_langs", "eng+chi_sim"), vcfg.get("ocr_engine", "auto"))
    try:
        return image_check.image_quality(products, cfg, db_path, exclude, has_video, ocr)
    except Exception:   # בדיקה שנכשלה לא עוצרת את התוכן - בוחרים כמו קודם
        log.exception("בדיקת התמונות נכשלה")
        return {}, set()


def render_videos(drafts: list[Draft], cfg: dict, output_dir: Path, now: datetime, avatar=None,
                  rcfg: dict | None = None, db_path: Path | None = None, alert=None,
                  client=None, talk=None) -> None:
    """מרנדר ריל לכל טיוטה. כשל ברינדור לא מפיל את התוכן: הטיוטה נשלחת בלי סרטון.

    avatar = FalAvatar (פתיחה עם נועה) או None. talk = TalkOpening (נועה מדברת) או None. rcfg = הגדרות הרינדור (src/content/render.py):
    preset / threads, ומדידה + התראה (alert(text)) על רינדור שנכשל או איטי.
    """
    from src.content.video import cleanup_videos, pick_music

    folder = output_dir / "content" / "videos"
    removed = cleanup_videos(folder, int(cfg["video_keep_days"]))
    removed += cleanup_videos(output_dir / "content" / "video_cache", int(cfg["video_keep_days"]))
    if removed:
        log.info("נמחקו %d ריל ישנים", removed)
    tracks = pick_music(Path(cfg["music_dir"]) if cfg.get("music_dir") else None, len(drafts), now)
    if not tracks:
        log.info("אין שירים ב-%s - הריל ייצא בלי אודיו", cfg.get("music_dir"))
    for i, draft in enumerate(drafts):
        render_one(draft, cfg, output_dir, now, avatar, tracks[i] if tracks else None,
                   float(((now.toordinal() + i) * 7) % 20), rcfg, db_path, alert, client=client, talk=talk)


def content_settings(config: dict) -> dict:
    """content מ-settings.yaml מעל CONTENT_DEFAULTS (למשל voice_profile ל-/check)."""
    return {**CONTENT_DEFAULTS, **((config or {}).get("content") or {})}


def greenscreen_attempt(draft: Draft, cfg: dict, out: Path, talk, words: list, voice: Path | None, track,
                        offset: float, client, db_path: Path | None, output_dir: Path, now: datetime) -> dict | None:
    """ריל greenscreen כשהתור הגיע (אחד ל-every_days ימים) ויש קריינות + נועה מדברת. None = ריל רגיל.
    התור נרשם לפני ההוצאה; כל כשל - הטיוטה חוזרת לתבנית שנבחרה והריל הרגיל ממשיך."""
    from src.content import greenscreen_ab as gs
    from src.core.settings import load_ha_options
    gcfg = gs.settings({"content": cfg}, load_ha_options())
    if not (gcfg["enabled"] and talk and voice and words and db_path):
        return None
    if not gs.due(db_path, now, gcfg):
        return None
    gs.mark(db_path, now)
    saved = (draft.template, draft.template_variant)
    try:
        info = gs.make_reel(draft, out, cfg, gcfg, talk, words, voice, track, offset, client, db_path, output_dir)
    except Exception as exc:   # noqa: BLE001 - כל כשל: ריל רגיל, לא בלי ריל
        log.warning("greenscreen ל-%s נכשל (%s) - ריל רגיל", draft.product.id, str(exc)[:200])
        draft.template, draft.template_variant = saved
        draft.visual_qa = {}
        return None
    log.info("ריל %s: greenscreen (fal $%.2f · %s)", draft.product.id, info["cost_usd"], info["identity"])
    return info


def render_one(draft: Draft, cfg: dict, output_dir: Path, now: datetime, avatar=None, track=None,
               offset: float = 0.0, rcfg: dict | None = None, db_path: Path | None = None,
               alert=None, client=None, talk=None, noa: bool = True) -> str:
    """ריל לטיוטה אחת, עם מדידת זמנים ובדיקה ויזואלית. מחזיר את הנתיב ("" בכשל).

    noa=False = בלי נועה בכלל (לא מדברת, לא קליפ התגובה, לא fal): הריל נפתח בתמונת המוצר.
    כפתור "🔇 בלי נועה" בטלגרם - בלי עלות fal.
    offset = מאיזו שנייה בשיר (כל ריל מתחיל מנקודה אחרת בקטע של 45 שניות).
    client = לקוח Claude לבדיקת ה-vision (None = נבנה מהמפתח, אם יש)."""
    import time

    from src.content.render import RENDER_DEFAULTS, check_render, record_timings
    from src.content.video import VideoError, render_reel
    rcfg = {**RENDER_DEFAULTS, **(rcfg or {})}
    out = output_dir / "content" / "videos" / f"{now.strftime('%Y%m%d_%H%M%S')}_{draft.product.id}.mp4"
    timings = dict(getattr(draft, "render_timings", None) or {})
    error = ""
    try:
        voice = Path(draft.voice_path) if draft.voice_path and Path(draft.voice_path).exists() else None
        from src.voice.base import load_words
        words = load_words(voice) if voice else []
        video = choose_template(draft, cfg, output_dir, db_path, alert)
        started = time.monotonic()
        # A/B: ריל greenscreen אחד ליומיים (src/content/greenscreen_ab.py). כשל = ממשיכים לתבנית הרגילה
        gs = greenscreen_attempt(draft, cfg, out, talk, words, voice, track, offset, client, db_path,
                                 output_dir, now) if noa else None
        if gs:
            timings["greenscreen"] = round(time.monotonic() - started, 1)
            draft.video_path = str(out)
            draft.music_track = track.name if track else ""
            record_timings(db_path, draft.product.id, timings, now)
            check_render(timings, "", draft.product.id, rcfg, alert, db_path, now)
            return draft.video_path
        # פתיחה: נועה מדברת (avatar.mode talk) -> talking-head של fal (אם מוגדר). אין קליפ תגובה.
        intro = talk_for(draft, talk, words, voice, output_dir / "content" / "avatar") if noa else {}
        if intro:
            timings["avatar"] = round(time.monotonic() - started, 1)
        if not intro and noa:   # בלי נועה מדברת: talking-head מ-fal (אם מוגדר)
            intro = intro_for(draft, avatar, words, voice, output_dir / "content" / "avatar")
            if avatar and voice:
                timings["avatar"] = round(time.monotonic() - started, 1)
        kwargs = dict(preset=rcfg["preset"], threads=int(rcfg["threads"]),
                      music=track, music_offset=offset, voice=voice,
                      voice_seconds=draft.voice_seconds, words=words,
                      captions=bool(cfg.get("word_captions", True)), **video, **intro)
        hints: dict = {}
        flagged = vet_product_images(draft, cfg, client, hints, db_path)   # לוגו / לא המוצר / מטושטשת / קולאז' - לא נכנסות
        if flagged:
            kwargs["exclude_images"] = sorted(flagged)
        if hints:
            kwargs["image_hints"] = hints
        manifest: dict = {}
        draft.video_path = str(render_reel(draft, out, Path(cfg["font_file"]), cfg["ffmpeg"],
                                           timings=timings, manifest=manifest, **kwargs))
        visual_qa(draft, out, manifest, kwargs, cfg, output_dir, client)
        # תגית A/B: האם הריל שרונדר בפועל נפתח בנועה מדברת (ה-manifest של הרינדור האחרון)
        draft.noa_opening = "on" if manifest.get("intro") else "off"
        draft.music_track = track.name if track else ""
        if track:
            log.info("ריל %s: מוזיקה %s מ-%gs", draft.product.id, track.name, offset)
        record_timings(db_path, draft.product.id, timings, now)
    except (VideoError, OSError) as exc:
        error = str(exc)[:500] or type(exc).__name__
        log.warning("רינדור הריל נכשל ל-%s: %s", draft.product.id, exc)
    check_render(timings, error, draft.product.id, rcfg, alert, db_path, now)
    return draft.video_path if not error else ""


def visual_qa(draft: Draft, out: Path, manifest: dict, kwargs: dict, cfg: dict, output_dir: Path,
              client=None, render=None) -> None:
    """בדיקה ויזואלית (src/content/reel_qa.py): אוטומטית, רינדור חוזר אחד עם תיקון פריסה,
    ואז Claude vision. ה-vision פועל, לא רק מדווח: תמונה שהוא מסמן (לא המוצר, לוגו, מטושטשת,
    קולאז') יוצאת מהריל ומרנדרים מחדש - עד image_fixes פעמים (ברירת מחדל 2); אחרי זה נכשל עם הסיבה.
    התוצאה ב-draft.visual_qa (ומשם להודעה בטלגרם). כשל בבדיקה לא מפיל.
    render = פונקציית הרינדור החוזר (ברירת מחדל render_reel; greenscreen במעבדה מעביר את שלו)."""
    from src.content import reel_qa
    from src.content.video import find_tool, render_reel
    render = render or render_reel
    qcfg = reel_qa.qa_settings(cfg)
    if not qcfg["enabled"]:
        return
    ffmpeg = find_tool(cfg["ffmpeg"])
    workdir = output_dir / "content" / "qa" / out.stem
    retried = False
    removed: list[dict] = []
    try:
        result = reel_qa.check(out, manifest, qcfg, workdir, ffmpeg)
        if not result.ok and qcfg["retry"]:
            # התיקון נוסף על הפריסה שכבר הוגדרה (במעבדת התוכן: מיקום / גודל הכתוביות)
            layout = {**(kwargs.get("layout") or {}),
                      **reel_qa.layout_fix(result.issues, manifest, result.faces)}
            log.warning("בדיקה ויזואלית נכשלה ל-%s (%s) - רינדור מחדש עם %s", draft.product.id,
                        "; ".join(i.text for i in result.issues[:3]), layout)
            manifest.clear()     # אותו מילון: מי שקרא (המעבדה) רואה את ה-manifest של הרינדור האחרון
            kwargs = {**kwargs, "layout": layout}
            render(draft, out, Path(cfg["font_file"]), cfg["ffmpeg"], manifest=manifest, **kwargs)
            retried = True
            result = reel_qa.check(out, manifest, qcfg, workdir, ffmpeg)
        vision_ran = False
        product = draft.short_name or draft.product.title
        if result.ok and qcfg["vision"]:
            vision_ran = True
            vclient = client or _qa_client()
            result.vision = reel_qa.confirm_images(
                reel_qa.vision_check(vclient, result.frames, qcfg, draft.voiceover, result.cuts, product,
                                     note=manifest.get("vision_note", "")), manifest)
            for _ in range(int(qcfg.get("image_fixes", 2))):
                bad = [dict(b, image=reel_qa.image_at(manifest, b["time"])) for b in result.vision.get("bad") or []]
                drop = sorted({b["image"] for b in bad if b["image"]})
                if not drop:
                    break      # אין תמונה להוציא (הבעיה בווידאו / בפתיחה) - נשאר נכשל עם הסיבה
                removed += [{"image": b["image"], "issue": b["issue"]} for b in bad if b["image"]]
                excluded = sorted(set(kwargs.get("exclude_images") or []) | set(drop))
                log.warning("vision ל-%s: מוציאים %s (%s) ומרנדרים מחדש", draft.product.id, ", ".join(drop),
                            ", ".join(sorted({b["issue"] for b in bad})))
                kwargs = {**kwargs, "exclude_images": excluded}
                manifest.clear()
                render(draft, out, Path(cfg["font_file"]), cfg["ffmpeg"], manifest=manifest, **kwargs)
                result = reel_qa.check(out, manifest, qcfg, workdir, ffmpeg)
                if not result.ok:
                    break
                result.vision = reel_qa.confirm_images(
                    reel_qa.vision_check(vclient, result.frames, qcfg, draft.voiceover, result.cuts, product,
                                     note=manifest.get("vision_note", "")), manifest)
        draft.visual_qa = reel_qa.summary(result, retried, vision_ran)
        if removed:
            draft.visual_qa["removed_images"] = removed
            if not draft.visual_qa["ok"]:
                draft.visual_qa["reasons"] = (draft.visual_qa["reasons"]
                                              + [f"גם אחרי הוצאת {len({r['image'] for r in removed})} תמונות"])[:5]
    except Exception as exc:
        log.warning("הבדיקה הוויזואלית לא רצה ל-%s: %s", draft.product.id, str(exc)[:200])
        draft.visual_qa = {"ok": False, "reasons": [f"הבדיקה לא רצה: {str(exc)[:120]}"],
                           "retried": retried, "vision": "skipped"}
    log.info("בדיקה ויזואלית %s: %s", draft.product.id, reel_qa.qa_line(draft.visual_qa))


def vet_product_images(draft: Draft, cfg: dict, client=None, hints: dict | None = None,
                       db_path: Path | None = None) -> dict[str, str]:
    """תמונות המקור של המוצר שלא נכנסות לריל ({image_N: issue}), לפני הרינדור: Claude vision על
    כל התמונות בקריאה אחת (reel_qa.vet_images). כבוי (visual_qa.vision / vet_images) או כשל = {}.
    hints (מתמלא) = לוגו קטן לחיתוך, scene ופרט לתקריב - ל-render_reel(image_hints=...).
    db_path = cache ההחלטות לפי hash של התמונה (אותה תמונה מוחלטת פעם אחת)."""
    import tempfile

    from src.content import reel_qa
    from src.content.video import collect_media
    qcfg = reel_qa.qa_settings(cfg)
    if not (qcfg["enabled"] and qcfg["vision"] and qcfg.get("vet_images", True)):
        return {}
    try:
        with tempfile.TemporaryDirectory(prefix="vet_") as tmp:
            media = collect_media(draft, Path(tmp), use_video=False)
            images = {k: v for k, v in media.items() if k.startswith("image_") and v.name != "background.jpg"}
            flagged = reel_qa.vet_images(client or _qa_client(), images, draft.short_name or draft.product.title,
                                         qcfg, hints, db_path)
    except Exception as exc:   # בדיקה שנכשלה לא עוצרת את הרינדור
        log.warning("בדיקת תמונות המקור לא רצה ל-%s: %s", draft.product.id, str(exc)[:200])
        return {}
    if flagged:
        log.info("תמונות מקור שלא בשימוש ל-%s: %s", draft.product.id,
                 ", ".join(f"{k} ({v})" for k, v in sorted(flagged.items())))
    return flagged


def _qa_client():
    """לקוח Claude לבדיקת ה-vision מהמפתח של התוכן (None = בלי vision)."""
    from src.core.settings import get_content_credentials
    key = get_content_credentials().get("anthropic_api_key", "")
    if not key:
        return None
    try:
        return make_client(key)
    except Exception:
        return None


VOICE_STOP = ("❌ <b>הקול של נועה לא זמין - התוכן נעצר</b>\n{reason}\n"
              "אין מעבר לקול או למודל אחר. לבדוק ב-ElevenLabs, ואם צריך להחליף - לעדכן במפורש את "
              "assets/avatar/noa_identity.yaml (ו-relock). /check מראה את המצב.")


def voice_gate(config: dict, credentials: dict, profile: str) -> str:
    """לפני תוכן: הקול של נועה קיים וזמין והמודל לא הוצא משימוש. מחזיר הודעת עצירה, או "" = להמשיך.
    תקלה זמנית (רשת, שרת) לא עוצרת כאן - הקריינות עצמה תנסה שוב."""
    from src.voice import VoiceError, VoiceUnavailable, verify_voice
    try:
        verify_voice(config, credentials, profile)
    except VoiceUnavailable as exc:
        log.error("הקול של נועה לא זמין: %s", exc)
        return VOICE_STOP.format(reason=html.escape(str(exc)))
    except VoiceError as exc:
        log.warning("בדיקת הקול לפני התוכן לא הושלמה (%s) - ממשיכים", exc)
    return ""


def _build_voice(config: dict, credentials: dict, profile: str):
    """ספק הקריינות, או None. הגדרה שגויה נרשמת ללוג ולא עוצרת את התוכן."""
    from src.voice import VoiceError, build_voice
    try:
        return build_voice(config, credentials, profile)
    except VoiceError as exc:
        log.error("קריינות כבויה: %s", exc)
        return None


def load_prompt(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8")


def save_drafts(drafts: list[Draft], output_dir: Path, now: datetime, rate: float,
                rate_source: str) -> Path:
    folder = output_dir / "content"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"drafts_{now.strftime('%Y%m%d_%H%M%S')}.json"
    payload = {"created_at": now.isoformat(timespec="seconds"), "usd_to_ils": rate,
               "usd_to_ils_source": rate_source, "drafts": [d.to_dict() for d in drafts]}
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def print_drafts(drafts: list[Draft]) -> None:
    if not drafts:
        return
    for i, d in enumerate(drafts, start=1):
        p = d.product
        print("=" * 70)
        print(f"{i}/{len(drafts)}  {p.title}  [{p.category}]  ₪{d.price_ils}  ({p.orders} הזמנות)")
        if d.warnings:
            print("⚠️  לבדוק:", "; ".join(d.warnings))
        if d.editor_score is not None:
            print(f"⭐ עורך: {d.editor_score}/10 - {d.editor_reason}")
        print(f"מבנה: {d.structure}")
        for title, text in (("פייסבוק", d.facebook_post), ("אינסטגרם", d.instagram_caption),
                            ("ריל: טקסטים למסך", d.reel_script), ("ריל: כיתוב", d.reel_caption)):
            print(f"\n--- {title} ---\n{text}")
        print(f"\n--- ריל: קובץ ---\n{d.video_path or '(לא נוצר)'}")
    print("=" * 70)


def auto_blockers(draft: Draft, settings: dict, paused: bool, video_later: bool = False) -> list[str]:
    """למה הטיוטה לא תתפרסם לבד במצב auto (ריק = תתפרסם).
    video_later = רינדור מראש: הריל ייווצר בלילה / לפני הפרסום, ולכן חסרון שלו לא חוסם."""
    reasons = []
    if paused:
        reasons.append("הפרסום מושהה (/resume)")
    if draft.warnings:
        reasons.append("לא עברה את בדיקות הכללים")
    min_score = int(settings["auto_min_score"])
    if draft.editor_score is None:
        reasons.append("אין ציון עורך")
    elif draft.editor_score < min_score:
        reasons.append(f"ציון עורך {draft.editor_score}/10 (צריך {min_score})")
    if not draft.video_path and not video_later:
        reasons.append("אין ריל")
    return reasons


def send_approval(sender, db_path: Path, draft: Draft, index: int, total: int,
                  now: datetime, config: dict, video_later: bool = False) -> None:
    """רושם את הטיוטה בטבלת drafts ושולח הודעה.

    approve: ✅ פרסם / ❌ דלג. auto: טיוטה שעברה את כל בדיקות הכללים וקיבלה ציון
    auto_min_score ומעלה נכנסת לבד לסלוט הבא, עם ❌ ביטול; אחרת מחכה ל-✅ ידני.
    כשל כאן לא מבטל את הטיוטה שכבר נשלחה - רק לא יהיו לה כפתורים.
    """
    from src.core.events import get_state
    from src.delivery.approval_bot import PAUSED_KEY, auto_message, created_now, pending_message
    from src.publish import queue

    try:
        settings = queue.publish_settings(config)
        created = created_now(now, settings["timezone"])
        draft_id = queue.add_draft(db_path, draft, created)
        text = buttons = None
        if settings["mode"] == "auto":
            blockers = auto_blockers(draft, settings, get_state(db_path, PAUSED_KEY) == "1", video_later)
            slot = None if blockers else queue.auto_queue(
                db_path, draft_id, created, settings["slots"], float(settings["reminder_minutes"]))
            if slot:
                log.info("טיוטה %d (%s) שובצה אוטומטית ל-%s", draft_id, draft.product.id, slot.isoformat())
                text, buttons = auto_message(queue.get_draft(db_path, draft_id), slot, created,
                                             index, total)
            else:
                text, buttons = pending_message(queue.get_draft(db_path, draft_id), index, total,
                                                not_auto="; ".join(blockers))
        if text is None:
            text, buttons = pending_message(queue.get_draft(db_path, draft_id), index, total)
        message_id = sender.send_text(text, buttons)
        if message_id:
            queue.set_message_id(db_path, draft_id, message_id)
    except Exception:
        log.exception("הודעת האישור לטיוטה %s נכשלה", draft.product.id)


def run_content(products: list[Product], config: dict, db_path: Path, output_dir: Path,
                credentials: dict, send: bool = True, now: datetime | None = None,
                client=None, sender=None, fx_session=None, voice=None,
                link_tagger=None, requested: bool = False) -> list[Draft]:
    """מריץ את מחולל התוכן על הטופ שהתקבל. send=False = טיוטות בלבד, בלי טלגרם ובלי posts.

    voice = ספק קריינות (לבדיקות); בלי - נבנה מ-settings (voice + content.voice_profile).
    link_tagger(product, sub_id) = לינק שותפים עם מזהה ייחודי לטיוטה (מעקב הזמנות לפי פוסט).
    requested = מוצר לפי בקשה (לינק שנשלח לבוט): בלי בחירה ובלי cooldown, אבל כל הבדיקות
    על הטיוטה (כללים, עורך, גילוי נאות) חלות כרגיל.
    במהלך הריצה יומן העלויות פעיל: כל קריאה ל-Claude / ElevenLabs / fal נרשמת בטבלת costs.
    """
    from src.finance.ledger import CostLedger, get_ledger, set_ledger
    previous = get_ledger()
    prices = (config.get("finance") or {}).get("prices")
    ledger = CostLedger(db_path, prices)
    set_ledger(ledger)
    from src.content.funnel import Funnel
    funnel = Funnel(received=len(products))
    try:
        drafts = _run_content(products, config, db_path, output_dir, credentials, send, now,
                              client, sender, fx_session, voice, link_tagger, requested, funnel)
        if not drafts:
            report_zero(funnel, db_path, credentials, send, sender)
        else:
            report_low_supply(funnel, config, len(drafts), credentials, send, sender)
        return drafts
    finally:
        if funnel.blocks is not None and funnel.blocks.found:
            log.info("%s", funnel.blocks.line())
        log.info("עלויות הריצה: %s", ledger.totals_text())
        # חזרה ליומן הקודם (ב-add-on: היומן הקבוע של התהליך), לא ל"אין יומן"
        set_ledger(previous)


def report_zero(funnel, db_path: Path, credentials: dict, send: bool, sender=None) -> None:
    """ריצה בלי טיוטות אף פעם לא שקטה: לוג, יומן האירועים (לדוח היומי) והודעה בטלגרם עם הסיבות."""
    from src.core.events import record_event
    log.warning("תוכן: %s", funnel.summary())
    try:
        record_event(db_path, "תוכן", funnel.summary())
    except Exception:
        log.exception("רישום 0 הטיוטות ביומן נכשל")
    if not send or funnel.notified:
        return
    try:
        (sender or TelegramSender(credentials.get("telegram_bot_token", ""),
                                  credentials.get("telegram_chat_id", ""))).send_text(funnel.zero_message())
        funnel.notified = True
    except Exception:
        log.exception("ההודעה על 0 טיוטות לא נשלחה")


def report_low_supply(funnel, config: dict, used: int, credentials: dict, send: bool, sender=None) -> bool:
    """אזהרה מוקדמת: המאגר שמתאים לקהל (בלי cooldown) מספיק לפחות מ-LOW_SUPPLY_DAYS ימים."""
    from src.content.funnel import LOW_SUPPLY_DAYS, low_supply_message
    if funnel.fit_pool is None:
        return False
    cfg = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
    per_day = int(cfg["posts_per_day"])
    left = max(0, funnel.fit_pool - used)
    if left >= per_day * LOW_SUPPLY_DAYS:
        return False
    log.warning("מאגר התוכן כמעט נגמר: %d מוצרים מתאימים נשארו", left)
    if not send:
        return False
    try:
        (sender or TelegramSender(credentials.get("telegram_bot_token", ""),
                                  credentials.get("telegram_chat_id", ""))).send_text(
            low_supply_message(left, per_day, cfg["cooldown_days"]))
        return True
    except Exception:
        log.exception("האזהרה על המאגר לא נשלחה")
        return False


def audience_selection(products: list[Product], config: dict, db_path: Path, client, now: datetime,
                       exclude: set, selection: dict,
                       fallback: list[Product], funnel=None) -> tuple[list[Product], dict[tuple[str, str], str]]:
    """בחירה לפי קהל: core_share מ-fit+core (סבב נישות וקטגוריות כרגיל), והשאר wildcard
    ("מציאה חמה") מ-fit בלי core, הנמכרים ביותר. audience_fit=false לא נכנס בכלל.
    כבוי (content.audience.enabled: false) = הבחירה הרגילה (fallback), בלי תיוג."""
    from src.content import audience

    acfg = audience.audience_settings(config)
    if not acfg["enabled"]:
        return fallback, {}
    cfg = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
    count = int(cfg["posts_per_day"])
    fresh = [p for p in products if (p.source, p.id) not in exclude]
    decisions = audience.classify(fresh, client, db_path, acfg, now)
    core_pool, wild_pool = audience.split_pools(fresh, decisions)
    from src.content import blocks
    from src.core.niches import niche_map, niche_of
    only_wild, mapping = set(wildcard_niches(config)), niche_map(config)
    moved = [p for p in core_pool if blocks.is_blocks(p) or niche_of(p, mapping) in only_wild]
    if moved:   # קוביות בנייה / מתנות: רק "מציאה חמה", אף פעם לא core
        core_pool = [p for p in core_pool if p not in moved]
        wild_pool = wild_pool + moved
    if funnel is not None:
        funnel.fit_pool = len(core_pool) + len(wild_pool)
        unknown = sum(1 for p in fresh if (p.source, p.id) not in decisions)
        funnel.drop("קהל", "לא סווגו (סיווג הקהל ב-Claude נכשל)", unknown)
        funnel.drop("קהל", "לא מתאים לקהל (audience_fit)", len(fresh) - unknown - len(core_pool) - len(wild_pool))
    wild_n = audience.wildcard_slots(count, 1 - float(acfg["core_share"]), now.toordinal())
    wild, fill_pool = blocks_wildcards(wild_pool, wild_n, config, db_path, now, funnel)
    core = select_for_content(core_pool, count - len(wild), set(), **niche_rotation(config, now),
                              **selection)
    if len(core) + len(wild) < count:   # אין מספיק core - משלימים מה-wildcard (ולהפך)
        wild += audience.pick_wildcards([p for p in fill_pool if p not in wild], count - len(core) - len(wild))
    types = {(p.source, p.id): "core" for p in core}
    types.update({(p.source, p.id): "wildcard" for p in wild})
    log.info("קהל: %d core + %d wildcard (מתוך %d מתאימים, %d לא מתאימים)", len(core), len(wild),
             len(core_pool) + len(wild_pool),
             sum(1 for p in fresh if not decisions.get((p.source, p.id), {}).get("audience_fit", True)))
    return core + wild, types


def blocks_wildcards(wild_pool: list[Product], wild_n: int, config: dict, db_path: Path, now: datetime,
                     funnel=None) -> tuple[list[Product], list[Product]]:
    """ה-wildcards של היום: סט קוביות אחד בדיוק כשהתור הגיע (כל wildcard_every_days ימים, גם כשאין
    היום מקום wildcard - הוא לוקח מקום מה-core), ובשאר הימים בלי קוביות בכלל.
    מחזיר (wildcards, המאגר להשלמה). wildcard_every_days: 0 = בלי תור (הקוביות כמו כל wildcard)."""
    from src.content import audience, blocks
    every = int(((config.get("content") or {}).get("blocks") or {}).get(
        "wildcard_every_days", blocks.WILDCARD_EVERY_DAYS))
    if every <= 0:
        return audience.pick_wildcards(wild_pool, wild_n), wild_pool
    sets = [p for p in wild_pool if blocks.is_blocks(p)]
    others = [p for p in wild_pool if not blocks.is_blocks(p)]
    due = blocks.wildcard_due(db_path, now, every)
    wild = audience.pick_wildcards(sets, 1) if due else []
    wild += audience.pick_wildcards(others, wild_n - len(wild))
    stats = getattr(funnel, "blocks", None)
    if stats is not None:
        stats.fit, stats.due = len(sets), due
        stats.picked = wild[0].id if due and sets else ""
        stats.next_due = "" if due else blocks.next_wildcard(db_path, every)
    return wild, others


def sub_id_for(product: Product, now: datetime) -> str:
    """מזהה ייחודי לטיוטה: תאריך + מזהה המוצר (מוצר לא חוזר באותו יום, cooldown)."""
    return f"af{now:%y%m%d}{product.id}"[:40]


def tag_links(products: list[Product], now: datetime,
              link_tagger) -> tuple[list[Product], dict[tuple[str, str], str]]:
    """לינק עם sub ID לכל מוצר שנבחר (על עותק). כשל או None = הלינק הקיים, וה-sub ID לא נרשם
    (כדי שהטיוטה לא תיחשב כמסומנת כשהלינק בפועל לא נושא אותו)."""
    tagged: dict[tuple[str, str], str] = {}
    if not link_tagger:
        return products, tagged
    products = [dataclasses.replace(p) for p in products]
    for product in products:
        sub_id = sub_id_for(product, now)
        try:
            link = link_tagger(product, sub_id)
        except Exception as exc:
            log.warning("לינק עם sub ID נכשל ל-%s: %s", product.id, exc)
            continue
        if link:
            product.affiliate_url = link
            tagged[(product.source, product.id)] = sub_id
    return products, tagged


def _run_content(products, config, db_path, output_dir, credentials, send, now,
                 client, sender, fx_session, voice, link_tagger=None, requested=False,
                 funnel=None) -> list[Draft]:
    from src.content.funnel import Funnel
    funnel = funnel if funnel is not None else Funnel(received=len(products))
    cfg = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
    now = now or datetime.now()

    if cfg["video_enabled"] and voice is None:
        # לפני שכותבים טיוטות (ומשלמים ל-Claude): הקול של נועה זמין? לא = עצירה והודעה
        stop = voice_gate(config, credentials, cfg["voice_profile"])
        if stop:
            funnel.stop("הקול של נועה לא זמין (נשלחה הודעה)")
            funnel.notified = send
            if send:
                (sender or TelegramSender(credentials.get("telegram_bot_token", ""),
                                          credentials.get("telegram_chat_id", ""))).send_text(stop)
            return []

    learning = learning_for(config, db_path)
    season = season_for(config, now)
    slot_types: dict[tuple[str, str], str] = {}
    if requested:
        chosen = blocks_gate(list(products), config, db_path, set(), credentials, client, now, funnel)
        if len(chosen) < len(products):
            reasons = [reason for (_, reason), _n in funnel.drops.items()] or ["קוביות בנייה"]
            raise ContentError("המוצר לא נכנס לתוכן: " + "; ".join(reasons))
    else:
        # רק מוצרים עם עמלה מאומתת (productdetail.get החזיר אותם עם עמלה)
        unverified = [p for p in products if not p.commission_verified]
        if unverified:
            log.info("%d מוצרים בלי עמלה מאומתת לא נכנסים לטיוטות", len(unverified))
            funnel.drop("עמלה", "עמלה לא מאומתת", len(unverified))
        products = [p for p in products if p.commission_verified]
        exclude = recently_posted(db_path, int(cfg["cooldown_days"]), now)
        funnel.drop("cooldown", f"פורסמו ב-{cfg['cooldown_days']} הימים האחרונים (cooldown)",
                    sum(1 for p in products if (p.source, p.id) in exclude))
        products = blocks_gate(products, config, db_path, exclude, credentials, client, now, funnel)
        selection = dict(learning["selection"])
        if season.weights:  # לוח עונתי: כפול משקלי הלמידה (כבוי = בלי שינוי)
            from src.content.seasonal import combine_weights
            selection["weights"] = combine_weights(selection.get("weights") or {}, season.weights)
        if cfg["video_enabled"]:  # ×1.3 למוצר עם וידאו שמיש ("וידאו קודם")
            from src.content.seller_video import VideoStats
            funnel.videos = VideoStats()
            bonus = video_bonus(products, cfg, db_path, output_dir, exclude, funnel.videos)
            log.info("%s", funnel.videos.line())
            # בלי וידאו שמיש: פחות מ-3 תמונות שמישות ×0.6, תמונה שמישה אחת = לא נכנס (image_check)
            penalty, dropped = media_penalty(products, cfg, db_path, exclude, bonus)
            if dropped:
                products = [p for p in products if (p.source, p.id) not in dropped]
                from src.content.image_check import check_settings
                funnel.drop("תמונות", f"פחות מ-{check_settings(cfg)['min_usable']} תמונות שמישות (ובלי וידאו)",
                            len(dropped))
            for key, factor in penalty.items():
                bonus[key] = bonus.get(key, 1.0) * factor
            if bonus:
                selection["bonus"] = bonus
        chosen = select_for_content(products, int(cfg["posts_per_day"]), exclude,
                                    **niche_rotation(config, now), **selection)
    if learning["hook_hint"]:
        cfg = {**cfg, "hook_hint": learning["hook_hint"]}
    if season.events:
        cfg = {**cfg, "extra_context": season.context()}
    cfg = with_benchmark(cfg, config, db_path, now)
    examples_cfg = self_learning_for(config, db_path, now)
    if not chosen:
        log.warning("אין מוצרים זמינים לתוכן (כולם פורסמו ב-%s הימים האחרונים?)", cfg["cooldown_days"])
        return []
    log.info("נבחרו לתוכן: %s", ", ".join(f"{p.id} [{p.category}]" for p in chosen))

    rate, rate_source = get_usd_to_ils(float(cfg["usd_to_ils"]), session=fx_session)
    system_prompt = load_prompt(cfg["prompt_file"])

    if client is None and not credentials.get("anthropic_api_key"):
        if send:
            raise ContentError("חסר מפתח ל-Claude API (NOA_ANTHROPIC_KEY / anthropic_api_key)")
        # dry-run בלי מפתח: מציגים מה היה נשלח למודל, בלי לקרוא ל-API
        funnel.stop("אין מפתח ל-Claude (dry-run)")
        print("אין NOA_ANTHROPIC_KEY ב-.env, לכן לא נקרא Claude. זה מה שהיה נשלח:\n")
        print(f"--- system ({cfg['prompt_file']}) ---\n{system_prompt}")
        for p in chosen:
            print(f"--- user ---\n{user_message(p, to_ils(p.price, rate))}\n")
        return []

    client = client or make_client(credentials["anthropic_api_key"])
    if not requested:
        chosen, slot_types = audience_selection(products, config, db_path, client, now, exclude,
                                                selection, chosen, funnel)
        if not chosen:
            log.warning("אין מוצרים שמתאימים לקהל (audience_fit) לתוכן")
            return []
    from src.content import editor
    editor_cfg = editor.editor_settings(cfg)
    editor_prompt = load_prompt(editor_cfg["prompt_file"]) if editor_cfg["enabled"] else ""
    drafts: list[Draft] = []
    failures: list[str] = []
    structures = structures_for_day(len(chosen), list(cfg["post_structures"]), now)
    used_today: list[str] = []  # ביטויים מוגבלים שכבר הופיעו בטיוטות של היום
    chosen, sub_ids = tag_links(chosen, now, link_tagger)
    for product, structure in zip(chosen, structures):
        try:
            product_cfg = with_examples(cfg, examples_cfg, db_path, product)
            draft = write_draft(client, product, rate, system_prompt, product_cfg, structure, used_today)
            if editor_cfg["enabled"]:  # ציון, ומתחת לסף - שכתוב אחד ובדיקה חוזרת
                draft = editor.edit(client, draft, rate, system_prompt, product_cfg, structure, used_today,
                                    editor_prompt)
            draft.sub_id = sub_ids.get((product.source, product.id), "")
            draft.slot_type = slot_types.get((product.source, product.id), "")
            drafts.append(draft)
            used_today += [p for p in _phrases_in(draft, cfg["limited_phrases"]) if p not in used_today]
        except Exception as exc:  # מוצר אחד שנכשל לא עוצר את השאר
            log.exception("כתיבת טיוטה נכשלה ל-%s", product.id)
            failures.append(f"{product.id}: {exc}")
            funnel.drop("כתיבה", f"כתיבת הטיוטה נכשלה ({type(exc).__name__})")

    from src.content.render import prerender_active, render_settings
    from src.core.settings import load_ha_options
    from src.publish import queue as publish_queue
    rcfg = render_settings(config, load_ha_options())
    try:
        mode = publish_queue.publish_settings(config)["mode"]
    except ValueError:
        mode = "approve"
    if send:
        sender = sender or TelegramSender(credentials.get("telegram_bot_token", ""),
                                          credentials.get("telegram_chat_id", ""))
    prerender = False
    if drafts and cfg["video_enabled"]:
        voice = voice or _build_voice(config, credentials, cfg["voice_profile"])
        if voice:
            from src.voice import VoiceUnavailable
            try:
                synthesize_voices(drafts, voice, cfg, output_dir, now)
            except VoiceUnavailable as exc:
                log.error("הקול של נועה לא זמין באמצע הריצה: %s", exc)
                funnel.stop(f"הקול של נועה לא זמין באמצע הריצה: {exc}")
                funnel.notified = send
                if send:
                    (sender or TelegramSender(credentials.get("telegram_bot_token", ""),
                                              credentials.get("telegram_chat_id", ""))).send_text(
                        VOICE_STOP.format(reason=html.escape(str(exc))))
                return []
        if prerender_active(rcfg, mode):
            # רינדור מראש (רק ב-auto): הריל ירונדר בלילה לטיוטות ששובצו (או לפני הסלוט)
            prerender = True
            log.info("רינדור מראש פעיל: %d טיוטות נשלחות בלי ריל", len(drafts))
        else:
            from src.avatar.fal import build_avatar
            from src.avatar.talk import build_talk
            options = load_ha_options()
            avatar = build_avatar(config, credentials, output_dir / "content" / "avatar", options)
            talk = build_talk(config, credentials, output_dir / "content" / "avatar", options, cfg["ffmpeg"])
            render_videos(drafts, cfg, output_dir, now, avatar, rcfg, db_path,
                          sender.send_text if send else None, client=client, talk=talk)

    if drafts:
        path = save_drafts(drafts, output_dir, now, rate, rate_source)
        log.info("נשמרו %d טיוטות: %s", len(drafts), path)

    if send:
        title = ("🔗 <b>טיוטה למוצר שביקשת</b>" if requested
                 else f"🍳 <b>{len(drafts)} טיוטות של נועה להיום</b>")
        note = (f"\n🎬 הריל ירונדר מראש בלילה ({html.escape(str(rcfg['window']))}) אחרי ✅, או לפני הפרסום"
                if prerender else "")
        sender.send_text(f"{title}\nשער דולר: {rate:.3f} ({html.escape(rate_source)}){note}")
        for i, draft in enumerate(drafts, start=1):
            try:
                sender.send_draft(draft, i, len(drafts))
            except Exception as exc:  # טיוטה שלא נשלחה לא עוצרת את השאר, ולא נרשמת כפורסמה
                log.exception("שליחת טיוטה %s לטלגרם נכשלה", draft.product.id)
                failures.append(f"{draft.product.id}: שליחה לטלגרם נכשלה ({exc}), "
                                f"הטיוטה שמורה ב-{path.name}")
                continue
            # נרשם מיד אחרי השליחה, כדי שכשל באמצע לא ימחק את מה שכבר נשלח
            record_posts(db_path, [draft.product], now)
            if draft.slot_type == "wildcard":
                from src.content import blocks
                if blocks.is_blocks(draft.product):   # התור של הקוביות: הבא בעוד wildcard_every_days
                    blocks.mark_wildcard(db_path, now)
            send_approval(sender, db_path, draft, i, len(drafts), now, config, video_later=prerender)
        if failures:
            sender.send_text("❌ <b>טיוטות שנכשלו:</b>\n" + html.escape("\n".join(failures)[:3000]))
            from src.core.events import record_event
            for failure in failures:  # לדוח היומי
                record_event(db_path, "תוכן", failure)

    if not drafts and failures:
        raise ContentError("כל הטיוטות נכשלו: " + "; ".join(failures))
    return drafts
