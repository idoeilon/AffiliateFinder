"""בדיקות לדף "לינק בביו": HTML, נתונים מהטיוטות שפורסמו, ודחיפה ל-GitHub (mock)."""

import base64
import json
from types import SimpleNamespace

import pytest
import requests

from src.publish import bio_page, queue
from src.publish.bio_page import BioPageError, GitHubPublisher, build_html, published_items
from tests.test_approval import SETTINGS, a_draft, at
from tests.test_instagram import FakeBothPublisher, setup

TOKEN = "github_pat_SECRET"
CFG = {**bio_page.BIO_DEFAULTS, "enabled": True, "repo": "noa/bio", "branch": "gh-pages"}


class FakeGitHub:
    def __init__(self, existing_sha=None, put_status=201):
        self.calls = []
        self.existing_sha, self.put_status = existing_sha, put_status

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        self.calls.append({"method": method, "url": url, "headers": headers, "params": params,
                           "json": json})
        if method == "GET":
            if self.existing_sha:
                return SimpleNamespace(status_code=200, json=lambda: {"sha": self.existing_sha})
            return SimpleNamespace(status_code=404, json=lambda: {"message": "Not Found"})
        if self.put_status >= 400:
            return SimpleNamespace(status_code=self.put_status,
                                   json=lambda: {"message": f"Bad credentials {TOKEN}"})
        return SimpleNamespace(status_code=self.put_status, json=lambda: {
            "commit": {"sha": "abc1234def"}, "content": {"html_url": "https://github.com/noa/bio"}})


def publish(db, pid, when, short_name=None):
    draft = a_draft(pid)
    draft.product.affiliate_url = f"https://s.click.example/{pid}"
    if short_name:
        draft.short_name = short_name
    draft_id = queue.add_draft(db, draft, when)
    queue.approve(db, draft_id, when, SETTINGS["slots"])
    queue.start_publishing(db, draft_id, when)
    queue.finish_publishing(db, draft_id, when, ig={"media_id": f"M{pid}", "container_id": "C", "url": "u"})
    return draft_id


def test_published_items_newest_first_unique_and_limited(tmp_path):
    db = tmp_path / "db.sqlite"
    for day, pid in enumerate(["a", "b", "a", "c"], start=10):
        publish(db, pid, at(day, 9))
    queue.add_draft(db, a_draft("pending"), at(14, 9))  # לא פורסמה - לא בדף
    items = published_items(db, limit=30)
    assert [i["link"] for i in items] == ["https://s.click.example/c", "https://s.click.example/a",
                                          "https://s.click.example/b"]
    assert items[0]["name"] == "מתקן לספוג לכיור" and items[0]["price_ils"] == 25
    assert len(published_items(db, limit=2)) == 2


def test_html_mobile_rtl_cards_and_disclosure():
    items = [{"name": "מתקן <ספוג>", "price_ils": 25, "image": "https://img/1.jpg",
              "link": "https://s.click.aliexpress.com/e/_x", "source": "aliexpress"}]
    page = build_html(items, CFG)
    assert '<html lang="he" dir="rtl">' in page and 'name="viewport"' in page
    assert "מתקן &lt;ספוג&gt;" in page and "<ספוג>" not in page
    assert "₪25" in page and ">לקנייה</a>" in page
    assert 'href="https://s.click.aliexpress.com/e/_x"' in page and 'rel="sponsored nofollow noopener"' in page
    footer = page.split("<footer>")[1]
    assert "#פרסומת" in footer and "קישורי שותפים (AliExpress)" in footer and "דמות AI" in footer


def test_html_empty_and_logo_image():
    page = build_html([], {**CFG, "logo_url": "https://img/logo.png"})
    assert "המציאות הראשונות בדרך" in page and 'src="https://img/logo.png"' in page


