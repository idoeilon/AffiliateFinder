"""ביצועי רינדור על ה-Pi: מדידה לכל שלב, הגדרות ffmpeg, רינדור מראש בלילה והתראות.

- מדידה: לכל ריל נמדד הזמן של כל שלב (קריינות, פתיחה עם נועה, הורדת חומרים, סצנות, חיבור).
  נכתב ללוג, ונשמר ב-state (render_last) כדי להופיע ב-/status.
- render_preset / render_threads: הגדרות libx264. ברירת המחדל (veryfast, 0) = כמו קודם.
- רינדור מראש (prerender, כבוי כברירת מחדל, ורק ב-publish_mode=auto): הטיוטה נשלחת בלי ריל (טקסטים בלבד),
  ובחלון הלילה (02:00-05:00) מרונדרות טיוטות שאושרו ועוד אין להן ריל. כך בזמן הסלוט רק
  מפרסמים. טיוטה שהגיע הסלוט שלה לפני הלילה - מרונדרת רגע לפני הפרסום.
- התראות (render_alerts, כבוי כברירת מחדל): רינדור שנכשל או שלקח יותר מ-alert_minutes.
"""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

RENDER_DEFAULTS = {
    "preset": "veryfast",      # libx264: ultrafast / superfast / veryfast / faster / fast / medium
    "threads": 0,              # 0 = ברירת המחדל של ffmpeg (כל הליבות)
    "prerender": False,        # רינדור מראש בלילה לטיוטות שאושרו
    "window": "02:00-05:00",   # חלון הרינדור מראש (שעון מקומי)
    "alerts": False,           # התראה בטלגרם על רינדור שנכשל / איטי
    "alert_minutes": 10,
    "lead_minutes": 90,        # טיוטה בתור בלי ריל: הרינדור (ברקע) מתחיל כך וכך דקות לפני הסלוט
}
PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium")
STATE_KEY = "render_last"
STAGES = (("voice", "קריינות"), ("avatar", "נועה"), ("media", "הורדה"), ("scenes", "סצנות"),
          ("final", "חיבור"), ("total", "רינדור"))

_LOCK = threading.Lock()   # רינדור אחד בכל פעם (לילה / לפני פרסום) - ה-Pi לא יעמוד בשניים
_FAILED: dict[int, str] = {}   # טיוטה -> היום שבו הרינדור שלה נכשל (לא מנסים שוב באותו לילה)


def render_settings(config: dict, options: dict | None = None) -> dict:
    """content.render מ-settings.yaml; options של ה-add-on דורסים."""
    cfg = {**RENDER_DEFAULTS, **(((config or {}).get("content") or {}).get("render") or {})}
    options = options or {}
    if str(options.get("render_preset") or "").strip():
        cfg["preset"] = str(options["render_preset"]).strip()
    if options.get("render_threads") not in (None, ""):
        cfg["threads"] = int(options["render_threads"])
    for key, option in (("prerender", "prerender_enabled"), ("alerts", "render_alerts_enabled")):
        if options.get(option) is not None:
            cfg[key] = bool(options[option])
    if cfg["preset"] not in PRESETS:
        log.warning("render_preset לא מוכר (%s) - veryfast", cfg["preset"])
        cfg["preset"] = "veryfast"
    cfg["threads"] = max(0, int(cfg["threads"] or 0))
    return cfg


def prerender_active(rcfg: dict, mode: str) -> bool:
    """רינדור מראש פועל רק במצב auto. ב-approve הטיוטה מרונדרת לפני שהיא נשלחת לאישור
    (כדי שרואים את הריל לפני ✅), כמו בלי הפיצ'ר."""
    return bool(rcfg.get("prerender")) and str(mode or "").strip().lower() == "auto"


def in_window(now: datetime, window: str) -> bool:
    """האם השעה בחלון "HH:MM-HH:MM" (כולל חלון שחוצה חצות)."""
    start, _, end = str(window).partition("-")
    minutes = now.hour * 60 + now.minute

    def parse(text: str) -> int:
        h, m = text.strip().split(":")
        return int(h) * 60 + int(m)

    a, b = parse(start), parse(end)
    return a <= minutes < b if a <= b else (minutes >= a or minutes < b)


# ---------- מדידה ----------

def timings_text(timings: dict) -> str:
    return " · ".join(f"{label} {timings[key]:.0f}s" for key, label in STAGES if key in timings)


def record_timings(db_path: Path | None, product_id: str, timings: dict, at: datetime) -> None:
    log.info("זמני רינדור %s: %s", product_id, timings_text(timings))
    if not db_path:
        return
    from src.core.events import set_state
    try:
        set_state(db_path, STATE_KEY, json.dumps({"product_id": product_id, "at": at.isoformat(timespec="minutes"),
                                                  "timings": timings}, ensure_ascii=False))
    except Exception as exc:
        log.warning("שמירת זמני הרינדור נכשלה: %s", type(exc).__name__)


def last_render_line(db_path: Path) -> str:
    """שורה ל-/status: הרינדור האחרון. ריק כשעוד לא היה."""
    from src.core.events import get_state
    try:
        data = json.loads(get_state(db_path, STATE_KEY) or "{}")
    except (ValueError, Exception):
        return ""
    if not data.get("timings"):
        return ""
    at = str(data.get("at", ""))[11:16] or "-"
    return f"🎬 רינדור אחרון ({at}): {timings_text(data['timings'])}"


