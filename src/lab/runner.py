"""מעבדת התוכן: python main.py --lab [--products ID,ID] [--count 3] [--variants ...] [--no-talk] [--reuse]

השרשרת האמיתית (בחירה עם כל הסינונים, קופירייטר, עורך, קריינות (Maya), פתיחת נועה,
רינדור ובדיקה ויזואלית) לכל מוצר × וריאנט - בלי טלגרם, בלי פרסום ובלי ה-DB של הייצור:
- DB נפרד: output/lab/lab.db (עותק של ה-DB המקומי בפעם הראשונה, בשביל ה-cache של הסינונים).
  המוצרים נקראים מהאיתור האחרון ב-DB של הייצור - קריאה בלבד.
- פלט לכל ריצה: output/lab/<תאריך-שעה>/ - mp4 לכל מוצר × וריאנט, script.txt, frames.jpg,
  costs.txt ו-index.html (גלריה מקומית).
- --reuse: התסריט והקריינות מהריצה הקודמת של אותו מוצר, ורינדור בלבד (בלי Claude ובלי ElevenLabs).
- "כפתורי הסגנון" ב-lab.yaml (src/lab/style.py). תקרת עלות לריצה (cost_cap_usd): לפני כל שלב
  בתשלום בודקים מה הוצא + ההערכה; מעבר לתקרה - עוצרים ושואלים.
- feedback.md ב-output/lab/: ההערות על הריצות, לסבב התיקונים הבא.
- approved.md ב-output/lab/: החוקים המאושרים (src/lab/approved.py). כל סרטון נבדק מולם, והתוצאה
  (✅ / ❌) בראש הגלריה. ריצה עם ❌ לא "מוכנה".
- "נועה מדברת" פעילה תמיד (--no-talk לכבות): כל סרטון נפתח בקליפ מהספרייה לפי הרגש + lip-sync.
  קליפ שנכשל = הסרטון בלי פנים של נועה ומסומן ❌ - בלי fallback שקט לקליפ התגובה.
"""

from __future__ import annotations

import copy
import dataclasses
import json
import logging
import shutil
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from src.content.writer import HOOK_TYPES, Draft
from src.core.models import Product
from src.lab import report
from src.lab.style import ALL_VARIANTS, EXPERIMENT_VARIANTS, applied, cap_opening, layout_for, load_lab

log = logging.getLogger(__name__)

LABELS = {"video_first": "וידאו קודם", "img_parallax": "תמונות · parallax",
          "img_problem": "תמונות · בעיה ← פתרון", "img_details": "תמונות · תקריבים",
          "img_broll": "B-roll ← תמונות", "img_beat": "תמונות · על הביט + callout + sfx",
          "img_aivideo": "וידאו AI · תמונות",
          "talk": "נועה מדברת"}
BROLL_DIR = Path("output/lab/broll")   # <מוצר>/broll.json מ-scripts/broll_experiment.py
AIVIDEO_DIR = Path("output/lab/aivideo")   # <מוצר>/aivideo.json מ-scripts/aivideo_lab.py
VOICE_EST_PER_PRODUCT = 0.05     # ElevenLabs: כ-400 תווים (הערכה לתקרה)


class LabError(RuntimeError):
    pass


class BudgetStop(RuntimeError):
    pass


def console_ask(question: str) -> bool:
    """שאלה במסוף. בלי מסוף (ריצה ברקע) - לא ממשיכים."""
    if not sys.stdin or not sys.stdin.isatty():
        log.warning("%s - אין מסוף לשאלה, לא ממשיכים", question)
        return False
    try:
        return input(f"{question} [y/N] ").strip().lower() in ("y", "yes", "כן")
    except EOFError:
        return False


class Budget:
    """תקרת העלות של הריצה, מול מה שנרשם ביומן העלויות בפועל."""

    def __init__(self, cap: float, ledger, ask=console_ask):
        self.cap = self.base = float(cap)
        self.ledger, self.ask = ledger, ask

    def spent(self) -> float:
        return sum(usd for _, usd in self.ledger.totals.values())

    def need(self, estimate: float, what: str) -> None:
        spent = self.spent()
        if spent + estimate <= self.cap:
            return
        question = (f"תקרת העלות ${self.cap:g}: הוצאו ${spent:.2f}, ו{what} עוד כ-${estimate:.2f}. "
                    f"להמשיך?")
        if not self.ask(question):
            raise BudgetStop(question.replace("להמשיך?", "עצרנו."))
        self.cap = spent + estimate + self.base   # אושר: עוד תקרה אחת מעבר לנקודה הזו


@dataclass
class LabOptions:
    products: list[str] = field(default_factory=list)
    count: int | None = None
    variants: list[str] | None = None
    talk: bool = True        # פתיחת "נועה מדברת" בכל סרטון (False = --no-talk, מסומן ❌)
    reuse: bool = False
    talk_clips: dict = field(default_factory=dict)   # מוצר -> קליפ מהספרייה (--talk-clip), במקום בחירה לפי רגש


