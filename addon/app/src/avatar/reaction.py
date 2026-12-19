"""פתיחת נועה מקליפ תגובה מוכן (assets/avatar/reactions): בלי עלות לכל ריל.

הקליפ מגיע עם YAML של זמני המחוות (הרמת אצבע, הצבעה). הקריינות מיושרת אליהם:
- הקול מוזז (voice_offset) כך שהמילה הראשונה של ה-hook נופלת על הרמת האצבע;
- ההחזקה מתקצרת (חיתוך באמצע + dissolve) כך שההצבעה מגיעה עם המילה השנייה.
התוצאה: פרמטרי פתיחה ל-render_reel (intro, intro_seconds, crossfade, voice_offset, intro_faces).
מיקום הפנים בקליפ (faces ב-YAML, scripts/annotate_faces.py): הכתוביות בפתיחה לא נכנסות אליו,
והבדיקה הוויזואלית בודקת מולו (גם ב-Pi, בלי OpenCV).
"""

from __future__ import annotations

import hashlib
import logging
import subprocess
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

REACTION_DEFAULTS = {
    # כבוי: בקליפ התגובה נועה עם פה סגור בזמן שדנית מדברת (לא מסונכרן). יוצא משימוש עד שתהיה לו
    # גרסה מסונכרנת - בלי "נועה מדברת" תקין, אין פנים של נועה בזמן הקריינות.
    "enabled": False,
    "clip": "assets/avatar/reactions/wait.yaml",
    "crossfade": 0.3,        # מעבר מהפתיחה לסצנות
}


class ReactionError(RuntimeError):
    pass


def reaction_settings(content_cfg: dict) -> dict:
    """content.reaction ב-settings.yaml."""
    return {**REACTION_DEFAULTS, **(content_cfg.get("reaction") or {})}


def load_reaction(path: str | Path) -> dict:
    """ה-YAML של הקליפ, עם נתיב מלא לקובץ הווידאו."""
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for key in ("file", "end", "gestures"):
        if key not in data:
            raise ReactionError(f"חסר {key} ב-{path.name}")
    data["path"] = path.parent / data["file"]
    data.setdefault("max_trim", 1.0)
    data.setdefault("dissolve", 0.12)
    data.setdefault("min_seconds", 2.0)
    data["face_boxes"] = [tuple(int(v) for v in row[2:6])
                          for row in ((data.get("faces") or {}).get("boxes") or []) if len(row) >= 6]
    return data


def face_union(reaction: dict) -> list[tuple[int, int, int, int]]:
    """מלבן אחד שמכסה את הפנים בכל הקליפ (שמרני: גם אחרי קיצור ההחזקה)."""
    boxes = reaction.get("face_boxes") or []
    if not boxes:
        return []
    return [(min(b[0] for b in boxes), min(b[1] for b in boxes),
             max(b[2] for b in boxes), max(b[3] for b in boxes))]


def align(words: list, reaction: dict) -> dict:
    """voice_offset, כמה לקצר את ההחזקה (trim), ואורך הפתיחה.

    המילה הראשונה -> הרמת האצבע; המילה השנייה -> ההצבעה (אם ההחזקה ארוכה מדי, מקצרים)."""
    g = reaction["gestures"]
    end = float(reaction["end"])
    first = words[0].start if words else 0.0
    offset = max(0.0, float(g["finger_up"]) - first)
    trim = 0.0
    if len(words) >= 2:
        target = offset + words[1].start                        # מתי המילה השנייה נשמעת
        room = min(float(reaction["max_trim"]),
                   float(g["hold_end"]) - float(g["finger_up"]) - 0.3,   # נשארת החזקה קצרה
                   end - float(reaction["min_seconds"]))
        trim = min(max(0.0, float(g["point"]) - target), max(0.0, room))
    if trim < 2 * float(reaction["dissolve"]):   # חיתוך קטן מדי לא שווה dissolve
        trim = 0.0
    return {"voice_offset": round(offset, 3), "trim": round(trim, 3), "seconds": round(end - trim, 3)}


def cut_window(reaction: dict, trim: float) -> tuple[float, float]:
    """החלק שנחתך מאמצע ההחזקה. ה-dissolve חופף את שני הצדדים ומקצר עוד dissolve,
    לכן החלון קצר מ-trim ב-dissolve, והקליפ יוצא קצר בדיוק ב-trim."""
    g = reaction["gestures"]
    middle = (float(g["finger_up"]) + float(g["hold_end"])) / 2
    span = trim - float(reaction["dissolve"])
    return round(middle - span / 2, 3), round(middle + span / 2, 3)


def build_clip(reaction: dict, trim: float, workdir: Path, ffmpeg: str = "ffmpeg") -> Path:
    """הקליפ אחרי קיצור ההחזקה (נשמר לפי הקיצור, כך שאותו קיצור לא מרונדר פעמיים)."""
    source = Path(reaction["path"])
    if not source.exists():
        raise ReactionError(f"קליפ התגובה חסר: {source}")
    end = float(reaction["end"])
    if trim <= 0:
        return source
    key = hashlib.sha1(f"{source.name}:{source.stat().st_size}:{trim:.3f}".encode()).hexdigest()[:10]
    out = workdir / f"reaction_{key}.mp4"
    if out.exists():
        return out
    workdir.mkdir(parents=True, exist_ok=True)
    a, b = cut_window(reaction, trim)
    dissolve = float(reaction["dissolve"])
    norm = "fps=30,settb=AVTB,format=yuv420p"
    graph = (f"[0:v]trim=0:{a:.3f},setpts=PTS-STARTPTS,{norm}[p1];"
             f"[0:v]trim={b:.3f}:{end:.3f},setpts=PTS-STARTPTS,{norm}[p2];"
             f"[p1][p2]xfade=transition=fade:duration={dissolve:.3f}:offset={a - dissolve:.3f}[v]")
    result = subprocess.run([ffmpeg, "-y", "-v", "error", "-i", str(source), "-filter_complex", graph,
                             "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                             str(out)], capture_output=True, timeout=120)
    if result.returncode != 0:
        out.unlink(missing_ok=True)
        raise ReactionError(result.stderr.decode("utf-8", "replace")[-300:])
    return out


def opening(words: list, cfg: dict, workdir: Path, ffmpeg: str = "ffmpeg", root: Path | None = None) -> dict:
    """פרמטרי הפתיחה ל-render_reel. בלי מילים (אין תזמון קריינות) - בלי פתיחה."""
    if not cfg.get("enabled") or not words:
        return {}
    path = Path(cfg["clip"])
    if not path.is_absolute() and root:
        path = root / path
    reaction = load_reaction(path)
    timing = align(words, reaction)
    clip = build_clip(reaction, timing["trim"], workdir, ffmpeg)
    log.info("פתיחת נועה: קול +%.2fs, החזקה -%.2fs, פתיחה %.2fs", timing["voice_offset"], timing["trim"],
             timing["seconds"])
    return {"intro": clip, "intro_seconds": timing["seconds"], "crossfade": float(cfg["crossfade"]),
            "voice_offset": timing["voice_offset"], "intro_faces": face_union(reaction)}
