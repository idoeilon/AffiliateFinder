"""קבצי הפלט של ריצת lab: script.txt, frames.jpg, costs.txt ו-index.html (גלריה מקומית)."""

from __future__ import annotations

import html
import shutil
import subprocess
from pathlib import Path

from src.content.writer import HOOK_TYPES, Draft

FRAME_COUNT = 8
THUMB_W, THUMB_H = 270, 480
HEADER = 150

FEEDBACK_TEMPLATE = """# הערות על ריצות המעבדה

כאן כותבים הערות על כל ריצה (תיקייה ב-output/lab/). בתחילת כל סבב תיקונים - קוראים את
הקובץ ומטפלים בכל הערה, ואז מסמנים אותה כטופלה.

תבנית:

## <תאריך-שעה של הריצה>
- [ ] <מזהה מוצר> / <וריאנט>: <מה לא טוב / מה לשנות>
"""


# ---------- script.txt ----------

def script_text(draft: Draft, reused_from: str = "") -> str:
    p = draft.product
    lines = [f"{draft.short_name or p.title}  ({p.id})", f"מחיר: ₪{draft.price_ils} · {p.orders} הזמנות · "
             f"מבנה: {draft.structure}"]
    if reused_from:
        lines.append(f"התסריט והקריינות מריצה קודמת: {reused_from}")
    lines += ["", "== הוקים =="]
    for label, option in zip("AB", draft.hook_options):
        mark = "  ← נבחר" if draft.hook_choice == label else ""
        kind = HOOK_TYPES.get(option.get("type", ""), option.get("type", ""))
        lines.append(f"{label}. {option.get('text', '')}  [{kind}]{mark}")
    chosen = draft.scenes[0].get("on_screen_text", "") if draft.scenes else ""
    lines += [f"ההוק שבריל: {chosen}", "", "== קריינות ==", draft.voiceover or "(אין)",
              f"({draft.voice_seconds:.1f} שניות)" if draft.voice_seconds else "", "",
              "== טקסטים למסך ==", draft.reel_script, "",
              "== כיתוב לריל (אינסטגרם / טיקטוק) ==", draft.reel_caption, "",
              "== אינסטגרם ==", draft.instagram_caption, "",
              "== פייסבוק ==", draft.facebook_post, "",
              "== פייסבוק: תגובה ראשונה ==", draft.facebook_first_comment, "",
              "== העורך =="]
    if draft.editor_score is None:
        lines.append("(לא נבדק)")
    else:
        lines.append(f"ציון: {draft.editor_score}/10" + (" (אחרי שכתוב)" if draft.editor_rewritten else ""))
        if draft.editor_scores:
            lines.append(" · ".join(f"{k} {v}" for k, v in draft.editor_scores.items()))
        lines.append(f"נימוק: {draft.editor_reason}")
    if draft.warnings:
        lines += ["", "== אזהרות ==", *draft.warnings]
    return "\n".join(lines).rstrip() + "\n"


# ---------- frames.jpg ----------

