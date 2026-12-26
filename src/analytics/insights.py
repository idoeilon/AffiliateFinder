"""האנליסט: פעם ביום אוסף נתוני ביצועים מ-Graph API לכל פוסט מ-14 הימים האחרונים.

פייסבוק (Reel בדף):
  views    - GET /{video_id}/video_insights?metric=blue_reels_play_count,fb_reels_total_plays
             (הגבוה מביניהם: "צפיות" בממשק של פייסבוק כוללות צפיות חוזרות; כל metric נבדק
             גם לבד אם הבקשה המשותפת נכשלה)
  post_id  - אם לא נשמר בפרסום (פייסבוק עוד לא יצר פוסט), נשלף מ-GET /{video_id}?fields=post_id
  comments - GET /{page_id}_{post_id}?fields=comments.limit(0).summary(true)
  shares   - GET /{page_id}_{post_id}?fields=shares
אינסטגרם (Reel):
  GET /{media_id}/insights?metric=views,reach,likes,comments,saved,shares
  + זמן צפייה ממוצע: ig_reels_avg_watch_time / post_video_avg_time_watched, אורך הריל (length)
    ולייקים בפייסבוק (reactions) - כל אחד בבקשה נפרדת
  (בקשה אחת; אם נכשלה - metric אחד בכל פעם, כדי ש-metric בעייתי לא יפיל את השאר)

כל metric שלא קיים או שאין עליו הרשאה - מדלגים עליו ורושמים לוג, בלי לקרוס.
הנתונים נשמרים בטבלה post_metrics: שורה לכל (טיוטה, פלטפורמה, metric, יום).
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS post_metrics (
    draft_id INTEGER NOT NULL,
    platform TEXT NOT NULL,        -- facebook / instagram
    metric TEXT NOT NULL,          -- views / reach / likes / comments / saves / shares
    value REAL,
    day TEXT NOT NULL,             -- היום שבו נאסף (YYYY-MM-DD, שעון מקומי)
    collected_at TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT 'default',  -- חשבון (ריבוי חשבונות)
    PRIMARY KEY (draft_id, platform, metric, day)
);
"""

LOOKBACK_DAYS = 14
FB_VIEWS_METRICS = ("blue_reels_play_count", "fb_reels_total_plays")
# זמן צפייה ממוצע (מילישניות) - בקשה נפרדת, כדי שלא יפיל את שאר ה-metrics
FB_WATCH_METRIC = "post_video_avg_time_watched"
IG_WATCH_METRIC = "ig_reels_avg_watch_time"
IG_METRICS = {"views": "views", "reach": "reach", "likes": "likes", "comments": "comments",
              "saved": "saves", "shares": "shares"}   # שם ב-API -> השם אצלנו


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def save_metrics(db_path: Path, draft_id: int, platform: str, values: dict[str, float],
                 now: datetime) -> None:
    with _connect(db_path) as conn:
        conn.executemany(
            "INSERT INTO post_metrics (draft_id, platform, metric, value, day, collected_at)"
            " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(draft_id, platform, metric, day)"
            " DO UPDATE SET value = excluded.value, collected_at = excluded.collected_at",
            [(draft_id, platform, metric, float(value), now.date().isoformat(),
              now.isoformat(timespec="seconds")) for metric, value in values.items()])


def latest_metrics(db_path: Path) -> dict[int, dict[str, dict[str, float]]]:
    """{draft_id: {platform: {metric: value}}} - הערך האחרון שנאסף לכל metric."""
    if not db_path.exists():
        return {}
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT m.* FROM post_metrics m JOIN (SELECT draft_id, platform, metric, MAX(day) AS day"
            " FROM post_metrics GROUP BY draft_id, platform, metric) last"
            " ON m.draft_id = last.draft_id AND m.platform = last.platform"
            " AND m.metric = last.metric AND m.day = last.day").fetchall()
    result: dict[int, dict[str, dict[str, float]]] = {}
    for r in rows:
        result.setdefault(r["draft_id"], {}).setdefault(r["platform"], {})[r["metric"]] = r["value"]
    return result


