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
from urllib.parse import urlsplit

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
    # שיפורים (bio_extras_enabled, כבוי כברירת מחדל): סינון לפי נישה, תגי Open Graph ודף לכל מוצר
    "extras": False,
    "site_url": "",              # הכתובת הציבורית של הדף (https://user.github.io/repo/) - ל-og:url ולשיתוף
    "niche_labels": {"kitchen": "🍳 מטבח", "home": "🏠 בית", "gift": "מתנות"},
    "products_dir": "p",         # תיקיית הדפים של המוצרים
    # כפתור "הצטרפו לערוץ": placeholder לערוץ טלגרם / וואטסאפ עתידי. ריק = מוסתר
    "join_url": "",
    "join_label": "📣 הצטרפו לערוץ",
}
LAST_HASH_KEY = "bio_page_hash"
LEGAL_HASH_PREFIX = "bio_legal_hash:"
PRODUCT_HASH_PREFIX = "bio_product_hash:"
PRODUCT_SEEN_PREFIX = "bio_product_seen:"   # slug -> היום האחרון שבו המוצר היה ברשימה
PRODUCT_KEEP_DAYS = 30   # דף מוצר שיצא מהרשימה נמחק אחרי 30 יום (לינקים ששותפו ממשיכים לעבוד עד אז)
_REPO = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")

# הלוגו של נועה: נדחף ל-repo של האתר לצד הדפים. bio.logo_url = assets/logo.png (נתיב יחסי באתר).
# 512 לדף ול-favicon, 1080 ל-Open Graph כשאין תמונת מוצר.
ROOT = Path(__file__).resolve().parents[2]
LOGO_PATH, LOGO_OG_PATH = "assets/logo.png", "assets/logo_1080.png"
BRAND_FILES = {LOGO_PATH: ROOT / "assets" / "brand" / "logo.png",
               LOGO_OG_PATH: ROOT / "assets" / "brand" / "logo_1080.png"}
BRAND_HASH_PREFIX = "bio_brand_hash:"
CNAME_PATH = "CNAME"   # הדומיין של GitHub Pages - תמיד בשורש ה-repo
CNAME_HASH_KEY = "bio_cname_hash"


def logo_src(cfg: dict, up: str = "") -> str:
    """כתובת הלוגו לתגית img / favicon. נתיב יחסי מקבל ../ בדפים שבתת-תיקייה."""
    url = str(cfg.get("logo_url") or "").strip()
    if not url or url.startswith(("https://", "/")):
        return url
    return up + url


def logo_og(cfg: dict) -> str:
    """הלוגו ל-Open Graph: כתובת מלאה (https) בלבד. הלוגו שלנו -> גרסת 1080."""
    url = str(cfg.get("logo_url") or "").strip()
    if url.startswith("https://"):
        return url
    if not url or url.startswith("/"):
        return ""
    return _page_url(cfg, LOGO_OG_PATH if url == LOGO_PATH else url)


def favicon(cfg: dict, up: str = "") -> str:
    src = logo_src(cfg, up)
    return f'<link rel="icon" type="image/png" href="{html.escape(src)}">\n' if src else ""


def brand_files(cfg: dict) -> list[tuple[str, bytes, bytes, str]]:
    """קובצי הלוגו לדחיפה, כש-logo_url מצביע על הלוגו שלנו (נתיב יחסי). קובץ חסר = מדלגים."""
    if str(cfg.get("logo_url") or "").strip() != LOGO_PATH:
        return []
    files = []
    for site_path, local in BRAND_FILES.items():
        if local.exists():
            data = local.read_bytes()
            files.append((site_path, data, data, BRAND_HASH_PREFIX + site_path))
        else:
            log.warning("הלוגו חסר: %s", local)
    return files


class BioPageError(RuntimeError):
    """הדחיפה ל-GitHub נכשלה. ההודעה בלי טוקן."""


def custom_domain(site_url: str) -> str:
    """הדומיין שלנו מתוך site_url, לקובץ CNAME. ריק = אין כתובת https, או כתובת github.io (בלי דומיין משלנו)."""
    parts = urlsplit(str(site_url or "").strip())
    host = (parts.hostname or "").lower()
    return "" if parts.scheme != "https" or host.endswith(".github.io") else host


