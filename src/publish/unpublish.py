"""/unpublish: הסרת פוסט מכל מקום - פייסבוק, אינסטגרם, ערוץ הטלגרם והאתר.

- מזהה טיוטה (מספר קטן) = הטיוטה הזו; מזהה מוצר = כל הטיוטות שפורסמו של המוצר.
- לפני המחיקה: הודעה עם מה שיימחק, ו-✅ / ❌. בלי ✅ לא נמחק כלום.
- פייסבוק: DELETE ל-Graph (הריל / הפוסט, בטוקן של הדף).
- אינסטגרם: DELETE ל-media (נתמך ב-Graph מסוף 2025, דורש instagram_manage_contents). נכשל -
  הודעה שצריך למחוק ידנית, עם קישור לפוסט.
- ערוץ הטלגרם: deleteMessage למזהה ההודעה שנשמר בפרסום (פוסטים מלפני 0.19.0 - ידנית).
- האתר: המוצר מוסתר מהקטלוג (catalog_status), ודף המוצר נמחק בעדכון הבא של האתר.
"""

from __future__ import annotations

import html
import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from src.core.events import get_state, record_event, set_state
from src.publish.channel import STATE_MESSAGE, STATE_POSTED

log = logging.getLogger(__name__)

STATE_DONE = "unpublished:{id}"
GRAPH_MISSING = (100, 803)        # האובייקט לא קיים (כבר נמחק)
DRAFT_ID_MAX_DIGITS = 9           # מזהה מוצר ב-AliExpress ארוך הרבה יותר


def _rows(db_path: Path, sql: str, args: tuple) -> list[dict]:
    if not db_path.exists():
        return []
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql, args).fetchall()]
        except sqlite3.OperationalError:
            return []


def find(db_path: Path, ident: str) -> tuple[str, list[dict]]:
    """("draft" / "product", הטיוטות). מזהה טיוטה קודם (מספר קצר), אחרת מזהה מוצר."""
    ident = str(ident).strip()
    if not ident.isdigit():
        return "", []
    if len(ident) <= DRAFT_ID_MAX_DIGITS:
        rows = _rows(db_path, "SELECT * FROM drafts WHERE id=?", (int(ident),))
        if rows:
            return "draft", rows
    rows = _rows(db_path, "SELECT * FROM drafts WHERE product_id=? AND (fb_url IS NOT NULL AND fb_url != ''"
                          " OR ig_url IS NOT NULL AND ig_url != '' OR status='published') ORDER BY id", (ident,))
    return ("product", rows) if rows else ("", [])


def targets(db_path: Path, row: dict) -> dict:
    """מה יש למחוק לטיוטה: מזהים וקישורים לכל פלטפורמה."""
    return {
        "fb_id": str(row.get("fb_video_id") or row.get("fb_post_id") or ""),
        "fb_url": str(row.get("fb_url") or ""),
        "ig_id": str(row.get("ig_media_id") or ""),
        "ig_url": str(row.get("ig_url") or ""),
        "channel": bool(get_state(db_path, STATE_POSTED.format(id=row["id"]))),
        "channel_message": str(get_state(db_path, STATE_MESSAGE.format(id=row["id"])) or ""),
    }


def _name(row: dict) -> str:
    return html.escape(str(row.get("short_name") or row.get("title") or row.get("product_id") or ""))


def confirm_text(db_path: Path, kind: str, rows: list[dict]) -> str:
    """ההודעה לפני המחיקה: מה יימחק בכל טיוטה."""
    head = rows[0]
    scope = (f"טיוטה #{head['id']}" if kind == "draft"
             else f"מוצר <code>{html.escape(str(head['product_id']))}</code> ({len(rows)} טיוטות)")
    lines = [f"🗑️ <b>להסיר מכל מקום?</b> {scope} · {_name(head)}"]
    for row in rows:
        t = targets(db_path, row)
        parts = []
        if t["fb_id"]:
            parts.append("פייסבוק")
        if t["ig_id"]:
            parts.append("אינסטגרם")
        if t["channel"]:
            parts.append("ערוץ הטלגרם" + ("" if t["channel_message"] else " (ידנית)"))
        done = " · כבר הוסר" if get_state(db_path, STATE_DONE.format(id=row["id"])) else ""
        lines.append(f"• #{row['id']}: {', '.join(parts) or 'אין פוסטים'}{done}")
    lines.append("• האתר: המוצר יוסתר ודף המוצר יימחק")
    lines.append("\nהמחיקה בפייסבוק ובאינסטגרם סופית.")
    return "\n".join(lines)


