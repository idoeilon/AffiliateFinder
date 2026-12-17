"""/unpublish (פייסבוק, אינסטגרם, ערוץ ואתר אחרי ✅), /site ו-/cost. הכול mock."""

import sqlite3

from src.core.events import set_state
from src.delivery.control import Control
from src.publish import catalog_status as cs
from src.publish import unpublish
from src.publish.channel import STATE_MESSAGE, STATE_POSTED
from src.publish.meta import MetaError
from src.delivery.telegram import TelegramError
from tests.test_approval import at
from tests.test_catalog_status import publish

PID = "1005000000000001"


class FakeMeta:
    """רושם DELETE; errors = מזהה -> MetaError שנזרק."""

    def __init__(self, errors=None, facebook=True):
        self.deleted, self.tokens = [], []
        self.errors = errors or {}
        self.token = "USER"
        self.facebook_enabled = facebook

    def page_token(self):
        return "PAGE"

    def _request(self, method, object_id, token, **kwargs):
        assert method == "DELETE"
        if object_id in self.errors:
            raise self.errors[object_id]
        self.deleted.append(object_id)
        self.tokens.append(token)
        return {"success": True}


class FakeChannel:
    def __init__(self, error=None):
        self.deleted, self.error = [], error

    def delete_message(self, message_id):
        if self.error:
            raise self.error
        self.deleted.append(message_id)


def control(db, meta=None, channel=None, sent=None, edits=None, site=lambda: "pushed", notes=None):
    notes = notes if notes is not None else []
    sent = sent if sent is not None else []
    edits = edits if edits is not None else []
    return Control(db, notes.append, lambda: at(17, 10), background=False, site_update=site,
                   services=lambda: (meta, channel), send=lambda text, buttons: sent.append((text, buttons)) or 77,
                   edit=lambda mid, text, buttons: edits.append((mid, text)),
                   finance=lambda: {"usd_to_ils": 3.3})


def test_find_by_draft_id_or_product_id(tmp_path):
    db = tmp_path / "db.sqlite"
    first = publish(db, PID, at(12, 9))
    second = publish(db, PID, at(13, 9))
    assert unpublish.find(db, str(first)) == ("draft", [unpublish._rows(db, "SELECT * FROM drafts WHERE id=?",
                                                                         (first,))[0]])
    kind, rows = unpublish.find(db, PID)
    assert kind == "product" and [r["id"] for r in rows] == [first, second]
    assert unpublish.find(db, "999") == ("", []) and unpublish.find(db, "abc") == ("", [])


