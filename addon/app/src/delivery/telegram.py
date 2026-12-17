"""שליחת טיוטות לטלגרם (צ'אט פרטי): תמונה, כל טקסט בבלוק נפרד להעתקה, והריל כסרטון.

בלוק <pre> בטלגרם = לחיצה אחת מעתיקה את כל הטקסט.
מגבלות טלגרם: כיתוב לתמונה עד 1024 תווים, הודעה עד 4096.
"""

from __future__ import annotations

import html
import json
import time
import logging
from pathlib import Path

import requests

from src.content.text import orders_text
from src.content.writer import Draft

log = logging.getLogger(__name__)

API = "https://api.telegram.org/bot{token}/{method}"
CAPTION_LIMIT = 1024
# מקום לכותרת ולתגיות ה-HTML מסביב לבלוק, והגנה מפני escape שמאריך את הטקסט
CHUNK = 3500


class TelegramError(RuntimeError):
    pass


def split_text(text: str, limit: int = CHUNK) -> list[str]:
    """מפצל טקסט ארוך לחלקים עד limit תווים, בשבירת שורה כשאפשר."""
    parts: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        parts.append(text[:cut])
        text = text[cut:].lstrip("\n")
    parts.append(text)
    return parts


def _keyboard(buttons: list[list[tuple[str, str]]]) -> str:
    return json.dumps({"inline_keyboard": [[{"text": text, "callback_data": data}
                                            for text, data in row] for row in buttons]},
                      ensure_ascii=False)


