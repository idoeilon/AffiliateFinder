"""דף "לינק בביו": HTML סטטי אחד, מותאם לנייד, RTL, עם המוצרים שפורסמו לאחרונה.

אינסטגרם מפנה ל"🔗 הלינק בביו" - הדף הזה. בראש: לוגו, ומתחתיו כרטיסים (תמונה, שם קצר
בעברית, מחיר בש"ח וכפתור "לקנייה" עם הלינק הקצר). החדשים למעלה, עד max_items מוצרים.
בתחתית: גילוי נאות.

אחרי כל פרסום מוצלח הדף נבנה מחדש ונדחף ל-repo נפרד (GitHub Pages) דרך Contents API:
  GET  /repos/{repo}/contents/{path}?ref={branch}  -> sha של הקובץ הקיים (אם יש)
  PUT  /repos/{repo}/contents/{path}               -> content ב-base64 + sha + branch
הטוקן (fine-grained, מוגבל ל-repo הזה בלבד) נשלח רק ב-header, ולא מופיע בלוג או בשגיאות.
דף זהה לקודם לא נדחף שוב (hash נשמר בטבלת state).
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path

import requests

log = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
BIO_DEFAULTS = {
    "enabled": False,
    "repo": "",                  # owner/name
    "branch": "main",
    "path": "index.html",
    "max_items": 30,
    "title": "נועה מהמטבח",
    "subtitle": "Shopping time · המציאות האחרונות לבית ולמטבח",
    "logo_url": "",              # ריק = לוגו טקסט
    "commit_message": "עדכון דף הלינק בביו",
}
LAST_HASH_KEY = "bio_page_hash"
LEGAL_HASH_PREFIX = "bio_legal_hash:"
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class BioPageError(RuntimeError):
    """הדחיפה ל-GitHub נכשלה. ההודעה בלי טוקן."""


def bio_settings(config: dict, options: dict | None = None) -> dict:
    """bio מ-settings.yaml; options של ה-add-on (bio_enabled / bio_repo / bio_branch) דורסים."""
    result = {**BIO_DEFAULTS, **(config.get("bio") or {})}
    options = options or {}
    for key in ("enabled", "repo", "branch"):
        if options.get(f"bio_{key}") not in (None, ""):
            result[key] = options[f"bio_{key}"]
    result["enabled"] = bool(result["enabled"])
    # דפים משפטיים: options של ה-add-on (legal_*) דורסים את bio.legal מ-settings.yaml
    legal = dict(result.get("legal") or {})
    if options.get("legal_enabled") is not None:
        legal["enabled"] = bool(options["legal_enabled"])
    for key in ("operator_name", "contact_email", "effective_date"):
        if str(options.get(f"legal_{key}") or "").strip():
            legal[key] = str(options[f"legal_{key}"]).strip()
    if legal:
        result["legal"] = legal
    return result


# ---------- הנתונים ----------

def published_items(db_path: Path, limit: int = 30) -> list[dict]:
    """מוצרים שפורסמו (בפייסבוק או באינסטגרם), החדשים קודם, בלי כפילויות של אותו מוצר."""
    if not db_path.exists():
        return []
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM drafts WHERE status = 'published' ORDER BY published_at DESC, id DESC")]
        except sqlite3.OperationalError:
            return []
    items, seen = [], set()
    for row in rows:
        key = (row["source"], row["product_id"])
        if key in seen:
            continue
        data = json.loads(row.get("data") or "{}")
        link = data.get("affiliate_url") or ""
        if not link:
            continue
        seen.add(key)
        from src.delivery.approval_bot import display_name
        items.append({"name": display_name(row), "price_ils": row.get("price_ils"),
                      "image": data.get("image_url") or "", "link": link,
                      "source": row["source"], "published_at": row.get("published_at") or ""})
        if len(items) >= limit:
            break
    return items


# ---------- HTML ----------

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"Heebo","Assistant","Rubik",system-ui,-apple-system,"Segoe UI",Arial,sans-serif;
background:linear-gradient(180deg,#fff4ec 0%,#ffe1cc 100%);color:#2b1d16;min-height:100vh}
.wrap{max-width:560px;margin:0 auto;padding:28px 16px 40px}
header{text-align:center;margin-bottom:22px}
.logo{width:96px;height:96px;border-radius:50%;margin:0 auto 12px;display:flex;align-items:center;
justify-content:center;background:#ff7a45;color:#fff;font-size:44px;box-shadow:0 6px 18px rgba(255,122,69,.35);
overflow:hidden}
.logo img{width:100%;height:100%;object-fit:cover}
h1{font-size:26px;font-weight:800}
.sub{font-size:15px;color:#7a5a4a;margin-top:4px}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:12px}
.card{background:#fff;border-radius:18px;overflow:hidden;box-shadow:0 3px 12px rgba(80,40,20,.10);
display:flex;flex-direction:column}
.card img{width:100%;aspect-ratio:1/1;object-fit:cover;background:#f3e6dc;display:block}
.info{padding:10px 10px 12px;display:flex;flex-direction:column;gap:6px;flex:1}
.name{font-size:15px;font-weight:700;line-height:1.3}
.price{font-size:18px;font-weight:800;color:#e4572e}
.buy{margin-top:auto;display:block;text-align:center;background:#ff7a45;color:#fff;text-decoration:none;
font-weight:800;font-size:16px;padding:10px 8px;border-radius:12px}
.buy:active{transform:scale(.98)}
.empty{text-align:center;color:#7a5a4a;padding:40px 0}
footer{margin-top:28px;font-size:12px;line-height:1.6;color:#7a5a4a;text-align:center}
@media (min-width:480px){.grid{gap:16px}h1{font-size:30px}}
""".strip()


