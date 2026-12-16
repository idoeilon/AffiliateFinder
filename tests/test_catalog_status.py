"""מי מוצג באתר הקטלוג: רק עמלה מאומתת; הסתרה ידנית (/hide /unhide), אימות יומי, פוסט שנמחק,
מחיקת דף המוצר מה-repo מיד, ו-migration שמסתיר את מטחנת הקפה. הכול mock."""

import json
import sqlite3
from types import SimpleNamespace

from src.publish import bio_page, catalog, catalog_status as cs
from src.publish.meta import MetaError
from src.sources.aliexpress import CommissionCheckFailed
from tests.test_approval import at
from tests.test_bio_page import TOKEN, FakeGitHub, a_draft
from tests.test_catalog import PUSH, cat_cfg, puts
from src.publish import queue
from tests.test_approval import SETTINGS

GRINDER = "1005013750540937"


def publish(db, pid, when, verified=True, fb=True):
    draft = a_draft(pid)
    draft.product.affiliate_url = f"https://s.click.example/{pid}"
    draft.product.commission_verified = verified
    draft_id = queue.add_draft(db, draft, when)
    queue.approve(db, draft_id, when, SETTINGS["slots"])
    queue.start_publishing(db, draft_id, when)
    queue.finish_publishing(db, draft_id, when, ig={"media_id": f"M{pid}", "container_id": "C", "url": "u"},
                            **({"fb": {"video_id": f"V{pid}", "post_id": f"P{pid}", "url": "u"}} if fb else {}))
    return draft_id


def ids(db):
    return [i["product_id"] for i in catalog.catalog_items(db, cat_cfg())]


def strip_flag(db, pid):
    """טיוטה מגרסה קודמת: בלי commission_verified בנתונים."""
    with sqlite3.connect(db) as conn:
        (raw,) = conn.execute("SELECT data FROM drafts WHERE product_id = ?", (pid,)).fetchone()
        data = json.loads(raw)
        data.pop("commission_verified", None)
        conn.execute("UPDATE drafts SET data = ? WHERE product_id = ?", (json.dumps(data), pid))


# ---------- מי מוצג ----------

def test_draft_records_commission_verification(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    data = json.loads(queue.get_draft(db, 1)["data"])
    assert data["commission_verified"] is True and data["commission_rate"] == 7.0


def test_only_verified_products_are_in_catalog(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10), verified=False)
    publish(db, "c", at(12, 11))
    strip_flag(db, "c")                                    # ישנה בלי סימון ובלי שורה ב-products
    assert ids(db) == ["a"]
    from src.core.storage import save_sqlite
    from tests.test_content import product
    save_sqlite([product(id="c")], db, "2026-12-12T09:00")  # נבחר בריצה היומית עם עמלה מאומתת
    assert ids(db) == ["c", "a"]


def test_migration_hides_coffee_grinder_once(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, GRINDER, at(12, 9))
    publish(db, "a", at(12, 10))
    assert ids(db) == ["a"]
    assert cs.removal_reason(cs.statuses(db)[("aliexpress", GRINDER)]) == "הוסתר ידנית"
    cs.set_hidden(db, GRINDER, False, at(12, 11))           # /unhide גובר - ה-migration לא חוזרת
    assert ids(db) == ["a", GRINDER]


# ---------- /hide /unhide ----------

def control(db, site_update=None):
    from src.delivery.control import Control
    sent = []
    return Control(db, sent.append, lambda: at(12, 12), background=False, site_update=site_update), sent


def test_hide_and_unhide_commands_rebuild_site(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "111", at(12, 9))
    publish(db, "222", at(12, 10))
    builds = []
    ctl, sent = control(db, site_update=lambda: builds.append(ids(db)))
    assert ctl.handle("/hide", ["111"])
    assert builds[-1] == ["222"] and "הוסתר" in sent[-1]
    assert ctl.handle("/unhide", ["111"])
    assert builds[-1] == ["222", "111"] and "חזר" in sent[-1]
    ctl.handle("/hide", [])
    assert "שימוש" in sent[-1] and len(builds) == 2
    ctl.handle("/hide", ["abc"])
    assert "שימוש" in sent[-1]
    from src.delivery.control import HELP
    assert "/hide" in HELP and "/unhide" in HELP


def test_hide_reports_failed_site_update(tmp_path):
    db = tmp_path / "db.sqlite"

    def boom():
        raise RuntimeError("x")
    ctl, sent = control(db, site_update=boom)
    ctl.handle("/hide", ["999"])
    assert "עדכון האתר נכשל" in sent[-1]
    assert cs.statuses(db)[("aliexpress", "999")]["hidden"] == 1


# ---------- הבדיקה היומית ----------

class Source:
    def __init__(self, rates=None, fail=None):
        self.rates, self.fail, self.asked = rates or {}, fail, []

    def get_commissions(self, products):
        self.asked.append([p.id for p in products])
        if self.fail:
            raise CommissionCheckFailed("ApiCallLimit", {k: v for k, v in self.rates.items()}, set(self.fail))
        return dict(self.rates)