def _probe(video: Path, ffmpeg: str) -> float:
    probe = shutil.which("ffprobe") or shutil.which(str(Path(ffmpeg).with_name("ffprobe")))
    if not probe:
        return 0.0
    out = subprocess.run([probe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(video)], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except ValueError:
        return 0.0


def frame_times(duration: float, count: int = FRAME_COUNT) -> list[float]:
    """count פריימים במרווחים שווים (באמצע כל קטע, לא בקצוות)."""
    return [round((i + 0.5) * duration / count, 2) for i in range(count)] if duration > 0 else []


def qa_text(qa: dict | None) -> str:
    """תוצאת הבדיקה הוויזואלית בטקסט פשוט (בלי אימוג'י - הפונט של התמונה לא מציג אותם)."""
    qa = qa or {}
    if not qa:
        return "בדיקה ויזואלית: לא רצה"
    text = "בדיקה ויזואלית: " + ("עברה" if qa.get("ok") else "נכשלה")
    if qa.get("retried"):
        text += " (אחרי רינדור חוזר)"
    text += f" · vision: {qa.get('vision', 'skipped')}"
    reasons = qa.get("reasons") or []
    return text + (" - " + "; ".join(reasons) if reasons else "")


def frames_sheet(video: Path, out: Path, qa: dict | None, ffmpeg: str, font: Path, title: str = "") -> Path | None:
    """8 פריימים מהסרטון ברשת 4x2, ומעליהם תוצאת ה-QA. None = לא הצליח לחלץ פריימים."""
    from PIL import Image, ImageDraw

    from src.content.video import _font, _visual
    times = frame_times(_probe(video, ffmpeg))
    if not times:
        return None
    tmp = out.with_suffix("")
    tmp.mkdir(parents=True, exist_ok=True)
    thumbs = []
    for i, t in enumerate(times):
        frame = tmp / f"f{i}.jpg"
        subprocess.run([ffmpeg, "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale={THUMB_W}:{THUMB_H}", str(frame)], capture_output=True)
        if frame.exists():
            thumbs.append((t, frame))
    if not thumbs:
        shutil.rmtree(tmp, ignore_errors=True)
        return None
    cols = 4
    rows = (len(thumbs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * THUMB_W, HEADER + rows * THUMB_H), (24, 24, 24))
    draw = ImageDraw.Draw(sheet)
    big, small = _font(font, 34, "Bold"), _font(font, 26, "Bold")
    width = cols * THUMB_W - 40
    if title:
        draw.text((width + 20, 18), _visual(title), font=big, fill=(255, 255, 255), anchor="ra")
    draw.text((width + 20, 70), _visual(qa_text(qa)[:95]), font=small,
              fill=(120, 220, 140) if (qa or {}).get("ok") else (255, 190, 90), anchor="ra")
    for i, (t, frame) in enumerate(thumbs):
        x, y = (cols - 1 - i % cols) * THUMB_W, HEADER + (i // cols) * THUMB_H   # מימין לשמאל
        with Image.open(frame) as img:
            sheet.paste(img.convert("RGB"), (x, y))
        draw.rectangle((x + 6, y + 6, x + 86, y + 40), fill=(0, 0, 0))
        draw.text((x + 12, y + 8), f"{t:.1f}s", font=small, fill=(255, 255, 255))
    out.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(out, quality=88)
    shutil.rmtree(tmp, ignore_errors=True)
    return out


# ---------- costs.txt ----------

def costs_text(totals: dict, rate: float, talk_lines: list[str], cap: float) -> str:
    """totals = service -> [כמות, דולרים] (CostLedger.totals)."""
    names = {"claude": "Claude", "elevenlabs": "ElevenLabs", "fal": "fal"}
    units = {"claude": "טוקנים", "elevenlabs": "תווים", "fal": "שניות וידאו"}
    lines = ["עלות בפועל של הריצה (לפי ה-usage של כל קריאה ומחירון finance.prices / lab.yaml)", ""]
    total = 0.0
    for service in ("claude", "elevenlabs", "fal"):
        amount, usd = totals.get(service, [0, 0.0])
        total += usd
        lines.append(f"{names[service]:<11} ${usd:7.4f}  (₪{usd * rate:6.2f})  {amount:g} {units[service]}")
    for service, (amount, usd) in sorted(totals.items()):
        if service not in names:
            total += usd
            lines.append(f"{service:<11} ${usd:7.4f}  (₪{usd * rate:6.2f})  {amount:g}")
    label = 'סה"כ'
    lines += ["-" * 50, f"{label:<11} ${total:7.4f}  (₪{total * rate:6.2f})  · תקרה ${cap:g}"]
    if talk_lines:
        lines += ["", "נועה מדברת (לכל קליפ):", *talk_lines]
    return "\n".join(lines) + "\n"


# ---------- index.html ----------

CSS = """
body{font-family:system-ui,-apple-system,"Segoe UI",Heebo,Arial,sans-serif;background:#111;color:#eee;margin:0;padding:24px}
h1{font-size:22px;margin:0 0 4px} .meta{color:#aaa;font-size:14px;margin-bottom:24px}
section{border-top:1px solid #333;padding:20px 0}
h2{font-size:19px;margin:0 0 6px} h2 a{color:#9cf;font-size:14px;font-weight:normal}
.info{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px;font-size:14px;margin-bottom:14px}
.box{background:#1c1c1c;border-radius:10px;padding:10px 12px;white-space:pre-wrap;line-height:1.5}
.box b{color:#ffd64a}
.row{display:flex;gap:14px;overflow-x:auto;padding-bottom:8px}
figure{margin:0;flex:0 0 auto;width:250px;background:#1c1c1c;border-radius:10px;padding:8px}
video{width:250px;height:444px;background:#000;border-radius:6px}
figcaption{font-size:13px;line-height:1.45;margin-top:6px}
.ok{color:#7d7} .bad{color:#fb5} .skip{color:#888;width:250px;font-size:13px}
a{color:#9cf}
table.rules{border-collapse:collapse;font-size:13px;margin:8px 0 22px}
table.rules th,table.rules td{border:1px solid #333;padding:5px 8px;text-align:right;vertical-align:top}
table.rules th{background:#1c1c1c;color:#ffd64a}
td.pass{color:#7d7} td.fail{color:#fb5;max-width:260px}
.verdict{font-size:18px;margin:10px 0} .verdict.ok{color:#7d7} .verdict.bad{color:#fb5}
"""


def _esc(text) -> str:
    return html.escape(str(text or ""))


def rules_table(run: dict) -> str:
    """טבלת החוקים המאושרים (approved.md): שורה לכל סרטון, ✅ / ❌ עם הסיבה לכל חוק."""
    from src.lab.approved import RULES, SHORT
    rows = []
    for item in run["products"]:
        name = item["draft"].get("short_name") or item["draft"].get("title") or item["dir"]
        for v in item["videos"]:
            if not v.get("file"):
                cells = f"<td class=\"fail\" colspan=\"{len(RULES)}\">{_esc(v.get('error'))}</td>"
            else:
                by_id = {r["id"]: r for r in v.get("rules") or []}
                cells = "".join(
                    f"<td class=\"{'pass' if by_id.get(rid, {}).get('ok') else 'fail'}\" "
                    f"title=\"{_esc(by_id.get(rid, {}).get('reason'))}\">"
                    f"{'✅' if by_id.get(rid, {}).get('ok') else '❌ ' + _esc(by_id.get(rid, {}).get('reason', 'לא נבדק'))}"
                    f"</td>" for rid, _ in RULES)
            rows.append(f"<tr><td>{_esc(name)}</td><td>{_esc(v['label'])}</td>{cells}</tr>")
    head = "".join(f"<th title=\"{_esc(text)}\">{_esc(SHORT[rid])}</th>" for rid, text in RULES)
    cls = "ok" if run.get("ready") else "bad"
    return (f"<div class=\"verdict {cls}\">{'✅ מוכן' if run.get('ready') else '❌ לא מוכן'} · "
            f"החוקים ב-<a href=\"../approved.md\">approved.md</a></div>"
            f"<table class=\"rules\"><tr><th>מוצר</th><th>וריאנט</th>{head}</tr>{''.join(rows)}</table>")


def index_html(run: dict) -> str:
    """גלריה אחת לריצה: לכל מוצר - הטקסטים והציונים, ואז כל הסרטונים זה לצד זה."""
    parts = [f"<!DOCTYPE html><html lang=\"he\" dir=\"rtl\"><head><meta charset=\"utf-8\">"
             f"<title>מעבדת תוכן · {_esc(run['stamp'])}</title><style>{CSS}</style></head><body>",
             f"<h1>מעבדת תוכן · {_esc(run['stamp'])}</h1>",
             f"<div class=\"meta\">{_esc(run['summary'])} · <a href=\"costs.txt\">costs.txt</a> · "
             f"<a href=\"lab.log\">lab.log</a> · הערות: <code>{_esc(run['feedback'])}</code></div>",
             rules_table(run)]
    for item in run["products"]:
        d = item["draft"]
        hooks = "<br>".join(
            f"{'<b>' if o.get('chosen') else ''}{_esc(o['label'])}. {_esc(o['text'])} "
            f"[{_esc(o['type'])}]{'</b> ← נבחר' if o.get('chosen') else ''}" for o in item["hooks"])
        score = (f"<b>{d['editor_score']}/10</b> · {_esc(d['editor_reason'])}"
                 if d.get("editor_score") is not None else "לא נבדק")
        parts.append(f"<section><h2>{_esc(d['short_name'] or d['title'])} · ₪{_esc(d['price_ils'])} "
                     f"<a href=\"{_esc(item['dir'])}/script.txt\">script.txt</a></h2>"
                     f"<div class=\"meta\">{_esc(d['id'])} · {_esc(item['note'])}</div>"
                     f"<div class=\"info\"><div class=\"box\"><b>הוקים</b><br>{hooks}</div>"
                     f"<div class=\"box\"><b>קריינות</b><br>{_esc(d['voiceover'])}</div>"
                     f"<div class=\"box\"><b>העורך</b><br>{score}</div>"
                     f"<div class=\"box\"><b>כיתוב לריל</b><br>{_esc(d['reel_caption'])}</div>"
                     f"<div class=\"box\"><b>נועה מדברת</b><br>{_esc(item.get('talk') or 'כבוי')}</div></div>"
                     f"<div class=\"row\">")
        for v in item["videos"]:
            if not v.get("file"):
                parts.append(f"<div class=\"skip\"><b>{_esc(v['label'])}</b><br>{_esc(v.get('error'))}</div>")
                continue
            qa = v.get("qa_line", "")
            cls = "ok" if (v.get("qa") or {}).get("ok") else "bad"
            extra = f"<br>{_esc(v['talk'])}" if v.get("talk") else ""
            if v.get("broll"):
                extra += f"<br>{_esc(v['broll'])}"
            for key in ("beat", "sfx"):
                if v.get(key):
                    extra += f"<br>{_esc(v[key])}"
            if v.get("excluded"):
                extra += "<br>תמונות שלא בשימוש: " + _esc(", ".join(f"{k} ({r})" for k, r in v["excluded"].items()))
            parts.append(f"<figure><video src=\"{_esc(v['file'])}\" controls preload=\"metadata\" playsinline>"
                         f"</video><figcaption><b>{_esc(v['label'])}</b> · {v.get('seconds', 0):.1f}s<br>"
                         f"<span class=\"{cls}\">{_esc(qa)}</span>{extra}<br>"
                         f"<a href=\"{_esc(v['frames'])}\">frames.jpg</a></figcaption></figure>")
        parts.append("</div></section>")
    parts.append("</body></html>")
    return "\n".join(parts)