def _code(exc) -> int | None:
    try:
        return int(getattr(exc, "code", None))
    except (TypeError, ValueError):
        return None


def _delete_graph(publisher, object_id: str, page: bool) -> str:
    """"ok" / "missing" / הודעת שגיאה (בלי טוקנים - MetaError כבר ממסך)."""
    from src.publish.meta import MetaError
    try:
        token = publisher.page_token() if page else publisher.token
        data = publisher._request("DELETE", object_id, token)
    except MetaError as exc:
        return "missing" if _code(exc) in GRAPH_MISSING else (str(exc)[:200] or "שגיאה")
    return "ok" if (data or {}).get("success", True) else "Graph לא אישר את המחיקה"


def execute(db_path: Path, rows: list[dict], publisher, channel_sender, now: datetime | None = None) -> list[str]:
    """מוחק את הפוסטים של הטיוטות ומסתיר את המוצרים מהאתר. מחזיר שורות לדוח בטלגרם."""
    from src.publish.catalog_status import set_hidden
    lines: list[str] = []
    for row in rows:
        t = targets(db_path, row)
        lines.append(f"<b>#{row['id']}</b> {_name(row)}")
        if t["fb_id"]:
            if publisher is None or not publisher.facebook_enabled:
                lines.append(f"⚠️ פייסבוק: אין חיבור ל-Meta - למחוק ידנית: {html.escape(t['fb_url'])}")
            else:
                result = _delete_graph(publisher, t["fb_id"], page=True)
                lines.append("✅ פייסבוק: נמחק" if result == "ok" else "✅ פייסבוק: כבר לא קיים"
                             if result == "missing" else
                             f"❌ פייסבוק: {html.escape(result)} - למחוק ידנית: {html.escape(t['fb_url'])}")
        if t["ig_id"]:
            result = _delete_graph(publisher, t["ig_id"], page=False) if publisher is not None else "אין חיבור ל-Meta"
            if result in ("ok", "missing"):
                lines.append("✅ אינסטגרם: נמחק" if result == "ok" else "✅ אינסטגרם: כבר לא קיים")
            else:
                lines.append(f"⚠️ אינסטגרם: ה-API לא מחק ({html.escape(result)}). "
                             f"למחוק ידנית: {html.escape(t['ig_url']) or 'הקישור לא נשמר'}")
        if t["channel"]:
            if t["channel_message"] and channel_sender is not None:
                try:
                    channel_sender.delete_message(int(t["channel_message"]))
                    lines.append("✅ ערוץ הטלגרם: נמחק")
                except Exception as exc:
                    text = str(exc)[:200]
                    lines.append("✅ ערוץ הטלגרם: כבר לא קיים" if "not found" in text.lower() else
                                 f"⚠️ ערוץ הטלגרם: {html.escape(text)} - למחוק ידנית")
            else:
                lines.append("⚠️ ערוץ הטלגרם: מזהה ההודעה לא נשמר (פוסט ישן) - למחוק ידנית")
        set_state(db_path, STATE_DONE.format(id=row["id"]), (now or datetime.now()).isoformat(timespec="seconds"))
    for source, product_id in sorted({(r["source"], str(r["product_id"])) for r in rows}):
        set_hidden(db_path, product_id, True, now, source=source, reason="הוסר מכל מקום (/unpublish)")
    lines.append("✅ האתר: המוצר הוסתר")
    record_event(db_path, "שליטה", f"/unpublish {', '.join(str(r['id']) for r in rows)}", at=now, level="info")
    log.info("unpublish: %s", " | ".join(lines).replace("<b>", "").replace("</b>", ""))
    return lines
