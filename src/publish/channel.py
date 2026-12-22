"""ערוץ הטלגרם (והעתקה לוואטסאפ): הפניה לערוץ בפוסטים, ופרסום מקביל אחרי Meta.

הגדרות: telegram_channel ב-settings.yaml; options של ה-add-on גוברים (גם ערך ריק = כבוי):
- telegram_channel_url: https://t.me/... - הלינק לערוץ. ריק = לא מוסיפים כלום לפוסטים.
- telegram_channel_id: @ערוץ - לאן הבוט מפרסם. הבוט צריך להיות מנהל בערוץ.
- telegram_channel_enabled (פיצ'ר telegram_channel, כבוי): כל פוסט שפורסם ב-Meta נשלח גם
  לערוץ - וידאו, כיתוב קצר, לינק המוצר וגילוי נאות.
- whatsapp_copy_enabled (פיצ'ר whatsapp_copy, כבוי): אחרי כל פרסום, הודעה מוכנה להעתקה
  לערוץ הוואטסאפ נשלחת אליי בטלגרם.

ההפניה לערוץ נוספת בזמן הפרסום (לא בכתיבת הטיוטה), כך שהיא חלה גם על טיוטות שכבר בתור:
- פייסבוק: בתגובה הראשונה, מיד אחרי לינק המוצר
- אינסטגרם: בכיתוב, שורה "📢 ערוץ טלגרם – הלינק בביו" (אחרי "הלינק בביו")
- שתיהן: השורה האחרונה בכיתוב, caption_line ("דילים יומיים בטלגרם 👈 @shoppingtime_il").
  כיבוי: caption_line_enabled: false, או telegram_caption_line_enabled ב-add-on
"""

from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

CHANNEL_DEFAULTS = {"url": "", "id": "", "enabled": False, "whatsapp_copy": False,
                    "caption_line_enabled": True, "caption_line": "דילים יומיים בטלגרם 👈 @shoppingtime_il"}
FB_CHANNEL_LINE = "📢 כל המציאות בערוץ הטלגרם: {url}"
IG_CHANNEL_NOTE = "📢 ערוץ טלגרם – הלינק בביו"
SHORT_LIMIT = 500        # הכיתוב הקצר בערוץ / בוואטסאפ
CAPTION_LIMIT = 1024     # מגבלת כיתוב לסרטון בטלגרם
STATE_POSTED = "channel_post:{id}"
STATE_MESSAGE = "channel_message:{id}"   # מזהה ההודעה בערוץ (נשמר מ-0.19.0)
STATE_WHATSAPP = "whatsapp_copy:{id}"


def channel_settings(config: dict, options: dict | None = None) -> dict:
    """telegram_channel מ-settings.yaml, ומעליו options של ה-add-on (אם השדה קיים בהם)."""
    cfg = {**CHANNEL_DEFAULTS, **((config or {}).get("telegram_channel") or {})}
    options = options or {}
    for key, option in (("url", "telegram_channel_url"), ("id", "telegram_channel_id")):
        if option in options:
            cfg[key] = str(options.get(option) or "")
    for key, option in (("enabled", "telegram_channel_enabled"), ("whatsapp_copy", "whatsapp_copy_enabled"),
                        ("caption_line_enabled", "telegram_caption_line_enabled")):
        if options.get(option) is not None:
            cfg[key] = bool(options[option])
    cfg["url"], cfg["id"] = str(cfg["url"] or "").strip(), str(cfg["id"] or "").strip()
    return cfg


# ---------- הפניה לערוץ בפוסטים ----------

def facebook_comment(comment: str, url: str) -> str:
    """התגובה הראשונה עם שורת הערוץ מיד אחרי לינק המוצר. בלי url (או כבר קיים) - בלי שינוי."""
    if not url or url in comment:
        return comment
    line = FB_CHANNEL_LINE.format(url=url)
    lines = comment.split("\n")
    at = next((i for i, text in enumerate(lines) if "http" in text), len(lines) - 1)
    lines.insert(at + 1, line)
    return "\n".join(lines)


def instagram_note(caption: str, url: str) -> str:
    """שורת הערוץ בכיתוב באינסטגרם, אחרי "🔗 הלינק בביו" (או בסוף). בלי url - בלי שינוי."""
    if not url or IG_CHANNEL_NOTE in caption:
        return caption
    from src.content.writer import IG_BIO_NOTE
    at = caption.find(IG_BIO_NOTE)
    if at < 0:
        return f"{caption}\n{IG_CHANNEL_NOTE}"
    end = at + len(IG_BIO_NOTE)
    return f"{caption[:end]}\n{IG_CHANNEL_NOTE}{caption[end:]}"


def caption_line(cfg: dict) -> str:
    """השורה שסוגרת כל כיתוב. ריק = כבוי: caption_line_enabled, טקסט ריק, או בלי url של ערוץ."""
    if not cfg.get("caption_line_enabled") or not cfg.get("url"):
        return ""
    return " ".join(str(cfg.get("caption_line") or "").split())


