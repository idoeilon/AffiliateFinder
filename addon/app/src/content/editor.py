"""העורך השיווקי: ציון 1-10 לכל טיוטה (hook, בהירות, עצירת גלילה, עמידה בכללי נועה).

ציון מתחת ל-min_score (ברירת מחדל 7) = שכתוב אחד ע"י נועה עם הערות העורך, ובדיקה חוזרת.
נשארת הגרסה הטובה מבין השתיים: השכתוב נבחר רק אם הציון שלו לא נמוך יותר ואין בו
יותר הפרות כללים מהמקור. הציון והנימוק נשמרים בטיוטה ומוצגים בהודעת הטלגרם.

כשל של העורך (API, JSON) לא עוצר את התוכן: הטיוטה נשארת בלי ציון, ובמצב auto
טיוטה בלי ציון לא מתפרסמת לבד (מחכה ל-✅ ידני).
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from src.content.writer import (
    DEFAULT_MODEL, FALLBACK_BETA, HOOK_TYPES, ContentError, Draft, _create, choose_hook,
    product_payload, write_draft,
)

log = logging.getLogger(__name__)

EDITOR_DEFAULTS = {
    "enabled": True,
    "min_score": 7,
    "prompt_file": "prompts/editor.md",
    "effort": "low",
}
CRITERIA = ("hook", "clarity", "scroll_stop", "noa_rules")
MAX_TOKENS = 4000

EDITOR_SCHEMA = {
    "type": "object",
    "properties": {
        "hook": {"type": "integer"},
        "clarity": {"type": "integer"},
        "scroll_stop": {"type": "integer"},
        "noa_rules": {"type": "integer"},
        "score": {"type": "integer"},
        "reason": {"type": "string"},
        "suggestions": {"type": "array", "items": {"type": "string"}},
        "hook_choice": {"type": "string", "enum": ["A", "B"]},   # איזה hook לריל
    },
    "required": ["hook", "clarity", "scroll_stop", "noa_rules", "score", "reason", "suggestions",
                 "hook_choice"],
    "additionalProperties": False,
}


@dataclass
class Review:
    score: int
    reason: str
    scores: dict[str, int] = field(default_factory=dict)
    suggestions: list[str] = field(default_factory=list)
    hook_choice: str = ""


def _clamp(value) -> int:
    try:
        return max(1, min(10, int(value)))
    except (TypeError, ValueError):
        return 1


def editor_settings(content_cfg: dict) -> dict:
    return {**EDITOR_DEFAULTS, **(content_cfg.get("editor") or {})}


def system_prompt(editor_prompt: str, noa_prompt: str) -> str:
    """הפרומפט של העורך + כללי נועה המלאים (כדי לבדוק עמידה בהם)."""
    return f"{editor_prompt}\n\n---\n\n# כללי נועה (לבדיקה)\n\n{noa_prompt}"


def review_message(draft: Draft, calibration: str = "") -> str:
    """מה העורך רואה: נתוני המוצר, כל הטקסטים, ותוצאת בדיקת הכללים בקוד.
    calibration = דוגמאות טובות וחלשות מהעבר (ספריית הדוגמאות). ריק = ההודעה כמו קודם."""
    payload = {
        "product": product_payload(draft.product, draft.price_ils),
        "facebook_post": draft.facebook_post,
        "instagram_caption": draft.instagram_caption,
        "reel_screen_texts": draft.reel_script,
        "reel_caption": draft.reel_caption,
        "voiceover": draft.voiceover,
        "hooks": {label: {"text": option["text"], "type": HOOK_TYPES.get(option["type"], option["type"])}
                  for label, option in zip("AB", draft.hook_options)},
        "rule_check": draft.warnings or "עברה את כל בדיקות הכללים בקוד",
    }
    text = ("טיוטה לבדיקה. שורת הגילוי, ההפניה ללינק וההאשטגים נוספו בקוד ותקינים.\n"
            + json.dumps(payload, ensure_ascii=False, indent=2))
    return text + ("\n\n" + calibration.strip() if calibration else "")


def review(client, draft: Draft, prompt: str, cfg: dict, editor_cfg: dict,
           sleep=time.sleep) -> Review:
    """ציון אחד לטיוטה. ContentError אם המודל לא החזיר ציון שמיש."""
    response = _create(
        client, sleep,
        model=editor_cfg.get("model") or cfg.get("model", DEFAULT_MODEL),
        max_tokens=MAX_TOKENS,
        betas=[FALLBACK_BETA],
        fallbacks="default",
        system=prompt,
        messages=[{"role": "user", "content": review_message(draft, cfg.get("editor_examples", ""))}],
        output_config={"effort": editor_cfg.get("effort", "low"),
                       "format": {"type": "json_schema", "schema": EDITOR_SCHEMA}},
    )
    if response.stop_reason in ("refusal", "max_tokens"):
        raise ContentError(f"העורך לא החזיר ציון ({response.stop_reason})")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContentError(f"JSON לא תקין מהעורך: {exc}") from exc
    scores = {name: _clamp(data.get(name)) for name in CRITERIA}
    score = _clamp(data.get("score"))
    if draft.warnings:  # הפרת כללים בקוד: לא יותר מ-4, מה שהמודל לא יגיד
        scores["noa_rules"] = min(scores["noa_rules"], 4)
        score = min(score, 4)
    reason = " ".join(str(data.get("reason") or "").split())[:300]
    suggestions = [" ".join(str(s).split())[:200] for s in data.get("suggestions") or []][:4]
    choice = str(data.get("hook_choice") or "").upper()
    return Review(score=score, reason=reason, scores=scores, suggestions=suggestions,
                  hook_choice=choice if choice in ("A", "B") else "")


def apply_review(draft: Draft, result: Review, rewritten: bool = False) -> Draft:
    draft.editor_score = result.score
    draft.editor_reason = result.reason
    draft.editor_scores = dict(result.scores)
    draft.editor_rewritten = rewritten
    return choose_hook(draft, result.hook_choice)


def feedback_for(result: Review, min_score: int) -> list[str]:
    """הערות העורך כ"בעיות" לשכתוב (כמו בעיות הכללים בניסיון חוזר)."""
    weak = [f"{name} {value}/10" for name, value in result.scores.items() if value < min_score]
    lines = [f"עורך שיווקי: ציון {result.score}/10 (צריך לפחות {min_score}). {result.reason}"]
    if weak:
        lines.append("חלש: " + ", ".join(weak))
    return lines + result.suggestions


def edit(client, draft: Draft, usd_to_ils: float, noa_prompt: str, cfg: dict, structure: str = "",
         used_today: list[str] | None = None, editor_prompt: str | None = None,
         sleep=time.sleep) -> Draft:
    """ציון, ואם מתחת לסף - שכתוב אחד ובדיקה חוזרת. מחזיר את הטיוטה שנבחרה (עם הציון)."""
    editor_cfg = editor_settings(cfg)
    min_score = int(editor_cfg["min_score"])
    if editor_prompt is None:
        editor_prompt = Path(editor_cfg["prompt_file"]).read_text(encoding="utf-8")
    prompt = system_prompt(editor_prompt, noa_prompt)
    try:
        first = review(client, draft, prompt, cfg, editor_cfg, sleep)
    except Exception as exc:
        log.warning("העורך השיווקי נכשל ל-%s: %s", draft.product.id, exc)
        draft.editor_reason = f"העורך לא זמין: {str(exc)[:150]}"
        return draft
    apply_review(draft, first)
    log.info("עורך: %s קיבל %d/10 (%s)", draft.product.id, first.score, first.reason)
    if first.score >= min_score:
        return draft

    log.info("עורך: %s מתחת ל-%d, נועה כותבת מחדש", draft.product.id, min_score)
    try:
        rewrite = write_draft(client, draft.product, usd_to_ils, noa_prompt, cfg, structure,
                              used_today, feedback=feedback_for(first, min_score))
        second = review(client, rewrite, prompt, cfg, editor_cfg, sleep)
    except Exception as exc:
        log.warning("השכתוב / הבדיקה החוזרת נכשלו ל-%s: %s", draft.product.id, exc)
        return draft
    log.info("עורך: השכתוב של %s קיבל %d/10 (%s)", draft.product.id, second.score, second.reason)
    if second.score >= first.score and len(rewrite.warnings) <= len(draft.warnings):
        return apply_review(rewrite, second, rewritten=True)
    draft.editor_reason = f"{first.reason} (השכתוב קיבל {second.score}/10, נשארה הגרסה המקורית)"
    return draft