def bio_settings(config: dict, options: dict | None = None) -> dict:
    """bio מ-settings.yaml; options של ה-add-on (bio_enabled / bio_repo / bio_branch) דורסים."""
    result = {**BIO_DEFAULTS, **(config.get("bio") or {})}
    options = options or {}
    domain = custom_domain(result["site_url"])
    for key in ("enabled", "repo", "branch", "site_url", "join_url"):
        if options.get(f"bio_{key}") not in (None, ""):
            result[key] = options[f"bio_{key}"]
    # bio_site_url ישן (github.io) שנשאר ב-add-on לא מחזיר את האתר מהדומיין שלנו לכתובת הקודמת
    if domain and not custom_domain(result["site_url"]):
        log.warning("bio_site_url ב-add-on אינו הדומיין של האתר - מתעלמים ממנו ומשתמשים ב-%s", domain)
        result["site_url"] = config["bio"]["site_url"]
    if options.get("bio_extras_enabled") is not None:
        result["extras"] = bool(options["bio_extras_enabled"])
    result["enabled"] = bool(result["enabled"])
    result["extras"] = bool(result["extras"])
    # דפים משפטיים: options של ה-add-on (legal_*) דורסים את bio.legal מ-settings.yaml
    legal = dict(result.get("legal") or {})
    if options.get("legal_enabled") is not None:
        legal["enabled"] = bool(options["legal_enabled"])
    for key in ("operator_name", "contact_email", "effective_date"):
        if str(options.get(f"legal_{key}") or "").strip():
            legal[key] = str(options[f"legal_{key}"]).strip()
    if legal:
        result["legal"] = legal
    from src.publish.catalog import catalog_settings
    result["catalog"] = catalog_settings(result, config, options)
    result["seo"] = dict(config.get("seo") or {})   # seo.google_verification - לדף הבית של הקטלוג
    result["social"] = dict(config.get("social") or {})   # הפרופילים ברשתות - ל-sameAs בדף הבית
    return result


# ---------- הנתונים ----------

def published_items(db_path: Path, limit: int = 30, raw: bool = False) -> list[dict]:
    """מוצרים שפורסמו (בפייסבוק או באינסטגרם), החדשים קודם, בלי כפילויות של אותו מוצר.
    raw=True מוסיף _data (נתוני הטיוטה) ו-_row (השורה) - לאתר הקטלוג."""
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
                      "source": row["source"], "published_at": row.get("published_at") or "",
                      "product_id": row["product_id"], "category": data.get("category", "")})
        if raw:
            items[-1].update({"_data": data, "_row": row})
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


EXTRA_CSS = """
.join{display:inline-block;margin-top:12px;background:#2b1d16;color:#fff;text-decoration:none;font-weight:700;
font-size:15px;padding:9px 18px;border-radius:999px}
.filter{position:absolute;opacity:0;pointer-events:none}
.chips{display:flex;gap:8px;justify-content:center;flex-wrap:wrap;margin-bottom:16px}
.chips label{background:#fff;border-radius:999px;padding:7px 16px;font-weight:700;font-size:15px;cursor:pointer;
box-shadow:0 2px 8px rgba(80,40,20,.08)}
.card a.open{color:inherit;text-decoration:none;display:block}
.page{background:#fff;border-radius:22px;overflow:hidden;box-shadow:0 3px 12px rgba(80,40,20,.10)}
.page img{width:100%;aspect-ratio:1/1;object-fit:cover;background:#f3e6dc;display:block}
.page .info{padding:16px;gap:10px}
.page .name{font-size:22px}.page .price{font-size:26px}
.back,.share{display:block;text-align:center;margin-top:14px;color:#7a5a4a;font-weight:700;text-decoration:none}
.share{background:#25d366;color:#fff;border-radius:12px;padding:10px 8px}
""".strip()

_SLUG = re.compile(r"[^A-Za-z0-9_-]+")


def product_slug(item: dict) -> str:
    return _SLUG.sub("-", f"{item.get('source', '')}-{item.get('product_id', '')}").strip("-") or "item"


def _niche_of(item: dict, niches: dict | None) -> str:
    return (niches or {}).get(item.get("category", ""), "")


