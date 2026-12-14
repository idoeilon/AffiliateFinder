"""דף הביו, שיפורים (bio_extras): סינון לפי נישה ב-CSS, Open Graph, דף לכל מוצר וכפתור "הצטרפו לערוץ"."""

import base64

from src.publish import bio_page
from tests.test_approval import at
from tests.test_bio_page import CFG, TOKEN, FakeGitHub, publish

NICHES = {"cookware": "kitchen", "laundry": "home"}
EXTRAS = {**CFG, "extras": True, "site_url": "https://noa.github.io/bio/"}


def items():
    return [{"name": "מחבת \"פלא\"", "price_ils": 59, "image": "https://img/1.jpg", "link": "https://s.click/1",
             "source": "aliexpress", "product_id": "1", "category": "cookware", "published_at": ""},
            {"name": "סל כביסה", "price_ils": 25, "image": "https://img/2.jpg", "link": "https://s.click/2",
             "source": "aliexpress", "product_id": "2", "category": "laundry", "published_at": ""}]


def test_off_by_default_and_options():
    cfg = bio_page.bio_settings({})
    assert cfg["extras"] is False and cfg["join_url"] == ""
    html = bio_page.build_html(items(), cfg, niches=NICHES)
    assert "og:title" not in html and "chips" not in html and 'class="join"' not in html
    cfg = bio_page.bio_settings({}, {"bio_extras_enabled": True, "bio_site_url": "https://x.github.io/b/",
                                     "bio_join_url": "https://t.me/noa"})
    assert cfg["extras"] is True and cfg["site_url"] == "https://x.github.io/b/" and cfg["join_url"] == "https://t.me/noa"


def test_niche_filter_css_only_no_scripts_no_cookies():
    html = bio_page.build_html(items(), EXTRAS, niches=NICHES)
    assert 'id="f-all" checked' in html and 'id="f-kitchen"' in html and 'id="f-home"' in html
    assert "🍳 מטבח" in html and "🏠 בית" in html
    assert 'class="card n-kitchen"' in html and 'class="card n-home"' in html
    assert "#f-kitchen:checked~main .card:not(.n-kitchen){display:none}" in html
    assert "<script" not in html and "cookie" not in html.lower()
    # נישה אחת בלבד - בלי סינון
    one = bio_page.build_html(items()[:1], EXTRAS, niches=NICHES)
    assert "chips" not in one.split("<body>")[1]


def test_open_graph_lazy_images_and_product_links():
    html = bio_page.build_html(items(), EXTRAS, niches=NICHES)
    assert '<meta property="og:title" content="נועה מהמטבח">' in html
    assert '<meta property="og:image" content="https://img/1.jpg">' in html
    assert '<meta property="og:url" content="https://noa.github.io/bio/">' in html
    assert 'loading="lazy" decoding="async"' in html
    assert 'href="p/aliexpress-1.html"' in html
    assert 'href="https://s.click/1" target="_blank" rel="sponsored nofollow noopener">לקנייה' in html


def test_product_page_for_sharing():
    page = bio_page.build_product_html(items()[0], {**EXTRAS, "legal": {"enabled": True}})
    assert "<title>מחבת &quot;פלא&quot; · נועה מהמטבח</title>" in page
    assert '<meta property="og:url" content="https://noa.github.io/bio/p/aliexpress-1.html">' in page
    assert '<meta property="og:description" content="₪59 · נועה מהמטבח">' in page
    assert 'href="https://wa.me/?text=' in page and "aliexpress-1.html" in page
    assert 'rel="sponsored nofollow noopener">לקנייה' in page
    assert 'href="../index.html"' in page and 'href="../privacy.html"' in page
    assert "#פרסומת" in page and "דמות AI" in page and "<script" not in page
    # בלי site_url - בלי כפתור שיתוף ובלי og:url
    bare = bio_page.build_product_html(items()[0], {**EXTRAS, "site_url": ""})
    assert "wa.me" not in bare and "og:url" not in bare


def test_join_button_hidden_unless_https_link():
    assert 'class="join"' not in bio_page.build_html(items(), {**CFG, "join_url": "javascript:alert(1)"})
    html = bio_page.build_html(items(), {**CFG, "join_url": "https://chat.whatsapp.com/abc"})
    assert '<a class="join" href="https://chat.whatsapp.com/abc"' in html and "📣 הצטרפו לערוץ" in html


