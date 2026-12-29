"""החוקים המאושרים (output/lab/approved.md): כל ריצת lab בודקת אותם אוטומטית לכל סרטון,
והתוצאה (✅ / ❌ עם הסיבה) מוצגת בראש הגלריה. סרטון עם ❌ אחד = הריצה לא "מוכנה".

כל חוק נבדק מנתונים אמיתיים של הרינדור: ה-manifest (פתיחה, shots, תמונות), פרטי קליפ
"נועה מדברת", הכתוביות שנבנו מתזמון הקריינות ותוצאת Claude vision.
"""

from __future__ import annotations

from pathlib import Path

RULES = [
    ("talk_opening", "פתיחה = נועה מדברת (Veo מהספרייה לפי רגש + lip-sync של fal), בכל סרטון"),
    ("no_silent_face", "אין פנים של נועה עם פה סגור בזמן שדנית מדברת. אין קליפ מדבר תקין = אין פנים. "
                       "קליפ התגובה wait.mp4 יצא משימוש (archive/reactions)"),
    ("full_frame", "התמונות ממלאות את כל המסך, בלי פס מטושטש"),
    ("captions", "כתוביות לפי צירופים: אף כתובית לא מתחילה במילה שמשלימה את הקודמת "
                 "(\"ותשעה\", \"שקלים\", \"בחודש\"); מספר + \"שקלים\" / \"הזמנות\" באותה כתובית"),
    ("clean_images", "בלי לוגו של מותג או מוכר, בלי קולאז', בלי תמונה שאינה המוצר ובלי כותרת שיווקית / "
                     "אינפוגרפיקה / שרטוט מידות מתמונת המקור"),
    ("vision", "אין בעיה חוסמת (blocking) בבדיקת Claude vision: גם סעיף שאין לו חוק משלו (קריאוּת, טקסט על "
               "פנים, עומס, התאמה) מכשיל. אף פעם לא ✅ כשהבדיקה הוויזואלית נכשלה"),
    ("whip", "מעבר whip לא משאיר את המוצר מטושטש יותר מ-0.2 שניות"),
]
SHORT = {"talk_opening": "נועה מדברת", "no_silent_face": "בלי פה סגור", "full_frame": "מסך מלא",
         "captions": "כתוביות", "clean_images": "תמונות נקיות", "vision": "vision", "whip": "whip"}
TOLERANCE = 0.05     # שניות


def approved_md() -> str:
    lines = ["# חוקים מאושרים - מעבדת התוכן", "",
             "כל ריצת lab בודקת את החוקים האלה אוטומטית לכל סרטון (src/lab/approved.py) ומציגה",
             "✅ / ❌ בראש הגלריה. ריצה עם ❌ לא מדווחת כמוכנה. חוק חדש = שורה כאן + בדיקה בקוד.", ""]
    lines += [f"{n}. **{rule_id}** - {text}" for n, (rule_id, text) in enumerate(RULES, start=1)]
    return "\n".join(lines) + "\n"


def ensure_approved(root: Path) -> Path:
    path = root / "approved.md"
    if not path.exists():
        root.mkdir(parents=True, exist_ok=True)
        path.write_text(approved_md(), encoding="utf-8")
    return path


def _talk_checks(manifest: dict, talk: dict | None, talk_on: bool) -> list[tuple]:
    intro = manifest.get("intro")
    out = []
    if talk and talk.get("ok") and intro:
        out.append(("talk_opening", True, f"{talk.get('emotion', '')} · \"{talk.get('text', '')}\""))
    elif not talk_on:
        out.append(("talk_opening", False, "הריצה בלי נועה מדברת (--no-talk)"))
    else:
        out.append(("talk_opening", False, (talk or {}).get("error") or "אין קליפ מדבר בפתיחה"))
    # פנים בזמן קריינות: רק קליפ מדבר, ורק עד שדנית ממשיכה (והקליפ לא נגמר לפני שהפנים יורדות)
    if intro and not (talk and talk.get("ok")):
        out.append(("no_silent_face", False, "פנים של נועה בפתיחה בלי קליפ מדבר תקין"))
    elif intro:
        end = float(intro[1])
        nxt = float(talk.get("next_start") or 0)
        clip = float(talk.get("clip_seconds") or 0)
        if talk.get("full"):      # greenscreen: נועה מדברת את כל הקריינות - ה-lip-sync חייב לכסות אותה
            voice_end = float(talk.get("voice_end") or 0)
            ok = bool(clip and voice_end) and clip + TOLERANCE >= voice_end
            out.append(("no_silent_face", ok,
                        f"lip-sync {clip:.2f}s, הקריינות נגמרת ב-{voice_end:.2f}s"
                        + ("" if ok else " - פה לא מסונכרן בזמן שדנית מדברת" if clip and voice_end else " (לא נמדד)")))
        elif nxt and end > nxt + TOLERANCE:
            out.append(("no_silent_face", False, f"הפנים עד {end:.2f}s, דנית ממשיכה ב-{nxt:.2f}s"))
        elif clip and end > clip + TOLERANCE:
            out.append(("no_silent_face", False, f"הפנים עד {end:.2f}s, הקליפ המדבר נגמר ב-{clip:.2f}s"))
        else:
            out.append(("no_silent_face", True, f"פנים 0-{end:.2f}s, רק בזמן ה-hook"))
    else:
        out.append(("no_silent_face", True, "בלי פנים של נועה"))
    return out


