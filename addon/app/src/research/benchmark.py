"""חוכמת ההמונים: ללמוד ממה שעובד אצל עמודים אחרים, לא מהטעם שלנו.

פעם בשבוע (פיצ'ר "benchmark", כבוי כברירת מחדל):
1. Instagram Graph API business_discovery: הרילס האחרונים של רשימת חשבונות עסקיים מתחרים
   (כיתוב, לייקים, תגובות, צפיות, זמן, קישור, media_url אם יש) ומספר העוקבים.
2. דירוג לפי engagement rate = (לייקים + תגובות) / עוקבים, ושמירה ב-DB.
3. Claude מנתח את ה-top 10 (כיתוב + הפריימים הראשונים מ-media_url): סוג hook, מה רואים בשנייה
   הראשונה, אורך, מבנה, CTA. התוצאה: דוח קצר "מה עובד השבוע" לטלגרם, וקובץ דפוסים שהקופירייטר
   מקבל כהשראה (src/content/runner.py: with_benchmark).

הרשאות: business_discovery דורש instagram_basic, instagram_manage_insights, pages_read_engagement,
וב-System User (תפקיד בדף דרך Business Manager) גם ads_read. שגיאה #10 גם עם כולן = ה-app עצמו
בלי גישה (Advanced Access / App Review) - הריצה עוצרת עם הסיבה, בלי לנחש.
media_url לא חוזר לרילס עם מוזיקה מורשית או כשהבעלים כיבה הורדות - אז רק תמונת השער (thumbnail_url).

עלות: קריאת Claude אחת בשבוע. ההערכה (לפי מספר התווים והתמונות, ו-max_tokens מלא) נבדקת מול
cost_cap_usd לפני הקריאה; העלות בפועל נרשמת ביומן העלויות (track_claude ב-_create).
"""

from __future__ import annotations

import base64
import html
import json
import logging
import re
import sqlite3
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