class TelegramSender:
    def __init__(self, token: str, chat_id: str, session=None, timeout: float = 60,
                 retry_delay: float = 3):
        if not token or not chat_id:
            raise TelegramError("חסרים telegram_bot_token / telegram_chat_id")
        self.token = token
        self.chat_id = str(chat_id)
        self.session = session or requests.Session()
        self.timeout = timeout
        self.retry_delay = retry_delay
        self.sleep = time.sleep

    def _post(self, method: str, payload: dict, files: dict | None, timeout: float | None = None):
        """POST עם ניסיון חוזר אחד על timeout/ניתוק. כישלון סופי -> TelegramError."""
        for attempt in (1, 2):
            if files:  # בניסיון חוזר הקובץ נקרא מההתחלה
                for item in files.values():
                    item[1].seek(0)
            kwargs = {"files": files} if files else {}
            try:
                return self.session.post(API.format(token=self.token, method=method),
                                         data=payload, timeout=timeout or self.timeout, **kwargs)
            except (requests.Timeout, requests.ConnectionError) as exc:
                reason = f"{type(exc).__name__}: {exc}".replace(self.token, "***")
                if attempt == 2:
                    log.error("טלגרם %s: ניסיון 2/2 נכשל (%s)", method, reason)
                    raise TelegramError(f"{method}: {type(exc).__name__}") from None
                log.warning("טלגרם %s: ניסיון 1/2 נכשל (%s), מנסים שוב בעוד %g שניות",
                            method, reason, self.retry_delay)
                self.sleep(self.retry_delay)

    def _call(self, method: str, payload: dict, files: dict | None = None,
              timeout: float | None = None) -> dict:
        resp = self._post(method, payload, files, timeout)
        try:
            data = resp.json()
        except ValueError:
            raise TelegramError(f"{method}: תשובה לא תקינה (HTTP {resp.status_code})")
        if not data.get("ok"):
            raise TelegramError(f"{method}: {data.get('description', 'שגיאה לא ידועה')}")
        return data

    def send_text(self, text: str, buttons: list[list[tuple[str, str]]] | None = None) -> int | None:
        """הודעה רגילה (HTML). text כבר בפורמט HTML. buttons = שורות של (טקסט, callback_data).

        מחזיר את מזהה ההודעה (לעריכה בהמשך).
        """
        payload = {"chat_id": self.chat_id, "text": text,
                   "parse_mode": "HTML", "disable_web_page_preview": "true"}
        if buttons is not None:
            payload["reply_markup"] = _keyboard(buttons)
        result = self._call("sendMessage", payload).get("result") or {}
        return result.get("message_id")

    def edit_text(self, message_id: int, text: str,
                  buttons: list[list[tuple[str, str]]] | None = None) -> None:
        """מעדכן הודעה קיימת. buttons=None מסיר את הכפתורים."""
        try:
            self._call("editMessageText", {"chat_id": self.chat_id, "message_id": message_id,
                                           "text": text, "parse_mode": "HTML",
                                           "disable_web_page_preview": "true",
                                           "reply_markup": _keyboard(buttons or [])})
        except TelegramError as exc:
            if "message is not modified" not in str(exc):  # אותו טקסט בדיוק - לא שגיאה
                raise

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        """סוגר את "השעון" על הכפתור ומציג הודעה קצרה."""
        self._call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:200]})

    def get_updates(self, offset: int | None, wait: int) -> list[dict]:
        """long polling: מחכה עד wait שניות ללחיצות ולפקודות (/pause, /resume) חדשות."""
        payload = {"timeout": wait, "allowed_updates": json.dumps(["callback_query", "message"])}
        if offset is not None:
            payload["offset"] = offset
        return self._call("getUpdates", payload, timeout=wait + 15).get("result") or []

    def send_block(self, title: str, text: str) -> None:
        """כותרת + טקסט בבלוק <pre> להעתקה. טקסט ארוך מפוצל לכמה הודעות."""
        parts = split_text(text)
        for i, part in enumerate(parts, start=1):
            label = title if len(parts) == 1 else f"{title} ({i}/{len(parts)})"
            self.send_text(f"<b>{html.escape(label)}</b>\n<pre>{html.escape(part)}</pre>")

    def send_video(self, path: str | Path, caption: str) -> int | None:
        """מעלה סרטון (עד 50MB לבוט). הכיתוב כטקסט רגיל, בלי HTML. מחזיר את מזהה ההודעה."""
        with open(path, "rb") as f:
            data = self._call("sendVideo", {"chat_id": self.chat_id, "caption": caption[:CAPTION_LIMIT],
                                            "supports_streaming": "true", "width": "1080", "height": "1920"},
                              files={"video": (Path(path).name, f, "video/mp4")})
        return (data.get("result") or {}).get("message_id")

    def delete_message(self, message_id: int) -> None:
        """מוחק הודעה (בערוץ: הבוט צריך להיות מנהל עם הרשאת מחיקה). כשל -> TelegramError."""
        self._call("deleteMessage", {"chat_id": self.chat_id, "message_id": int(message_id)})

    def send_draft(self, draft: Draft, index: int, total: int) -> None:
        p = draft.product
        link = p.affiliate_url or p.product_url
        caption = (f"<b>{index}/{total} · {html.escape(p.title[:200])}</b>\n"
                   f"₪{draft.price_ils} · {orders_text(p.orders)} · "
                   f"{p.positive_rate if p.positive_rate is not None else '-'}% פידבק חיובי\n"
                   f"קטגוריה: {html.escape(p.category)}\n{html.escape(link)}")
        from src.content.reel_qa import qa_line
        qa = html.escape(qa_line(getattr(draft, "visual_qa", None)))
        if qa:
            caption += f"\n{qa}"
        if len(caption) > CAPTION_LIMIT:  # לא חותכים HTML באמצע: כיתוב מינימלי
            caption = (f"<b>{index}/{total}</b> ₪{draft.price_ils}\n{html.escape(link[:700])}"
                       + (f"\n{qa[:200]}" if qa else ""))
        try:
            if not p.image_url:
                raise TelegramError("אין תמונה")
            self._call("sendPhoto", {"chat_id": self.chat_id, "photo": p.image_url,
                                     "caption": caption, "parse_mode": "HTML"})
        except TelegramError as exc:
            # תמונה שטלגרם לא הצליח למשוך: שולחים את אותו מידע כהודעה רגילה
            log.warning("שליחת תמונה נכשלה (%s), שולחים בלי תמונה", exc)
            self.send_text(caption)
        if draft.warnings:
            self.send_text("⚠️ <b>לבדוק לפני פרסום</b> (הטיוטה לא עמדה בכללים):\n"
                           + html.escape("\n".join(draft.warnings)[:3000]))
        self.send_block("📘 פייסבוק", draft.facebook_post)
        if draft.facebook_first_comment:
            self.send_block("💬 תגובה ראשונה בפייסבוק", draft.facebook_first_comment)
        self.send_block("📸 אינסטגרם", draft.instagram_caption)
        sent_video = False
        if draft.video_path:
            try:
                self.send_video(draft.video_path, draft.reel_caption)
                sent_video = True
            except (TelegramError, OSError) as exc:
                log.warning("שליחת הריל נכשלה (%s), שולחים טקסטים בלבד", exc)
        if not sent_video or len(draft.reel_caption) > CAPTION_LIMIT:
            # בלי סרטון (או כיתוב ארוך מדי לסרטון): הכיתוב והתסריט כבלוקים להעתקה
            self.send_block("🎬 כיתוב לריל", draft.reel_caption)
        if not sent_video:
            self.send_block("🎞️ טקסטים למסך (הריל לא נוצר)", draft.reel_script)
            if draft.voiceover:
                self.send_block("🎙️ קריינות", draft.voiceover)