def _store_names(items: list[dict]) -> str:
    from src.content.writer import STORE_NAMES
    names = sorted({STORE_NAMES.get(i["source"], i["source"]) for i in items}) or ["AliExpress"]
    return ", ".join(names)


def footer_links(cfg: dict) -> str:
    from src.publish.legal_pages import footer_links as links
    return links(cfg)


def build_html(items: list[dict], cfg: dict, now: datetime | None = None) -> str:
    """הדף המלא. כל טקסט עובר escape; לינקים עם rel="sponsored nofollow"."""
    esc = html.escape
    title = esc(str(cfg.get("title") or BIO_DEFAULTS["title"]))
    subtitle = esc(str(cfg.get("subtitle") or ""))
    logo = (f'<img src="{esc(cfg["logo_url"])}" alt="{title}">' if cfg.get("logo_url") else "🛍️")
    cards = []
    for item in items:
        image = (f'<img src="{esc(item["image"])}" alt="{esc(item["name"])}" loading="lazy">'
                 if item.get("image") else '<img alt="">')
        price = f'<div class="price">₪{esc(str(item["price_ils"]))}</div>' if item.get("price_ils") else ""
        cards.append(
            f'<article class="card">{image}<div class="info">'
            f'<div class="name">{esc(item["name"])}</div>{price}'
            f'<a class="buy" href="{esc(item["link"])}" target="_blank" '
            f'rel="sponsored nofollow noopener">לקנייה</a></div></article>')
    body = f'<main class="grid">{"".join(cards)}</main>' if cards else \
        '<p class="empty">המציאות הראשונות בדרך 🙂</p>'
    updated = f" · עודכן {now.strftime('%d.%m.%Y')}" if now else ""
    disclosure = (f"#פרסומת · הקישורים בדף הם קישורי שותפים ({esc(_store_names(items))}): "
                  "על קנייה דרכם אנחנו עשויים לקבל עמלה, בלי עלות נוספת לכם. "
                  "המחירים בש\"ח משוערים ועשויים להשתנות. נועה היא דמות AI.")
    return (
        '<!DOCTYPE html>\n<html lang="he" dir="rtl">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{title} · הלינק בביו</title>\n'
        '<meta name="robots" content="noindex">\n'
        f'<style>{CSS}</style>\n</head>\n<body>\n<div class="wrap">\n'
        f'<header><div class="logo">{logo}</div><h1>{title}</h1>'
        f'<p class="sub">{subtitle}</p></header>\n{body}\n'
        f'<footer>{disclosure}{updated}{footer_links(cfg)}</footer>\n</div>\n</body>\n</html>\n')


# ---------- GitHub ----------