DEFAULTS = {
    "enabled": False,
    "accounts": [],                 # שמות משתמש של חשבונות עסקיים / קריאייטורים באינסטגרם
    "weekly_day": 6,                # datetime.weekday(): ראשון = 6
    "media_limit": 25,              # כמה פוסטים אחרונים לבקש מכל חשבון
    "lookback_days": 30,            # רק רילס מהתקופה הזו נכנסים לדירוג
    "top_n": 10,
    "max_per_account": 3,           # שחשבון אחד לא ימלא את כל ה-top
    "frames": 2,                    # פריימים לכל ריל (0s, 1s)
    "model": "claude-opus-5-5",
    "max_tokens": 3000,
    "cost_cap_usd": 1.0,            # לריצה. ההערכה מעל התקרה = לא קוראים ל-Claude
    "patterns_file": "benchmark_patterns.md",   # ליד ה-DB
    "patterns_max_age_days": 14,    # קובץ ישן יותר לא נכנס לפרומפט
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS benchmark_accounts (
    username TEXT PRIMARY KEY,
    followers INTEGER,
    media_count INTEGER,
    fetched_at TEXT,
    error TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS benchmark_reels (
    media_id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    caption TEXT,
    like_count INTEGER,
    comments_count INTEGER,
    view_count INTEGER,
    posted_at TEXT,
    permalink TEXT,
    media_url TEXT,
    thumbnail_url TEXT,
    followers INTEGER,
    engagement_rate REAL,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS benchmark_runs (
    at TEXT NOT NULL,
    reels INTEGER,
    cost_usd REAL,
    report TEXT,
    patterns TEXT
);
"""

MEDIA_FIELDS = ("id,caption,like_count,comments_count,{views}media_type,media_product_type,media_url,"
                "thumbnail_url,permalink,timestamp")
BLOCKED_HINT = ("business_discovery חסום (#10): ה-app בלי גישה לפיצ'ר. ההרשאות הנדרשות: instagram_basic, "
                "instagram_manage_insights, pages_read_engagement ו-ads_read (System User); אם כולן קיימות - "
                "צריך Advanced Access / App Review ל-app ב-Meta")


class BenchmarkError(RuntimeError):
    pass


def settings(config: dict, options: dict | None = None) -> dict:
    cfg = {**DEFAULTS, **(((config or {}).get("research") or {}).get("benchmark") or {})}
    if options and options.get("benchmark_enabled") is not None:
        cfg["enabled"] = bool(options["benchmark_enabled"])
    cfg["accounts"] = [str(a).strip().lstrip("@") for a in cfg.get("accounts") or [] if str(a).strip()]
    return cfg


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


# ---------- איסוף ----------

def _discovery_fields(username: str, limit: int, views: bool = True) -> str:
    media = MEDIA_FIELDS.format(views="view_count," if views else "")
    return (f"business_discovery.username({username})"
            f"{{username,name,followers_count,media_count,media.limit({int(limit)}){{{media}}}}}")


def fetch_account(publisher, username: str, limit: int = 25) -> dict:
    """{username, followers, media_count, media: [...]} מ-business_discovery. MetaError = כשל (עם הקוד)."""
    from src.publish.meta import MetaError
    if not getattr(publisher, "ig_user_id", ""):
        raise BenchmarkError("אין instagram_user_id - business_discovery רץ דרך החשבון העסקי שלנו")
    try:
        data = publisher._request("GET", publisher.ig_user_id, publisher.token,
                                  params={"fields": _discovery_fields(username, limit)})
    except MetaError as exc:
        if str(exc.code) != "100":
            raise
        # view_count לא זמין בכל גרסה / לכל חשבון - בלי השדה, ושאר הנתונים כרגיל
        data = publisher._request("GET", publisher.ig_user_id, publisher.token,
                                  params={"fields": _discovery_fields(username, limit, views=False)})
    bd = data.get("business_discovery") or {}
    return {"username": bd.get("username") or username, "followers": int(bd.get("followers_count") or 0),
            "media_count": int(bd.get("media_count") or 0), "media": (bd.get("media") or {}).get("data") or []}


def is_reel(media: dict) -> bool:
    return media.get("media_product_type") == "REELS" or media.get("media_type") == "VIDEO"


def engagement_rate(likes: int, comments: int, followers: int) -> float | None:
    """(לייקים + תגובות) / עוקבים. בלי עוקבים - None (לא מדרגים)."""
    if not followers:
        return None
    return round((int(likes or 0) + int(comments or 0)) / followers, 5)


def store(db_path: Path, account: dict, now: datetime) -> int:
    """שומר את החשבון והרילס שלו. מחזיר כמה רילס נשמרו."""
    followers = account["followers"]
    reels = [m for m in account["media"] if is_reel(m)]
    with _connect(db_path) as conn:
        conn.execute("INSERT INTO benchmark_accounts (username, followers, media_count, fetched_at, error)"
                     " VALUES (?, ?, ?, ?, '') ON CONFLICT(username) DO UPDATE SET followers = excluded.followers,"
                     " media_count = excluded.media_count, fetched_at = excluded.fetched_at, error = ''",
                     (account["username"], followers, account["media_count"], now.isoformat()))
        for m in reels:
            likes, comments = int(m.get("like_count") or 0), int(m.get("comments_count") or 0)
            conn.execute(
                "INSERT OR REPLACE INTO benchmark_reels (media_id, username, caption, like_count, comments_count,"
                " view_count, posted_at, permalink, media_url, thumbnail_url, followers, engagement_rate, fetched_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(m.get("id")), account["username"], m.get("caption") or "", likes, comments,
                 m.get("view_count"), m.get("timestamp") or "", m.get("permalink") or "", m.get("media_url") or "",
                 m.get("thumbnail_url") or "", followers, engagement_rate(likes, comments, followers),
                 now.isoformat()))
    return len(reels)


def _record_error(db_path: Path, username: str, error: str, now: datetime) -> None:
    with _connect(db_path) as conn:
        conn.execute("INSERT INTO benchmark_accounts (username, fetched_at, error) VALUES (?, ?, ?)"
                     " ON CONFLICT(username) DO UPDATE SET fetched_at = excluded.fetched_at, error = excluded.error",
                     (username, now.isoformat(), error[:300]))


def collect(publisher, db_path: Path, accounts: list[str], now: datetime, limit: int = 25) -> dict:
    """{ok: {username: רילס}, failed: {username: סיבה}, blocked: ""}. #10 = ה-app חסום: עוצרים מיד
    (כל החשבונות ייכשלו באותה סיבה) ומחזירים את ההסבר."""
    from src.publish.meta import MetaError
    ok, failed = {}, {}
    for username in accounts:
        try:
            ok[username] = store(db_path, fetch_account(publisher, username, limit), now)
        except MetaError as exc:
            if str(exc.code) == "10":
                return {"ok": ok, "failed": failed, "blocked": BLOCKED_HINT}
            failed[username] = str(exc)[:200]
            _record_error(db_path, username, str(exc), now)
        except BenchmarkError as exc:
            return {"ok": ok, "failed": failed, "blocked": str(exc)}
    return {"ok": ok, "failed": failed, "blocked": ""}


def verify(publisher, accounts: list[str]) -> dict[str, str]:
    """לכל חשבון: "ok · N עוקבים · M רילס" או הסיבה. #10 = חסום (לא בודקים את השאר)."""
    from src.publish.meta import MetaError
    result = {}
    for username in accounts:
        try:
            acc = fetch_account(publisher, username, 25)
            result[username] = f"ok · {acc['followers']:,} עוקבים · {sum(map(is_reel, acc['media']))} רילס מתוך 25"
        except MetaError as exc:
            if str(exc.code) == "10":
                return {**result, "_blocked": BLOCKED_HINT}
            result[username] = str(exc)[:160]
        except BenchmarkError as exc:
            return {**result, "_blocked": str(exc)}
    return result


def top_reels(db_path: Path, now: datetime, days: int = 30, n: int = 10, per_account: int = 3) -> list[dict]:
    """הרילס עם ה-engagement rate הגבוה ביותר מ-days הימים האחרונים, לכל היותר per_account מכל חשבון."""
    since = _posted((now - timedelta(days=days)).isoformat())
    with _connect(db_path) as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM benchmark_reels WHERE engagement_rate IS NOT NULL ORDER BY engagement_rate DESC")]
    chosen, count = [], {}
    for r in rows:
        if _posted(r["posted_at"]) < since:
            continue
        if count.get(r["username"], 0) >= per_account:
            continue
        count[r["username"]] = count.get(r["username"], 0) + 1
        chosen.append(r)
        if len(chosen) >= n:
            break
    return chosen


def _posted(value: str) -> datetime:
    """זמן מ-Graph ("2026-12-20T10:00:00+0000") או isoformat; לא תקין = הכי ישן."""
    if not value:
        return datetime.min
    text = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", value)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return datetime.min
    return moment.replace(tzinfo=None) if moment.tzinfo is None else moment.astimezone().replace(tzinfo=None)


# ---------- פריימים ----------

def frames_for(reel: dict, workdir: Path, ffmpeg: str = "ffmpeg", count: int = 2, session=None) -> dict:
    """{"frames": [(תיאור, קובץ)], "length_s": שניות או None, "source": video / thumbnail / none}.
    media_url (הסרטון) = הפריימים הראשונים + האורך; בלי media_url - רק תמונת השער."""
    workdir.mkdir(parents=True, exist_ok=True)
    out = {"frames": [], "length_s": None, "source": "none"}
    url = reel.get("media_url") or ""
    if url:
        for i in range(max(0, int(count))):
            path = workdir / f"{reel['media_id']}_{i}.jpg"
            try:
                subprocess.run([ffmpeg, "-y", "-v", "error", "-ss", f"{float(i):.2f}", "-i", url, "-frames:v", "1",
                                "-vf", "scale=360:-2", str(path)], check=True, capture_output=True, timeout=60)
                out["frames"].append((f"{float(i):.0f}s", path))
            except (subprocess.SubprocessError, OSError) as exc:
                log.info("benchmark: פריים %s מ-%s נכשל: %s", i, reel["media_id"], str(exc)[:120])
                break
        out["length_s"] = video_length(url, ffmpeg)
        if out["frames"]:
            out["source"] = "video"
            return out
    thumb = reel.get("thumbnail_url") or ""
    if thumb:
        import requests
        try:
            resp = (session or requests).get(thumb, timeout=30)
            resp.raise_for_status()
            path = workdir / f"{reel['media_id']}_thumb.jpg"
            path.write_bytes(resp.content)
            out["frames"].append(("תמונת שער", path))
            out["source"] = "thumbnail"
        except Exception as exc:   # noqa: BLE001 - תמונה שלא ירדה = בלי פריים, לא עוצר
            log.info("benchmark: תמונת השער של %s לא ירדה: %s", reel["media_id"], str(exc)[:120])
    return out


def video_length(url: str, ffmpeg: str = "ffmpeg") -> float | None:
    """אורך הסרטון לפי "Duration:" של ffmpeg. לא ידוע = None."""
    try:
        res = subprocess.run([ffmpeg, "-hide_banner", "-i", url], capture_output=True, text=True, timeout=60)
    except (subprocess.SubprocessError, OSError):
        return None
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", res.stderr or "")
    return round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 1) if m else None


# ---------- ניתוח ----------

SYSTEM = (
    "אתה אנליסט תוכן לרשתות. תקבל את הרילס עם ה-engagement הגבוה ביותר השבוע מעמודים של מציאות,\n"
    "מוצרים לבית ו\"finds\" (ישראלים ובינלאומיים): כיתוב, מספרים ופריימים מהשנייה הראשונה.\n"
    "לכל ריל: hook_type (שאלה / בעיה / הלם-מספר / לפני-אחרי / הדגמה / POV / רשימה / אחר), first_second\n"
    "(מה רואים ושומעים בשנייה הראשונה, משפט), length (האורך אם ידוע, אחרת \"לא ידוע\"), structure\n"
    "(רצף הסצנות בקצרה), cta (מה מבקשים מהצופה). אחר כך patterns: 3-6 דפוסים שחוזרים אצל המובילים,\n"
    "ניסוחים פרקטיים שקופירייטר יכול ליישם בריל של מוצר מ-AliExpress; avoid: 0-3 דברים שלא עובדים\n"
    "או שלא מתאימים לנו; summary: 2-3 משפטים. הכול בעברית, קצר. בלי להעתיק כיתובים ובלי שמות מותגים\n"
    "בדפוסים. אל תמציא נתונים שלא קיבלת (אורך לא ידוע = \"לא ידוע\")."
)

SCHEMA_JSON = {
    "type": "object",
    "properties": {
        "reels": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "hook_type": {"type": "string"},
                           "first_second": {"type": "string"}, "length": {"type": "string"},
                           "structure": {"type": "string"}, "cta": {"type": "string"}},
            "required": ["n", "hook_type", "first_second", "length", "structure", "cta"],
            "additionalProperties": False}},
        "patterns": {"type": "array", "items": {"type": "string"}},
        "avoid": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
    },
    "required": ["reels", "patterns", "avoid", "summary"],
    "additionalProperties": False,
}