def parse_variants(text: str | None) -> list[str] | None:
    if not text:
        return None
    if text.strip() == "all":
        return list(ALL_VARIANTS)
    names = [v.strip() for v in text.split(",") if v.strip()]
    unknown = [v for v in names if v not in ALL_VARIANTS + EXPERIMENT_VARIANTS]
    if unknown:
        raise LabError(f"וריאנט לא מוכר: {', '.join(unknown)} "
                       f"(קיימים: all, {', '.join(ALL_VARIANTS + EXPERIMENT_VARIANTS)})")
    return names


def parse_talk_clips(text: str | None) -> dict:
    """--talk-clip: מוצר=קליפ מופרדים בפסיק (למשל 1005008248056658=problem_1). אין ברירת מחדל: בלי הדגל - בחירה לפי רגש."""
    clips = {}
    for part in (text or "").split(","):
        if not part.strip():
            continue
        product, sep, clip = part.partition("=")
        if not sep or not product.strip() or not clip.strip():
            raise LabError(f"--talk-clip: צריך מוצר=קליפ, התקבל '{part.strip()}'")
        clips[product.strip()] = clip.strip()
    return clips


def parse_products(text: str | None) -> list[str]:
    return [p.strip() for p in (text or "").split(",") if p.strip()]


# ---------- טיוטה <-> JSON (בשביל --reuse) ----------

def draft_state(draft: Draft) -> dict:
    state = {f.name: getattr(draft, f.name) for f in dataclasses.fields(Draft)
             if f.name not in ("product", "render_timings")}
    state["product"] = dataclasses.asdict(draft.product)
    return state


def draft_from_state(state: dict) -> Draft:
    state = dict(state)
    product = Product(**state.pop("product"))
    names = {f.name for f in dataclasses.fields(Draft)}
    return Draft(product=product, **{k: v for k, v in state.items() if k in names})


# ---------- תיקיות ו-DB ----------

def prepare_db(prod_db: Path, lab_db: Path) -> None:
    """ה-DB של המעבדה: עותק של ה-DB המקומי בפעם הראשונה (cache של סיווג קהל, וידאו ותמונות)."""
    if lab_db.exists() or not prod_db.exists():
        return
    lab_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(prod_db) as src, sqlite3.connect(lab_db) as dst:
        src.backup(dst)
    log.info("DB של המעבדה נוצר מעותק של %s", prod_db)


def ensure_feedback(root: Path) -> Path:
    path = root / "feedback.md"
    if not path.exists():
        root.mkdir(parents=True, exist_ok=True)
        path.write_text(report.FEEDBACK_TEMPLATE, encoding="utf-8")
    return path


def run_dirs(root: Path) -> list[Path]:
    """תיקיות הריצות, מהחדשה לישנה."""
    return sorted((d for d in root.iterdir() if d.is_dir() and d.name[:8].isdigit()),
                  key=lambda d: d.name, reverse=True) if root.exists() else []


def previous_product(root: Path, current: Path, product_id: str) -> Path | None:
    """התיקייה של המוצר בריצה הקודמת שיש בה תסריט וקריינות."""
    for run in run_dirs(root):
        folder = run / product_id
        if run != current and (folder / "draft.json").exists():
            return folder
    return None


def last_run_products(root: Path, current: Path) -> list[str]:
    for run in run_dirs(root):
        meta = run / "run.json"
        if run != current and meta.exists():
            return list(json.loads(meta.read_text(encoding="utf-8")).get("products") or [])
    return []


def tried_products(root: Path, current: Path) -> set[str]:
    """המוצרים שכבר רצו במעבדה (בכל הריצות הקודמות)."""
    tried: set[str] = set()
    for run in run_dirs(root):
        if run != current:
            tried |= {d.name for d in run.iterdir() if d.is_dir() and (d / "draft.json").exists()}
    return tried


def load_by_ids(prod_db: Path, ids: list[str]) -> list[Product]:
    """המוצרים לפי מזהה: מהאיתור האחרון, ואם לא שם - מטבלת המוצרים."""
    from src.core.storage import PRODUCT_FIELDS, load_latest_top
    latest = {p.id: p for p in load_latest_top(prod_db)}
    found = {i: latest[i] for i in ids if i in latest}
    missing = [i for i in ids if i not in found]
    if missing and prod_db.exists():
        cols = ", ".join(PRODUCT_FIELDS)
        with sqlite3.connect(prod_db) as conn:
            for pid in missing:
                row = conn.execute(f"SELECT {cols} FROM products WHERE id = ? LIMIT 1", (pid,)).fetchone()
                if row:
                    data = dict(zip(PRODUCT_FIELDS, row))
                    data["commission_verified"] = bool(data["commission_verified"])
                    data["video_url"] = data["video_url"] or ""
                    data["image_urls"] = json.loads(data["image_urls"] or "[]")
                    found[pid] = Product(**data)
    still = [i for i in ids if i not in found]
    if still:
        raise LabError(f"מוצרים שלא נמצאו ב-{prod_db}: {', '.join(still)}")
    return [found[i] for i in ids]


# ---------- בחירה ----------

