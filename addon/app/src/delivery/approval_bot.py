"""בוט האישור: כפתורי ✅ פרסם / ❌ דלג בטלגרם, ותור הפרסום.

הבוט מושך לחיצות ב-getUpdates (long polling), כך שלא צריך כתובת ציבורית
או פורט פתוח ב-Home Assistant. רק לחיצות מה-chat_id שהוגדר מטופלות.
"""

from __future__ import annotations

import html
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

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


def _head(row: dict) -> str:
    return f"{html.escape((row.get('title') or '')[:80])} · ₪{row.get('price_ils')}"


def track_title(filename: str) -> str:
    """freepd_happy_whistling_ukulele.mp3 -> Happy Whistling Ukulele"""
    stem = Path(filename).stem.removeprefix("freepd_")
    return stem.replace("_", " ").title()


def pending_message(row: dict, index: int | None = None, total: int | None = None):
    label = f"טיוטה {index}/{total}" if index else "טיוטה"
    music = f"\n🎵 {html.escape(track_title(row['music_track']))}" if row.get("music_track") else ""
    text = f"🗳️ <b>{label}</b> · {_head(row)}{music}\nלפרסם כ-Reel בפייסבוק ובאינסטגרם?"
    return text, [[("✅ פרסם", f"pub:{row['id']}"), ("❌ דלג", f"skip:{row['id']}")]]


def queued_message(row: dict, slot: datetime, now: datetime):
    text = f"⏳ <b>בתור לפרסום</b> · {slot_text(slot, now)}\n{_head(row)}"
    return text, [[("↩️ ביטול", f"undo:{row['id']}")]]


def skipped_message(row: dict):
    return f"❌ <b>דולג</b> · {_head(row)}", None


def expired_message(row: dict, hours: float):
    return f"⌛ <b>פג תוקף</b> (לא אושר תוך {hours:g} שעות) · {_head(row)}", None


class ApprovalBot:
    def __init__(self, sender: TelegramSender, db_path: Path, settings: dict,
                 now_fn: Callable[[], datetime] | None = None):
        self.sender = sender
        self.db_path = db_path
        self.settings = settings
        self.now_fn = now_fn or (lambda: queue.local_now(settings["timezone"]))
        self.offset: int | None = None

    # ---------- לחיצות ----------

    def handle_update(self, update: dict) -> None:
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
            return f"✅ בתור: {slot_text(slot, now)}"
        if action == "skip":
            if not queue.skip(self.db_path, draft_id, now):
                return f"כבר טופלה ({row['status']})"
            log.info("טיוטה %d (%s) דולגה", draft_id, row["product_id"])
            self._edit(row, *skipped_message(row))
            return "❌ דולג"
        if action == "undo":
            if not queue.unqueue(self.db_path, draft_id, now):
                return f"אי אפשר לבטל ({row['status']})"
            log.info("האישור לטיוטה %d (%s) בוטל", draft_id, row["product_id"])
            self._edit(row, *pending_message(row))
            return "↩️ בוטל, הטיוטה ממתינה שוב"
        return "פעולה לא מוכרת"

    def _edit(self, row: dict, text: str, buttons) -> None:
        if row.get("telegram_message_id"):
            self.sender.edit_text(row["telegram_message_id"], text, buttons)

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
        updates = self.sender.get_updates(self.offset, int(self.settings["poll_seconds"]))
        for update in updates:
            # offset מתקדם לפני הטיפול: לחיצה שנכשלה לא תחזור בלולאה אינסופית
            self.offset = update["update_id"] + 1
            try:
                self.handle_update(update)
            except Exception:
                log.exception("טיפול בלחיצה נכשל")
        return len(updates)

    def run_forever(self, stop: threading.Event | None = None,
                    sleep: Callable[[float], None] = time.sleep) -> None:
        stop = stop or threading.Event()
        log.info("בוט האישור פועל (סלוטים: %s, %s)", ", ".join(self.settings["slots"]),
                 self.settings["timezone"])
        while not stop.is_set():
            try:
                self.expire()
                self.poll_once()
            except Exception:
                log.exception("שגיאה בבוט האישור, ממשיכים בעוד 10 שניות")
                sleep(10)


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