class Publisher:
    """Graph מזויף: object_id ב-missing -> קוד 100; ב-denied -> קוד 10."""
    token = "USER"

    def __init__(self, missing=(), denied=()):
        self.missing, self.denied, self.calls = set(missing), set(denied), []

    def page_token(self):
        return "PAGE"

    def _request(self, method, path, token, params=None):
        self.calls.append((path, token))
        if path in self.missing:
            raise MetaError("(#100) Object does not exist", 100)
        if path in self.denied:
            raise MetaError("(#10) no permission", 10)
        return {"id": path}


def test_daily_check_removes_unaffiliated_and_restores(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10))
    result = cs.check_catalog(db, Source({"a": 7.0}), Publisher(), at(13, 6))   # b לא הוחזר
    assert [(r[1], r[2]) for r in result["removed"]] == [("b", "לא בתוכנית השותפים")]
    assert ids(db) == ["a"]
    assert "🚫 יצא מהקטלוג" in cs.check_text(result)
    result = cs.check_catalog(db, Source({"a": 7.0, "b": 5.0}), Publisher(), at(14, 6))
    assert [r[1] for r in result["restored"]] == ["b"] and ids(db) == ["b", "a"]
    assert cs.check_text(cs.check_catalog(db, Source({"a": 7.0, "b": 5.0}), Publisher(), at(15, 6))) == ""


def test_failed_api_call_keeps_previous_state(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10))
    result = cs.check_catalog(db, Source({"a": 7.0}, fail=["b"]), Publisher(), at(13, 6))
    assert result["unknown"] == 1 and not result["removed"]
    assert ids(db) == ["b", "a"]                                   # לא ידוע ≠ נכשל


def test_deleted_posts_remove_product_only_when_all_are_gone(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10))
    publish(db, "c", at(12, 11))
    pub = Publisher(missing={"Va", "Ma", "Vb"}, denied={"Mc", "Vc"})
    result = cs.check_catalog(db, None, pub, at(13, 6))
    assert [(r[1], r[2]) for r in result["removed"]] == [("a", "הפוסט נמחק")]
    assert ids(db) == ["c", "b"]                                   # b: האינסטגרם קיים; c: שגיאת הרשאה = לא ידוע
    assert ("Va", "PAGE") in pub.calls and ("Ma", "USER") in pub.calls


# ---------- דף המוצר נמחק מה-repo מיד ----------

def test_removed_product_page_is_deleted_from_repo_immediately(tmp_path):
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    publish(db, "b", at(12, 10))
    gh = FakeGitHub()
    bio_page.update_bio_page(db, PUSH, TOKEN, at(12, 11), session=gh, output_dir=tmp_path)
    assert "p/aliexpress-b.html" in puts(gh)
    cs.set_hidden(db, "b", True, at(12, 12))
    gh = FakeGitHub(existing_sha="sha1", put_status=200)                          # הקבצים קיימים ב-repo
    bio_page.update_bio_page(db, PUSH, TOKEN, at(12, 13), session=gh, output_dir=tmp_path)
    deleted = [c["url"].rsplit("/contents/", 1)[1] for c in gh.calls if c["method"] == "DELETE"]
    assert deleted == ["p/aliexpress-b.html"]                     # בלי לחכות 30 יום
    assert not (tmp_path / "bio" / "p" / "aliexpress-b.html").exists()
    home = (tmp_path / "bio" / "index.html").read_text(encoding="utf-8")
    assert "aliexpress-b" not in home and "aliexpress-a" in home
    # בלי קטלוג (הדף הבודד) - ההתנהגות הקודמת, בלי מחיקה מיידית
    gh = FakeGitHub(existing_sha="sha1", put_status=200)
    bio_page.cleanup_product_pages(db, {**PUSH, "catalog": cat_cfg(enabled=False)}, [], TOKEN, at(12, 14), gh)
    assert not [c for c in gh.calls if c["method"] == "DELETE"]


def test_daily_job_notifies_and_rebuilds(tmp_path, monkeypatch):
    import main
    db = tmp_path / "db.sqlite"
    publish(db, "a", at(12, 9))
    monkeypatch.setattr(main, "load_ha_options", lambda: {"catalog_enabled": True})
    monkeypatch.setattr(main, "build_order_source", lambda config: Source({}))
    builds, sent = [], []
    job = main.build_catalog_check({}, db, Publisher(), lambda: builds.append(1), sent.append)
    job(at(13, 6))
    assert builds == [1] and "לא בתוכנית השותפים" in sent[-1]
    assert main.build_catalog_check({}, db, Publisher(), None, sent.append) is None
    monkeypatch.setattr(main, "load_ha_options", lambda: {})
    assert main.build_catalog_check({}, db, Publisher(), lambda: None, sent.append) is None


def test_on_demand_product_is_marked_verified():
    from src.content.on_demand import fetch_product
    from tests.test_content import product
    item = product(id="1005001", commission_verified=False)
    src = SimpleNamespace(get_product=lambda pid: item)
    got = fetch_product("https://www.aliexpress.com/item/1005001.html", src)
    assert got.commission_verified is True
