"""בוט האישור: כפתורי ✅ פרסם / ❌ דלג בטלגרם, תור הפרסום והפרסום עצמו.

הבוט מושך לחיצות ב-getUpdates (long polling), כך שלא צריך כתובת ציבורית
או פורט פתוח ב-Home Assistant. רק לחיצות מה-chat_id שהוגדר מטופלות.
"""

from __future__ import annotations

import html
import json
import logging
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from src.core.events import get_state, set_state
from src.delivery import feedback
from src.delivery.telegram import TelegramSender
from src.publish import queue

log = logging.getLogger(__name__)

_DAYS = ["ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳", "א׳"]  # weekday(): שני=0


def slot_text(slot: datetime, now: datetime) -> str:
    """"היום ב-17:30" / "מחר ב-12:30" / "יום ג׳ 15.12 ב-20:30"."""
    days = (slot.date() - now.date()).days
    hhmm = slot.strftime("%H:%M")
    if days == 0:
        return f"היום ב-{hhmm}"
    if days == 1:
        return f"מחר ב-{hhmm}"
    return f"יום {_DAYS[slot.weekday()]} {slot.day}.{slot.month} ב-{hhmm}"


# גיבוי לטיוטות בלי short_name (מלפני שהשדה נוסף)
CATEGORY_NAMES = {"kitchen_tools": "כלי מטבח", "cookware": "כלי בישול", "bakeware": "מוצר לאפייה",
                  "coffee_tea": "מוצר לקפה ותה", "kitchen_storage": "אחסון למטבח",
                  "kitchen_appliances": "מכשיר חשמלי למטבח", "cleaning": "מוצר ניקיון",
                  "home_organization": "מוצר לארגון ואחסון", "bathroom": "מוצר לאמבטיה",
                  "laundry": "מוצר לכביסה", "lighting": "תאורה לבית", "home_gadgets": "גאדג'ט לבית",
                  "building_blocks": "קוביות בנייה"}


def display_name(row: dict) -> str:
    """שם קצר בעברית להודעות: short_name, ואם אין - שם הקטגוריה."""
    if row.get("short_name"):
        return row["short_name"]
    category = json.loads(row.get("data") or "{}").get("category", "")
    return CATEGORY_NAMES.get(category, "מוצר")


def _head(row: dict) -> str:
    return f"{html.escape(display_name(row))} · ₪{row.get('price_ils')}"


def track_title(filename: str) -> str:
    """freepd_happy_whistling_ukulele.mp3 -> Happy Whistling Ukulele"""
    stem = Path(filename).stem.removeprefix("freepd_")
    return stem.replace("_", " ").title()


def score_line(row: dict) -> str:
    """"⭐ עורך: 8/10 · נימוק" (או ריק אם אין ציון ואין נימוק)."""
    data = json.loads(row.get("data") or "{}")
    score, reason = data.get("editor_score"), data.get("editor_reason") or ""
    if score is None and not reason:
        return ""
    rewritten = " (אחרי שכתוב)" if data.get("editor_rewritten") else ""
    head = f"⭐ עורך: {score}/10{rewritten}" if score is not None else "⭐ עורך: בלי ציון"
    return f"\n{head}" + (f" · {html.escape(reason[:200])}" if reason else "")


def qa_text(row: dict) -> str:
    """שורת הבדיקה הוויזואלית מנתוני הטיוטה (ריק אם הריל עוד לא נבדק)."""
    from src.content.reel_qa import qa_line
    line = qa_line(json.loads(row.get("data") or "{}").get("visual_qa"))
    return f"\n{html.escape(line)}" if line else ""


PAUSED_KEY = "publishing_paused"


def pending_message(row: dict, index: int | None = None, total: int | None = None,
                    not_auto: str = ""):
    label = f"טיוטה {index}/{total}" if index else "טיוטה"
    music = f"\n🎵 {html.escape(track_title(row['music_track']))}" if row.get("music_track") else ""
    why = f"\n✋ לא תתפרסם לבד: {html.escape(not_auto)}" if not_auto else ""
    no_noa = bool(json.loads(row.get("data") or "{}").get("no_noa"))
    note = "\n🔇 גרסה בלי נועה (הריל נפתח בתמונת המוצר)" if no_noa else ""
    text = f"🗳️ <b>{label}</b> · {_head(row)}{score_line(row)}{qa_text(row)}{music}{why}{note}\nלפרסם כ-Reel?"
    buttons = [("✅ פרסם", f"pub:{row['id']}"), ("❌ דלג", f"skip:{row['id']}")]
    if not no_noa:   # כבר בלי נועה - אין מה לרנדר שוב
        buttons.append(("🔇 בלי נועה", f"nonoa:{row['id']}"))
    return text, [buttons]


def rerendering_message(row: dict):
    return f"🔇 <b>מרנדר בלי נועה...</b> · {_head(row)}\nהריל החדש יישלח לאישור כאן.", None


def replaced_message(row: dict):
    return f"🔇 <b>הוחלף בגרסה בלי נועה</b> · {_head(row)} (ההודעה החדשה למטה)", None


def queued_message(row: dict, slot: datetime, now: datetime):
    text = f"⏳ <b>בתור לפרסום</b> · {slot_text(slot, now)}\n{_head(row)}"
    return text, [[("🚀 פרסם עכשיו", f"now:{row['id']}"), ("↩️ ביטול", f"undo:{row['id']}")]]


def auto_message(row: dict, slot: datetime, now: datetime, index: int | None = None,
                 total: int | None = None):
    """מצב auto: הטיוטה שובצה לבד. ❌ ביטול מחזיר אותה להמתנה לאישור ידני."""
    label = f"טיוטה {index}/{total}" if index else "טיוטה"
    text = (f"🤖 <b>{label} · תתפרסם אוטומטית</b> · {slot_text(slot, now)}\n{_head(row)}"
            f"{score_line(row)}\nפייסבוק + אינסטגרם. שעה לפני תגיע תזכורת.")
    return text, [[("❌ ביטול", f"cancel:{row['id']}"), ("🚀 פרסם עכשיו", f"now:{row['id']}")]]


def reminder_message(row: dict, slot: datetime, now: datetime):
    minutes = max(0, round((slot - now).total_seconds() / 60))
    text = (f"⏰ <b>בעוד {minutes} דקות מתפרסם אוטומטית</b> · {slot.strftime('%H:%M')}\n"
            f"{_head(row)}{score_line(row)}")
    return text, [[("❌ ביטול", f"cancel:{row['id']}")]]