def _og_tags(title: str, description: str, image: str, url: str) -> str:
    """תגי Open Graph לשיתוף (וואטסאפ, פייסבוק, טלגרם). בלי סקריפטים ובלי מעקב."""
    esc = html.escape
    tags = [("og:type", "website"), ("og:locale", "he_IL"), ("og:title", title),
            ("og:description", description), ("og:image", image), ("og:url", url)]
    out = "".join(f'<meta property="{k}" content="{esc(v)}">\n' for k, v in tags if v)
    return out + '<meta name="twitter:card" content="summary_large_image">\n'


def _join_button(cfg: dict) -> str:
    url = str(cfg.get("join_url") or "").strip()
    if not url.startswith("https://"):
        return ""
    label = html.escape(str(cfg.get("join_label") or BIO_DEFAULTS["join_label"]))
    return f'<a class="join" href="{html.escape(url)}" target="_blank" rel="noopener">{label}</a>'


def _page_url(cfg: dict, path: str = "") -> str:
    base = str(cfg.get("site_url") or "").strip()
    if not base.startswith("https://"):
        return ""
    return base.rstrip("/") + "/" + path.lstrip("/")


def _disclosure(items: list[dict]) -> str:
    return (f"#פרסומת · הקישורים בדף הם קישורי שותפים ({html.escape(_store_names(items))}): "
            "על קנייה דרכם אנחנו עשויים לקבל עמלה, בלי עלות נוספת לכם. "
            "המחירים בש\"ח משוערים ועשויים להשתנות. נועה היא דמות AI.")


def _filter(items: list[dict], cfg: dict, niches: dict | None) -> tuple[str, str]:
    """סינון לפי נישה ב-CSS בלבד (radio + :checked), בלי JavaScript. (HTML, CSS). ריק = נישה אחת."""
    present = []
    for item in items:
        niche = _niche_of(item, niches)
        if niche and niche not in present:
            present.append(niche)
    if len(present) < 2:
        return "", ""
    labels = {**BIO_DEFAULTS["niche_labels"], **(cfg.get("niche_labels") or {})}
    esc = html.escape
    radios = '<input class="filter" type="radio" name="niche" id="f-all" checked>' + "".join(
        f'<input class="filter" type="radio" name="niche" id="f-{esc(n)}">' for n in present)
    chips = '<nav class="chips"><label for="f-all">הכול</label>' + "".join(
        f'<label for="f-{esc(n)}">{esc(str(labels.get(n, n)))}</label>' for n in present) + "</nav>"
    css = "".join(f"#f-{n}:checked~main .card:not(.n-{n}){{display:none}}"
                  f"#f-{n}:checked~.chips label[for=f-{n}]{{background:#ff7a45;color:#fff}}" for n in present)
    css += "#f-all:checked~.chips label[for=f-all]{background:#ff7a45;color:#fff}"
    return radios + chips, css


def build_html(items: list[dict], cfg: dict, now: datetime | None = None, niches: dict | None = None) -> str:
    """הדף המלא. כל טקסט עובר escape; לינקים עם rel="sponsored nofollow".
    extras = סינון לפי נישה, Open Graph וקישור לדף של כל מוצר. כבוי = הדף כמו קודם."""
    esc = html.escape
    extras = bool(cfg.get("extras"))
    title = esc(str(cfg.get("title") or BIO_DEFAULTS["title"]))
    subtitle = esc(str(cfg.get("subtitle") or ""))
    logo = (f'<img src="{esc(logo_src(cfg))}" alt="{title}">' if cfg.get("logo_url") else "🛍️")
    products_dir = str(cfg.get("products_dir") or BIO_DEFAULTS["products_dir"]).strip("/")
    cards = []
    for item in items:
        image = (f'<img src="{esc(item["image"])}" alt="{esc(item["name"])}" loading="lazy">'
                 if item.get("image") else '<img alt="">')
        price = f'<div class="price">₪{esc(str(item["price_ils"]))}</div>' if item.get("price_ils") else ""
        name = f'<div class="name">{esc(item["name"])}</div>'
        css_class = "card"
        if extras:
            image = image.replace(' loading="lazy">', ' loading="lazy" decoding="async">')
            page = f"{products_dir}/{product_slug(item)}.html"
            image = f'<a class="open" href="{esc(page)}">{image}</a>'
            name = f'<a class="open" href="{esc(page)}">{name}</a>'
            niche = _niche_of(item, niches)
            css_class += f" n-{esc(niche)}" if niche else ""
        cards.append(
            f'<article class="{css_class}">{image}<div class="info">'
            f'{name}{price}'
            f'<a class="buy" href="{esc(item["link"])}" target="_blank" '
            f'rel="sponsored nofollow noopener">לקנייה</a></div></article>')
    body = f'<main class="grid">{"".join(cards)}</main>' if cards else \
        '<p class="empty">המציאות הראשונות בדרך 🙂</p>'
    filter_html, filter_css = _filter(items, cfg, niches) if extras and cards else ("", "")
    join = _join_button(cfg)
    css = CSS + ("\n" + EXTRA_CSS + filter_css if extras or join else "")
    head_extra = ""
    if extras:
        image = (items[0].get("image") if items else "") or logo_og(cfg)
        head_extra = _og_tags(f"{cfg.get('title') or BIO_DEFAULTS['title']}", str(cfg.get("subtitle") or ""),
                              image, _page_url(cfg))
    updated = f" · עודכן {now.strftime('%d.%m.%Y')}" if now else ""
    return (
        '<!DOCTYPE html>\n<html lang="he" dir="rtl">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{title} · הלינק בביו</title>\n'
        '<meta name="robots" content="noindex">\n'
        f'{favicon(cfg)}{head_extra}<style>{css}</style>\n</head>\n<body>\n<div class="wrap">\n'
        f'<header><div class="logo">{logo}</div><h1>{title}</h1>'
        f'<p class="sub">{subtitle}</p>{join}</header>\n{filter_html}{body}\n'
        f'<footer>{_disclosure(items)}{updated}{footer_links(cfg)}</footer>\n</div>\n</body>\n</html>\n')