def test_unpublish_asks_for_confirmation_before_deleting(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = publish(db, PID, at(12, 9))
    set_state(db, STATE_POSTED.format(id=draft_id), "1")
    meta, sent = FakeMeta(), []
    control(db, meta, sent=sent).handle("/unpublish", [str(draft_id)])
    text, buttons = sent[0]
    assert "להסיר מכל מקום?" in text and "פייסבוק, אינסטגרם, ערוץ הטלגרם (ידנית)" in text
    assert buttons == [[("✅ למחוק מכל מקום", f"unpd:{draft_id}"), ("❌ ביטול", f"unpx:{draft_id}")]]
    assert meta.deleted == []                                    # בלי ✅ לא נמחק כלום
    assert cs.removal_reason(cs.statuses(db).get(("aliexpress", PID))) == ""


def test_confirm_deletes_everywhere_and_hides_from_site(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = publish(db, PID, at(12, 9))
    set_state(db, STATE_POSTED.format(id=draft_id), "1")
    set_state(db, STATE_MESSAGE.format(id=draft_id), "555")
    meta, channel, edits, site = FakeMeta(), FakeChannel(), [], []
    ctl = control(db, meta, channel, edits=edits, site=lambda: site.append(1) or "pushed")
    assert ctl.handle_button(f"unpd", draft_id, 42) == "🗑️ מוחק..."
    assert meta.deleted == [f"V{PID}", f"M{PID}"] and meta.tokens == ["PAGE", "USER"]
    assert channel.deleted == [555] and site == [1]
    final = edits[-1][1]
    assert edits[-1][0] == 42 and "✅ פייסבוק: נמחק" in final and "✅ אינסטגרם: נמחק" in final
    assert "✅ ערוץ הטלגרם: נמחק" in final and "✅ האתר: המוצר הוסתר" in final
    assert cs.removal_reason(cs.statuses(db)[("aliexpress", PID)]) == "הוסתר ידנית"
    assert ctl.handle_button("unpd", draft_id, 42) == "כבר הוסר"


def test_instagram_failure_asks_for_manual_delete_with_link(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = publish(db, PID, at(12, 9))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET ig_url='https://www.instagram.com/reel/abc/' WHERE id=?", (draft_id,))
    meta = FakeMeta(errors={f"M{PID}": MetaError("OAuthException 10: no permission", code=10),
                            f"V{PID}": MetaError("GraphMethodException 100: does not exist", code=100)})
    edits = []
    control(db, meta, edits=edits).handle_button("unpd", draft_id, 9)
    final = edits[-1][1]
    assert "✅ פייסבוק: כבר לא קיים" in final
    assert "⚠️ אינסטגרם: ה-API לא מחק (OAuthException 10: no permission). " \
           "למחוק ידנית: https://www.instagram.com/reel/abc/" in final
    assert cs.removal_reason(cs.statuses(db)[("aliexpress", PID)]) == "הוסתר ידנית"   # האתר בכל מקרה


def test_product_mode_removes_all_drafts_and_cancel_deletes_nothing(tmp_path):
    db = tmp_path / "db.sqlite"
    first = publish(db, PID, at(12, 9))
    second = publish(db, PID, at(13, 9), fb=False)
    meta, edits = FakeMeta(), []
    ctl = control(db, meta, edits=edits)
    assert ctl.handle_button("unpx", first, 5) == "בוטל" and meta.deleted == []
    assert "בוטלה" in edits[-1][1]
    ctl.handle_button("unpp", first, 5)
    assert meta.deleted == [f"V{PID}", f"M{PID}", f"M{PID}"]
    assert f"#{first}" in edits[-1][1] and f"#{second}" in edits[-1][1]


def test_channel_without_message_id_and_without_meta(tmp_path):
    db = tmp_path / "db.sqlite"
    draft_id = publish(db, PID, at(12, 9))
    set_state(db, STATE_POSTED.format(id=draft_id), "1")
    notes = []
    ctl = Control(db, notes.append, lambda: at(17, 10), background=False, site_update=lambda: "pushed",
                  services=lambda: (None, FakeChannel()))
    ctl.handle_button("unpd", draft_id)                        # בלי edit: התוצאה כהודעה
    assert "⚠️ פייסבוק: אין חיבור ל-Meta - למחוק ידנית" in notes[-1]
    assert "⚠️ ערוץ הטלגרם: מזהה ההודעה לא נשמר (פוסט ישן) - למחוק ידנית" in notes[-1]
    set_state(db, STATE_MESSAGE.format(id=draft_id), "8")
    bad = FakeChannel(TelegramError("deleteMessage: Bad Request: message to delete not found"))
    assert "כבר לא קיים" in "\n".join(unpublish.execute(db, [unpublish.find(db, str(draft_id))[1][0]],
                                                         None, bad, at(17, 11)))


def test_channel_post_saves_message_id(tmp_path):
    from src.publish.channel import share_after_publish

    class Sender:
        def send_text(self, text):
            return 321
    db = tmp_path / "db.sqlite"
    row = {"id": 7}
    share_after_publish(row, {"name": "x"}, {"enabled": True, "id": "@c"}, db, lambda t: None, Sender())
    from src.core.events import get_state
    assert get_state(db, STATE_MESSAGE.format(id=7)) == "321"


def test_bot_routes_unpublish_buttons_to_control(tmp_path):
    from src.delivery.approval_bot import ApprovalBot
    from src.delivery.telegram import TelegramSender
    from tests.test_approval import SETTINGS
    from tests.test_finance import FakeBotSession
    db = tmp_path / "db.sqlite"
    draft_id = publish(db, PID, at(12, 9))
    session = FakeBotSession()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS, now_fn=lambda: at(17, 10))
    bot.control = control(db, FakeMeta())
    bot.handle_update({"callback_query": {"id": "q1", "data": f"unpx:{draft_id}",
                                          "message": {"chat": {"id": 123}, "message_id": 5}}})
    assert session.of("answerCallbackQuery")[-1]["text"] == "בוטל"


# ---------- /site ----------

def test_site_command_pushes_and_reports(tmp_path):
    db = tmp_path / "db.sqlite"
    for result, expected in (("pushed", "האתר עודכן ונדחף"), ("unchanged", "כבר מעודכן"),
                             ("כבוי (bio_enabled / bio_repo)", "כבוי")):
        notes = []
        control(db, site=lambda r=result: r, notes=notes).handle("/site", [])
        assert expected in notes[-1]
    notes = []
    Control(db, notes.append, lambda: at(17, 10), background=False).handle("/site", [])
    assert "האתר כבוי" in notes[-1]


# ---------- /cost ----------

def test_cost_records_manual_cost_in_ils_and_usd(tmp_path):
    db = tmp_path / "db.sqlite"
    notes = []
    ctl = control(db, notes=notes)
    ctl.handle("/cost", ["33", "₪", "מיקרופון", "לצילום"])
    assert "₪33.00 · מיקרופון לצילום" in notes[-1]
    ctl.handle("/cost", ["20", "usd", "דומיין"])
    assert "$20.00 (₪66.00)" in notes[-1]
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT service, units, unit, round(amount_usd, 2), detail FROM costs").fetchall()
    assert rows == [("manual", 33.0, "ILS", 10.0, "מיקרופון לצילום"), ("manual", 20.0, "USD", 20.0, "דומיין")]
    for bad in ([], ["x", "ILS", "a"], ["5", "EUR", "a"], ["5", "ILS"]):
        ctl.handle("/cost", bad)
        assert notes[-1].startswith("שימוש: /cost")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM costs").fetchone()[0] == 2