IMAGE_TOKENS = 450          # הערכה לתמונה של 360px
CHARS_PER_TOKEN = 2.5       # עברית / אנגלית מעורב - הערכה זהירה


def build_content(reels: list[dict], media: dict[str, dict]) -> list[dict]:
    content: list[dict] = []
    for n, r in enumerate(reels, start=1):
        info = media.get(r["media_id"]) or {}
        length = info.get("length_s")
        er = r.get("engagement_rate") or 0
        content.append({"type": "text", "text": (
            f"ריל {n} · @{r['username']} · {r.get('followers') or 0:,} עוקבים · {r.get('like_count') or 0:,} לייקים · "
            f"{r.get('comments_count') or 0:,} תגובות" + (f" · {r['view_count']:,} צפיות" if r.get("view_count") else "")
            + f" · engagement {er:.2%} · אורך: {f'{length:.0f}s' if length else 'לא ידוע'}\n"
            f"כיתוב: {(r.get('caption') or '')[:500]}")})
        for label, path in info.get("frames") or []:
            content.append({"type": "text", "text": f"ריל {n} - {label}:"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                        "data": base64.b64encode(Path(path).read_bytes()).decode()}})
    content.append({"type": "text", "text": "נתח לפי ההוראות."})
    return content


def estimate_cost(content: list[dict], model: str, max_tokens: int, prices: dict | None = None) -> float:
    """הערכה מלמעלה: כל התווים + התמונות, ו-max_tokens מלא בפלט."""
    from src.finance.ledger import PRICE_DEFAULTS
    rates = ((prices or PRICE_DEFAULTS).get("claude") or {}).get(model) or PRICE_DEFAULTS["claude"]["claude-opus-5-5"]
    chars = len(SYSTEM) + sum(len(c.get("text", "")) for c in content if c["type"] == "text")
    tokens_in = chars / CHARS_PER_TOKEN + IMAGE_TOKENS * sum(1 for c in content if c["type"] == "image")
    return round((tokens_in * rates["input"] + max_tokens * rates["output"]) / 1_000_000, 4)