def build_product_html(item: dict, cfg: dict, index_name: str = "index.html") -> str:
    """דף לכל מוצר (לשיתוף בוואטסאפ): תמונה גדולה, שם, מחיר, כפתור קנייה, גילוי נאות ו-Open Graph.
    שיתוף = קישור wa.me עם כתובת הדף (רק כשיש site_url). בלי סקריפטים ובלי cookies."""
    esc = html.escape
    title = str(cfg.get("title") or BIO_DEFAULTS["title"])
    products_dir = str(cfg.get("products_dir") or BIO_DEFAULTS["products_dir"]).strip("/")
    path = f"{products_dir}/{product_slug(item)}.html"
    url = _page_url(cfg, path)
    price = f"₪{item['price_ils']}" if item.get("price_ils") else ""
    description = " · ".join(x for x in (price, title) if x)
    image = (f'<img src="{esc(item["image"])}" alt="{esc(item["name"])}" decoding="async">'
             if item.get("image") else "")
    share = ""
    if url:
        from urllib.parse import quote
        text = quote(f"{item['name']} {price}\n{url}".strip())
        share = (f'<a class="share" href="https://wa.me/?text={text}" target="_blank" rel="noopener">'
                 "💬 לשתף בוואטסאפ</a>")
    back = "../" * (path.count("/")) + index_name.rsplit("/", 1)[-1]
    return (
        '<!DOCTYPE html>\n<html lang="he" dir="rtl">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{esc(item["name"])} · {esc(title)}</title>\n'
        '<meta name="robots" content="noindex">\n'
        f'{favicon(cfg, "../" * path.count("/"))}'
        f'{_og_tags(item["name"], description, item.get("image") or logo_og(cfg), url)}'
        f'<style>{CSS}\n{EXTRA_CSS}</style>\n</head>\n<body>\n<div class="wrap">\n'
        f'<article class="page">{image}<div class="info">'
        f'<div class="name">{esc(item["name"])}</div>'
        + (f'<div class="price">{esc(price)}</div>' if price else "")
        + f'<a class="buy" href="{esc(item["link"])}" target="_blank" rel="sponsored nofollow noopener">לקנייה</a>'
        f'</div></article>\n{share}<a class="back" href="{esc(back)}">← לכל המציאות של {esc(title)}</a>\n'
        f'<footer>{_disclosure([item])}{footer_links({**cfg, "_depth": path.count("/")})}</footer>\n'
        '</div>\n</body>\n</html>\n')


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

    def put_file(self, path: str, content: str | bytes, message: str) -> dict:
        raw = content if isinstance(content, bytes) else content.encode("utf-8")   # bytes = תמונה (הלוגו)
        body = {"message": message, "branch": self.branch,
                "content": base64.b64encode(raw).decode("ascii")}
        sha = self.current_sha(path)
        if sha:
            body["sha"] = sha
        resp = self._call("PUT", path, json=body)
        if resp.status_code not in (200, 201):
            raise self._error("PUT", path, resp)
        data = resp.json()
        return {"commit": (data.get("commit") or {}).get("sha", ""),
                "url": (data.get("content") or {}).get("html_url", "")}

    def delete_file(self, path: str, message: str) -> bool:
        """מוחק קובץ מה-repo. False = הקובץ כבר לא קיים."""
        sha = self.current_sha(path)
        if not sha:
            return False
        resp = self._call("DELETE", path, json={"message": message, "sha": sha, "branch": self.branch})
        if resp.status_code not in (200, 204):
            raise self._error("DELETE", path, resp)
        return True


