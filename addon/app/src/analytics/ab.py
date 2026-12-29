"""A/B: תגיות וריאנט לכל טיוטה, והשוואת אחוז הצפייה הממוצע לפי תגית ב-/report.

התגיות נגזרות מנתוני הטיוטה (עמודת data), כך שגם טיוטות ישנות נכנסות:
- noa_opening: on / off (נועה מדברת בפתיחה; "בלי נועה" = off). לא נשמר בטיוטות ישנות = לא נספר
- hook_type: סוג ה-hook של הקופירייטר
- media: video (video_first) / images
- template: תבנית המשנה (img_parallax / img_problem / ...) או video_first

מנצח מוכרז רק עם מספיק נתונים: לכל צד לפחות min_per_arm רילס עם אחוז צפייה, והפער בין
הממוצעים גדול מ-z פעמים שגיאת התקן של ההפרש (Welch, ~95% ב-z=1.96). אחרת "עוד אין מנצח".
"""

from __future__ import annotations

import html
import json
import math
from datetime import datetime
from pathlib import Path

TAGS = {"noa_opening": "פתיחה עם נועה", "hook_type": "סוג hook", "media": "וידאו / תמונות",
        "template": "תבנית"}
DEFAULTS = {"days": 14, "min_per_arm": 8, "z": 1.96}


def tags_for(data: dict) -> dict[str, str]:
    """התגיות של טיוטה מנתוני ה-data שלה. תגית בלי ערך ידוע - לא נכנסת."""
    tags: dict[str, str] = {}
    noa = data.get("noa_opening") or ("off" if data.get("no_noa") else "")
    if noa in ("on", "off"):
        tags["noa_opening"] = noa
    if data.get("hook_type"):
        tags["hook_type"] = str(data["hook_type"])
    template = data.get("template") or ""
    if template == "video_first":
        tags["media"] = "video"
    elif template in ("images", "greenscreen"):
        tags["media"] = "images"
    if template:
        tags["template"] = str(data.get("template_variant") or template)
    return tags


def _mean_se(values: list[float]) -> tuple[float, float]:
    mean = sum(values) / len(values)
    if len(values) < 2:
        return mean, float("inf")
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    return mean, math.sqrt(var / len(values))


def compare(rows: list[dict], cfg: dict | None = None) -> dict[str, dict]:
    """rows = [{"tags": {...}, "watch_pct": float}]. לכל תגית: {"arms": {ערך: {"n", "mean"}}, "winner", "note"}."""
    cfg = {**DEFAULTS, **(cfg or {})}
    result: dict[str, dict] = {}
    for tag in TAGS:
        groups: dict[str, list[float]] = {}
        for r in rows:
            value = (r.get("tags") or {}).get(tag)
            if value and r.get("watch_pct") is not None:
                groups.setdefault(value, []).append(float(r["watch_pct"]))
        if not groups:
            continue
        arms = {k: {"n": len(v), "mean": round(sum(v) / len(v), 1)} for k, v in groups.items()}
        result[tag] = {"arms": arms, "winner": "", "note": _verdict(groups, cfg)}
        if result[tag]["note"].startswith("🏆"):
            result[tag]["winner"] = max(groups, key=lambda k: sum(groups[k]) / len(groups[k]))
    return result


def _verdict(groups: dict[str, list[float]], cfg: dict) -> str:
    if len(groups) < 2:
        return "רק ערך אחד - אין השוואה"
    ranked = sorted(groups, key=lambda k: sum(groups[k]) / len(groups[k]), reverse=True)
    best, second = ranked[0], ranked[1]
    need = int(cfg["min_per_arm"])
    short = [k for k in (best, second) if len(groups[k]) < need]
    if short:
        return "עוד אין מנצח: " + ", ".join(f"{k} צריך עוד {need - len(groups[k])}" for k in short)
    (m1, se1), (m2, se2) = _mean_se(groups[best]), _mean_se(groups[second])
    se = math.sqrt(se1 ** 2 + se2 ** 2)
    if se == 0 or (m1 - m2) / se >= float(cfg["z"]):
        return f"🏆 {best} (+{m1 - m2:.1f} נק' מול {second})"
    return f"עוד אין מנצח: הפער {m1 - m2:.1f} נק' בתוך הרעש (±{float(cfg['z']) * se:.1f})"


def tagged_reels(db_path: Path, now: datetime, days: int = 14) -> list[dict]:
    """הרילס מ-days הימים האחרונים עם אחוז צפייה ותגיות (מ-summary.reel_week + נתוני הטיוטה)."""
    from src.analytics.summary import reel_week
    from src.publish.queue import get_draft
    rows = []
    for reel in reel_week(db_path, now, days):
        row = get_draft(db_path, reel["id"]) or {}
        rows.append({"id": reel["id"], "watch_pct": reel.get("watch_pct"),
                     "tags": tags_for(json.loads(row.get("data") or "{}"))})
    return rows


def report_lines(db_path: Path, now: datetime, cfg: dict | None = None) -> list[str]:
    """הסעיף ב-/report. ריק כשאין אף ריל עם אחוז צפייה."""
    cfg = {**DEFAULTS, **(cfg or {})}
    rows = [r for r in tagged_reels(db_path, now, int(cfg["days"])) if r["watch_pct"] is not None]
    if not rows:
        return []
    result = compare(rows, cfg)
    lines = [f"\n🧪 <b>A/B · % צפייה ממוצע לפי תגית</b> ({int(cfg['days'])} ימים, {len(rows)} רילס; "
             f"מנצח רק עם {int(cfg['min_per_arm'])}+ לכל צד ופער מעבר לרעש)"]
    for tag, r in result.items():
        arms = " · ".join(f"{html.escape(k)} {a['mean']:.0f}% (n={a['n']})"
                          for k, a in sorted(r["arms"].items(), key=lambda kv: -kv[1]["mean"]))
        lines.append(f"• {TAGS[tag]}: {arms} → {html.escape(r['note'])}")
    return lines