class GitHubPublisher:
    """דוחף קובץ אחד ל-repo דרך Contents API. הטוקן רק ב-header."""

    def __init__(self, token: str, repo: str, branch: str = "main", session=None, timeout: float = 30):
        if not token:
            raise BioPageError("חסר bio_github_token")
        if not _REPO.match(repo or ""):
            raise BioPageError(f"bio_repo צריך להיות owner/name (התקבל: {repo!r})")
        self.token, self.repo, self.branch = token, repo, branch or "main"
        self.session = session or requests.Session()
        self.timeout = timeout

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.token}", "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28"}

    def _call(self, method: str, path: str, **kwargs):
        url = f"{GITHUB_API}/repos/{self.repo}/contents/{path.lstrip('/')}"
        try:
            resp = self.session.request(method, url, headers=self._headers(), timeout=self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise BioPageError(f"GitHub {method} {path}: {type(exc).__name__}") from None
        return resp

    def _error(self, method: str, path: str, resp) -> BioPageError:
        try:
            message = str(resp.json().get("message") or "")
        except ValueError:
            message = ""
        message = message.replace(self.token, "***")[:200]
        return BioPageError(f"GitHub {method} {path}: HTTP {resp.status_code} {message}".strip())

    def current_sha(self, path: str) -> str | None:
        resp = self._call("GET", path, params={"ref": self.branch})
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise self._error("GET", path, resp)
        return resp.json().get("sha")

    def put_file(self, path: str, content: str, message: str) -> dict:
        body = {"message": message, "branch": self.branch,
                "content": base64.b64encode(content.encode("utf-8")).decode("ascii")}
        sha = self.current_sha(path)
        if sha:
            body["sha"] = sha
        resp = self._call("PUT", path, json=body)
        if resp.status_code not in (200, 201):
            raise self._error("PUT", path, resp)
        data = resp.json()
        return {"commit": (data.get("commit") or {}).get("sha", ""),
                "url": (data.get("content") or {}).get("html_url", "")}


def get_token(options: dict | None = None) -> str:
    """BIO_GITHUB_TOKEN ב-.env, או bio_github_token ב-add-on."""
    return (os.environ.get("BIO_GITHUB_TOKEN") or str((options or {}).get("bio_github_token") or "")).strip()


def update_bio_page(db_path: Path, cfg: dict, token: str, now: datetime | None = None,
                    session=None, output_dir: Path | None = None, retention_days: int = 90) -> str:
    """בונה את הדף מהטיוטות שפורסמו ודוחף אותו, ואיתו את הדפים המשפטיים (אם פעילים).
    מחזיר "pushed" / "unchanged" / "disabled".

    עותק מקומי נשמר ב-output_dir/bio/ (לבדיקה). זורק BioPageError בכישלון.
    כל קובץ נדחף רק כשהתוכן שלו השתנה (hash ב-state).
    """
    if not cfg.get("enabled"):
        return "disabled"
    from src.core.events import get_state, set_state
    from src.publish.legal_pages import build_pages

    items = published_items(db_path, int(cfg.get("max_items") or 30))
    index_path = str(cfg.get("path") or "index.html")
    folder = index_path.rsplit("/", 1)[0] + "/" if "/" in index_path else ""
    # ה-hash של הדף הראשי בלי שורת "עודכן" - אחרת הדף "משתנה" כל יום בלי מוצר חדש
    files = [(index_path, build_html(items, cfg, now), build_html(items, cfg), LAST_HASH_KEY)]
    for name, page in build_pages(cfg, retention_days).items():
        files.append((folder + name, page, page, f"{LEGAL_HASH_PREFIX}{name}"))
    if output_dir:
        for path, page, _, _ in files:
            local = output_dir / "bio" / path.rsplit("/", 1)[-1]
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_text(page, encoding="utf-8")
    publisher = None
    pushed = 0
    for path, page, stable, key in files:
        digest = hashlib.sha256(stable.encode("utf-8")).hexdigest()
        if get_state(db_path, key) == digest:
            continue
        publisher = publisher or GitHubPublisher(token, str(cfg.get("repo") or ""),
                                                 str(cfg.get("branch") or "main"), session=session)
        message = str(cfg.get("commit_message") or BIO_DEFAULTS["commit_message"])
        result = publisher.put_file(path, page, message if key == LAST_HASH_KEY else f"עדכון {path}")
        set_state(db_path, key, digest)
        pushed += 1
        log.info("דף הביו: %s עודכן (%s)", path, result.get("commit", "")[:7])
    return "pushed" if pushed else "unchanged"