def select_products(config: dict, cfg: dict, prod_db: Path, lab_db: Path, work: Path, client,
                    now: datetime, count: int, tried: set[str] | None = None) -> list[Product]:
    """כמו מחולל התוכן: עמלה מאומתת, וידאו / תמונות שמישים, התאמה לקהל - בלי cooldown.
    tried = מוצרים שכבר רצו במעבדה: לא נבחרים שוב, כל עוד נשארו מספיק מוצרים חדשים."""
    from src.content.runner import audience_selection, media_penalty, niche_rotation, video_bonus
    from src.content.selector import select_for_content
    from src.core.storage import load_latest_top
    products = [p for p in load_latest_top(prod_db) if p.commission_verified]
    if not products:
        raise LabError(f"אין מוצרים עם עמלה מאומתת באיתור האחרון ({prod_db})")
    selection: dict = {}
    if cfg["video_enabled"]:
        bonus = video_bonus(products, cfg, lab_db, work, set())
        penalty, dropped = media_penalty(products, cfg, lab_db, set(), bonus)
        products = [p for p in products if (p.source, p.id) not in dropped]
        for key, factor in penalty.items():
            bonus[key] = bonus.get(key, 1.0) * factor
        if bonus:
            selection["bonus"] = bonus
    exclude = {(p.source, p.id) for p in products if p.id in (tried or set())}
    if len(products) - len(exclude) < count:
        exclude = set()      # אין מספיק מוצרים חדשים - מותר לחזור על מוצר שכבר נבדק
    chosen = select_for_content(products, count, exclude, **niche_rotation(config, now), **selection)
    lab_config = {**config, "content": {**(config.get("content") or {}), "posts_per_day": count}}
    chosen, _ = audience_selection(products, lab_config, lab_db, client, now, exclude, selection, chosen)
    return chosen[:count]


# ---------- הריצה ----------

@dataclass
class Context:
    config: dict
    cfg: dict
    lab: dict
    run_dir: Path
    work: Path
    db: Path
    budget: Budget
    client: object = None
    vision: bool = True
    talk: object = None
    talk_on: bool = True
    talk_error: str = ""
    excluded: dict = field(default_factory=dict)   # מוצר -> {image_N: סיבה}: לא נכנסות לאף וריאנט
    hints: dict = field(default_factory=dict)      # מוצר -> {image_N: לוגו לחיתוך / scene / פרט}
    talk_lines: list = field(default_factory=list)
    talk_clips: dict = field(default_factory=dict)  # מוצר -> קליפ מהספרייה (LabOptions.talk_clips)


