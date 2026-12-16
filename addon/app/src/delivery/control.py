"""שליטה מטלגרם (telegram_control, כבוי כברירת מחדל). רק מה-chat_id המורשה - הבדיקה בבוט.

/mode approve|auto          מצב פרסום, נשמר ב-DB (גובר על options עד /reset mode)
/features                   רשימת הפיצ'רים ומצבם (on/off, ומאיפה הערך)
/enable X  /disable X       החלפה בזמן ריצה, נשמר ב-DB (גובר על options עד /reset X)
/reset X                    חזרה לערך מה-options (X = פיצ'ר או mode)
/run                        מחזור איתור + תוכן עכשיו (ברקע)
/report                     הדוח היומי עכשיו
/categories                 הקטגוריות ב-AliExpress (כמו --list-categories)
/check                      בדיקת כל החיבורים ✅/❌
/supervisor                 סבב של המפקח עכשיו, עם כל הממצאים
/forget ID                  בקשת מחיקה: רשומות תגובה->לינק לפי מזהה משתמש או תגובה
/hide ID  /unhide ID         הסתרה ידנית של מוצר מאתר הקטלוג (ודף המוצר נמחק) / החזרה
/help

כל שינוי נרשם ב-events (kind "שליטה"). פעולות ארוכות רצות ב-thread, אחת בכל פעם.
"""

from __future__ import annotations

import html
import logging
import threading
from pathlib import Path
from typing import Callable

from src.core import features

log = logging.getLogger(__name__)

HELP = """🎛️ <b>פקודות</b>
/status · /pause · /resume
/mode approve|auto
/features · /enable X · /disable X · /reset X
/run · /report · /categories · /check · /supervisor
/forget ID · /hide ID · /unhide ID · /help"""

BACKGROUND = ("run", "categories", "check", "supervisor")


