"""סינון לפי קהל: לכל מוצר Claude (מודל זול) מחליט אם הוא מתאים לקהל, ואם הוא בנישה.

- audience_fit: האם ישראלי/ת בני 25–45 עם בית או דירה היו קונים את זה לעצמם או לבית
- is_core_niche: בית ומטבח

קריאה אחת (batch) לכל המוצרים שעוד אין להם החלטה; ההחלטות נשמרות בטבלת audience
ב-DB, כך שמוצר מסווג פעם אחת. מוצר עם audience_fit=false לא נכנס לטיוטות בכלל.

חלוקת הטיוטות: core_share (80%) מ-fit + core, והשאר "מציאה חמה" (wildcard) מ-fit בלי core,
מהנמכרים ביותר. כל טיוטה מתויגת slot_type: core / wildcard.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from datetime import datetime
from pathlib import Path

from src.core.models import Product

log = logging.getLogger(__name__)

AUDIENCE_DEFAULTS = {
    "enabled": False,              # מופעל ב-settings.yaml (content.audience.enabled)
    "model": "claude-haiku-5-5",   # מודל זול: שאלת כן/לא על כותרת
    "effort": "low",
    "core_share": 0.8,             # חלק הטיוטות מהנישה (השאר wildcard)
    "batch_size": 60,              # כמה מוצרים בקריאה אחת
    "max_tokens": 8000,
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS audience (
    source TEXT NOT NULL,
    product_id TEXT NOT NULL,
    audience_fit INTEGER NOT NULL,
    is_core_niche INTEGER NOT NULL,
    reason TEXT,
    model TEXT,
    decided_at TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT 'default',  -- חשבון (ריבוי חשבונות)
    PRIMARY KEY (source, product_id)
);
"""

SYSTEM = """אתה מסווג מוצרים לעמוד תוכן ישראלי על בית ומטבח.
לכל מוצר ענה על שתי שאלות:
1. audience_fit: האם ישראלי/ת בני 25–45 עם בית או דירה היו קונים את זה לעצמם או לבית?
   false למוצרים לקהל אחר (ילדים/בני נוער, אספנים, צבא/ציד, רכב, מקצועי/תעשייתי, מבוגרים),
   למוצרים לא חוקיים או מסוכנים, ולמוצרים שרוב הקהל הזה לא היה צריך.
2. is_core_niche: האם המוצר שייך לבית ומטבח (כלי מטבח, בישול ואפייה, אחסון וארגון,
   ניקיון, כביסה, אמבטיה, תאורה ועיצוב לבית)? מוצר אישי (גאדג'ט, אופנה, טיפוח) = false.
סט קוביות בנייה בעיצוב מקורי (פרחים, צמחים, בתים, רכבים כלליים, קישוט לשולחן) = מתנה / עיצוב לבית:
   audience_fit true, is_core_niche false. סט עם LEGO, זיכיון, דמויות מוכרות או לילדים קטנים = false.
reason: עד 8 מילים בעברית.
החזר תשובה לכל id שקיבלת, בלי להשמיט."""

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "audience_fit": {"type": "boolean"},
                    "is_core_niche": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "audience_fit", "is_core_niche", "reason"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["items"],
    "additionalProperties": False,
}


class AudienceError(RuntimeError):
    pass


def audience_settings(config: dict) -> dict:
    return {**AUDIENCE_DEFAULTS, **((config.get("content") or {}).get("audience") or {})}


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    return conn


def load_decisions(db_path: Path) -> dict[tuple[str, str], dict]:
    """(source, id) -> {audience_fit, is_core_niche, reason}."""
    if not db_path.exists():
        return {}
    with _connect(db_path) as conn:
        return {(s, i): {"audience_fit": bool(f), "is_core_niche": bool(c), "reason": r or ""}
                for s, i, f, c, r in conn.execute(
                    "SELECT source, product_id, audience_fit, is_core_niche, reason FROM audience")}


def save_decisions(db_path: Path, products: dict[str, Product], items: list[dict],
                   model: str, now: datetime) -> int:
    rows = []
    for item in items:
        product = products.get(str(item.get("id")))
        if product is None:   # id שלא שלחנו
            continue
        rows.append((product.source, product.id, int(bool(item["audience_fit"])),
                     int(bool(item["is_core_niche"])), str(item.get("reason", ""))[:200], model,
                     now.isoformat(timespec="seconds")))
    with _connect(db_path) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO audience (source, product_id, audience_fit, is_core_niche, reason,"
            " model, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    return len(rows)


def _message(products: list[Product]) -> str:
    lines = [{"id": p.id, "title": p.title[:140], "category": p.category} for p in products]
    return "סווג את המוצרים:\n" + json.dumps(lines, ensure_ascii=False)


def _ask(client, products: list[Product], cfg: dict) -> list[dict]:
    from src.content.writer import _create
    response = _create(
        client,
        model=cfg["model"],
        max_tokens=int(cfg["max_tokens"]),
        system=SYSTEM,
        messages=[{"role": "user", "content": _message(products)}],
        output_config={"effort": cfg["effort"], "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise AudienceError(f"הסיווג לא הושלם ({response.stop_reason})")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        return list(json.loads(text)["items"])
    except (json.JSONDecodeError, KeyError, TypeError) as exc:
        raise AudienceError(f"JSON לא תקין מהסיווג: {exc}") from exc


def classify(products: list[Product], client, db_path: Path, cfg: dict,
             now: datetime | None = None) -> dict[tuple[str, str], dict]:
    """מסווג מוצרים שעוד אין להם החלטה (קריאה אחת לכל batch_size), ומחזיר את כל ההחלטות.

    כשל בסיווג נרשם ללוג; המוצרים שלא סווגו פשוט לא ייבחרו (לא מנחשים)."""
    now = now or datetime.now()
    decisions = load_decisions(db_path)
    missing = [p for p in products if (p.source, p.id) not in decisions]
    size = max(1, int(cfg["batch_size"]))
    for start in range(0, len(missing), size):
        batch = missing[start:start + size]
        try:
            items = _ask(client, batch, cfg)
        except Exception as exc:
            log.error("סיווג קהל נכשל ל-%d מוצרים: %s", len(batch), exc)
            continue
        saved = save_decisions(db_path, {p.id: p for p in batch}, items, cfg["model"], now)
        log.info("סיווג קהל: %d/%d מוצרים", saved, len(batch))
    return load_decisions(db_path)


def wildcard_slots(count: int, share: float, day_index: int) -> int:
    """כמה מקומות wildcard היום. לאורך זמן בדיוק share מהטיוטות (למשל 20% מ-3 ביום = 3 ב-5 ימים)."""
    if count <= 0 or share <= 0:
        return 0
    return min(count, math.floor((day_index + 1) * count * share) - math.floor(day_index * count * share))


def split_pools(products: list[Product],
                decisions: dict[tuple[str, str], dict]) -> tuple[list[Product], list[Product]]:
    """(core, wildcard): רק audience_fit=true. מוצר בלי החלטה לא נכנס."""
    core, wild = [], []
    for p in products:
        d = decisions.get((p.source, p.id))
        if not d or not d["audience_fit"]:
            continue
        (core if d["is_core_niche"] else wild).append(p)
    return core, wild


def pick_wildcards(pool: list[Product], count: int) -> list[Product]:
    """המציאות החמות: הנמכרים ביותר."""
    return sorted(pool, key=lambda p: p.orders or 0, reverse=True)[:max(0, count)]
