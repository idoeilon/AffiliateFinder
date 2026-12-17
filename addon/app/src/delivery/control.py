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
/site                       בנייה ודחיפה של האתר עכשיו (ברקע)
/unpublish ID               הסרת פוסט מפייסבוק, אינסטגרם, הערוץ והאתר - אחרי ✅ (טיוטה או מוצר)
/cost סכום מטבע תיאור        רישום עלות ידנית (ILS / USD) - "ידני" בדוח הכספים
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
/forget ID · /hide ID · /unhide ID · /site
/unpublish ID · /cost סכום מטבע תיאור · /help"""

BACKGROUND = ("run", "categories", "check", "supervisor", "site")


class Control:
    """actions: שם -> פונקציה בלי פרמטרים שמחזירה טקסט להודעה (run, categories, check, supervisor).
    feature_states: () -> {שם: (פעיל, מה-DB)}. reconfigure: () -> None, אחרי כל שינוי."""

    def __init__(self, db_path: Path, notify: Callable[[str], None], now_fn: Callable,
                 actions: dict[str, Callable[[], str]] | None = None,
                 feature_states: Callable[[], dict] | None = None,
                 reconfigure: Callable[[], None] | None = None,
                 report: Callable[[], str] | None = None,
                 background: bool = True, site_update: Callable[[], object] | None = None,
                 finance: Callable[[], dict] | None = None,
                 services: Callable[[], tuple] | None = None,
                 send: Callable | None = None, edit: Callable | None = None):
        self.db_path = db_path
        self.notify = notify
        self.now_fn = now_fn
        self.actions = dict(actions or {})
        self.feature_states = feature_states or (lambda: {})
        self.reconfigure = reconfigure or (lambda: None)
        self.report = report
        self.background = background
        self.site_update = site_update      # בנייה ודחיפה של האתר (/hide /unhide /site). None = כבוי
        self.actions.setdefault("site", self._site_text)
        self.finance = finance or (lambda: {})          # finance_settings (שער הדולר ל-/cost)
        # /unpublish: () -> (MetaPublisher או None, שולח לערוץ או None); send(text, buttons) -> message_id;
        # edit(message_id, text, buttons)
        self.services = services or (lambda: (None, None))
        self.send = send
        self.edit = edit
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
        note = "\n(האתר כבוי - יחול כשיופעל)"
        if self.site_update:
            try:
                if self.site_update() in ("pushed", "unchanged"):
                    note = ""
            except Exception as exc:
                log.error("עדכון האתר אחרי /hide נכשל: %s", type(exc).__name__)
                note = "\n⚠️ עדכון האתר נכשל - יתעדכן בסבב הבא (או /site)"
        self.notify((f"🙈 {pid} הוסתר מהקטלוג ודף המוצר נמחק" if hidden
                     else f"👀 {pid} חזר לקטלוג (אם העמלה מאומתת והפוסט קיים)") + note)

    def cmd_hide(self, args) -> None:
        self._catalog(args, True)

    def cmd_unhide(self, args) -> None:
        self._catalog(args, False)

    # ---------- /site ----------

    def _site_text(self) -> str:
        if not self.site_update:
            return "🌐 האתר כבוי (bio_enabled / bio_repo / bio_github_token)"
        result = self.site_update()
        if result == "pushed":
            return "🌐 האתר עודכן ונדחף ל-GitHub (GitHub Pages מתעדכן תוך דקה-שתיים)"
        if result == "unchanged":
            return "🌐 האתר כבר מעודכן - אין שינויים לדחוף"
        return f"🌐 האתר: {html.escape(str(result or 'כבוי'))}"

    # ---------- /cost ----------

    def cmd_cost(self, args) -> None:
        from src.finance.ledger import parse_currency, record_manual
        usage = "שימוש: /cost &lt;סכום&gt; &lt;מטבע&gt; &lt;תיאור&gt;\nלמשל: /cost 20 USD דומיין לשנה"
        try:
            amount = float(args[0].replace(",", "")) if args else 0.0
        except ValueError:
            amount = 0.0
        currency = parse_currency(args[1]) if len(args) > 1 else None
        description = " ".join(args[2:]).strip()
        if amount <= 0 or not currency or not description:
            self.notify(usage + ("\nמטבע: ILS או USD" if len(args) > 1 and not currency else ""))
            return
        rate = float((self.finance() or {}).get("usd_to_ils") or 3.3)
        usd = record_manual(self.db_path, amount, currency, description, rate, self.now_fn())
        from src.core.events import record_event
        record_event(self.db_path, "שליטה", f"/cost {amount:g} {currency}", at=self.now_fn(), level="info")
        shown = f"₪{amount:,.2f}" if currency == "ILS" else f"${amount:,.2f} (₪{usd * rate:,.2f})"
        self.notify(f"🧾 נרשמה עלות ידנית: {shown} · {html.escape(description)}\nבדוח הכספים תחת \"ידני\"")

    # ---------- /unpublish ----------

    def cmd_unpublish(self, args) -> None:
        from src.publish import unpublish
        ident = (args[0].strip() if args else "")
        kind, rows = unpublish.find(self.db_path, ident)
        if not rows:
            self.notify("שימוש: /unpublish &lt;מזהה טיוטה או product_id&gt;" if not ident.isdigit()
                        else f"לא נמצאה טיוטה או מוצר שפורסם עם המזהה {html.escape(ident)}")
            return
        action = "unpd" if kind == "draft" else "unpp"
        buttons = [[("✅ למחוק מכל מקום", f"{action}:{rows[0]['id']}"), ("❌ ביטול", f"unpx:{rows[0]['id']}")]]
        text = unpublish.confirm_text(self.db_path, kind, rows)
        if self.send:
            self.send(text, buttons)
        else:
            self.notify(text)

    def handle_button(self, action: str, draft_id: int, message_id: int | None = None) -> str:
        """כפתורי /unpublish: unpd (טיוטה) / unpp (כל המוצר של הטיוטה) / unpx (ביטול)."""
        from src.publish import queue, unpublish
        row = queue.get_draft(self.db_path, draft_id)
        if not row:
            return "הטיוטה לא נמצאה"
        if action == "unpx":
            self._edit(message_id, f"↩️ ההסרה בוטלה (#{draft_id}) - לא נמחק כלום")
            return "בוטל"
        if action not in ("unpd", "unpp"):
            return "פעולה לא מוכרת"
        rows = [row] if action == "unpd" else unpublish.find(self.db_path, str(row["product_id"]))[1] or [row]
        if all(unpublish.get_state(self.db_path, unpublish.STATE_DONE.format(id=r["id"])) for r in rows):
            return "כבר הוסר"
        if not self._busy.acquire(blocking=False):
            return f"⏳ כבר רץ: /{self._running}. לנסות שוב כשיסתיים"
        self._running = "unpublish"
        self._edit(message_id, f"🗑️ מוחק את #{draft_id}...")

        def work():
            try:
                publisher, channel_sender = self.services()
                lines = unpublish.execute(self.db_path, rows, publisher, channel_sender, self.now_fn())
                note = ""
                if self.site_update:
                    try:
                        self.site_update()
                    except Exception as exc:
                        log.error("עדכון האתר אחרי /unpublish נכשל: %s", type(exc).__name__)
                        note = "\n⚠️ עדכון האתר נכשל - יתעדכן בסבב הבא (או /site)"
                text = "🗑️ <b>הוסר</b>\n" + "\n".join(lines) + note
                if not self._edit(message_id, text):
                    self.notify(text)
            except Exception as exc:
                log.exception("/unpublish נכשל")
                self.notify(f"❌ /unpublish נכשל: {type(exc).__name__}")
            finally:
                self._running = ""
                self._busy.release()
        if self.background:
            threading.Thread(target=work, name="telegram-unpublish", daemon=True).start()
        else:
            work()
        return "🗑️ מוחק..."

    def _edit(self, message_id: int | None, text: str) -> bool:
        if not (self.edit and message_id):
            return False
        try:
            self.edit(message_id, text, None)
            return True
        except Exception:
            log.exception("עדכון הודעת /unpublish נכשל")
            return False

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