def run_lab(opts: LabOptions, config: dict, prod_db: Path, output_dir: Path, credentials: dict,
            now: datetime | None = None, ask=console_ask, client=None, voice=None, talk_maker=None,
            lab_file: str | Path = "lab.yaml") -> Path:
    """ריצת מעבדה אחת. מחזיר את הנתיב ל-index.html."""
    from src.content.fx import get_usd_to_ils
    from src.content.runner import CONTENT_DEFAULTS
    from src.finance.ledger import CostLedger, get_ledger, set_ledger

    lab = load_lab(lab_file)
    now = now or datetime.now()
    root = output_dir / "lab"
    run_dir = root / now.strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(run_dir / "lab.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.getLogger().addHandler(handler)
    lab_db = root / "lab.db"
    prepare_db(prod_db, lab_db)
    feedback = ensure_feedback(root)
    from src.lab.approved import ensure_approved
    ensure_approved(root)
    cfg = {**CONTENT_DEFAULTS, **(config.get("content") or {})}
    ledger = CostLedger(lab_db, (config.get("finance") or {}).get("prices"))
    previous = get_ledger()
    set_ledger(ledger)
    ctx = Context(config, cfg, lab, run_dir, root / "work", lab_db, Budget(lab["cost_cap_usd"], ledger, ask),
                  client, vision=not opts.reuse or bool(lab["reuse_vision"]), talk_on=bool(opts.talk),
                  talk_clips=dict(opts.talk_clips))
    rate, _ = get_usd_to_ils(float(cfg["usd_to_ils"]))
    items: list[dict] = []
    stopped = ""
    try:
        with applied(lab["style"]):
            items = _run(opts, ctx, prod_db, root, credentials, now, rate, voice, talk_maker)
    except BudgetStop as exc:
        stopped = str(exc)
        log.warning("%s", stopped)
    finally:
        set_ledger(previous)
        try:
            _write_reports(ctx, items, now, rate, feedback, stopped)
        finally:
            logging.getLogger().removeHandler(handler)
            handler.close()
    return run_dir / "index.html"


def _client(ctx: Context, credentials: dict):
    if ctx.client is None:
        key = credentials.get("anthropic_api_key", "")
        if not key:
            raise LabError("חסר NOA_ANTHROPIC_KEY ב-.env")
        from src.content.writer import make_client
        ctx.client = make_client(key)
    return ctx.client


def _run(opts: LabOptions, ctx: Context, prod_db: Path, root: Path, credentials: dict, now: datetime,
         rate: float, voice, talk_maker) -> list[dict]:
    lab, cfg = ctx.lab, ctx.cfg
    variants = opts.variants or list(lab["variants"])
    count = int(opts.count or lab["count"])
    ids = opts.products or (last_run_products(root, ctx.run_dir) if opts.reuse else [])
    if opts.reuse and not ids:
        raise LabError("--reuse: אין ריצה קודמת עם מוצרים (או לתת --products)")
    reused = {i: previous_product(root, ctx.run_dir, i) for i in ids} if opts.reuse else {}
    fresh = (len(ids) or count) - sum(1 for v in reused.values() if v)
    talk_n = (len(ids) or count) if opts.talk else 0     # קליפ אחד לכל מוצר, משותף לכל הווריאנטים
    est = lab["estimates"]
    videos = (len(ids) or count) * len(variants)
    veo = (0.0 if lab["talk"].get("source", "library") == "library"
           else float(lab["talk"]["veo_seconds"]) * float(lab["talk"]["veo_per_second"]))
    ctx.budget.need(fresh * (float(est["claude_per_product"]) + VOICE_EST_PER_PRODUCT)
                    + (videos * float(est["vision_per_video"]) * 2 if ctx.vision else 0)   # x2: רינדור חוזר
                    + talk_n * (veo + 3.5 * float(lab["talk"]["lipsync_per_second"])),
                    "הריצה כולה (הערכה מראש)")

    if ids:
        products = load_by_ids(prod_db, ids)
    else:
        ctx.budget.need(0.05, "הבחירה (סיווג קהל)")
        products = select_products(ctx.config, cfg, prod_db, ctx.db, ctx.work, _client(ctx, credentials), now,
                                   count, tried_products(root, ctx.run_dir))
        if not products:
            raise LabError("אף מוצר לא עבר את הסינונים")
    log.info("מעבדה: %s · וריאנטים: %s · נועה מדברת: %d", ", ".join(p.id for p in products),
             ", ".join(variants), talk_n)
    (ctx.run_dir / "run.json").write_text(json.dumps(
        {"products": [p.id for p in products], "variants": variants, "talk": talk_n, "reuse": opts.reuse,
         "style": lab["style"]}, ensure_ascii=False, indent=2), encoding="utf-8")

    drafts = _write_all(products, ctx, credentials, now, rate, voice, reused)
    if ctx.talk_on and drafts:
        from src.lab.talk import LibraryTalk, TalkError, TalkMaker
        try:
            if talk_maker:
                ctx.talk = talk_maker
            elif lab["talk"].get("source", "library") == "library":   # הספרייה של הייצור, לפי רגש
                ctx.talk = LibraryTalk(credentials.get("fal_key", ""), lab["talk"], ctx.work / "talk", cfg["ffmpeg"])
            else:                                                       # veo: קליפ Veo חדש לריצה
                ctx.talk = TalkMaker(credentials.get("fal_key", ""), lab["talk"], ctx.work / "talk",
                                     ffmpeg=cfg["ffmpeg"])
        except TalkError as exc:
            log.error("נועה מדברת לא זמינה: %s", exc)
            ctx.talk_error = str(exc)
    from src.content.video import pick_music
    tracks = pick_music(Path(cfg["music_dir"]) if cfg.get("music_dir") else None, videos or 1, now) or [None]
    items, n = [], 0
    for product, draft, note in drafts:
        item = {"product": product, "draft": draft, "note": note, "videos": []}
        items.append(item)
        if draft is None:
            continue
        pdir = ctx.run_dir / product.id
        talk = product_talk(draft, ctx) if ctx.talk_on else None
        item["talk"] = talk
        for variant in variants:
            track = tracks[n % len(tracks)]
            offset = float(((now.toordinal() + n) * 7) % 20)
            n += 1
            item["videos"].append(render_variant(draft, variant, pdir, ctx, track, offset, talk=talk))
    return items


def _write_all(products: list[Product], ctx: Context, credentials: dict, now: datetime, rate: float,
               voice, reused: dict) -> list[tuple[Product, Draft | None, str]]:
    """תסריט + קריינות לכל מוצר (או מהריצה הקודמת עם --reuse)."""
    from src.content import editor
    from src.content.runner import _build_voice, _phrases_in, load_prompt, structures_for_day
    from src.content.writer import write_draft
    cfg, lab = ctx.cfg, ctx.lab
    out: list[tuple[Product, Draft | None, str]] = []
    structures = structures_for_day(len(products), list(cfg["post_structures"]), now)
    used_today: list[str] = []
    system_prompt = editor_cfg = editor_prompt = None
    for product, structure in zip(products, structures):
        pdir = ctx.run_dir / product.id
        pdir.mkdir(parents=True, exist_ok=True)
        note = (f"{product.orders} הזמנות · עמלה {product.commission_rate or 0:g}% · "
                f"{'יש סרטון' if product.video_url else 'בלי סרטון'}")
        source = reused.get(product.id)
        if source:
            draft = _reuse(source, pdir)
            note += f" · תסריט וקריינות מ-{source.parent.name}"
            if not draft.voice_path and draft.voiceover:   # בריצה הקודמת הקריינות נכשלה: רק היא
                if voice is None:
                    profile = cfg["voice_profile"]
                    voice = _build_voice(ctx.config, credentials,
                                         profile) or False
                if voice:
                    draft.warnings = [w for w in draft.warnings if "קריינות" not in w]
                    _synthesize(draft, voice, pdir, ctx)
                    (pdir / "draft.json").write_text(json.dumps(draft_state(draft), ensure_ascii=False,
                                                                indent=2), encoding="utf-8")
                    note += " (קריינות חדשה)"
            (pdir / "script.txt").write_text(report.script_text(draft, source.parent.name), encoding="utf-8")
            out.append((product, draft, note))
            continue
        try:
            client = _client(ctx, credentials)
            if system_prompt is None:
                system_prompt = load_prompt(cfg["prompt_file"])
                editor_cfg = editor.editor_settings(cfg)
                editor_prompt = load_prompt(editor_cfg["prompt_file"]) if editor_cfg["enabled"] else ""
            ctx.budget.need(float(lab["estimates"]["claude_per_product"]), f"התסריט ל-{product.id}")
            draft = write_draft(client, product, rate, system_prompt, cfg, structure, used_today)
            if editor_cfg["enabled"]:
                draft = editor.edit(client, draft, rate, system_prompt, cfg, structure, used_today, editor_prompt)
            used_today += [p for p in _phrases_in(draft, cfg["limited_phrases"]) if p not in used_today]
        except BudgetStop:
            raise
        except Exception as exc:   # מוצר אחד שנכשל לא עוצר את השאר
            log.exception("התסריט נכשל ל-%s", product.id)
            out.append((product, None, f"{note} · התסריט נכשל: {str(exc)[:200]}"))
            continue
        if voice is None:
            profile = cfg["voice_profile"]
            voice = _build_voice(ctx.config, credentials, profile) or False
        if voice and draft.voiceover:
            _synthesize(draft, voice, pdir, ctx)
        elif not voice:
            draft.warnings.append("בלי קריינות (אין מפתח ElevenLabs או שהקריינות כבויה)")
        (pdir / "draft.json").write_text(json.dumps(draft_state(draft), ensure_ascii=False, indent=2),
                                         encoding="utf-8")
        (pdir / "script.txt").write_text(report.script_text(draft), encoding="utf-8")
        out.append((product, draft, note))
    return out


def _synthesize(draft: Draft, voice, pdir: Path, ctx: Context) -> None:
    from src.finance.ledger import track_elevenlabs
    from src.voice import VoiceError
    price = float(ctx.budget.ledger.prices["elevenlabs_per_1k_chars"])
    ctx.budget.need(len(draft.voiceover) / 1000 * price, f"הקריינות ל-{draft.product.id}")
    try:
        result = voice.synthesize(draft.voiceover, pdir / "voice.mp3")
        result.save_words()
        track_elevenlabs(result.characters, f"{draft.product.id} (lab)")
        draft.voice_path, draft.voice_seconds = str(result.audio_path), result.duration
    except (VoiceError, OSError) as exc:
        log.warning("הקריינות נכשלה ל-%s: %s", draft.product.id, exc)
        draft.warnings.append(f"הקריינות נכשלה: {exc}")


def _reuse(source: Path, pdir: Path) -> Draft:
    """הטיוטה והקריינות מהריצה הקודמת, מועתקות לתיקיית הריצה הנוכחית."""
    draft = draft_from_state(json.loads((source / "draft.json").read_text(encoding="utf-8")))
    shutil.copy2(source / "draft.json", pdir / "draft.json")
    for name in ("voice.mp3", "voice.words.json"):
        if (source / name).exists():
            shutil.copy2(source / name, pdir / name)
    voice = pdir / "voice.mp3"
    draft.voice_path = str(voice) if voice.exists() else ""
    draft.video_path, draft.visual_qa = "", {}
    return draft


def render_variant(draft: Draft, variant: str, pdir: Path, ctx: Context, track=None, offset: float = 0.0,
                   talk: dict | None = None) -> dict:
    """ריל אחד (מוצר × וריאנט) + בדיקה ויזואלית + frames.jpg + החוקים המאושרים. כשל = רשומה עם
    error, בלי לעצור. talk = הפתיחה של "נועה מדברת" למוצר (product_talk); נכשלה = בלי פנים של נועה."""
    from src.content import reel_qa, video_check
    from src.content.render import RENDER_DEFAULTS
    from src.content.runner import image_params, vet_product_images, visual_qa
    from src.content.video import VideoError, find_tool, render_reel
    from src.lab import approved
    from src.voice.base import load_words
    cfg = ctx.cfg
    label = LABELS[variant]
    result = {"variant": variant, "label": label}
    d = copy.copy(draft)
    d.warnings, d.visual_qa = list(draft.warnings), {}
    if variant == "video_first":
        vcfg = {**video_check.CHECK_DEFAULTS, **(cfg.get("video_check") or {})}
        check = (video_check.check_product(d.product, ctx.db, vcfg, ctx.work / "content" / "video_cache",
                                           cfg["ffmpeg"]) if d.product.video_url else None)
        if not (check and check.usable(float(vcfg["min_usable_seconds"]))):
            reason = "אין למוצר סרטון" if not d.product.video_url else (
                f"הסרטון לא שמיש: {check.reason}" if check and check.reason else "מעט וידאו שמיש")
            return {**result, "error": f"דולג - {reason}"}
        d.template, d.template_variant = "video_first", ""
        video = {"video_ranges": check.ranges, "video_file": Path(check.path) if check.path else None}
    else:
        vcfg = {**video_check.CHECK_DEFAULTS, **(cfg.get("video_check") or {})}
        d.template, d.template_variant = "images", variant
        video = {"use_video": False}
        if variant == "img_broll":
            clips, note = broll_clips(d.product.id)
            if not clips:
                return {**result, "error": f"דולג - {note}"}
            video["broll"] = clips
            result["broll"] = note
        if variant == "img_aivideo":
            clips, note = aivideo_clips(d.product.id)
            if not clips:
                return {**result, "error": f"דולג - {note}"}
            video["broll"] = clips
            result["broll"] = note
        if variant == "img_beat":
            from src.lab import beat
            if not track:
                return {**result, "error": "דולג - img_beat צריך שיר רקע"}
            video["beats"] = beat.beats(Path(track), offset, float(d.voice_seconds or 0) + 4.0, cfg["ffmpeg"])
            if not video["beats"]:
                return {**result, "error": "דולג - לא נמצא ביט בשיר"}
            result["beat"] = f"{len(video['beats'])} ביטים, {60 / (video['beats'][1] - video['beats'][0]):.0f} BPM"
    video.update(image_params(d, cfg, ctx.db, vcfg))
    voice = Path(d.voice_path) if d.voice_path and Path(d.voice_path).exists() else None
    words = load_words(voice) if voice else []
    # פתיחה: רק "נועה מדברת". אין קליפ מדבר תקין = בלי פנים של נועה (לא קליפ התגובה)
    intro = cap_opening(dict(talk["intro"]), ctx.lab["style"]) if talk and talk.get("ok") else {}
    if talk:
        result["talk"] = talk["line"]
    rcfg = {**RENDER_DEFAULTS, **(cfg.get("render") or {})}
    kwargs = dict(preset=rcfg["preset"], threads=int(rcfg["threads"]), music=track, music_offset=offset,
                  voice=voice, voice_seconds=d.voice_seconds, words=words,
                  captions=bool(cfg.get("word_captions", True)), layout=layout_for(ctx.lab["style"]),
                  **video, **intro)
    if ctx.vision:
        if d.product.id not in ctx.excluded:
            ctx.budget.need(float(ctx.lab["estimates"]["vision_per_video"]), f"בדיקת התמונות של {d.product.id}")
            ctx.excluded[d.product.id] = vet_product_images(d, cfg, ctx.client,
                                                            ctx.hints.setdefault(d.product.id, {}), ctx.db)
        if ctx.excluded[d.product.id]:
            kwargs["exclude_images"] = sorted(ctx.excluded[d.product.id])
        if ctx.hints.get(d.product.id):
            kwargs["image_hints"] = ctx.hints[d.product.id]
    out = pdir / f"{variant}.mp4"
    manifest: dict = {}
    timings: dict = {}
    try:
        render_reel(d, out, Path(cfg["font_file"]), cfg["ffmpeg"], timings=timings, manifest=manifest, **kwargs)
    except (VideoError, OSError) as exc:
        log.warning("רינדור %s / %s נכשל: %s", d.product.id, variant, exc)
        return {**result, "error": f"הרינדור נכשל: {str(exc)[:200]}"}
    if variant == "img_beat":
        from src.lab import beat
        sfx = beat.ensure_sfx(ffmpeg=cfg["ffmpeg"])
        whoosh, pop = beat.sfx_times(manifest.get("shots") or [])
        mixed = beat.mix_sfx(out, out.with_name(f"{out.stem}.sfx.mp4"), whoosh, pop, sfx, cfg["ffmpeg"])
        mixed.replace(out)
        result["sfx"] = f"{len(whoosh)} whoosh, {len(pop)} pop (CC0, נוצרו ב-ffmpeg: output/lab/sfx/LICENSE.txt)"
        if not pop:
            result["sfx"] += " · בלי callout: אין פרט מה-vision"
    qa_cfg = cfg
    if ctx.vision:
        # עד 3 קריאות vision: הבדיקה + שני רינדורים חוזרים אחרי הוצאת תמונות
        ctx.budget.need(3 * float(ctx.lab["estimates"]["vision_per_video"]), f"בדיקת ה-vision ל-{d.product.id}")
    else:
        qa_cfg = {**cfg, "visual_qa": {**(cfg.get("visual_qa") or {}), "vision": False}}
    visual_qa(d, out, manifest, kwargs, qa_cfg, ctx.work, ctx.client)
    for row in d.visual_qa.get("removed_images") or []:   # מה שהוצא כאן לא נכנס לווריאנטים הבאים
        ctx.excluded.setdefault(d.product.id, {})[row["image"]] = row["issue"]
    qa = reel_qa.qa_line(d.visual_qa)
    talk_check = None
    if talk:
        talk_check = {**(talk.get("info") or {}), "ok": bool(talk.get("ok")), "error": talk.get("error", ""),
                      "text": talk.get("text", ""), "emotion": talk.get("emotion", "")}
    rules = approved.check_video(manifest, d.visual_qa, talk_check, words, Path(cfg["font_file"]),
                                 talk_on=ctx.talk_on)
    frames = report.frames_sheet(out, pdir / f"{variant}_frames.jpg", d.visual_qa, find_tool(cfg["ffmpeg"]),
                                 Path(cfg["font_file"]), f"{d.short_name or d.product.id} · {label}")
    if kwargs.get("exclude_images"):
        result["excluded"] = {k: ctx.excluded.get(d.product.id, {}).get(k, "") for k in kwargs["exclude_images"]}
    result.update({"music": str(track) if track else "", "music_offset": offset,
                   "callouts": [s["start"] for s in manifest.get("shots") or [] if s.get("callout")]})
    final = {**result, "file": f"{pdir.name}/{out.name}", "frames": f"{pdir.name}/{frames.name}" if frames else "",
             "qa": d.visual_qa, "qa_line": qa, "seconds": float(manifest.get("duration") or 0),
             "render_seconds": timings.get("total", 0), "rules": rules}
    # לגלריות של ניסויים (scripts/greenscreen_lab.py): הרשומה של הסרטון ליד הקובץ
    import json as _json
    (pdir / f"{variant}.json").write_text(_json.dumps({k: v for k, v in final.items() if k != "qa"},
                                                      ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    return final


def broll_clips(product_id: str, root: Path | None = None) -> tuple[list[dict], str]:
    """קליפי ה-B-roll של המוצר (broll.json). קודם מה שעבר את בדיקת ה-vision; אין כאלה = הקליפים שנכשלו,
    עם הערה מפורשת ("לא עבר vision") - לתצוגה בלבד. ([], סיבה) = אין קליפים."""
    folder = (root or BROLL_DIR) / product_id
    try:
        data = json.loads((folder / "broll.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], "אין B-roll למוצר (scripts/broll_experiment.py)"
    rows = [c for c in data.get("clips") or [] if (folder / c["file"]).exists()]
    approved = [c for c in rows if c.get("approved")]
    use = approved or [c for c in rows if c.get("preview", True)]   # preview: false = לא מוצג גם כתצוגה
    clips = [{"file": str(folder / c["file"]), "start": float(c.get("start", 0.0)),
              "seconds": float(c.get("seconds", 2.0))} for c in use]
    if not clips:
        return [], "אין קליפי B-roll"
    names = ", ".join(c["name"] for c in use)
    if approved:
        return clips, f"✅ B-roll: {names} (עבר vision מול תמונת המקור)"
    problems = "; ".join(p for c in use for p in (c.get("problems") or [])[:1])
    return clips, f"❌ B-roll לא עבר vision - לתצוגה בלבד: {names}" + (f" ({problems})" if problems else "")


def aivideo_clips(product_id: str, root: Path | None = None) -> tuple[list[dict], str]:
    """קליפ ה-AI של המוצר לווריאנט img_aivideo (aivideo.json): רק מה שעבר את שער הנאמנות (vision + פיקסלים).
    בלי תצוגה של קליפ שנכשל: קליפ שמשנה את המוצר לא נכנס לריל, גם לא במעבדה. ([], סיבה) = אין."""
    folder = (root or AIVIDEO_DIR) / product_id
    try:
        data = json.loads((folder / "aivideo.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], "אין וידאו AI למוצר (scripts/aivideo_lab.py)"
    use = [c for c in data.get("clips") or [] if c.get("approved") and (folder / c["file"]).exists()]
    if not use:
        return [], "אף קליפ AI לא עבר את שער הנאמנות"
    clips = [{"file": str(folder / c["file"]), "start": float(c.get("start", 0.3)),
              "seconds": float(c.get("seconds", 2.5))} for c in use[:1]]
    return clips, f"✅ וידאו AI: {use[0]['name']} (עבר את שער הנאמנות מול תמונת המקור)"


def product_talk(d: Draft, ctx: Context) -> dict:
    """קליפ "נועה מדברת" אחד למוצר (משותף לכל הווריאנטים, אותו hook = מה-cache).
    {"ok", "intro", "line", "error", "text", "emotion", "info"}. נכשל = ok False והסיבה - בלי fallback."""
    from src.lab.talk import TalkError
    from src.voice.base import load_words
    fail = {"ok": False, "intro": {}, "text": "", "emotion": "", "info": {}}
    talk = ctx.talk
    if talk is None:
        error = "נועה מדברת לא זמינה" + (f": {ctx.talk_error}" if ctx.talk_error else " (חסר FAL_KEY או ספרייה)")
        return {**fail, "error": error, "line": "❌ " + error}
    voice = Path(d.voice_path) if d.voice_path and Path(d.voice_path).exists() else None
    words = load_words(voice) if voice else []
    if not voice or not words:
        return {**fail, "error": "אין קריינות עם תזמון", "line": "❌ נועה מדברת: אין קריינות עם תזמון"}
    clip_name = ctx.talk_clips.get(d.product.id, "")
    try:
        estimate = talk.estimate(words, voice, clip_name)
    except TalkError as exc:
        return {**fail, "error": str(exc)[:200], "line": f"❌ נועה מדברת: {str(exc)[:200]}"}
    if estimate and talk.made >= int(ctx.lab["talk"]["max_clips"]) and not ctx.budget.ask(
            f"כבר נוצרו {talk.made} קליפים של נועה מדברת בריצה (max_clips). ליצור עוד אחד (~${estimate:.2f})?"):
        return {**fail, "error": "מעבר ל-max_clips בלי אישור", "line": "❌ נועה מדברת: מעבר ל-max_clips"}
    if estimate:
        ctx.budget.need(estimate, f"קליפ נועה מדברת ל-{d.product.id}")
    try:
        clip = talk.clip(words, voice, ctx.work / "talk" / d.product.id, d.hook_type, clip_name)
    except TalkError as exc:
        log.warning("נועה מדברת נכשלה ל-%s: %s", d.product.id, exc)
        return {**fail, "error": f"הקליפ המדבר נכשל: {str(exc)[:200]}",
                "line": f"❌ נועה מדברת נכשלה: {str(exc)[:200]}"}
    if clip is None:
        return {**fail, "error": "אין משפט פתיחה קצר מספיק בקריינות",
                "line": "❌ נועה מדברת: אין משפט פתיחה קצר מספיק"}
    cost = "מה-cache, $0" if not clip.cost_usd else f"${clip.cost_usd:.2f}"
    info = clip.info or {}
    sync = info.get("sync")
    tries = [t for t in info.get("sync_tries") or [] if t is not None]
    sync_text = ("סנכרון פה-קול: לא נמדד" if sync is None else f"סנכרון פה-קול {sync:.2f} (מידע בלבד)"
                 + (f" (ניסיונות: {', '.join(f'{t:.2f}' for t in tries)})" if len(tries) > 1 else ""))
    line = (f"נועה אומרת: \"{clip.text}\"" + (f" · רגש: {clip.emotion}" if clip.emotion else "")
            + f" · {cost} · {sync_text}" + (f" · {clip.identity}" if clip.identity else ""))
    ctx.talk_lines.append(f"{d.product.id}: \"{clip.text}\" · {clip.seconds:.2f}s · {cost} · {sync_text}")
    return {"ok": True, "intro": clip.intro(float(ctx.lab["talk"]["crossfade"])), "line": line, "error": "",
            "text": clip.text, "emotion": clip.emotion, "info": dict(clip.info or {})}


def _write_reports(ctx: Context, items: list[dict], now: datetime, rate: float, feedback: Path,
                   stopped: str) -> None:
    ledger = ctx.budget.ledger
    (ctx.run_dir / "costs.txt").write_text(
        report.costs_text(ledger.totals, rate, ctx.talk_lines, ctx.budget.base)
        + (f"\n⛔ {stopped}\n" if stopped else ""), encoding="utf-8")
    products = []
    for item in items:
        draft, product = item["draft"], item["product"]
        data = draft.to_dict() if draft else {"id": product.id, "title": product.title, "short_name": "",
                                              "price_ils": "", "voiceover": "", "reel_caption": "",
                                              "editor_score": None, "editor_reason": ""}
        hooks = [{"label": label, "text": o.get("text", ""), "type": HOOK_TYPES.get(o.get("type", ""), ""),
                  "chosen": draft.hook_choice == label}
                 for label, o in zip("AB", draft.hook_options)] if draft else []
        products.append({"draft": data, "hooks": hooks, "dir": product.id, "note": item["note"],
                         "videos": item["videos"], "talk": (item.get("talk") or {}).get("line", "")})
    from src.lab.approved import all_ok
    made = sum(1 for p in products for v in p["videos"] if v.get("file"))
    failed = sum(1 for p in products for v in p["videos"] if v.get("file") and not all_ok(v.get("rules") or []))
    # רינדור שנכשל = לא מוכן. "דולג" (למשל אין למוצר סרטון ל"וידאו קודם") - לא כשל
    errors = sum(1 for p in products for v in p["videos"]
                 if not v.get("file") and not str(v.get("error", "")).startswith("דולג"))
    spent = ctx.budget.spent()
    ready = made > 0 and not failed and not errors and not stopped
    verdict = "✅ כל החוקים המאושרים עברו" if ready else (f"❌ לא מוכן: {failed} סרטונים עם ❌"
                                                         + (f", {errors} נכשלו" if errors else ""))
    summary = (f"{verdict} · {len(products)} מוצרים · {made} סרטונים · ${spent:.2f} (₪{spent * rate:.2f})"
               + (f" · ⛔ {stopped}" if stopped else ""))
    meta_path = ctx.run_dir / "run.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}
    meta.update({"ready": ready, "failed_videos": failed, "spent_usd": round(spent, 4)})
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    run = {"stamp": ctx.run_dir.name, "summary": summary, "feedback": str(feedback), "products": products,
           "ready": ready}
    (ctx.run_dir / "index.html").write_text(report.index_html(run), encoding="utf-8")
    log.info("מעבדה: %s", summary)