def analyze(client, reels: list[dict], media: dict[str, dict], cfg: dict) -> dict:
    """קריאת Claude אחת. BenchmarkError = ההערכה מעל התקרה / תשובה לא תקינה. מחזיר גם cost_estimate."""
    from src.content.writer import _create
    content = build_content(reels, media)
    est = estimate_cost(content, cfg["model"], int(cfg["max_tokens"]))
    if est > float(cfg["cost_cap_usd"]):
        raise BenchmarkError(f"הערכת העלות ${est:.3f} מעל התקרה ${float(cfg['cost_cap_usd']):g} - לא נקרא ל-Claude")
    response = _create(client, model=cfg["model"], max_tokens=int(cfg["max_tokens"]), system=SYSTEM,
                       messages=[{"role": "user", "content": content}],
                       output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA_JSON}})
    if response.stop_reason in ("refusal", "max_tokens"):
        raise BenchmarkError(f"Claude עצר ({response.stop_reason})")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        raise BenchmarkError("תשובת Claude לא JSON תקין") from None
    data["cost_estimate"] = est
    data["cost_usd"] = actual_cost(response, cfg["model"])
    return data


def actual_cost(response, model: str) -> float | None:
    from src.finance.ledger import PRICE_DEFAULTS
    usage = getattr(response, "usage", None)
    rates = PRICE_DEFAULTS["claude"].get(getattr(response, "model", "") or model) or PRICE_DEFAULTS["claude"].get(model)
    if usage is None or not rates:
        return None
    return round((getattr(usage, "input_tokens", 0) * rates["input"]
                  + getattr(usage, "output_tokens", 0) * rates["output"]) / 1_000_000, 4)