def end_with_line(caption: str, line: str) -> str:
    """הכיתוב עם line כשורה אחרונה (אחרי הגילוי הנאות). כבר בסוף, או line ריק - בלי שינוי."""
    if not line or caption.rstrip().endswith(line):
        return caption
    return f"{caption.rstrip()}\n\n{line}".lstrip()


# ---------- הטקסטים לערוץ ולוואטסאפ ----------

def _short(data: dict) -> str:
    """הכיתוב הקצר: גוף כיתוב הריל (בלי ביו / האשטגים / גילוי), או השם הקצר."""
    from src.content.writer import IG_BIO_NOTE
    body = str(data.get("reel_caption") or data.get("instagram_caption") or "")
    body = body.split(f"\n\n{IG_BIO_NOTE}")[0].split(IG_BIO_NOTE)[0].strip()
    lines = [line for line in body.split("\n") if not line.strip().startswith("#")]
    body = "\n".join(lines).strip() or str(data.get("short_name") or "")
    return body if len(body) <= SHORT_LIMIT else body[:SHORT_LIMIT - 1].rstrip() + "…"


def _disclosure(data: dict) -> str:
    from src.content.writer import DISCLOSURE, STORE_NAMES
    store = STORE_NAMES.get(data.get("source", ""), data.get("source", "") or "AliExpress")
    return DISCLOSURE.format(store=store)


def channel_text(data: dict) -> str:
    """כיתוב לפוסט בערוץ: כיתוב קצר, לינק המוצר וגילוי נאות (טקסט רגיל, עד 1024 תווים)."""
    link = data.get("affiliate_url") or ""
    tail = (f"\n\n👈 לפרטים ולהזמנה: {link}" if link else "") + f"\n{_disclosure(data)}"
    short = _short(data)
    room = CAPTION_LIMIT - len(tail)
    if len(short) > room:
        short = short[:max(0, room - 1)].rstrip() + "…"
    return short + tail


def whatsapp_text(data: dict, url: str = "") -> str:
    """הודעה מוכנה להעתקה לערוץ הוואטסאפ (*מודגש* בסגנון וואטסאפ)."""
    name = str(data.get("short_name") or "").strip()
    link = data.get("affiliate_url") or ""
    parts = [f"*{name}*" if name else "", _short(data), f"👈 {link}" if link else "",
             f"📢 כל המציאות גם בטלגרם: {url}" if url else "", _disclosure(data)]
    head, *rest = [p for p in parts if p]
    return head + "\n\n" + "\n".join(rest) if rest else head


# ---------- אחרי פרסום ----------

def share_after_publish(row: dict, data: dict, cfg: dict, db_path, notify, channel_sender=None,
                        me=None, now=None) -> list[str]:
    """אחרי הצלחה ב-Meta: פוסט לערוץ (telegram_channel) והודעת העתקה לוואטסאפ (whatsapp_copy).

    פעם אחת לכל טיוטה (state), גם אם הפרסום רץ שוב. כשל לא משפיע על הפרסום; מדווח לי.
    channel_sender = TelegramSender לערוץ; me = TelegramSender אליי (send_block)."""
    from src.core.events import get_state, record_event, set_state
    done = []
    if cfg.get("enabled") and cfg.get("id") and channel_sender:
        key = STATE_POSTED.format(id=row["id"])
        if not get_state(db_path, key):
            video = row.get("video_path") or data.get("video_path") or ""
            try:
                from pathlib import Path
                if video and Path(video).exists():
                    message_id = channel_sender.send_video(video, channel_text(data))
                else:
                    message_id = channel_sender.send_text(html.escape(channel_text(data)))
                set_state(db_path, key, (now.isoformat() if now else "1"))
                if message_id:   # ל-/unpublish (מחיקה מהערוץ)
                    set_state(db_path, STATE_MESSAGE.format(id=row["id"]), str(message_id))
                log.info("טיוטה %d נשלחה לערוץ הטלגרם %s", row["id"], cfg["id"])
                done.append("channel")
            except Exception as exc:
                error = str(exc)[:300] or type(exc).__name__
                log.error("ערוץ הטלגרם נכשל לטיוטה %d: %s", row["id"], error)
                record_event(db_path, "ערוץ טלגרם", error, at=now)
                notify(f"❌ <b>ערוץ הטלגרם נכשל</b> ({html.escape(cfg['id'])}): <code>{html.escape(error)}</code>\n"
                       "הבוט צריך להיות מנהל בערוץ עם הרשאת פרסום.")
    if cfg.get("whatsapp_copy") and me:
        key = STATE_WHATSAPP.format(id=row["id"])
        if not get_state(db_path, key):
            try:
                me.send_block("📲 להעתקה לערוץ הוואטסאפ", whatsapp_text(data, cfg.get("url", "")))
                set_state(db_path, key, (now.isoformat() if now else "1"))
                done.append("whatsapp")
            except Exception as exc:
                log.error("הודעת הוואטסאפ לא נשלחה לטיוטה %d: %s", row["id"], str(exc)[:200])
    return done