def cancelled_message(row: dict):
    return f"❌ <b>הפרסום האוטומטי בוטל</b> · {_head(row)}\nהטיוטה מחכה ל-✅ / ❌.", None


def publishing_message(row: dict):
    return f"🚀 <b>מפרסם עכשיו...</b>\n{_head(row)}", None


def published_message(row: dict, result: dict, now: datetime, platforms: tuple[str, ...] = ()):
    """"✅ פורסם" + שורה לכל פלטפורמה, וכפתורים לתיקון מה שנכשל."""
    text = f"✅ <b>פורסם</b> · {now.strftime('%H:%M')}\n{_head(row)}"
    buttons = []
    if "instagram" in platforms:
        fb_ok = bool(row.get("fb_video_id") or result.get("video_id"))
        text += f"\n📘 פייסבוק: {'✓' if fb_ok else '✗'} · 📸 אינסטגרם: {'✓' if row.get('ig_media_id') else '✗'}"
        if not row.get("ig_media_id"):
            buttons.append([("🔁 נסה שוב באינסטגרם", f"retryig:{row['id']}")])
        if "facebook" in platforms and not fb_ok:
            buttons.append([("🔁 נסה שוב בפייסבוק", f"retryfb:{row['id']}")])
    if result.get("comment_error"):
        text += "\n⚠️ התגובה הראשונה לא נוספה"
        buttons.append([("💬 הוסף תגובה שוב", f"recomment:{row['id']}")])
    return text, buttons or None


def failed_message(row: dict, error: str):
    return (f"❌ <b>הפרסום נכשל</b>\n{_head(row)}\n<code>{html.escape(error[:300])}</code>",
            [[("🔁 נסה שוב", f"retry:{row['id']}")]])


def links_message(row: dict, result: dict, ig: dict | None = None, ig_error: str = "",
                  fb_error: str = "") -> str:
    """הודעה נפרדת אחרי פרסום, עם לינקים לבדיקה (ושגיאה של פלטפורמה שנכשלה)."""
    lines = [f"📣 <b>פורסם</b> · {_head(row)}"]
    if result:
        lines.append(f"📘 פייסבוק - הריל: {html.escape(result.get('url') or '-')}")
        if result.get("comment_url"):
            lines.append(f"💬 התגובה הראשונה: {html.escape(result['comment_url'])}")
        elif result.get("comment_error"):
            lines.append(f"⚠️ התגובה הראשונה נכשלה: {html.escape(result['comment_error'][:300])}")
        elif result.get("comment_id"):
            lines.append("💬 התגובה הראשונה נוספה (בלי לינק ישיר)")
    elif fb_error:
        lines.append(f"❌ פייסבוק נכשל: <code>{html.escape(fb_error[:300])}</code>")
    if ig:
        label = "" if ig.get("ai_label", True) else " (בלי תווית AI - לא נתמך)"
        lines.append(f"📸 אינסטגרם - הריל: {html.escape(ig.get('url') or '-')}{label}")
    elif ig_error:
        lines.append(f"❌ אינסטגרם נכשל: <code>{html.escape(ig_error[:300])}</code>")
    if row.get("music_track"):
        lines.append(f"🎵 {html.escape(track_title(row['music_track']))}")
    return "\n".join(lines)


def skipped_message(row: dict):
    return f"❌ <b>דולג</b> · {_head(row)}", None


def expired_message(row: dict, hours: float):
    return f"⌛ <b>פג תוקף</b> (לא אושר תוך {hours:g} שעות) · {_head(row)}", None


def postponed_message(row: dict, slot: datetime, now: datetime):
    return (f"🎬 <b>הריל לא מוכן בזמן</b> · {_head(row)}\n"
            f"הרינדור עוד רץ (או נכשל). הפרסום עבר ל-{slot_text(slot, now)}."), None


RENDER_LEAD_MINUTES = 90     # כמה זמן לפני הסלוט מתחילים לרנדר טיוטה בתור שאין לה ריל
MAX_RENDER_POSTPONES = 3     # אחרי כמה דחיות טיוטה בלי ריל מסומנת כנכשלה
POSTPONE_KEY = "render_postponed:"
OFFSET_KEY = "telegram_offset"   # update אחרון שטופל: אחרי הפעלה מחדש לא מטפלים בו שוב
TIKTOK_DONE = ("published", "processing", "manual_sent", "awaiting", "uploading", "interrupted")
DAILY_JOBS_KEY = "daily_jobs_last_run"
DAILY_JOBS_TIME = "21:00"   # שעת העבודות היומיות כשהדוח כבוי (report_time ריק)