# ---------- פלט ----------

def report_text(analysis: dict, reels: list[dict], collected: dict) -> str:
    """HTML לטלגרם: "מה עובד השבוע"."""
    esc = html.escape
    lines = ["📊 <b>מה עובד השבוע</b> (חוכמת ההמונים: top 10 לפי engagement אצל עמודים אחרים)",
             esc(analysis.get("summary") or "")]
    if analysis.get("patterns"):
        lines.append("\n<b>מה חוזר אצל המובילים</b>")
        lines += [f"• {esc(p)}" for p in analysis["patterns"][:6]]
    if analysis.get("avoid"):
        lines.append("\n<b>פחות עובד / לא מתאים לנו</b>")
        lines += [f"• {esc(p)}" for p in analysis["avoid"][:3]]
    by_n = {int(x.get("n") or 0): x for x in analysis.get("reels") or []}
    if reels:
        lines.append("\n<b>הרילס המובילים</b>")
        for n, r in enumerate(reels[:5], start=1):
            x = by_n.get(n, {})
            lines.append(f"{n}. @{esc(r['username'])} · {(r.get('engagement_rate') or 0):.2%} · "
                         f"{esc(x.get('hook_type', ''))} · {esc(x.get('first_second', ''))[:90]}"
                         + (f' · <a href="{esc(r["permalink"])}">ריל</a>' if r.get("permalink") else ""))
    ok, failed = collected.get("ok") or {}, collected.get("failed") or {}
    lines.append(f"\n{len(ok)} חשבונות · {sum(ok.values())} רילס" + (f" · {len(failed)} נכשלו" if failed else ""))
    if analysis.get("cost_usd") is not None:
        lines.append(f"💸 Claude: ${analysis['cost_usd']:.3f}")
    return "\n".join(lines)