def test_update_pushes_product_pages_once(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10))
    gh = FakeGitHub()
    assert bio_page.update_bio_page(db, EXTRAS, TOKEN, at(12, 11), session=gh, output_dir=tmp_path,
                                    niches=NICHES) == "pushed"
    puts = [c["url"].rsplit("/contents/", 1)[1] for c in gh.calls if c["method"] == "PUT"]
    assert puts == ["index.html", "p/aliexpress-b.html", "p/aliexpress-a.html"]
    assert (tmp_path / "bio" / "p" / "aliexpress-a.html").exists()
    page = base64.b64decode(next(c for c in gh.calls if c["method"] == "PUT" and
                                 c["url"].endswith("aliexpress-a.html"))["json"]["content"]).decode()
    assert "og:title" in page
    assert bio_page.update_bio_page(db, EXTRAS, TOKEN, at(13, 11), session=gh, niches=NICHES) == "unchanged"


class RepoFake:
    """GitHub מדומה עם קבצים: GET (sha), PUT, DELETE."""

    def __init__(self):
        self.files: dict[str, str] = {}
        self.deleted: list[str] = []

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        from types import SimpleNamespace
        path = url.split("/contents/", 1)[1]
        if method == "GET":
            if path in self.files:
                return SimpleNamespace(status_code=200, json=lambda: {"sha": "sha-" + path})
            return SimpleNamespace(status_code=404, json=lambda: {"message": "Not Found"})
        if method == "PUT":
            self.files[path] = json["content"]
            return SimpleNamespace(status_code=201, json=lambda: {"commit": {"sha": "c1"}, "content": {}})
        if method == "DELETE":
            assert json["sha"] == "sha-" + path
            self.files.pop(path, None)
            self.deleted.append(path)
            return SimpleNamespace(status_code=200, json=lambda: {})
        raise AssertionError(method)


def test_stale_product_pages_deleted_after_30_days(tmp_path):
    from datetime import timedelta
    db = tmp_path / "db.sqlite"
    repo = RepoFake()
    cfg = {**EXTRAS, "max_items": 2}
    publish(db, "a", at(1, 9))
    publish(db, "b", at(2, 9))
    bio_page.update_bio_page(db, cfg, TOKEN, at(2, 10), session=repo, output_dir=tmp_path)
    assert "p/aliexpress-a.html" in repo.files and "p/aliexpress-b.html" in repo.files
    # מוצר חדש דוחק את a מהרשימה (max_items=2)
    publish(db, "c", at(3, 9))
    bio_page.update_bio_page(db, cfg, TOKEN, at(3, 10), session=repo, output_dir=tmp_path)
    assert "p/aliexpress-a.html" in repo.files   # עדיין לא עברו 30 יום
    later = at(2, 10) + timedelta(days=30)   # 30 יום מהפעם האחרונה שהיה ברשימה
    bio_page.update_bio_page(db, cfg, TOKEN, later, session=repo, output_dir=tmp_path)
    assert repo.deleted == []
    bio_page.update_bio_page(db, cfg, TOKEN, later + timedelta(days=1), session=repo, output_dir=tmp_path)
    assert repo.deleted == ["p/aliexpress-a.html"]
    assert "p/aliexpress-b.html" in repo.files and "p/aliexpress-c.html" in repo.files
    assert not (tmp_path / "bio" / "p" / "aliexpress-a.html").exists()
    assert (tmp_path / "bio" / "p" / "aliexpress-b.html").exists()
    # ריצה נוספת - אין מה למחוק
    bio_page.update_bio_page(db, cfg, TOKEN, later + timedelta(days=2), session=repo, output_dir=tmp_path)
    assert repo.deleted == ["p/aliexpress-a.html"]


def test_no_cleanup_when_extras_off(tmp_path):
    from datetime import timedelta
    db = tmp_path / "db.sqlite"
    repo = RepoFake()
    publish(db, "a", at(1, 9))
    bio_page.update_bio_page(db, {**CFG, "max_items": 1}, TOKEN, at(1, 10), session=repo)
    publish(db, "b", at(2, 9))
    bio_page.update_bio_page(db, {**CFG, "max_items": 1}, TOKEN, at(2, 10) + timedelta(days=60), session=repo)
    assert repo.deleted == [] and not any(p.startswith("p/") for p in repo.files)