def test_github_put_new_file_token_in_header_only():
    gh = FakeGitHub()
    GitHubPublisher(TOKEN, "noa/bio", "gh-pages", session=gh).put_file("index.html", "<p>שלום</p>", "msg")
    get, put = gh.calls
    assert get["url"] == "https://api.github.com/repos/noa/bio/contents/index.html"
    assert get["params"] == {"ref": "gh-pages"}
    assert put["json"]["branch"] == "gh-pages" and "sha" not in put["json"]
    assert base64.b64decode(put["json"]["content"]).decode() == "<p>שלום</p>"
    for call in gh.calls:
        assert TOKEN not in call["url"] and call["headers"]["Authorization"] == f"Bearer {TOKEN}"


def test_github_update_sends_existing_sha():
    gh = FakeGitHub(existing_sha="OLD")
    GitHubPublisher(TOKEN, "noa/bio", session=gh).put_file("index.html", "x", "msg")
    assert gh.calls[1]["json"]["sha"] == "OLD"


def test_github_errors_hide_token():
    with pytest.raises(BioPageError) as info:
        GitHubPublisher(TOKEN, "noa/bio", session=FakeGitHub(put_status=401)).put_file("index.html", "x", "m")
    assert TOKEN not in str(info.value) and "401" in str(info.value)

    class Down:
        def request(self, *a, **k):
            raise requests.ConnectionError(f"https://x?token={TOKEN}")
    with pytest.raises(BioPageError) as info:
        GitHubPublisher(TOKEN, "noa/bio", session=Down()).current_sha("index.html")
    assert TOKEN not in str(info.value)


def test_github_validates_settings():
    with pytest.raises(BioPageError):
        GitHubPublisher("", "noa/bio")
    with pytest.raises(BioPageError):
        GitHubPublisher(TOKEN, "not a repo")


def test_update_bio_page_disabled_by_default(tmp_path):
    assert bio_page.bio_settings({})["enabled"] is False
    assert bio_page.update_bio_page(tmp_path / "db.sqlite", bio_page.bio_settings({}), TOKEN) == "disabled"


def test_update_bio_page_pushes_once_until_changed(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    gh = FakeGitHub()
    assert bio_page.update_bio_page(db, CFG, TOKEN, at(12, 10), session=gh, output_dir=tmp_path) == "pushed"
    assert (tmp_path / "bio" / "index.html").exists()
    assert bio_page.update_bio_page(db, CFG, TOKEN, at(13, 10), session=gh) == "unchanged"
    publish(db, "b", at(13, 9))
    assert bio_page.update_bio_page(db, CFG, TOKEN, at(13, 11), session=gh) == "pushed"
    assert [c["method"] for c in gh.calls].count("PUT") == 2


def test_addon_options_override_settings():
    cfg = bio_page.bio_settings({"bio": {"repo": "a/b"}},
                                {"bio_enabled": True, "bio_repo": "noa/bio", "bio_branch": "gh-pages"})
    assert cfg["enabled"] and cfg["repo"] == "noa/bio" and cfg["branch"] == "gh-pages"


def test_bot_updates_bio_after_successful_publish_only(tmp_path):
    calls = []
    db, draft_id, session, bot = setup(tmp_path, FakeBothPublisher(fail="x", ig_fail="y"))
    bot.after_publish = lambda: calls.append(1)
    bot.publish_due()
    assert calls == []  # נכשל בשתי הפלטפורמות - אין עדכון
    db2 = tmp_path / "two"
    db2.mkdir()
    db, draft_id, session, bot = setup(db2, FakeBothPublisher())
    bot.after_publish = lambda: calls.append(1)
    bot.publish_due()
    assert calls == [1]


def test_bio_failure_does_not_break_publish(tmp_path):
    db, draft_id, session, bot = setup(tmp_path, FakeBothPublisher())

    def boom():
        raise BioPageError("GitHub PUT index.html: HTTP 403")
    bot.after_publish = boom
    bot.publish_due()
    assert queue.get_draft(db, draft_id)["status"] == "published"
    from src.core.events import events
    assert any("403" in e["message"] for e in events(db))