def recent_posts(db_path: Path, now: datetime, days: int = LOOKBACK_DAYS) -> list[dict]:
    """טיוטות שפורסמו ב-days הימים האחרונים (בפייסבוק או באינסטגרם)."""
    if not db_path.exists():
        return []
    since = now - timedelta(days=days)
    with _connect(db_path) as conn:
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM drafts WHERE fb_video_id IS NOT NULL OR ig_media_id IS NOT NULL")]
        except sqlite3.OperationalError:
            return []
    recent = []
    for row in rows:
        stamp = row.get("published_at") or row.get("fb_published_at") or row.get("ig_published_at")
        try:
            moment = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            continue
        if moment.tzinfo is None:
            moment = moment.astimezone()
        if moment >= since:
            recent.append(row)
    return recent


# ---------- פוסט שנמחק ----------
# Graph מחזיר GraphMethodException code 100: "Object with ID ... does not exist". קוד 100 לבד לא מספיק
# (גם metric לא תקין הוא 100, כ-OAuthException), ולכן בודקים גם את הסוג או את הטקסט.

PLATFORM_PREFIX = {"facebook": "fb", "instagram": "ig"}


class PostGone(RuntimeError):
    """הפוסט כבר לא קיים ב-Graph (נמחק)."""


def post_gone(exc: Exception) -> bool:
    text = str(exc).lower()
    return "does not exist" in text or (str(getattr(exc, "code", "")) == "100"
                                        and "graphmethodexception" in text)


def is_deleted(row: dict, platform: str) -> bool:
    return bool(row.get(f"{PLATFORM_PREFIX[platform]}_deleted_at"))


def mark_deleted(db_path: Path, draft_id: int, platform: str, now: datetime, reason: object = "") -> None:
    """מסמן את הפוסט כנמחק בפלטפורמה. מכאן לא בודקים אותו יותר (insights, תגובות) - בלי אזהרה חוזרת."""
    from src.publish import queue
    column = f"{PLATFORM_PREFIX[platform]}_deleted_at"
    with queue._connect(db_path) as conn:   # מוסיף את העמודה ל-DB ישן
        conn.execute(f"UPDATE drafts SET {column} = ? WHERE id = ? AND {column} IS NULL",
                     (now.isoformat(timespec="seconds"), draft_id))
    log.info("הפוסט של טיוטה %s ב-%s כבר לא קיים (%s) - סומן כנמחק ולא נבדק יותר", draft_id, platform, reason)


def _insight_value(item: dict) -> float | None:
    """ערך מתוך פריט insights: values[0].value או total_value.value."""
    if item.get("total_value") and "value" in item["total_value"]:
        return item["total_value"]["value"]
    values = item.get("values") or []
    if values and isinstance(values[0].get("value"), (int, float)):
        return values[0]["value"]
    return None


