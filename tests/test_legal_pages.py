"""משימה 21: מדיניות פרטיות ותנאי שימוש (עברית + אנגלית), נדחפים עם דף הביו."""

from datetime import datetime, timedelta, timezone

from src.engage import comment_links
from src.publish import bio_page, legal_pages
from tests.test_bio_page import CFG, TOKEN, FakeGitHub, at, publish

LEGAL = {"enabled": True, "operator_name": "עידו", "contact_email": "privacy@example.com",
         "effective_date": "15.12.2026"}


def test_disabled_by_default():
    assert legal_pages.build_pages({}) == {}
    assert legal_pages.footer_links({}) == ""
    assert "privacy.html" not in bio_page.build_html([], CFG)


def test_four_pages_with_real_content():
    pages = legal_pages.build_pages({**CFG, "legal": LEGAL}, retention_days=60)
    assert set(pages) == {"privacy.html", "privacy-en.html", "terms.html", "terms-en.html"}
    he, en = pages["privacy.html"], pages["privacy-en.html"]
    assert 'dir="rtl"' in he and 'lang="en"' in en and 'dir="ltr"' in en
    for page in (he, en):
        assert "privacy@example.com" in page and "60" in page and "15.12.2026" in page
        assert ":root" not in page and "<script" not in page          # סטטי, בלי סקריפטים
    assert "לא נשמרים: תוכן התגובה" in he and "Not stored: the comment text" in en
    assert "דמות שנוצרה בבינה מלאכותית" in he and "AI-generated character" in en
    assert "קישורי שותפים" in pages["terms.html"] and "affiliate links" in pages["terms-en.html"]
    assert 'href="privacy-en.html"' in he and 'href="privacy.html"' in en


def test_text_is_escaped_and_missing_fields_reported(caplog):
    page = legal_pages.build_page("privacy", "he", {"operator_name": "<b>x</b>"}, {"title": "נועה"})
    assert "<b>x</b>" not in page and "&lt;b&gt;" in page
    assert legal_pages.missing_fields({"operator_name": "a"}) == ["contact_email", "effective_date"]


def test_pushed_with_bio_page_once_and_linked(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    gh = FakeGitHub()
    cfg = {**CFG, "legal": LEGAL}
    assert bio_page.update_bio_page(db, cfg, TOKEN, at(12, 10), session=gh, output_dir=tmp_path) == "pushed"
    puts = [c for c in gh.calls if c["method"] == "PUT"]
    assert len(puts) == 5 and any(c["url"].endswith("/privacy-en.html") for c in puts)
    assert 'href="privacy.html"' in (tmp_path / "bio" / "index.html").read_text(encoding="utf-8")
    assert (tmp_path / "bio" / "terms.html").exists()
    # שום דבר לא השתנה: אין דחיפות
    assert bio_page.update_bio_page(db, cfg, TOKEN, at(13, 10), session=gh) == "unchanged"
    # עדכון התאריך משנה רק את הדפים המשפטיים
    cfg["legal"] = {**LEGAL, "effective_date": "1.1.2027"}
    before = len(gh.calls)
    bio_page.update_bio_page(db, cfg, TOKEN, at(13, 11), session=gh)
    assert [c["method"] for c in gh.calls[before:]].count("PUT") == 4


def test_comment_records_purged_and_forgotten(tmp_path):
    db = tmp_path / "db.sqlite"
    tz = timezone(timedelta(hours=2))
    now = datetime(2026, 12, 14, 12, tzinfo=tz)
    with comment_links._connect(db) as conn:
        for user, comment, age in (("U1", "C1", 100), ("U2", "C2", 5), ("U2", "C3", 1)):
            conn.execute("INSERT INTO comment_replies (platform, draft_id, user_id, comment_id, replied_at, status)"
                         " VALUES ('instagram', ?, ?, ?, ?, 'sent')",
                         (age, user, comment, (now - timedelta(days=age)).isoformat(timespec="seconds")))
    assert comment_links.purge_old(db, now, 90) == 1
    assert comment_links.forget_user(db, "C2") == 2           # לפי מזהה תגובה: כל הרשומות של U2
    with comment_links._connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM comment_replies").fetchone()[0] == 0


def test_addon_options_override_legal_settings():
    from src.publish.bio_page import bio_settings
    config = {"bio": {"legal": {"enabled": False, "operator_name": "מ-yaml"}}}
    cfg = bio_settings(config, {"legal_enabled": True, "legal_contact_email": "a@b.c", "legal_operator_name": ""})
    assert cfg["legal"]["enabled"] is True
    assert cfg["legal"]["contact_email"] == "a@b.c"
    assert cfg["legal"]["operator_name"] == "מ-yaml"  # ריק ב-options לא דורס
    assert bio_settings(config, {})["legal"]["enabled"] is False
