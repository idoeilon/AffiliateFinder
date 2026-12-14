"""TikTok בטלגרם לפני כל פרסום (tiktok_interactive), לפי Content Sharing Guidelines של TikTok.

אחרי הפרסום ב-Meta נשלחת הודעת הגדרות לסרטון, במקום פרסום ישיר:
  - שם החשבון שאליו מפרסמים (creator_info)
  - רמת פרטיות: כפתורים לפי privacy_level_options, בלי ערך ברירת מחדל. אי אפשר לפרסם בלי לבחור
  - תגובות / דואט / סטיץ': כבויים כברירת מחדל. מה שהחשבון חוסם לא מוצג
  - תוכן מסחרי (Branded content): כבוי כברירת מחדל, עם הסבר על התווית שתופיע
  - אורך הסרטון מול max_video_post_duration_sec. סרטון ארוך מדי לא נשלח
  - שורת ההסכמה (Music Usage Confirmation, ועם תוכן ממותג גם Branded Content Policy)
הבחירות נשמרות ב-state (tiktok_choice:<id>), כך שהפעלה מחדש לא מאבדת אותן.
"""

from __future__ import annotations

import html
import json
from pathlib import Path

STATE_PREFIX = "tiktok_choice:"
PRIVACY_LABELS = {
    "PUBLIC_TO_EVERYONE": "🌍 כולם",
    "MUTUAL_FOLLOW_FRIENDS": "👥 חברים",
    "FOLLOWER_OF_CREATOR": "👤 עוקבים",
    "SELF_ONLY": "🔒 רק אני",
}
TOGGLES = {"c": ("comment", "💬 תגובות", "comment_disabled"),
           "d": ("duet", "🎭 דואט", "duet_disabled"),
           "s": ("stitch", "✂️ סטיץ'", "stitch_disabled")}


def new_choice(creator: dict, seconds: float, message_id: int | None = None) -> dict:
    """מצב התחלתי: שום רמת פרטיות לא נבחרה, וכל האפשרויות כבויות."""
    return {"privacy": "", "comment": False, "duet": False, "stitch": False, "brand": False,
            "options": list(creator.get("privacy_level_options") or []),
            "nickname": str(creator.get("creator_nickname") or ""),
            "username": str(creator.get("creator_username") or ""),
            "blocked": [name for _, (name, _, flag) in TOGGLES.items() if creator.get(flag)],
            "max_seconds": float(creator.get("max_video_post_duration_sec") or 0),
            "seconds": float(seconds or 0), "message_id": message_id}


def load(db_path: Path, draft_id: int) -> dict | None:
    from src.core.events import get_state
    raw = get_state(db_path, f"{STATE_PREFIX}{draft_id}")
    return json.loads(raw) if raw else None


def save(db_path: Path, draft_id: int, choice: dict | None) -> None:
    from src.core.events import set_state
    set_state(db_path, f"{STATE_PREFIX}{draft_id}", json.dumps(choice, ensure_ascii=False) if choice else "")


def _mark(on: bool) -> str:
    return "✅" if on else "⬜"


def message(head: str, draft_id: int, choice: dict) -> tuple[str, list]:
    """(טקסט, כפתורים) להודעת ההגדרות."""
    account = choice["nickname"] or "-"
    if choice["username"]:
        account += f" (@{choice['username']})"
    privacy = PRIVACY_LABELS.get(choice["privacy"], choice["privacy"]) if choice["privacy"] else "לא נבחרה (חובה)"
    lines = [f"🎵 <b>TikTok · הגדרות לפרסום</b> · {head}",
             f"חשבון: <b>{html.escape(account)}</b>",
             f"פרטיות: <b>{html.escape(privacy)}</b>"]
    for name, label, _ in TOGGLES.values():
        if name not in choice["blocked"]:
            lines.append(f"{label}: {'מותר' if choice[name] else 'כבוי'}")
    if choice["seconds"]:
        limit = f" (מקסימום {choice['max_seconds']:.0f})" if choice["max_seconds"] else ""
        lines.append(f"⏱️ אורך: {choice['seconds']:.0f} שניות{limit}")
    if choice["brand"]:
        lines.append('🏷️ תוכן מסחרי: <b>Branded content</b>. על הסרטון תופיע התווית "Paid partnership"')
    else:
        lines.append("🏷️ תוכן מסחרי: כבוי. בקישורי שותפים מומלץ להדליק. #פרסומת נשאר בכיתוב בכל מקרה")
    if choice["brand"] and choice["privacy"] == "SELF_ONLY":
        lines.append("⚠️ תוכן ממותג לא יכול להיות פרטי. לבחור פרטיות אחרת או לכבות תוכן מסחרי")
    consent = "By posting, you agree to TikTok's Music Usage Confirmation"
    if choice["brand"]:
        consent += " and Branded Content Policy"
    lines.append(f"\n<i>{consent}.</i>\nהפרסום עשוי לקחת כמה דקות.")

    privacy_row = [(("✔️ " if choice["privacy"] == level else "") + PRIVACY_LABELS.get(level, level),
                    f"ttp{i}:{draft_id}") for i, level in enumerate(choice["options"])]
    toggles = [(f"{_mark(choice[name])} {label}", f"tt{key}:{draft_id}")
               for key, (name, label, _) in TOGGLES.items() if name not in choice["blocked"]]
    buttons = [row for row in (privacy_row[:2], privacy_row[2:], toggles) if row]
    buttons.append([(f"{_mark(choice['brand'])} 🏷️ תוכן ממותג", f"ttb:{draft_id}")])
    buttons.append([("📤 פרסם ב-TikTok", f"ttgo:{draft_id}"), ("⏭️ דלג", f"ttno:{draft_id}")])
    return "\n".join(lines), buttons


def apply(choice: dict, action: str) -> str:
    """מעדכן את הבחירה לפי הכפתור. מחזיר טקסט קצר לחלונית בטלגרם ("" = לא מוכר)."""
    if action.startswith("ttp") and action[3:].isdigit():
        index = int(action[3:])
        if index >= len(choice["options"]):
            return ""
        choice["privacy"] = choice["options"][index]
        return PRIVACY_LABELS.get(choice["privacy"], choice["privacy"])
    key = action[2:]
    if key in TOGGLES:
        name = TOGGLES[key][0]
        if name in choice["blocked"]:
            return "החשבון לא מאפשר"
        choice[name] = not choice[name]
        return f"{TOGGLES[key][1]}: {'מותר' if choice[name] else 'כבוי'}"
    if key == "b":
        choice["brand"] = not choice["brand"]
        return "תוכן ממותג: " + ("דלוק" if choice["brand"] else "כבוי")
    return ""


def ready(choice: dict) -> str:
    """"" = אפשר לפרסם; אחרת למה לא."""
    if not choice["privacy"]:
        return "קודם לבחור רמת פרטיות"
    if choice["brand"] and choice["privacy"] == "SELF_ONLY":
        return "תוכן ממותג לא יכול להיות פרטי"
    if choice["max_seconds"] and choice["seconds"] > choice["max_seconds"]:
        return "הסרטון ארוך מהמותר לחשבון"
    return ""