def get_token(options: dict | None = None) -> str:
    """BIO_GITHUB_TOKEN ב-.env, או bio_github_token ב-add-on."""
    return (os.environ.get("BIO_GITHUB_TOKEN") or str((options or {}).get("bio_github_token") or "")).strip()


def update_bio_page(db_path: Path, cfg: dict, token: str, now: datetime | None = None,
                    session=None, output_dir: Path | None = None, retention_days: int = 90,
                    niches: dict | None = None) -> str:
    """בונה את הדף מהטיוטות שפורסמו ודוחף אותו, ואיתו את הדפים המשפטיים (אם פעילים).
    catalog.enabled = כל אתר הקטלוג (דף בית, דפי מוצר, מועדפים, נכסים, sitemap ודפים משפטיים).
    מחזיר "pushed" / "unchanged" / "disabled".

    עותק מקומי נשמר ב-output_dir/bio/ (לבדיקה). זורק BioPageError בכישלון.
    כל קובץ נדחף רק כשהתוכן שלו השתנה (hash ב-state).
    """
    if not cfg.get("enabled"):
        return "disabled"
    from src.core.events import get_state, set_state
    from src.publish.legal_pages import build_pages

    index_path = str(cfg.get("path") or "index.html")
    folder = index_path.rsplit("/", 1)[0] + "/" if "/" in index_path else ""
    catalog_on = bool((cfg.get("catalog") or {}).get("enabled"))
    if catalog_on:   # אתר הקטלוג המלא (src/publish/catalog.py) במקום הדף הבודד
        from src.publish.catalog import site_files
        items, site = site_files(db_path, cfg, now, niches, retention_days)
        files = [(folder + path, page, stable, key) for path, page, stable, key in site]
        # CNAME בשורש ה-repo (גם כשהאתר בתת-תיקייה). רק נכתב, אף פעם לא נמחק: מחיקה מנתקת את הדומיין
        domain = custom_domain(cfg.get("site_url"))
        if domain:
            files.append((CNAME_PATH, domain, domain, CNAME_HASH_KEY))
    else:
        items = published_items(db_path, int(cfg.get("max_items") or 30))
        # ה-hash של הדף הראשי בלי שורת "עודכן" - אחרת הדף "משתנה" כל יום בלי מוצר חדש
        files = [(index_path, build_html(items, cfg, now, niches), build_html(items, cfg, niches=niches),
                  LAST_HASH_KEY)]
        if cfg.get("extras"):   # דף לכל מוצר (לשיתוף)
            products_dir = str(cfg.get("products_dir") or BIO_DEFAULTS["products_dir"]).strip("/")
            for item in items:
                page = build_product_html(item, cfg, index_path)
                files.append((f"{folder}{products_dir}/{product_slug(item)}.html", page, page,
                              f"{PRODUCT_HASH_PREFIX}{product_slug(item)}"))
        for name, page in build_pages(cfg, retention_days).items():
            files.append((folder + name, page, page, f"{LEGAL_HASH_PREFIX}{name}"))
    # הלוגו (bytes) לצד הדפים: לתגית img, ל-favicon ול-Open Graph
    files += [(folder + path, data, data, key) for path, data, _, key in brand_files(cfg)]
    if output_dir:
        for path, page, _, _ in files:
            local = output_dir / "bio" / (path[len(folder):] if folder and path.startswith(folder) else path)
            local.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(page, bytes):
                local.write_bytes(page)
            else:
                local.write_text(page, encoding="utf-8")
    publisher = None
    pushed = 0
    for path, page, stable, key in files:
        digest = hashlib.sha256(stable if isinstance(stable, bytes) else stable.encode("utf-8")).hexdigest()
        if get_state(db_path, key) == digest:
            continue
        publisher = publisher or GitHubPublisher(token, str(cfg.get("repo") or ""),
                                                 str(cfg.get("branch") or "main"), session=session)
        message = str(cfg.get("commit_message") or BIO_DEFAULTS["commit_message"])
        result = publisher.put_file(path, page, message if key == LAST_HASH_KEY else f"עדכון {path}")
        set_state(db_path, key, digest)
        pushed += 1
        log.info("דף הביו: %s עודכן (%s)", path, result.get("commit", "")[:7])
    if cfg.get("extras") or catalog_on:   # דפי מוצר שיצאו מהרשימה
        removed = cleanup_product_pages(db_path, cfg, items, token, now, session, output_dir, folder)
        pushed += removed
    return "pushed" if pushed else "unchanged"