def check_render(timings: dict | None, error: str, product_id: str, rcfg: dict,
                 alert: Callable[[str], None] | None, db_path: Path | None, at: datetime) -> None:
    """התראה על רינדור שנכשל או שלקח יותר מ-alert_minutes (רק כש-alerts דלוק)."""
    if not rcfg.get("alerts"):
        return
    limit = float(rcfg["alert_minutes"]) * 60
    total = float((timings or {}).get("total") or 0)
    if error:
        text = f"⚠️ <b>רינדור נכשל</b> · {product_id}\n{error[:300]}"
    elif total > limit:
        text = (f"🐢 <b>רינדור איטי</b> · {product_id}: {total / 60:.1f} דקות (סף {rcfg['alert_minutes']})\n"
                f"{timings_text(timings or {})}")
    else:
        return
    if db_path:
        from src.core.events import record_event
        record_event(db_path, "רינדור", text.replace("<b>", "").replace("</b>", ""), at=at,
                     level="error" if error else "warning")
    if alert:
        try:
            alert(text)
        except Exception as exc:
            log.warning("התראת רינדור לא נשלחה: %s", type(exc).__name__)


# ---------- רינדור מראש ----------

def draft_from_data(data: dict):
    """בונה Draft מהנתונים שנשמרו בטבלת drafts (לרינדור מאוחר)."""
    from src.content.writer import Draft
    from src.core.models import Product
    product = Product(source=data.get("source", ""), id=str(data.get("id", "")),
                      title=data.get("title", ""), price=data.get("price_usd"),
                      orders=int(data.get("orders") or 0), image_url=data.get("image_url", ""),
                      category=data.get("category", ""), positive_rate=data.get("positive_rate"),
                      affiliate_url=data.get("affiliate_url", ""),
                      video_url=data.get("video_url", ""), image_urls=list(data.get("image_urls") or []))
    return Draft(product=product, price_ils=int(data.get("price_ils") or 0),
                 facebook_post=data.get("facebook_post", ""),
                 instagram_caption=data.get("instagram_caption", ""),
                 reel_script=data.get("reel_script", ""), reel_caption=data.get("reel_caption", ""),
                 short_name=data.get("short_name", ""), scenes=list(data.get("reel_scenes") or []),
                 voiceover=data.get("voiceover", ""), voice_path=data.get("voice_path", ""),
                 voice_seconds=float(data.get("voice_seconds") or 0.0),
                 template_variant=data.get("template_variant", ""), noa_opening=data.get("noa_opening", ""))


def needs_video(row: dict) -> bool:
    path = row.get("video_path") or ""
    return not path or not Path(path).exists()


def render_row(row: dict, render: Callable, db_path: Path) -> dict:
    """מרנדר את הריל של טיוטה ששמורה ב-DB ומעדכן אותה. מחזיר את השורה המעודכנת.

    render(draft) -> נתיב הסרטון או "" (הפונקציה של runner, עם המדידה וההתראות)."""
    from src.publish import queue
    with _LOCK:
        fresh = queue.get_draft(db_path, row["id"]) or row
        if not needs_video(fresh):
            return fresh   # כבר רונדר (בלילה / בניסיון קודם)
        draft = draft_from_data(json.loads(fresh.get("data") or "{}"))
        path = render(draft)
        if path:
            queue.set_video(db_path, fresh["id"], path, draft.music_track, draft.visual_qa,
                            draft.template, draft.template_variant, draft.noa_opening)
        return queue.get_draft(db_path, fresh["id"]) or fresh


class RerenderError(RuntimeError):
    pass


def render_without_noa(row: dict, render: Callable, db_path: Path) -> dict:
    """"🔇 בלי נועה": אותה טיוטה, אותה קריינות (הקובץ השמור), בלי פתיחה של נועה. מחזיר את השורה
    המעודכנת (ריל חדש, data.no_noa). render(draft) -> נתיב או "" (render_one עם noa=False).
    RerenderError = לא רונדר (אין קריינות שמורה / הרינדור נכשל) - הריל הקודם נשאר."""
    from src.publish import queue
    with _LOCK:
        fresh = queue.get_draft(db_path, row["id"]) or row
        draft = draft_from_data(json.loads(fresh.get("data") or "{}"))
        if not draft.voice_path or not Path(draft.voice_path).exists():
            # בלי הקובץ אין "אותה קריינות" - לא מייצרים קריינות חדשה בשקט
            raise RerenderError("קובץ הקריינות של הטיוטה לא נמצא")
        path = render(draft)
        if not path:
            raise RerenderError("הרינדור נכשל")
        queue.set_video(db_path, fresh["id"], path, draft.music_track, draft.visual_qa,
                        draft.template, draft.template_variant, draft.noa_opening)
        queue.update_data(db_path, fresh["id"], no_noa=True)
        return queue.get_draft(db_path, fresh["id"]) or fresh


def render_queued(db_path: Path, render: Callable, today: str = "", limit: int = 3) -> int:
    """בחלון הלילה: טיוטות שאושרו (בתור) ועוד אין להן ריל, לפי סדר הסלוטים.
    טיוטה שנכשלה לא מנוסה שוב באותו לילה (תנוסה שוב רגע לפני הפרסום)."""
    from src.publish import queue
    done = 0
    for row in queue.queued(db_path):
        if done >= limit:
            break
        if not needs_video(row) or _FAILED.get(row["id"]) == today:
            continue
        updated = render_row(row, render, db_path)
        if needs_video(updated):
            _FAILED[row["id"]] = today
        else:
            done += 1
    return done