class Control:
    """actions: שם -> פונקציה בלי פרמטרים שמחזירה טקסט להודעה (run, categories, check, supervisor).
    feature_states: () -> {שם: (פעיל, מה-DB)}. reconfigure: () -> None, אחרי כל שינוי."""

    def __init__(self, db_path: Path, notify: Callable[[str], None], now_fn: Callable,
                 actions: dict[str, Callable[[], str]] | None = None,
                 feature_states: Callable[[], dict] | None = None,
                 reconfigure: Callable[[], None] | None = None,
                 report: Callable[[], str] | None = None,
                 background: bool = True, site_update: Callable[[], object] | None = None):
        self.db_path = db_path
        self.notify = notify
        self.now_fn = now_fn
        self.actions = actions or {}
        self.feature_states = feature_states or (lambda: {})
        self.reconfigure = reconfigure or (lambda: None)
        self.report = report
        self.background = background
        self.site_update = site_update      # בנייה ודחיפה של האתר (/hide /unhide). None = כבוי
        self._busy = threading.Lock()
        self._running = ""

    def handle(self, command: str, args: list[str]) -> bool:
        """True אם הפקודה טופלה כאן."""
        handler = getattr(self, "cmd_" + command.lstrip("/"), None)
        if handler is None:
            return False
        handler(args)
        return True

    def _changed(self, text: str) -> None:
        try:
            self.reconfigure()
        except Exception:
            log.exception("החלת השינוי נכשלה")
            text += "\n⚠️ השינוי נשמר, אבל ההחלה נכשלה - יחול בהפעלה הבאה"
        self.notify(text)

    def cmd_help(self, args) -> None:
        self.notify(HELP)

    def cmd_mode(self, args) -> None:
        mode = (args[0].lower() if args else "")
        if mode not in ("auto", "approve"):
            self.notify("שימוש: /mode approve או /mode auto")
            return
        features.set_mode(self.db_path, mode, self.now_fn())
        log.info("מצב פרסום שונה מטלגרם: %s", mode)
        self._changed(f"🔁 מצב פרסום: <b>{mode}</b> (נשמר, גובר על options עד /reset mode)")

    def cmd_features(self, args) -> None:
        states = self.feature_states()
        lines = ["🧩 <b>פיצ'רים</b>"]
        for name, (_, description) in features.FEATURES.items():
            on, from_db = states.get(name, (False, False))
            lines.append(f"{'🟢' if on else '⚪'} <code>{name}</code> - {description}"
                         + (" · <i>מטלגרם</i>" if from_db else ""))
        lines.append("\n/enable X · /disable X · /reset X")
        self.notify("\n".join(lines))

    def _toggle(self, args, on: bool) -> None:
        name = (args[0].lower() if args else "")
        if name not in features.FEATURES:
            self.notify(f"פיצ'ר לא מוכר: {html.escape(name) or '-'}\nהרשימה: /features")
            return
        features.set_feature(self.db_path, name, on, self.now_fn())
        log.info("פיצ'ר %s %s מטלגרם", name, "הודלק" if on else "כובה")
        self._changed(f"{'🟢' if on else '⚪'} <b>{name}</b> {'הודלק' if on else 'כובה'} "
                      "(נשמר, גובר על options עד /reset)")

    def cmd_enable(self, args) -> None:
        self._toggle(args, True)

    def cmd_disable(self, args) -> None:
        self._toggle(args, False)

    def cmd_reset(self, args) -> None:
        name = (args[0].lower() if args else "")
        if name != "mode" and name not in features.FEATURES:
            self.notify("שימוש: /reset &lt;פיצ'ר&gt; או /reset mode")
            return
        had = features.reset(self.db_path, name, self.now_fn())
        self._changed(f"↩️ <b>{name}</b>: חזרה לערך מה-options" if had else f"ל-{name} לא היה ערך מטלגרם")

    def cmd_report(self, args) -> None:
        if self.report:
            self.notify(self.report())

    def cmd_forget(self, args) -> None:
        from src.core.events import record_event
        from src.engage.comment_links import forget_user
        if not args:
            self.notify("שימוש: /forget &lt;מזהה משתמש או מזהה תגובה&gt;")
            return
        from src.engage.engagement import forget_user as forget_engagement
        removed = forget_user(self.db_path, args[0]) + forget_engagement(self.db_path, args[0])
        record_event(self.db_path, "שליטה", f"/forget: נמחקו {removed} רשומות", at=self.now_fn(), level="info")
        self.notify(f"🗑️ נמחקו {removed} רשומות של תגובה→לינק ומעורבות")

    def _catalog(self, args, hidden: bool) -> None:
        from src.core.events import record_event
        from src.publish.catalog_status import set_hidden
        pid = (args[0].strip() if args else "")
        if not pid.isdigit():
            self.notify(f"שימוש: /{'hide' if hidden else 'unhide'} &lt;product_id&gt;")
            return
        set_hidden(self.db_path, pid, hidden, self.now_fn())
        record_event(self.db_path, "שליטה", f"/{'hide' if hidden else 'unhide'} {pid}", at=self.now_fn(), level="info")
        note = ""
        if self.site_update:
            try:
                self.site_update()
            except Exception as exc:
                log.error("עדכון האתר אחרי /hide נכשל: %s", type(exc).__name__)
                note = "\n⚠️ עדכון האתר נכשל - יתעדכן בסבב הבא"
        else:
            note = "\n(האתר כבוי - יחול כשיופעל)"
        self.notify((f"🙈 {pid} הוסתר מהקטלוג ודף המוצר נמחק" if hidden
                     else f"👀 {pid} חזר לקטלוג (אם העמלה מאומתת והפוסט קיים)") + note)

    def cmd_hide(self, args) -> None:
        self._catalog(args, True)

    def cmd_unhide(self, args) -> None:
        self._catalog(args, False)

    def __getattr__(self, name: str):
        # /run /categories /check /supervisor - פעולות ארוכות, ברקע
        if name.startswith("cmd_") and name[4:] in BACKGROUND:
            return lambda args, action=name[4:]: self._start(action)
        raise AttributeError(name)

    def _start(self, action: str) -> None:
        fn = self.actions.get(action)
        if fn is None:
            self.notify(f"/{action} לא זמין כאן")
            return
        if not self._busy.acquire(blocking=False):
            self.notify(f"⏳ כבר רץ: /{self._running}. לנסות שוב כשיסתיים")
            return
        self._running = action
        if action == "run":
            from src.core.events import record_event
            record_event(self.db_path, "שליטה", "/run", at=self.now_fn(), level="info")
            self.notify("🏃 מתחיל מחזור איתור + תוכן...")

        def work():
            try:
                self.notify(fn())
            except Exception as exc:
                log.exception("/%s נכשל", action)
                self.notify(f"❌ /{action} נכשל: {type(exc).__name__}")
            finally:
                self._running = ""
                self._busy.release()
        if self.background:
            threading.Thread(target=work, name=f"telegram-{action}", daemon=True).start()
        else:
            work()