def _vision_checks(qa: dict) -> list[tuple]:
    vision = (qa or {}).get("vision")
    if vision not in ("pass", "fail"):
        if vision == "error":
            reason = "הקריאה ל-Claude vision נכשלה - לא נבדק"
        elif (qa or {}).get("reasons"):     # vision רץ רק אחרי שהבדיקה האוטומטית עוברת
            reason = "לא נבדק - הבדיקה האוטומטית נכשלה: " + qa["reasons"][0]
        else:
            reason = "Claude vision לא רץ - לא נבדק"
        return [("full_frame", False, reason), ("clean_images", False, reason), ("vision", False, reason)]
    failed = set(qa.get("vision_failed") or [])
    bad = qa.get("vision_bad") or []
    removed = qa.get("removed_images") or []
    note = f" · הוצאו: {', '.join(r['image'] + ' (' + r['issue'] + ')' for r in removed)}" if removed else ""
    # הערות minor - ליד השורה של הסעיף שלהן, בלי להכשיל. בעיות ok (נבדק ותקין) לא מוצגות בכלל
    minor = [m for m in qa.get("vision_minor") or [] if isinstance(m, dict)]

    def notes(checks: tuple) -> str:
        found = [m["text"] for m in minor if m.get("check") in checks]
        return f" · הערה: {'; '.join(found[:2])}" if found else ""

    out = [("full_frame", "fills_frame" not in failed,
            ("התמונה לא ממלאת את המסך" if "fills_frame" in failed else "מסך מלא") + notes(("fills_frame",)))]
    names = {"logo": "לוגו", "collage": "קולאז'", "wrong_product": "לא המוצר", "blurry": "מטושטש",
             "text_graphic": "כותרת שיווקית / שרטוט"}
    issues = [names[n] for n in names if n in failed]
    issues += [f"{b['issue']} ({b['time']:.1f}s)" for b in bad]
    out.append(("clean_images", not issues,
                ("; ".join(issues) if issues else "תקין") + note + notes(tuple(names))))
    # כל סעיף חוסם אחר (קריאוּת, טקסט על פנים, עומס, התאמה) - ואף פעם לא ✅ כש-vision נכשל
    from src.content.reel_qa import CHECK_NAMES
    covered = {"fills_frame", *names}
    other = [CHECK_NAMES.get(n, n) for n in failed if n not in covered]
    other += [p.get("text") or p.get("check", "") for p in qa.get("vision_blocking") or []
              if isinstance(p, dict) and p.get("check") not in covered and p.get("check") not in failed]
    if vision == "fail" and not other and all(ok for _, ok, _ in out):
        other = list(qa.get("vision_reasons") or []) or ["Claude vision נכשל"]
    out.append(("vision", not other, "; ".join(other[:3]) if other else "אין בעיה חוסמת" + notes(("other",))))
    return out


def _caption_check(words: list, font: Path) -> tuple:
    from src.content.captions import caption_problems, chunk_words
    if not words:
        return ("captions", False, "אין תזמון קריינות - אין כתוביות לבדוק")
    problems = caption_problems(chunk_words([w for w in words if w.text.strip()], font))
    return ("captions", not problems, "; ".join(problems[:2]) if problems else "כל הצירופים שלמים")


def _whip_check(manifest: dict) -> tuple:
    from src.content.image_template import MAX_WHIP_BLUR, whip_blur_seconds
    blur = whip_blur_seconds(manifest.get("shots") or [])
    return ("whip", blur <= MAX_WHIP_BLUR + 1e-6, f"טשטוש עד {blur:.2f}s בחיתוך")


def check_video(manifest: dict, qa: dict, talk: dict | None, words: list, font: Path,
                talk_on: bool = True) -> list[dict]:
    """[{"id", "ok", "reason"}] לכל חוק, לפי הסדר ב-RULES."""
    found = {rule_id: (ok, reason) for rule_id, ok, reason in
             [*_talk_checks(manifest, talk, talk_on), *_vision_checks(qa),
              _caption_check(words, font), _whip_check(manifest)]}
    return [{"id": rule_id, "ok": found[rule_id][0], "reason": found[rule_id][1]} for rule_id, _ in RULES]


def all_ok(rules: list[dict]) -> bool:
    return bool(rules) and all(r["ok"] for r in rules)
