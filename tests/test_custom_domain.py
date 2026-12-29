"""הדומיין של אתר הקטלוג (shoppingtimeil.com): קובץ CNAME וכל הכתובות שנוצרות. הכול mock."""

import base64
from datetime import timedelta
from pathlib import Path

import yaml

from src.publish import bio_page
from tests.test_bio_page import TOKEN, FakeGitHub, at, publish
from tests.test_seo import FakeRepo

CONFIG = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
ON = {"bio_enabled": True, "catalog_enabled": True,
      "bio_repo": "shoppingtimeisrael/shoppingtimeisrael.github.io"}
HOME = "https://shoppingtimeil.com/"


def settings(**options):
    return bio_page.bio_settings(CONFIG, {**ON, **options})


def sent(gh):
    return {c["url"].rsplit("/contents/", 1)[1]: c["json"] for c in gh.calls if c["method"] == "PUT"}


def test_custom_domain_from_site_url():
    assert bio_page.custom_domain("https://shoppingtimeil.com") == "shoppingtimeil.com"
    assert bio_page.custom_domain("https://ShoppingTimeIL.com/") == "shoppingtimeil.com"
    for url in ("", None, "https://noa.github.io/shop/", "http://shoppingtimeil.com", "shoppingtimeil.com"):
        assert bio_page.custom_domain(url) == ""


def test_settings_use_the_domain_and_ignore_old_github_io_option():
    assert settings()["site_url"] == "https://shoppingtimeil.com"
    assert settings(bio_site_url="")["site_url"] == "https://shoppingtimeil.com"
    assert settings(bio_site_url="https://shoppingtimeisrael.github.io/")["site_url"] == "https://shoppingtimeil.com"
    assert settings(bio_site_url="https://other.example/")["site_url"] == "https://other.example/"


def test_every_generated_url_uses_the_domain(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    gh = FakeGitHub()
    bio_page.update_bio_page(db, settings(), TOKEN, at(12, 11), session=gh, output_dir=tmp_path)
    files = {path: base64.b64decode(body["content"]) for path, body in sent(gh).items()}
    assert files["CNAME"] == b"shoppingtimeil.com"
    assert (tmp_path / "bio" / "CNAME").read_text(encoding="utf-8") == "shoppingtimeil.com"
    pages = {path: raw.decode("utf-8") for path, raw in files.items() if not path.endswith(".png")}
    assert not [path for path, text in pages.items() if "github.io" in text]
    home, product = pages["index.html"], pages["p/aliexpress-a.html"]
    assert f'<link rel="canonical" href="{HOME}">' in home and f'og:url" content="{HOME}"' in home
    assert f'"url": "{HOME}"' in home and f'"logo": "{HOME}assets/logo_1080.png"' in home   # JSON-LD
    token = CONFIG["seo"]["google_verification"]
    assert token and f'<meta name="google-site-verification" content="{token}" />' in home
    assert f'<link rel="canonical" href="{HOME}p/aliexpress-a.html">' in product
    assert f'"url": "{HOME}p/aliexpress-a.html"' in product
    assert f"<loc>{HOME}</loc>" in pages["sitemap.xml"] and f"<loc>{HOME}p/aliexpress-a.html</loc>" in pages["sitemap.xml"]
    assert f"Sitemap: {HOME}sitemap.xml" in pages["robots.txt"]
    assert f"({HOME}p/aliexpress-a.html)" in pages["llms.txt"]


def test_cname_replaces_old_value_and_is_never_deleted(tmp_path):
    db, repo = tmp_path / "db.sqlite", FakeRepo({"CNAME": b"old.example"})
    cfg = settings()
    cfg["catalog"] = {**cfg["catalog"], "max_items": 1}

    def update(when, **changes):
        return bio_page.update_bio_page(db, {**cfg, **changes}, TOKEN, when, session=repo)

    publish(db, "a", at(12, 9))
    update(at(12, 11))
    assert repo.files["CNAME"] == b"shoppingtimeil.com"
    assert update(at(12, 12)) == "unchanged"            # לא השתנה = לא נדחף שוב
    publish(db, "b", at(13, 9))
    update(at(13, 11))
    late = at(13, 11) + timedelta(days=60)              # הניקוי של דפי מוצר ישנים רץ
    update(late)
    update(late, catalog={**cfg["catalog"], "enabled": False})   # הקטלוג כבוי
    update(late, site_url="https://noa.github.io/")              # כתובת בלי דומיין משלנו
    assert repo.deleted == ["p/aliexpress-a.html"]
    assert repo.files["CNAME"] == b"shoppingtimeil.com"


def test_cname_in_repo_root_even_when_site_is_in_a_folder(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    gh = FakeGitHub()
    bio_page.update_bio_page(db, {**settings(), "path": "docs/index.html"}, TOKEN, at(12, 11), session=gh)
    assert "CNAME" in sent(gh) and "docs/index.html" in sent(gh) and "docs/CNAME" not in sent(gh)
