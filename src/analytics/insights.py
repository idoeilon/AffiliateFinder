"""האנליסט: פעם ביום אוסף נתוני ביצועים מ-Graph API לכל פוסט מ-14 הימים האחרונים.

פייסבוק (Reel בדף):
  views    - GET /{video_id}/video_insights?metric=blue_reels_play_count
  comments - GET /{page_id}_{post_id}?fields=comments.limit(0).summary(true)
  shares   - GET /{page_id}_{post_id}?fields=shares
אינסטגרם (Reel):
  GET /{media_id}/insights?metric=views,reach,likes,comments,saved,shares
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
FB_VIEWS_METRIC = "blue_reels_play_count"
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
        self.skipped.append(f"{platform}:{metric}")
        log.warning("אנליסט: %s %s ל-%s דולג (%s)", platform, metric, target, exc)

    # ---------- פייסבוק ----------

    def facebook(self, row: dict) -> dict[str, float]:
        from src.publish.meta import MetaError
        token = self.publisher.page_token()
        get = self.publisher._request
        values: dict[str, float] = {}
        video_id, post_id = row.get("fb_video_id"), row.get("fb_post_id")
        try:
            data = get("GET", f"{video_id}/video_insights", token,
                       params={"metric": FB_VIEWS_METRIC}).get("data") or []
            value = _insight_value(data[0]) if data else None
            if value is None:
                raise MetaError("אין ערך בתשובה")
            values["views"] = value
        except MetaError as exc:
            self._skip("facebook", "views", str(video_id), exc)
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
            log.info("אנליסט: insights מלא ל-%s נכשל (%s), metric אחד בכל פעם", media_id, exc)
        values: dict[str, float] = {}
        for name in IG_METRICS:
            try:
                values.update(parse(get("GET", f"{media_id}/insights", token, params={"metric": name})))
            except MetaError as exc:
                self._skip("instagram", IG_METRICS[name], str(media_id), exc)
        return values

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
                if not enabled:
                    continue
                try:
                    values = fetch(row)
                except Exception as exc:  # כשל לא צפוי בפוסט אחד לא עוצר את השאר
                    log.warning("אנליסט: %s לטיוטה %s נכשל (%s)", platform, row["id"], exc)
                    continue
                if values:
                    save_metrics(self.db_path, row["id"], platform, values, now)
                    saved[platform] += len(values)
        log.info("אנליסט: %d פוסטים, %d ערכים מפייסבוק, %d מאינסטגרם, %d דולגו",
                 saved["posts"], saved["facebook"], saved["instagram"], len(self.skipped))
        return saved