class InsightsCollector:
    """אוסף metrics עם MetaPublisher קיים (אותו טוקן, רק ב-header)."""

    def __init__(self, publisher, db_path: Path):
        self.publisher = publisher
        self.db_path = db_path
        self.skipped: list[str] = []   # metrics שדולגו בריצה האחרונה (לבדיקות / לוג)

    def _skip(self, platform: str, metric: str, target: str, exc: Exception) -> None:
        if post_gone(exc):
            raise PostGone(str(exc))
        self.skipped.append(f"{platform}:{metric}")
        log.warning("אנליסט: %s %s ל-%s דולג (%s)", platform, metric, target, exc)

    # ---------- פייסבוק ----------

    def facebook(self, row: dict) -> dict[str, float]:
        from src.publish.meta import MetaError
        token = self.publisher.page_token()
        get = self.publisher._request
        values: dict[str, float] = {}
        video_id, post_id = row.get("fb_video_id"), row.get("fb_post_id")
        views = self._fb_views(video_id, token)
        if views is not None:
            values["views"] = views
        if not post_id:
            post_id = self._backfill_post_id(row, token)
        if not post_id:
            return values
        target = f"{self.publisher.page_id}_{post_id}"
        try:
            data = get("GET", target, token, params={"fields": "comments.limit(0).summary(true)"})
            values["comments"] = ((data.get("comments") or {}).get("summary") or {}).get("total_count", 0)
        except MetaError as exc:
            self._skip("facebook", "comments", target, exc)
        try:
            data = get("GET", target, token, params={"fields": "shares"})
            values["shares"] = (data.get("shares") or {}).get("count", 0)  # בלי שיתופים = אין שדה
        except MetaError as exc:
            self._skip("facebook", "shares", target, exc)
        return values

    def _fb_views(self, video_id: str, token: str) -> float | None:
        """הגבוה מבין ה-metrics של צפיות ב-Reel. None (ונרשם בלוג) אם אף אחד לא החזיר ערך."""
        from src.publish.meta import MetaError
        get = self.publisher._request
        found: dict[str, float] = {}
        errors: list[str] = []
        for metrics in (FB_VIEWS_METRICS, *[(m,) for m in FB_VIEWS_METRICS]):
            if all(m in found for m in metrics):
                continue
            try:
                data = get("GET", f"{video_id}/video_insights", token,
                           params={"metric": ",".join(metrics)}).get("data") or []
            except MetaError as exc:
                errors.append(str(exc))
                continue
            for item in data:
                value = _insight_value(item)
                if item.get("name") in FB_VIEWS_METRICS and value is not None:
                    found[item["name"]] = value
            if len(found) == len(FB_VIEWS_METRICS):
                break
        if not found:
            self._skip("facebook", "views", str(video_id), MetaError("; ".join(errors) or "אין ערך בתשובה"))
            return None
        return max(found.values())

    def _backfill_post_id(self, row: dict, token: str) -> str:
        """post_id שלא נשמר בפרסום: שולפים מהווידאו ושומרים (גם תגובה->לינק צריך אותו)."""
        from src.publish.meta import MetaError
        try:
            post_id = str(self.publisher._request("GET", str(row["fb_video_id"]), token,
                                                  params={"fields": "post_id"}).get("post_id") or "")
        except MetaError as exc:
            if post_gone(exc):
                raise PostGone(str(exc)) from None
            log.warning("אנליסט: post_id לטיוטה %s לא נמצא (%s)", row["id"], exc)
            return ""
        if post_id:
            with _connect(self.db_path) as conn:
                conn.execute("UPDATE drafts SET fb_post_id = ? WHERE id = ?", (post_id, row["id"]))
            log.info("אנליסט: post_id נשלף ונשמר לטיוטה %s", row["id"])
        return post_id

    # ---------- אינסטגרם ----------

    def instagram(self, row: dict) -> dict[str, float]:
        from src.publish.meta import MetaError
        media_id = row["ig_media_id"]
        get = self.publisher._request
        token = self.publisher.token

        def parse(data: dict) -> dict[str, float]:
            out = {}
            for item in data.get("data") or []:
                value = _insight_value(item)
                if item.get("name") in IG_METRICS and value is not None:
                    out[IG_METRICS[item["name"]]] = value
            return out

        try:
            return parse(get("GET", f"{media_id}/insights", token,
                             params={"metric": ",".join(IG_METRICS)}))
        except MetaError as exc:
            if post_gone(exc):
                raise PostGone(str(exc)) from None
            log.info("אנליסט: insights מלא ל-%s נכשל (%s), metric אחד בכל פעם", media_id, exc)
        values: dict[str, float] = {}
        for name in IG_METRICS:
            try:
                values.update(parse(get("GET", f"{media_id}/insights", token, params={"metric": name})))
            except MetaError as exc:
                self._skip("instagram", IG_METRICS[name], str(media_id), exc)
        return values

    # ---------- זמן צפייה, אורך ולייקים ----------

    def watch(self, row: dict, platform: str) -> dict[str, float]:
        """avg_watch_ms (זמן צפייה ממוצע), ובפייסבוק גם length_s (אורך הריל) ו-likes (תגובות רגש).
        כל ערך בבקשה משלו; מה שלא קיים / אין הרשאה - מדלגים ורושמים לוג."""
        from src.publish.meta import MetaError
        get = self.publisher._request
        out: dict[str, float] = {}

        def pick(data: dict, name: str) -> float | None:
            for item in data.get("data") or []:
                if item.get("name") == name:
                    return _insight_value(item)
            return None

        if platform == "instagram":
            media_id = str(row["ig_media_id"])
            try:
                value = pick(get("GET", f"{media_id}/insights", self.publisher.token,
                                 params={"metric": IG_WATCH_METRIC}), IG_WATCH_METRIC)
                if value is not None:
                    out["avg_watch_ms"] = value
            except MetaError as exc:
                self._skip("instagram", "avg_watch", media_id, exc)
            return out
        token = self.publisher.page_token()
        video_id = str(row["fb_video_id"])
        try:
            value = pick(get("GET", f"{video_id}/video_insights", token, params={"metric": FB_WATCH_METRIC}),
                         FB_WATCH_METRIC)
            if value is not None:
                out["avg_watch_ms"] = value
        except MetaError as exc:
            self._skip("facebook", "avg_watch", video_id, exc)
        try:
            length = get("GET", video_id, token, params={"fields": "length"}).get("length")
            if length:
                out["length_s"] = float(length)
        except MetaError as exc:
            self._skip("facebook", "length", video_id, exc)
        if row.get("fb_post_id"):
            target = f"{self.publisher.page_id}_{row['fb_post_id']}"
            try:
                data = get("GET", target, token, params={"fields": "reactions.limit(0).summary(true)"})
                out["likes"] = ((data.get("reactions") or {}).get("summary") or {}).get("total_count", 0)
            except MetaError as exc:
                self._skip("facebook", "likes", target, exc)
        return out

    # ---------- הכול ----------

    def collect(self, now: datetime, days: int = LOOKBACK_DAYS) -> dict[str, int]:
        """אוסף ושומר לכל הפוסטים האחרונים. מחזיר כמה ערכים נשמרו לכל פלטפורמה."""
        self.skipped = []
        saved = {"facebook": 0, "instagram": 0, "posts": 0}
        for row in recent_posts(self.db_path, now, days):
            saved["posts"] += 1
            for platform, enabled, fetch in (
                    ("facebook", row.get("fb_video_id") and self.publisher.facebook_enabled, self.facebook),
                    ("instagram", row.get("ig_media_id") and self.publisher.instagram_enabled, self.instagram)):
                if not enabled or is_deleted(row, platform):
                    continue
                try:
                    values = fetch(row)
                except PostGone as exc:
                    mark_deleted(self.db_path, row["id"], platform, now, exc)
                    continue
                except Exception as exc:  # כשל לא צפוי בפוסט אחד לא עוצר את השאר
                    log.warning("אנליסט: %s לטיוטה %s נכשל (%s)", platform, row["id"], exc)
                    continue
                try:
                    values = {**self.watch(row, platform), **values}
                except Exception as exc:  # זמן צפייה הוא תוספת: כשל בו לא מפיל את הצפיות
                    log.warning("אנליסט: זמן צפייה (%s) לטיוטה %s נכשל (%s)", platform, row["id"], exc)
                if values:
                    save_metrics(self.db_path, row["id"], platform, values, now)
                    saved[platform] += len(values)
        log.info("אנליסט: %d פוסטים, %d ערכים מפייסבוק, %d מאינסטגרם, %d דולגו",
                 saved["posts"], saved["facebook"], saved["instagram"], len(self.skipped))
        return saved