class ApprovalBot:
    def __init__(self, sender: TelegramSender, db_path: Path, settings: dict,
                 now_fn: Callable[[], datetime] | None = None, publisher=None,
                 after_publish: Callable[[], object] | None = None,
                 daily_jobs: dict[str, Callable[[datetime], object]] | None = None,
                 report_context: dict | None = None,
                 interval_jobs: dict[str, tuple[float, Callable[[datetime], object]]] | None = None,
                 tiktok=None, tiktok_cfg: dict | None = None):
        self.sender = sender
        self.db_path = db_path
        self.settings = settings
        self.publisher = publisher  # MetaPublisher, או None = טיוטות שאושרו נשארות בתור
        # נקרא אחרי כל פרסום מוצלח (עדכון דף הלינק בביו). כשל בו לא משפיע על הפרסום.
        self.after_publish = after_publish
        # איסוף יומי לפני הדוח (אנליסט, הזמנות): שם -> פונקציה(now). כשל באחת לא עוצר את הדוח.
        self.daily_jobs = daily_jobs or {}
        self.report_context = report_context or {}
        # עבודות מחזוריות: שם -> (דקות, פונקציה(now)). למשל תגובה->לינק כל 15 דקות, המפקח
        self.interval_jobs = interval_jobs or {}
        self._last_run: dict[str, datetime] = {}
        # TikTok: TikTokPublisher (direct post) או ManualTikTok (טלגרם). None = כבוי
        self.tiktok = tiktok
        self.tiktok_cfg = tiktok_cfg or {}
        # ערוץ הטלגרם / העתקה לוואטסאפ (src/publish/channel.py): הגדרות, ושולח לערוץ (או None)
        self.channel_cfg: dict = {}
        self.channel_sender = None
        self._warned_no_publisher = False
        # שליטה מטלגרם (src/delivery/control.py). None = רק /pause /resume /status
        self.control = None
        # סוכן המעורבות (src/engage/engagement.py): כפתורי eng* וקבלת נוסח אחרי ✏️ ערוך. None = כבוי
        self.engagement = None
        # הודעה שאינה פקודה (לינק של מוצר) -> פונקציה(טקסט). None = מתעלמים
        self.on_link: Callable[[str], None] | None = None
        # רינדור מראש: שורה בלי ריל -> שורה עם ריל, רגע לפני הפרסום. None = כבוי
        self.prepare_video: Callable[[dict], dict] | None = None
        # "🔇 בלי נועה": שורה -> שורה עם ריל חדש בלי פתיחה של נועה (render.render_without_noa).
        # זורק חריגה בכשל. None = הכפתור עונה "לא זמין"
        self.rerender_without_noa: Callable[[dict], dict] | None = None
        # הרינדור רץ ב-thread נפרד, כך שהבוט ממשיך לענות (❌, /pause) בזמן הרינדור.
        # טיוטה בלי ריל: הרינדור מתחיל render_lead_minutes לפני הסלוט; לא מוכן בסלוט = סלוט הבא
        self.render_lead_minutes = RENDER_LEAD_MINUTES
        self.start_thread: Callable[[Callable[[], None]], None] = lambda target: threading.Thread(
            target=target, name="render-before-publish", daemon=True).start()
        self._render_guard = threading.Lock()
        self._rendering_id: int | None = None
        self._render_failed: set[int] = set()   # נכשלו - מנסים שוב רק אחרי דחייה לסלוט הבא
        # שורות נוספות ל-/status (זמני רינדור, לוח עונתי)
        self.status_lines: Callable[[], list[str]] | None = None
        self.now_fn = now_fn or (lambda: queue.local_now(settings["timezone"]))
        self.offset: int | None = None

    # ---------- לחיצות ----------

    def handle_update(self, update: dict) -> None:
        if update.get("message"):
            self.handle_command(update["message"])
            return
        cq = update.get("callback_query")
        if not cq:
            return
        chat_id = str(((cq.get("message") or {}).get("chat") or {}).get("id", ""))
        if chat_id != self.sender.chat_id:
            log.warning("לחיצה מצ'אט לא מורשה (%s) - מתעלמים", chat_id)
            self.sender.answer_callback(cq["id"], "אין הרשאה")
            return
        action, _, raw_id = (cq.get("data") or "").partition(":")
        if not raw_id.isdigit():
            self.sender.answer_callback(cq["id"], "כפתור לא מוכר")
            return
        if action in ("spendok", "spendno"):
            reply = self.handle_spend(int(raw_id), approve=action == "spendok")
        elif action.startswith("tt"):
            reply = self.handle_tiktok(action, int(raw_id))
        elif action.startswith("eng"):
            reply = (self.engagement.handle(action, int(raw_id), self.now_fn()) if self.engagement
                     else "סוכן המעורבות כבוי")
        elif action.startswith("fb"):   # למה ❌ / מה היה טוב (src/delivery/feedback.py)
            reply = self.handle_feedback(action, int(raw_id), (cq.get("message") or {}).get("message_id"))
        elif action.startswith("unp"):   # /unpublish: ✅ / ❌ (src/delivery/control.py)
            reply = (self.control.handle_button(action, int(raw_id), (cq.get("message") or {}).get("message_id"))
                     if self.control else "השליטה מטלגרם כבויה")
        else:
            reply = self.handle_action(action, int(raw_id))
        self.sender.answer_callback(cq["id"], reply)

    def handle_action(self, action: str, draft_id: int) -> str:
        """מבצע את הפעולה, מעדכן את הודעת הטיוטה ומחזיר טקסט קצר לחלונית בטלגרם."""
        row = queue.get_draft(self.db_path, draft_id)
        if not row:
            return "הטיוטה לא נמצאה"
        now = self.now_fn()
        if action == "pub":
            slot = queue.approve(self.db_path, draft_id, now, self.settings["slots"])
            if not slot:
                return f"כבר טופלה ({row['status']})"
            log.info("טיוטה %d (%s) אושרה, בתור ל-%s", draft_id, row["product_id"], slot.isoformat())
            self._edit(row, *queued_message(row, slot, now))
            self.ask_feedback(row, "approved", now)
            return f"✅ בתור: {slot_text(slot, now)}"
        if action == "cancel":
            if not queue.cancel_auto(self.db_path, draft_id, now):
                return f"אי אפשר לבטל ({row['status']})"
            log.info("הפרסום האוטומטי של טיוטה %d (%s) בוטל", draft_id, row["product_id"])
            fresh = queue.get_draft(self.db_path, draft_id) or row
            self._edit(row, *pending_message(fresh))
            if row.get("reminder_message_id"):
                self._edit({**row, "telegram_message_id": row["reminder_message_id"]},
                           *cancelled_message(row))
            return "❌ בוטל - הטיוטה מחכה לאישור"
        if action == "skip":
            if not queue.skip(self.db_path, draft_id, now):
                return f"כבר טופלה ({row['status']})"
            log.info("טיוטה %d (%s) דולגה", draft_id, row["product_id"])
            self._edit(row, *skipped_message(row))
            self.ask_feedback(row, "rejected", now)
            return "❌ דולג"
        if action == "now":
            if row["status"] == "queued" and self._needs_render(row):
                self.start_render(row)
                return "🎬 הריל עוד ברינדור - הטיוטה תתפרסם בסלוט שלה"
            if not queue.publish_now(self.db_path, draft_id, now):
                return f"אפשר לפרסם עכשיו רק טיוטה שבתור ({row['status']})"
            if not self.publisher:
                return "אין חיבור ל-Meta (META_ACCESS_TOKEN) - הטיוטה תחכה בתור"
            if self.paused():
                return "⏸️ הפרסום מושהה - יתפרסם אחרי /resume"
            log.info("טיוטה %d (%s): פרסם עכשיו", draft_id, row["product_id"])
            return "🚀 מפרסם עכשיו, זה לוקח כדקה-שתיים"
        if action == "retry":
            if not queue.retry(self.db_path, draft_id, now):
                return f"אין מה לנסות שוב ({row['status']})"
            self._edit(row, *publishing_message(row))
            return "🔁 מנסים שוב"
        if action in ("retryig", "retryfb"):
            if not queue.retry_missing(self.db_path, draft_id, now):
                return f"אין מה לנסות שוב ({row['status']})"
            self._edit(row, *publishing_message(row))
            return "🔁 מנסים שוב רק במה שלא פורסם"
        if action == "recomment":
            return self.retry_comment(row)
        if action == "nonoa":
            return self.start_without_noa(row)
        if action == "undo":
            if not queue.unqueue(self.db_path, draft_id, now):
                return f"אי אפשר לבטל ({row['status']})"
            log.info("האישור לטיוטה %d (%s) בוטל", draft_id, row["product_id"])
            self._safe(lambda: feedback.clear_decision(self.db_path, draft_id))
            self._edit(row, *pending_message(row))
            return "↩️ בוטל, הטיוטה ממתינה שוב"
        return "פעולה לא מוכרת"

    # ---------- למה ❌ / מה היה טוב ----------

    def _safe(self, fn) -> None:
        try:
            fn()
        except Exception:   # משוב שנכשל לא עוצר אישור / דילוג
            log.exception("רישום המשוב נכשל")

    def ask_feedback(self, row: dict, decision: str, now: datetime) -> None:
        """רושם את ההחלטה ושולח את השאלה: ❌ -> "למה?", ✅ -> "מה היה טוב?" (לא חובה)."""
        kind = "reject" if decision == "rejected" else "good"

        def send() -> None:
            feedback.record_decision(self.db_path, row["id"], decision, now)
            self.sender.send_text(feedback.QUESTIONS[kind].format(name=_head(row)),
                                  feedback.buttons(kind, row["id"]))
        self._safe(send)

    def handle_feedback(self, action: str, draft_id: int, message_id: int | None) -> str:
        parsed = feedback.parse(action)
        if not parsed:
            return "כפתור לא מוכר"
        kind, reason = parsed
        row = queue.get_draft(self.db_path, draft_id)
        if not row:
            return "הטיוטה לא נמצאה"
        on = feedback.toggle(self.db_path, draft_id, kind, reason, self.now_fn())
        if message_id:
            try:
                self.sender.edit_text(message_id, feedback.QUESTIONS[kind].format(name=_head(row)),
                                      feedback.marked_buttons(self.db_path, kind, draft_id))
            except Exception:
                log.exception("עדכון שאלת המשוב נכשל")
        return f"{'נרשם' if on else 'הוסר'}: {feedback.NAMES[reason]}"

    # ---------- תקציב שיווק ממומן (מודל בלבד) ----------

    def spend_budget(self) -> float:
        return float((self.report_context.get("finance") or {}).get("marketing_budget_monthly_ils") or 0)

    def request_spend(self, amount_ils: float, purpose: str, draft_id: int | None = None) -> int | None:
        """בקשת הוצאה: נשמרת כ-pending ונשלחת לטלגרם עם ✅ / ❌. None אם חורגת מהתקציב."""
        from src.finance import marketing
        now = self.now_fn()
        budget = self.spend_budget()
        try:
            request_id = marketing.create_request(self.db_path, amount_ils, purpose, budget, now, draft_id)
        except marketing.SpendError as exc:
            log.warning("בקשת הוצאה נדחתה: %s", exc)
            return None
        row = marketing.get_request(self.db_path, request_id)
        message_id = self.sender.send_text(*marketing.request_message(
            row, marketing.remaining(self.db_path, budget, now)))
        if message_id:
            marketing.set_message_id(self.db_path, request_id, message_id)
        return request_id

    def handle_spend(self, request_id: int, approve: bool) -> str:
        from src.finance import marketing
        now = self.now_fn()
        try:
            status = marketing.decide(self.db_path, request_id, approve, self.spend_budget(), now)
        except marketing.SpendError as exc:
            return str(exc)
        row = marketing.get_request(self.db_path, request_id) or {}
        log.info("בקשת הוצאה %d: %s", request_id, status)
        if row.get("telegram_message_id"):
            mark = "✅ אושרה" if status == "approved" else "❌ נדחתה"
            try:
                self.sender.edit_text(row["telegram_message_id"],
                                      f"💸 בקשת הוצאה ₪{row['amount_ils']:g} · {mark}\n"
                                      f"{html.escape(row.get('purpose') or '')}", None)
            except Exception:
                log.exception("עדכון הודעת בקשת ההוצאה נכשל")
        return "✅ אושרה (מודל בלבד, לא הוצא כסף)" if status == "approved" else "❌ נדחתה"

    # ---------- פקודות: /pause /resume /status ----------

    def paused(self) -> bool:
        return get_state(self.db_path, PAUSED_KEY) == "1"

    def handle_command(self, message: dict) -> None:
        chat_id = str((message.get("chat") or {}).get("id", ""))
        if chat_id != self.sender.chat_id:
            log.warning("פקודה מצ'אט לא מורשה (%s) - מתעלמים", chat_id)
            return
        words = (message.get("text") or "").strip().split()
        command = words[0].split("@")[0].lower() if words else ""
        args = words[1:]
        now = self.now_fn()
        if command == "/pause":
            set_state(self.db_path, PAUSED_KEY, "1")
            log.info("הפרסום הושהה (/pause)")
            self._notify("⏸️ <b>הפרסום מושהה</b>\nשום דבר לא יתפרסם (גם לא אוטומטית) עד /resume.\n"
                         "טיוטות חדשות יחכו לאישור ידני.")
        elif command == "/resume":
            set_state(self.db_path, PAUSED_KEY, "0")
            moved = queue.reschedule_overdue(self.db_path, now, self.settings["slots"],
                                             float(self.settings["reminder_minutes"]))
            log.info("הפרסום חודש (/resume), %d טיוטות הוזזו", len(moved))
            lines = ["▶️ <b>הפרסום חודש</b>"]
            lines += [f"• {_head(row)} → {slot_text(slot, now)}" for row, slot in moved]
            self._notify("\n".join(lines))
        elif command in ("/status", "/start"):
            self._notify(self.status_text(now))
        elif self.control and command.startswith("/") and self.control.handle(command, args):
            return
        elif (self.engagement and not command.startswith("/") and self.engagement.editing()
              and self.engagement.receive_edit(message.get("text") or "", now)):
            return   # הנוסח החדש לתשובה (אחרי ✏️ ערוך)
        elif self.on_link and not command.startswith("/"):
            # לינק של AliExpress -> טיוטה לפי בקשה (src/content/on_demand.py)
            self.on_link(message.get("text") or "")
        elif command.startswith("/"):
            self._notify("פקודות: /pause /resume /status" + (" · /help" if self.control else ""))

    def status_text(self, now: datetime) -> str:
        mode = {"auto": "אוטומטי 🤖", "approve": "באישור ידני ✅"}.get(self.settings.get("mode"), "-")
        lines = [f"ℹ️ <b>מצב פרסום</b>: {mode}" + (" · ⏸️ מושהה" if self.paused() else ""),
                 f"פלטפורמות: {' + '.join(self.platforms()) or 'אין חיבור ל-Meta'}"]
        upcoming = [r for r in queue.queued(self.db_path)][:5]
        for row in upcoming:
            slot = datetime.fromisoformat(row["scheduled_for"])
            lines.append(f"• {slot_text(slot, now)} · {_head(row)}" + (" 🤖" if row.get("auto") else ""))
        if not upcoming:
            lines.append("אין טיוטות בתור")
        if self._rendering_id is not None:
            lines.append(f"🎬 ריל ברינדור עכשיו (טיוטה {self._rendering_id})")
        if self.status_lines:
            try:
                lines += self.status_lines()
            except Exception as exc:
                log.warning("שורות /status נוספות נכשלו: %s", type(exc).__name__)
        return "\n".join(lines)

    # ---------- תזכורת לפני פרסום אוטומטי ----------

    def send_reminders(self) -> int:
        """שעה (reminder_minutes) לפני פרסום אוטומטי: הודעה עם ❌ ביטול. לא בזמן השהיה."""
        if self.paused():
            return 0
        now = self.now_fn()
        sent = 0
        for row in queue.reminders_due(self.db_path, now, float(self.settings["reminder_minutes"])):
            slot = datetime.fromisoformat(row["scheduled_for"])
            try:
                message_id = self.sender.send_text(*reminder_message(row, slot, now))
            except Exception:
                log.exception("תזכורת לטיוטה %d נכשלה, ננסה שוב", row["id"])
                continue
            queue.mark_reminded(self.db_path, row["id"], now, message_id)
            sent += 1
        return sent

    def _edit(self, row: dict, text: str, buttons) -> None:
        if row.get("telegram_message_id"):
            try:
                self.sender.edit_text(row["telegram_message_id"], text, buttons)
            except Exception:  # הודעה שלא התעדכנה לא עוצרת פרסום
                log.exception("עדכון הודעה בטלגרם נכשל לטיוטה %s", row.get("id"))

    # ---------- פרסום ----------

    def publish_due(self) -> int:
        """מפרסם טיוטות שהגיע זמנן (סלוט, או "פרסם עכשיו"), אחת אחרי השנייה."""
        now = self.now_fn()
        rows = queue.due(self.db_path, now)
        if not rows:
            return 0
        if self.paused():  # הטיוטות נשארות בתור; /resume מזיז אותן לסלוטים הבאים
            return 0
        if not self.publisher:
            if not self._warned_no_publisher:
                log.warning("יש %d טיוטות שהגיע זמנן, אבל אין META_ACCESS_TOKEN / facebook_page_id",
                            len(rows))
                self._warned_no_publisher = True
            return 0
        done = 0
        for row in rows:
            if self._needs_render(row):   # הריל לא מוכן בזמן הסלוט -> הסלוט הבא
                self.postpone_unrendered(row, now)
                continue
            if queue.start_publishing(self.db_path, row["id"], self.now_fn()):
                self.publish_one(row)
                done += 1
        return done

    # ---------- רינדור לפני פרסום (ברקע) ----------

    def _needs_render(self, row: dict) -> bool:
        if not self.prepare_video:
            return False
        from src.content.render import needs_video
        return needs_video(row)

    def rendering(self) -> int | None:
        return self._rendering_id

    def start_render(self, row: dict) -> bool:
        """מתחיל לרנדר ב-thread נפרד. False = כבר רץ רינדור (אחד בכל פעם)."""
        with self._render_guard:
            if self._rendering_id is not None:
                return False
            self._rendering_id = row["id"]
        log.info("רינדור ברקע לטיוטה %d (%s)", row["id"], row.get("product_id"))

        def work() -> None:
            try:
                updated = self.prepare_video(row)
                if self._needs_render(updated or row):
                    self._render_failed.add(row["id"])
            except Exception as exc:
                log.error("רינדור לפני הפרסום נכשל לטיוטה %d: %s", row["id"], type(exc).__name__)
                self._render_failed.add(row["id"])
            finally:
                with self._render_guard:
                    self._rendering_id = None

        try:
            self.start_thread(work)
        except Exception:
            with self._render_guard:
                self._rendering_id = None
            raise
        return True

    def start_without_noa(self, row: dict) -> str:
        """🔇 בלי נועה: רינדור מחדש ברקע (אותה קריינות, פתיחה בתמונת המוצר), ושליחה חוזרת לאישור.
        רק לטיוטה שממתינה; רינדור אחד בכל פעם (גם מול הרינדור לפני פרסום)."""
        if row["status"] != "pending":
            return f"כבר טופלה ({row['status']})"
        if json.loads(row.get("data") or "{}").get("no_noa"):
            return "הריל כבר בלי נועה"
        if not self.rerender_without_noa:
            return "רינדור מחדש לא זמין"
        with self._render_guard:
            if self._rendering_id is not None:
                return "⏳ רינדור אחר רץ עכשיו - נסה שוב בעוד כמה דקות"
            self._rendering_id = row["id"]
        log.info("טיוטה %d (%s): רינדור מחדש בלי נועה", row["id"], row.get("product_id"))
        self._edit(row, *rerendering_message(row))   # בלי כפתורים: לא מאשרים את הגרסה הישנה באמצע

        def work() -> None:
            try:
                updated = self.rerender_without_noa(row)
                self._send_for_approval(updated)
                self._edit(row, *replaced_message(row))
            except Exception as exc:
                log.error("רינדור בלי נועה נכשל לטיוטה %d: %s", row["id"], str(exc)[:200])
                self._edit(row, *pending_message(queue.get_draft(self.db_path, row["id"]) or row))
                self._notify(f"❌ <b>הרינדור בלי נועה נכשל</b> · {_head(row)}\n"
                             f"{html.escape(str(exc)[:300])}\nהגרסה הקודמת עדיין ממתינה לאישור.")
            finally:
                with self._render_guard:
                    self._rendering_id = None

        try:
            self.start_thread(work)
        except Exception:
            with self._render_guard:
                self._rendering_id = None
            raise
        return "🔇 מרנדר בלי נועה (בלי עלות fal) - הריל יגיע לאישור"

    def _send_for_approval(self, row: dict) -> None:
        """הריל החדש + הודעת אישור חדשה (הכפתורים עוברים אליה)."""
        data = json.loads(row.get("data") or "{}")
        self.sender.send_video(row["video_path"], data.get("reel_caption", ""))
        message_id = self.sender.send_text(*pending_message(row))
        if message_id:
            queue.set_message_id(self.db_path, row["id"], message_id)

    def prepare_upcoming(self) -> bool:
        """טיוטה בתור בלי ריל שהסלוט שלה מתקרב: מתחילים לרנדר ברקע (גם בזמן השהיה)."""
        if not self.prepare_video or self._rendering_id is not None:
            return False
        limit = self.now_fn() + timedelta(minutes=float(self.render_lead_minutes))
        for row in queue.queued(self.db_path):
            if datetime.fromisoformat(row["scheduled_for"]) > limit:
                break
            if row["id"] not in self._render_failed and self._needs_render(row):
                return self.start_render(row)
        return False

    def postpone_unrendered(self, row: dict, now: datetime) -> None:
        """הגיע הסלוט והריל לא מוכן: הסלוט הבא + התראה. אחרי MAX_RENDER_POSTPONES - נכשלה."""
        key = POSTPONE_KEY + str(row["id"])
        count = int(get_state(self.db_path, key) or 0) + 1
        if count > MAX_RENDER_POSTPONES:
            error = f"הריל לא רונדר גם אחרי {MAX_RENDER_POSTPONES} סלוטים"
            if queue.fail_queued(self.db_path, row["id"], now, error):
                log.error("טיוטה %d: %s", row["id"], error)
                self._edit(row, *failed_message(row, error))
                self._notify(f"❌ <b>הפרסום נכשל</b> · {_head(row)}\n{error}. אפשר 🔁 לנסות שוב.")
            return
        slot = queue.postpone(self.db_path, row["id"], now, self.settings["slots"],
                              float(self.settings["reminder_minutes"]))
        if not slot:
            return
        set_state(self.db_path, key, str(count))
        self._render_failed.discard(row["id"])   # ניסיון רינדור חדש לפני הסלוט הבא
        log.warning("טיוטה %d: הריל לא מוכן בסלוט - עברה ל-%s", row["id"], slot.isoformat())
        from src.core.events import record_event
        record_event(self.db_path, "רינדור", f"טיוטה {row['id']}: הריל לא מוכן בסלוט, עברה ל-"
                     f"{slot.isoformat(timespec='minutes')}", at=now, level="warning")
        self._notify(postponed_message(row, slot, now)[0])
        if not row.get("auto"):
            self._edit(row, *queued_message(row, slot, now))
        self.start_render(row)

    def platforms(self) -> tuple[str, ...]:
        """לאן מפרסמים: פייסבוק (אם יש דף) ואינסטגרם (אם יש ig_user_id)."""
        if not self.publisher:
            return ()
        names = []
        if getattr(self.publisher, "facebook_enabled", True):
            names.append("facebook")
        if getattr(self.publisher, "instagram_enabled", False):
            names.append("instagram")
        return tuple(names)

    def publish_one(self, row: dict) -> None:
        """כל פלטפורמה בנפרד: כישלון באחת לא מפיל את השנייה. מה שכבר פורסם - מדלגים."""
        self._edit(row, *publishing_message(row))
        if self.prepare_video:   # הריל רונדר ברקע אחרי שהשורה נקראה - הנתיב העדכני מה-DB
            row = queue.get_draft(self.db_path, row["id"]) or row
        data = json.loads(row.get("data") or "{}")
        video = row.get("video_path") or ""
        platforms = self.platforms()
        fb = ig = None
        fb_error = ig_error = ""
        from src.publish.channel import caption_line, end_with_line
        last_line = caption_line(self.channel_cfg)   # "דילים יומיים בטלגרם" בסוף כל כיתוב
        if "facebook" in platforms and not row.get("fb_video_id"):
            try:
                fb = self.publisher.publish_facebook(video, end_with_line(data.get("facebook_post", ""), last_line),
                                                     self._first_comment(data))
                queue.save_platform(self.db_path, row["id"], self.now_fn(), fb=fb)
                log.info("טיוטה %d (%s) פורסמה בפייסבוק: %s", row["id"], row["product_id"], fb.get("url"))
            except Exception as exc:
                fb_error = str(exc) or type(exc).__name__
                log.error("פרסום טיוטה %d (%s) בפייסבוק נכשל: %s", row["id"], row["product_id"], fb_error)
        if "instagram" in platforms and not row.get("ig_media_id"):
            from src.content.writer import instagram_reel_caption
            try:
                ig = self.publisher.publish_instagram(video, instagram_reel_caption(data, last_line))
                queue.save_platform(self.db_path, row["id"], self.now_fn(), ig=ig)
                log.info("טיוטה %d (%s) פורסמה באינסטגרם: %s", row["id"], row["product_id"], ig.get("url"))
            except Exception as exc:
                ig_error = str(exc) or type(exc).__name__
                log.error("פרסום טיוטה %d (%s) באינסטגרם נכשל: %s", row["id"], row["product_id"], ig_error)

        now = self.now_fn()
        updated = queue.finish_publishing(self.db_path, row["id"], now, fb, fb_error, ig, ig_error)
        if updated.get("status") == "failed":
            error = " | ".join(e for e in (f"פייסבוק: {fb_error}" if fb_error else "",
                                           f"אינסטגרם: {ig_error}" if ig_error else "") if e)
            error = error or "אין פלטפורמה לפרסום"
            self._edit(row, *failed_message(row, error))
            self._notify(f"❌ <b>הפרסום נכשל</b> · {_head(row)}\n<code>{html.escape(error[:500])}</code>")
            return
        self._edit(row, *published_message(updated, fb or {}, now, platforms))
        self._notify(links_message(row, fb or {}, ig, ig_error, fb_error))
        self.publish_tiktok(updated, data)
        if fb or ig:
            from src.publish.channel import share_after_publish
            share_after_publish(updated, data, self.channel_cfg, self.db_path, self._notify,
                                self.channel_sender, self.sender, now)
        if (fb or ig) and self.after_publish:
            try:
                self.after_publish()
            except Exception as exc:
                log.error("העדכון שאחרי הפרסום נכשל: %s", exc)
                from src.core.events import record_event
                record_event(self.db_path, "דף ביו", str(exc), at=now)

    def _first_comment(self, data: dict) -> str:
        """התגובה הראשונה בפייסבוק, עם שורת ערוץ הטלגרם אחרי לינק המוצר (אם מוגדר)."""
        from src.publish.channel import facebook_comment
        return facebook_comment(data.get("facebook_first_comment", ""), self.channel_cfg.get("url", ""))

    def publish_tiktok(self, row: dict, data: dict) -> str:
        """אחרי פרסום ב-Meta: TikTok (אוטומטי או ידני), פעם אחת לכל טיוטה. כשל לא משפיע על Meta.
        tiktok_interactive: במקום לפרסם, שולח הודעת הגדרות (פרטיות ואפשרויות) לבחירה בטלגרם."""
        if not self.tiktok or row.get("tt_status") in TIKTOK_DONE:
            return ""
        if self.tiktok_cfg.get("interactive") and hasattr(self.tiktok, "creator_info"):
            return self.tiktok_ask(row)
        from src.publish.tiktok import tiktok_caption
        # "uploading" נשאר רק אם התהליך נעצר באמצע: לא מפרסמים שוב לבד (אולי כבר עלה)
        queue.set_tiktok(self.db_path, row["id"], self.now_fn(), "uploading")
        try:
            result = self.tiktok.publish(row.get("video_path") or "", tiktok_caption(data, self.tiktok_cfg))
        except Exception as exc:
            return self._tiktok_failed(row, str(exc) or type(exc).__name__)
        return self._tiktok_result(row, result)

    def _tiktok_failed(self, row: dict, error: str) -> str:
        log.error("TikTok נכשל לטיוטה %d: %s", row["id"], error)
        queue.set_tiktok(self.db_path, row["id"], self.now_fn(), "failed", error=error)
        from src.core.events import record_event
        record_event(self.db_path, "TikTok", error[:500], at=self.now_fn())
        self._notify(f"❌ <b>TikTok נכשל</b> · {_head(row)}\n<code>{html.escape(error[:400])}</code>")
        return "failed"

    def _tiktok_result(self, row: dict, result: dict) -> str:
        status = result.get("status", "")
        queue.set_tiktok(self.db_path, row["id"], self.now_fn(), status, result.get("publish_id", ""),
                         result.get("post_id", ""))
        if status == "published":
            self._notify(f"🎵 <b>פורסם ב-TikTok</b> · {_head(row)}")
        elif status == "processing":
            self._notify(f"🎵 TikTok עוד מעבד את הסרטון · {_head(row)}")
        return status

    # ---------- TikTok: בחירה בטלגרם לפני הפרסום (src/publish/tiktok_flow.py) ----------

    def tiktok_ask(self, row: dict) -> str:
        from src.publish import tiktok_flow
        from src.publish.tiktok import TikTokError, check_duration, video_seconds
        try:
            creator = self.tiktok.creator_info()
            seconds = video_seconds(row.get("video_path") or "")
            check_duration(row.get("video_path") or "", creator, seconds)
        except TikTokError as exc:
            return self._tiktok_failed(row, str(exc))
        except Exception as exc:
            return self._tiktok_failed(row, type(exc).__name__)
        choice = tiktok_flow.new_choice(creator, seconds)
        text, buttons = tiktok_flow.message(_head(row), row["id"], choice)
        choice["message_id"] = self.sender.send_text(text, buttons)
        tiktok_flow.save(self.db_path, row["id"], choice)
        queue.set_tiktok(self.db_path, row["id"], self.now_fn(), "awaiting")
        return "awaiting"

    def handle_tiktok(self, action: str, draft_id: int) -> str:
        from src.publish import tiktok_flow
        row = queue.get_draft(self.db_path, draft_id)
        choice = tiktok_flow.load(self.db_path, draft_id)
        if not row or not choice or row.get("tt_status") != "awaiting" or not self.tiktok:
            return "כבר טופל"
        message_id = choice.get("message_id")

        def edit(text: str, buttons=None) -> None:
            if message_id:
                try:
                    self.sender.edit_text(message_id, text, buttons)
                except Exception as exc:
                    log.warning("עדכון הודעת TikTok נכשל: %s", type(exc).__name__)

        if action == "ttno":
            queue.set_tiktok(self.db_path, draft_id, self.now_fn(), "skipped")
            tiktok_flow.save(self.db_path, draft_id, None)
            edit(f"⏭️ TikTok דולג · {_head(row)}")
            return "⏭️ דולג"
        if action == "ttgo":
            reason = tiktok_flow.ready(choice)
            if reason:
                return reason
            from src.publish.tiktok import tiktok_caption
            edit(f"⏳ מפרסם ב-TikTok · {_head(row)}\nזה עשוי לקחת כמה דקות")
            tiktok_flow.save(self.db_path, draft_id, None)
            # כמו בפרסום הישיר: אם התהליך נעצר באמצע, העלייה הבאה תדווח (ולא תפרסם שוב לבד)
            queue.set_tiktok(self.db_path, draft_id, self.now_fn(), "uploading")
            data = json.loads(row.get("data") or "{}")
            try:
                result = self.tiktok.publish(row.get("video_path") or "", tiktok_caption(data, self.tiktok_cfg),
                                             choice=choice)
            except Exception as exc:
                self._tiktok_failed(row, str(exc) or type(exc).__name__)
                edit(f"❌ TikTok נכשל · {_head(row)}")
                return "❌ נכשל"
            status = self._tiktok_result(row, result)
            edit(f"🎵 TikTok · {_head(row)}: " + {"published": "פורסם", "processing": "בעיבוד"}.get(status, status))
            return "📤 נשלח ל-TikTok"
        answer = tiktok_flow.apply(choice, action)
        if not answer:
            return "כפתור לא מוכר"
        tiktok_flow.save(self.db_path, draft_id, choice)
        edit(*tiktok_flow.message(_head(row), draft_id, choice))
        return answer

    def retry_comment(self, row: dict) -> str:
        if row["status"] != "published" or row.get("fb_comment_id") or not row.get("fb_video_id"):
            return "אין תגובה להוסיף"
        if not self.publisher:
            return "אין חיבור ל-Meta"
        data = json.loads(row.get("data") or "{}")
        try:
            comment = self.publisher.first_comment(
                {"video_id": row["fb_video_id"], "post_id": row.get("fb_post_id") or ""},
                self._first_comment(data))
        except Exception as exc:
            return f"התגובה נכשלה שוב: {str(exc)[:150]}"
        queue.set_comment(self.db_path, row["id"], self.now_fn(), comment["comment_id"], comment["url"])
        result = {"url": row.get("fb_url"), "comment_url": comment["url"], "comment_id": comment["comment_id"],
                  "video_id": row.get("fb_video_id")}
        self._edit(row, *published_message(queue.get_draft(self.db_path, row["id"]) or row, result,
                                           self.now_fn(), self.platforms()))
        self._notify(links_message(row, result))
        return "💬 התגובה נוספה"

    # ---------- דוח יומי ----------

    def maybe_send_report(self) -> bool:
        """שולח את הדוח היומי פעם אחת ביום, בשעה report_time (גם אחרי הפעלה מחדש)."""
        from src.delivery import report
        from src.core.events import get_state
        now = self.now_fn()
        report_time = str(self.settings.get("report_time") or "")
        if not report_time:
            # הדוח כבוי, אבל האנליסט, ההזמנות והסיכום השבועי עדיין רצים פעם ביום
            if report.report_due(now, DAILY_JOBS_TIME, get_state(self.db_path, DAILY_JOBS_KEY)):
                self.run_daily_jobs(now)
            return False
        if not report.report_due(now, report_time, report.last_sent(self.db_path)):
            return False
        self.run_daily_jobs(now)
        try:
            self.sender.send_text(report.build_report(self.db_path, now, paused=self.paused(),
                                                      mode=str(self.settings.get("mode", "")),
                                                      context=self.report_context))
        except Exception:
            log.exception("שליחת הדוח היומי נכשלה, ננסה שוב בסבב הבא")
            return False
        report.mark_sent(self.db_path, now)
        log.info("הדוח היומי נשלח")
        return True

    def run_daily_jobs(self, now: datetime) -> None:
        """פעם ביום (לפני הדוח): כל עבודה בנפרד, וכשל נרשם ל-events ולא מפיל את השאר."""
        from src.core.events import get_state, set_state
        from src.delivery import report
        today = now.date().isoformat()
        if today in (report.last_sent(self.db_path), get_state(self.db_path, DAILY_JOBS_KEY),
                     getattr(self, "_jobs_ran_on", "")):
            return
        self._jobs_ran_on = today  # גם אם שליחת הדוח תיכשל, לא אוספים שוב כל סבב
        set_state(self.db_path, DAILY_JOBS_KEY, today)
        for name, job in self.daily_jobs.items():
            try:
                job(now)
            except Exception as exc:
                log.exception("העבודה היומית %s נכשלה", name)
                from src.core.events import record_event
                record_event(self.db_path, name, str(exc)[:500], at=now)

    def run_interval_jobs(self) -> None:
        """כל עבודה מחזורית רצה כשעבר הזמן שלה. כשל נרשם ל-events ולא עוצר את הבוט."""
        now = self.now_fn()
        for name, (minutes, job) in self.interval_jobs.items():
            last = self._last_run.get(name)
            if last and (now - last).total_seconds() < float(minutes) * 60:
                continue
            self._last_run[name] = now
            try:
                job(now)
            except Exception as exc:
                log.exception("העבודה המחזורית %s נכשלה", name)
                from src.core.events import record_event
                record_event(self.db_path, name, str(exc)[:500], at=now)

    def _notify(self, text: str) -> None:
        try:
            self.sender.send_text(text)
        except Exception:
            log.exception("הודעה לטלגרם נכשלה")

    # ---------- תפוגה ----------

    def expire(self) -> int:
        hours = float(self.settings["approval_hours"])
        expired = queue.expire_pending(self.db_path, self.now_fn(), hours)
        for row in expired:
            log.info("טיוטה %d (%s) פגה", row["id"], row["product_id"])
            try:
                self._edit(row, *expired_message(row, hours))
            except Exception:
                log.exception("עדכון הודעת תפוגה נכשל לטיוטה %d", row["id"])
        return len(expired)

    # ---------- לולאה ----------

    def poll_once(self) -> int:
        if self.offset is None:   # אחרי הפעלה מחדש: ממשיכים מה-update האחרון שטופל
            saved = get_state(self.db_path, OFFSET_KEY)
            self.offset = int(saved) if saved.isdigit() else None
        updates = self.sender.get_updates(self.offset, int(self.settings["poll_seconds"]))
        for update in updates:
            # offset מתקדם (ונשמר) לפני הטיפול: לחיצה שנכשלה לא תחזור בלולאה אינסופית,
            # וגם לא אחרי הפעלה מחדש (טלגרם מאשר updates רק בקריאה הבאה עם offset)
            self.offset = update["update_id"] + 1
            set_state(self.db_path, OFFSET_KEY, str(self.offset))
            try:
                self.handle_update(update)
            except Exception:
                log.exception("טיפול בלחיצה נכשל")
        return len(updates)

    def run_forever(self, stop: threading.Event | None = None,
                    sleep: Callable[[float], None] = time.sleep) -> None:
        stop = stop or threading.Event()
        self.startup()
        while not stop.is_set():
            try:
                self.tick()
            except Exception:
                log.exception("שגיאה בבוט האישור, ממשיכים בעוד 10 שניות")
                sleep(10)

    def startup(self) -> None:
        """בעליית הבוט: טיוטה שנקטעה באמצע פרסום (הפעלה מחדש) מסומנת כנכשלה."""
        log.info("בוט האישור פועל (מצב %s%s, סלוטים: %s, %s, פרסום: %s)",
                 self.settings.get("mode", "approve"), ", מושהה" if self.paused() else "",
                 ", ".join(self.settings["slots"]), self.settings["timezone"], " + ".join(self.platforms()) or "כבוי - אין טוקן")
        for row in queue.recover_interrupted(self.db_path, self.now_fn()):
            log.warning("טיוטה %d נקטעה באמצע פרסום - סומנה כנכשלה", row["id"])
            self._edit(row, *failed_message(row, "הפרסום נקטע באמצע. לבדוק בדף לפני ניסיון חוזר."))
        for row in queue.recover_tiktok(self.db_path, self.now_fn()):
            log.warning("TikTok לטיוטה %d נקטע באמצע ההעלאה", row["id"])
            self._notify(f"⚠️ <b>TikTok נקטע באמצע ההעלאה</b> · {_head(row)}\n"
                         "הבוט הופעל מחדש. לבדוק באפליקציה של TikTok אם הסרטון עלה. לא נשלח שוב אוטומטית.")

    def tick(self) -> None:
        """סבב אחד של הלולאה (גם לסימולציה בבדיקות)."""
        self.expire()
        self.maybe_send_report()
        self.send_reminders()
        self.prepare_upcoming()
        self.publish_due()
        self.run_interval_jobs()
        self.poll_once()
        self.publish_due()  # "פרסם עכשיו" שנלחץ הרגע - בלי לחכות לסבב הבא


def start_in_thread(bot: ApprovalBot) -> threading.Thread:
    """מצב add-on: הבוט רץ ב-thread לצד המתזמן היומי."""
    thread = threading.Thread(target=bot.run_forever, name="approval-bot", daemon=True)
    thread.start()
    return thread


def created_now(now: datetime, tz_name: str) -> datetime:
    """זמן יצירה עם אזור זמן. now בלי אזור זמן = שעון המערכת (כמו datetime.now())."""
    from zoneinfo import ZoneInfo
    if now.tzinfo is None:
        now = now.astimezone()  # שעון המערכת, יהיה אשר יהיה אזור הזמן של הקונטיינר
    return now.astimezone(ZoneInfo(tz_name))