def patterns_text(analysis: dict, now: datetime) -> str:
    """הקובץ שהקופירייטר מקבל: דפוסים מנוסחים, בלי כיתובים ובלי שמות."""
    lines = [f"# מה עובד השבוע אצל עמודים אחרים ({now.date().isoformat()})", ""]
    lines += [f"- {p}" for p in analysis.get("patterns") or []]
    if analysis.get("avoid"):
        lines += ["", "פחות עובד:"] + [f"- {p}" for p in analysis["avoid"]]
    return "\n".join(lines) + "\n"


def patterns_path(db_path: Path, cfg: dict) -> Path:
    return Path(db_path).parent / str(cfg["patterns_file"])


def writer_context(config: dict, db_path: Path, now: datetime, options: dict | None = None) -> str:
    """הדפוסים לפרומפט של הקופירייטר. ריק כשכבוי / אין קובץ / הקובץ ישן מ-patterns_max_age_days."""
    cfg = settings(config, options)
    path = patterns_path(db_path, cfg)
    if not cfg["enabled"] or not path.exists():
        return ""
    age = now.timestamp() - path.stat().st_mtime
    if age > float(cfg["patterns_max_age_days"]) * 86400:
        return ""
    body = path.read_text(encoding="utf-8").strip()
    return ("השראה - מה עובד השבוע בריילס של עמודים אחרים (דפוסים, לא להעתיק ניסוחים; "
            "הכללים של נועה והגילוי הנאות קודמים לכל דפוס):\n" + body) if body else ""


def weekly_due(now: datetime, cfg: dict) -> bool:
    return now.weekday() == int(cfg["weekly_day"])


def run(publisher, client, db_path: Path, cfg: dict, now: datetime, workdir: Path,
        ffmpeg: str = "ffmpeg", notify=None, analyze_fn=analyze) -> str:
    """ריצה אחת: איסוף, דירוג, פריימים, ניתוח, דוח וקובץ דפוסים. מחזיר את הדוח (גם כשנכשל - עם הסיבה)."""
    if not cfg["accounts"]:
        text = "📊 <b>מה עובד השבוע</b>\nאין חשבונות ב-research.benchmark.accounts"
    else:
        collected = collect(publisher, db_path, cfg["accounts"], now, int(cfg["media_limit"]))
        if collected["blocked"]:
            text = f"📊 <b>מה עובד השבוע</b>\n⛔ {html.escape(collected['blocked'])}"
        else:
            reels = top_reels(db_path, now, int(cfg["lookback_days"]), int(cfg["top_n"]), int(cfg["max_per_account"]))
            if not reels:
                text = "📊 <b>מה עובד השבוע</b>\nאין רילס עם נתונים מהתקופה"
            else:
                media = {r["media_id"]: frames_for(r, workdir, ffmpeg, int(cfg["frames"])) for r in reels}
                try:
                    analysis = analyze_fn(client, reels, media, cfg)
                except BenchmarkError as exc:
                    text = f"📊 <b>מה עובד השבוע</b>\n⛔ {html.escape(str(exc))}"
                else:
                    text = report_text(analysis, reels, collected)
                    patterns = patterns_text(analysis, now)
                    patterns_path(db_path, cfg).write_text(patterns, encoding="utf-8")
                    with _connect(db_path) as conn:
                        conn.execute("INSERT INTO benchmark_runs (at, reels, cost_usd, report, patterns)"
                                     " VALUES (?, ?, ?, ?, ?)",
                                     (now.isoformat(), len(reels), analysis.get("cost_usd"), text, patterns))
    if notify:
        notify(text)
    return text