def _state_keys(db_path: Path, prefix: str) -> dict[str, str]:
    from src.core.events import _connect
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT key, value FROM state WHERE key LIKE ?", (prefix + "%",)).fetchall()
    return {key[len(prefix):]: value or "" for key, value in rows}


def _delete_state(db_path: Path, *keys: str) -> None:
    from src.core.events import _connect
    with _connect(db_path) as conn:
        conn.executemany("DELETE FROM state WHERE key = ?", [(k,) for k in keys])


def cleanup_product_pages(db_path: Path, cfg: dict, items: list[dict], token: str,
                          now: datetime | None = None, session=None, output_dir: Path | None = None,
                          folder: str = "") -> int:
    """דפי מוצר (p/) של מוצרים שיצאו מהרשימה יותר מ-PRODUCT_KEEP_DAYS יום - נמחקים מה-repo
    ומהעותק המקומי. מחזיר כמה נמחקו. דף שנדחף לפני שהיה מעקב: השעון מתחיל היום.
    נמחקים רק דפים שאנחנו דחפנו (יש להם hash ב-state); קובץ אחר ב-repo (אימות של Google וכו') לא נמחק לעולם.
    באתר הקטלוג: מוצר שהוצא (הוסתר / לא בתוכנית / הפוסט נמחק) - הדף נמחק מיד, בלי 30 הימים."""
    from src.core.events import set_state
    today = (now or datetime.now().astimezone()).date()
    current = {product_slug(item) for item in items}
    blocked = set()
    if (cfg.get("catalog") or {}).get("enabled"):
        from src.publish.catalog_status import blocked_slugs
        blocked = blocked_slugs(db_path) - current
    for slug in current:
        set_state(db_path, PRODUCT_SEEN_PREFIX + slug, today.isoformat())
    seen = _state_keys(db_path, PRODUCT_SEEN_PREFIX)
    pushed = set(_state_keys(db_path, PRODUCT_HASH_PREFIX))
    products_dir = str(cfg.get("products_dir") or BIO_DEFAULTS["products_dir"]).strip("/")
    publisher = None
    removed = 0
    for slug in sorted(pushed - current):
        now_gone = slug in blocked
        try:
            last = datetime.fromisoformat(seen.get(slug, "")).date()
        except ValueError:
            last = today
            if not now_gone:
                set_state(db_path, PRODUCT_SEEN_PREFIX + slug, today.isoformat())
                continue
        if not now_gone and (today - last).days <= PRODUCT_KEEP_DAYS:
            continue
        path = f"{folder}{products_dir}/{slug}.html"
        publisher = publisher or GitHubPublisher(token, str(cfg.get("repo") or ""),
                                                 str(cfg.get("branch") or "main"), session=session)
        publisher.delete_file(path, f"מחיקת {path} ({'הוצא מהקטלוג' if now_gone else 'יצא מהרשימה'})")
        if output_dir:
            (output_dir / "bio" / products_dir / f"{slug}.html").unlink(missing_ok=True)
        _delete_state(db_path, PRODUCT_SEEN_PREFIX + slug, PRODUCT_HASH_PREFIX + slug)
        removed += 1
        log.info("דף הביו: %s נמחק (לא ברשימה מאז %s)", path, last.isoformat())
    return removed
