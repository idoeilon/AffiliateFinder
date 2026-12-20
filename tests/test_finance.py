"""בדיקות לכספים: יומן עלויות, משיכת הזמנות (mock), סיכום בדוח ותקציב שיווק עם ✅ בטלגרם."""

import sqlite3
from types import SimpleNamespace

import pytest

from src.content.writer import _create
from src.delivery import report
from src.delivery.approval_bot import ApprovalBot
from src.delivery.telegram import TelegramSender
from src.finance import ledger, marketing
from src.finance.orders import income_between, income_by_draft, parse_order, sync_orders
from src.finance.summary import finance_lines, finance_settings
from src.publish import queue
from src.sources.aliexpress import AliExpressSource
from tests.test_aliexpress import FakeSession
from tests.test_approval import SETTINGS, TZ, FakeBotSession, a_draft, at, callback

CREDS = {"app_key": "k", "app_secret": "s", "tracking_id": "t"}
FIN = finance_settings({"finance": {"usd_to_ils": 4.0, "marketing_budget_monthly_ils": 100}})


def usage(inp=0, out=0, cache_read=0, cache_write=0):
    return SimpleNamespace(input_tokens=inp, output_tokens=out, cache_read_input_tokens=cache_read,
                           cache_creation_input_tokens=cache_write)


@pytest.fixture
def active_ledger(tmp_path):
    db = tmp_path / "db.sqlite"
    book = ledger.CostLedger(db, now_fn=lambda: at(12, 10))
    ledger.set_ledger(book)
    yield db
    ledger.set_ledger(None)


# ---------- עלויות ----------

def test_claude_cost_uses_all_usage_fields():
    rates = ledger.PRICE_DEFAULTS["claude"]["claude-opus-5-5"]
    tokens, cost = ledger.claude_cost(usage(1_000_000, 100_000, 500_000, 200_000), rates)
    assert tokens == 1_800_000
    assert cost == pytest.approx(4.0 + 2.0 + 0.10 + 1.0)


def test_create_records_claude_usage_by_served_model(active_ledger):
    reply = SimpleNamespace(model="claude-opus-5-5", usage=usage(2000, 500))
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: reply)))
    _create(client, lambda s: None, model="claude-opus-5-5", max_tokens=10)
    totals = ledger.costs_between(active_ledger, at(12, 0), at(13, 0))
    assert totals["claude"] == pytest.approx((2000 * 4 + 500 * 20) / 1_000_000)


def test_unknown_model_priced_as_default_and_no_ledger_is_noop(tmp_path, active_ledger):
    ledger.track_claude(SimpleNamespace(model="claude-new-9", usage=usage(1_000_000)), "x")
    assert ledger.costs_between(active_ledger, at(12, 0), at(13, 0))["claude"] == pytest.approx(4.0)
    ledger.set_ledger(None)
    ledger.track_claude(SimpleNamespace(model="m", usage=usage(5)), "m")  # לא נופל, לא נרשם
    ledger.track_elevenlabs(100)
    assert not (tmp_path / "other.sqlite").exists()


def test_elevenlabs_and_fal_costs_and_price_override(tmp_path):
    db = tmp_path / "db.sqlite"
    book = ledger.CostLedger(db, {"elevenlabs_per_1k_chars": 0.5,
                                  "claude": {"claude-x": {"input": 1}}}, now_fn=lambda: at(12, 9))
    assert "claude-opus-5-5" in book.prices["claude"] and "claude-x" in book.prices["claude"]
    book.elevenlabs(2000, "p1")
    book.fal("clip", 2)
    totals = ledger.costs_between(db, at(12, 0), at(13, 0))
    assert totals == {"elevenlabs": pytest.approx(1.0), "fal": pytest.approx(0.4)}
    assert ledger.costs_between(db, at(13, 0), at(14, 0)) == {}


def test_run_content_records_voice_characters(tmp_path):
    from tests.test_voice import FakeVoice
    from src.content.runner import CONTENT_DEFAULTS, synthesize_voices
    db = tmp_path / "db.sqlite"
    ledger.set_ledger(ledger.CostLedger(db, now_fn=lambda: at(12, 9)))
    try:
        draft = a_draft("v1")
        synthesize_voices([draft], FakeVoice(), CONTENT_DEFAULTS, tmp_path, at(12, 9))
    finally:
        ledger.set_ledger(None)
    with sqlite3.connect(db) as conn:
        row = conn.execute("SELECT service, units, unit FROM costs").fetchone()
    assert row == ("elevenlabs", len(draft.voiceover), "chars")


# ---------- הכנסות: הזמנות ----------

def orders_payload(orders, total_pages=1):
    return {"aliexpress_affiliate_order_list_response": {"resp_result": {
        "resp_code": 200, "result": {"total_page_no": total_pages, "orders": {"order": orders}}}}}


def raw_order(sub, pid, paid, commission="1.50"):
    return {"order_id": f"O{sub}", "sub_order_id": sub, "product_id": pid, "paid_time": paid,
            "order_status": "Payment Completed", "paid_amount": "15.00",
            "estimated_paid_commission": commission, "settled_currency": "USD"}


def published(db, pid, when):
    draft_id = queue.add_draft(db, a_draft(pid), at(10, 9))
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE drafts SET status = 'published', published_at = ? WHERE id = ?",
                     (when.isoformat(), draft_id))
    return draft_id


def test_parse_order_prefers_finished_commission_and_skips_without_id():
    raw = {**raw_order("1", "P", "2026-12-12 10:00:00"), "estimated_finished_commission": "2.00"}
    assert parse_order(raw, TZ)["commission"] == 2.0
    assert parse_order(raw, TZ)["paid_time"] == at(12, 10).isoformat()
    assert parse_order({"product_id": "P"}, TZ) is None


def test_sync_orders_pages_saves_and_matches_post(tmp_path):
    db = tmp_path / "db.sqlite"
    post = published(db, "P1", at(11, 12))
    published(db, "P1", at(12, 20))  # פורסם אחרי התשלום - לא הוא
    session = FakeSession(
        orders_payload([raw_order("1", "P1", "2026-12-12 10:00:00")], total_pages=2),
        orders_payload([raw_order("2", "P2", "2026-12-01 09:00:00", "0.50")], total_pages=2),
        orders_payload([raw_order("1", "P1", "2026-12-12 10:00:00", "1.75")]),  # סטטוס שני: עדכון
    )
    source = AliExpressSource({}, CREDS, session=session)
    result = sync_orders(source, db, at(12, 21), days=14,
                         statuses=["Payment Completed", "Buyer Confirmed Receipt"])
    assert result == {"orders": 3, "failed": []}
    sent = session.calls[0]
    assert sent["method"] == "aliexpress.affiliate.order.list" and sent["status"] == "Payment Completed"
    assert sent["start_time"] == "2026-11-28 21:00:00" and sent["end_time"] == "2026-12-12 21:00:00"
    assert [c["page_no"] for c in session.calls] == ["1", "2", "1"]
    assert income_by_draft(db) == {post: 1.75}
    assert income_between(db, at(12, 0), at(13, 0)) == {"commission": 1.75, "orders": 1, "by_sub_id": 0,
                                                        "by_time": 1}
    assert income_between(db, at(1, 0), at(13, 0))["orders"] == 2


def test_sync_orders_api_error_is_logged_not_raised_when_some_succeed(tmp_path):
    db = tmp_path / "db.sqlite"
    error = {"error_response": {"code": "InsufficientPermission", "msg": "no access"}}
    source = AliExpressSource({}, CREDS, session=FakeSession(
        orders_payload([raw_order("1", "P1", "2026-12-12 10:00:00")]), error))
    result = sync_orders(source, db, at(12, 21), statuses=["Payment Completed", "Buyer Confirmed Receipt"])
    assert result == {"orders": 1, "failed": ["Buyer Confirmed Receipt"]}


# ---------- דוח ----------

def test_report_shows_income_cost_profit_today_and_month(tmp_path):
    db = tmp_path / "db.sqlite"
    source = AliExpressSource({}, CREDS, session=FakeSession(orders_payload([
        raw_order("1", "P1", "2026-12-12 10:00:00", "2.50"),
        raw_order("2", "P2", "2026-12-02 10:00:00", "1.00")])))
    sync_orders(source, db, at(12, 21), days=14, statuses=["Payment Completed"])
    book = ledger.CostLedger(db, now_fn=lambda: at(12, 9))
    book.record("claude", 1000, "tokens", 0.50, "claude-opus-5-5")
    ledger.CostLedger(db, now_fn=lambda: at(3, 9)).record("elevenlabs", 500, "chars", 0.25)
    text = report.build_report(db, at(12, 21), context={"finance": FIN})
    assert "💰 <b>כספים</b>" in text
    assert "• היום: הכנסה ₪10.00 (1 הזמנות) · עלות ₪2.00 · רווח ₪8.00" in text
    assert "• מתחילת החודש: הכנסה ₪14.00 (2 הזמנות) · עלות ₪3.00 · רווח ₪11.00" in text
    assert "עלויות: שימוש ₪3.00 (Claude ₪2.00, ElevenLabs ₪1.00) · קבוע ₪0.00 · ידני ₪0.00" in text
    assert "שיווק ממומן: אושרו ₪0 מתוך ₪100" in text


def test_report_without_finance_context_and_loss_without_income(tmp_path):
    db = tmp_path / "db.sqlite"
    assert "כספים" not in report.build_report(db, at(12, 21))
    ledger.CostLedger(db, now_fn=lambda: at(12, 9)).record("claude", 1, "tokens", 1.0)
    lines = finance_lines(db, at(12, 21), finance_settings({}))
    assert any("📉 הפסד ₪3.30 (אין עדיין הכנסות)" in line for line in lines)
    assert not any("רווח -" in line for line in lines)
    assert lines[-1] == "• שיווק ממומן: תקציב 0 (כבוי)"


def test_fixed_manual_and_usage_split(tmp_path):
    db = tmp_path / "db.sqlite"
    cfg = finance_settings({"finance": {"usd_to_ils": 3.3, "fixed_costs": [
        {"name": "Claude Max", "amount": 31, "currency": "USD"},     # $1 ליום בדצמבר
        {"name": "דומיין", "amount": 0, "currency": "ILS"},           # 0 = לא נספר
        {"name": "שבור", "amount": "x", "currency": "ILS"},
        {"name": "מטבע לא מוכר", "amount": 5, "currency": "EUR"}]}})
    assert [f["name"] for f in cfg["fixed_costs"]] == ["Claude Max"]
    ledger.CostLedger(db, now_fn=lambda: at(12, 9)).record("fal", 3.0, "seconds", 0.1686, "kling")
    usd = ledger.record_manual(db, 33, "ILS", "מיקרופון", 3.3, at(12, 10))
    assert usd == pytest.approx(10.0)
    lines = finance_lines(db, at(12, 21), cfg)
    today = next(line for line in lines if line.startswith("• היום"))
    # שימוש 0.1686$ + קבוע 1$ + ידני 10$ = 11.1686$ × 3.3
    assert "עלות ₪36.86" in today and "📉 הפסד ₪36.86 (אין עדיין הכנסות)" in today
    month = next(line for line in lines if line.startswith("• מתחילת החודש"))
    assert "עלות ₪73.16" in month          # 0.56 + 12 ימים של קבוע (12$ × 3.3 = 39.60) + 33
    split = next(line for line in lines if "עלויות:" in line)
    assert "שימוש ₪0.56 (fal ₪0.56) · קבוע ₪39.60 · ידני ₪33.00" in split


def test_currency_parsing_and_fal_seconds(tmp_path):
    assert ledger.parse_currency("₪") == "ILS" and ledger.parse_currency('ש"ח') == "ILS"
    assert ledger.parse_currency("usd") == "USD" and ledger.parse_currency("$") == "USD"
    assert ledger.parse_currency("eur") is None
    db = tmp_path / "db.sqlite"
    book = ledger.CostLedger(db, now_fn=lambda: at(12, 9))
    ledger.set_ledger(book)
    try:
        ledger.track_fal_seconds(2.5, "kling")
        ledger.track_fal_seconds(None, "kling")      # בלי משך: לפי קליפ
    finally:
        ledger.set_ledger(None)
    import sqlite3
    rows = sqlite3.connect(db).execute("SELECT units, unit, amount_usd FROM costs ORDER BY rowid").fetchall()
    assert rows == [(2.5, "seconds", pytest.approx(0.1405)), (1.0, "clips", pytest.approx(0.20))]


# ---------- תקציב שיווק ממומן ----------

def test_budget_zero_by_default_blocks_any_request(tmp_path):
    assert finance_settings({})["marketing_budget_monthly_ils"] == 0
    with pytest.raises(marketing.SpendError, match="חורג מהתקציב"):
        marketing.create_request(tmp_path / "db.sqlite", 10, "בוסט", 0, at(12, 9))


def test_spend_needs_telegram_approval_and_respects_budget(tmp_path):
    db = tmp_path / "db.sqlite"
    session = FakeBotSession()
    bot = ApprovalBot(TelegramSender("T", "123", session=session), db, SETTINGS,
                      now_fn=lambda: at(12, 10), report_context={"finance": FIN})
    first = bot.request_spend(60, "בוסט לריל <מטבח>")
    message = session.of("sendMessage")[-1]
    assert "₪60" in message["text"] and "&lt;מטבח&gt;" in message["text"]
    assert f"spendok:{first}" in message["reply_markup"]
    assert marketing.get_request(db, first)["status"] == "pending"
    assert marketing.approved_this_month(db, at(12, 10)) == 0  # בלי ✅ לא נספר

    second = bot.request_spend(40, "עוד")
    third = bot.request_spend(50, "ממתינה")  # רק מאושרות נספרות, אז עוד בתקציב
    bot.handle_update(callback(first, "spendok"))
    assert marketing.get_request(db, first)["status"] == "approved"
    assert "✅" in session.of("answerCallbackQuery")[-1]["text"]
    assert session.of("editMessageText")[-1]["message_id"] == 101
    bot.handle_update(callback(first, "spendok", update_id=2))
    assert "כבר טופלה" in session.of("answerCallbackQuery")[-1]["text"]
    assert bot.request_spend(50, "חורג") is None  # נשארו 40
    bot.handle_update(callback(third, "spendok", update_id=4))  # בדיקה חוזרת באישור
    assert "אין מספיק תקציב" in session.of("answerCallbackQuery")[-1]["text"]
    assert marketing.get_request(db, third)["status"] == "pending"
    bot.handle_update(callback(second, "spendno", update_id=3))
    assert marketing.get_request(db, second)["status"] == "rejected"
    assert marketing.remaining(db, 100, at(12, 10)) == 40


def test_approval_rechecks_budget_and_resets_monthly(tmp_path):
    db = tmp_path / "db.sqlite"
    a = marketing.create_request(db, 70, "א", 100, at(12, 9))
    b = marketing.create_request(db, 70, "ב", 100, at(12, 9))
    assert marketing.decide(db, a, True, 100, at(12, 10)) == "approved"
    with pytest.raises(marketing.SpendError, match="אין מספיק תקציב"):
        marketing.decide(db, b, True, 100, at(12, 10))
    assert marketing.get_request(db, b)["status"] == "pending"
    january = at(12, 10).replace(year=2027, month=1, day=2)
    assert marketing.remaining(db, 100, january) == 100
    assert marketing.decide(db, b, True, 100, january) == "approved"


def test_unauthorized_chat_cannot_approve_spend(tmp_path):
    db = tmp_path / "db.sqlite"
    rid = marketing.create_request(db, 10, "x", 100, at(12, 9))
    bot = ApprovalBot(TelegramSender("T", "123", session=FakeBotSession()), db, SETTINGS,
                      now_fn=lambda: at(12, 10), report_context={"finance": FIN})
    bot.handle_update(callback(rid, "spendok", chat_id="999"))
    assert marketing.get_request(db, rid)["status"] == "pending"


def test_process_ledger_records_outside_run_content_and_run_logs_totals(tmp_path, caplog):
    """ב-add-on יומן קבוע לתהליך: קריאה מחוץ למחולל התוכן נרשמת; run_content מחזיר אליו ומדווח סיכום."""
    import logging
    from datetime import datetime, timedelta, timezone
    from src.finance.summary import finance_lines, finance_settings
    db = tmp_path / "a.db"
    base = ledger.CostLedger(db)
    ledger.set_ledger(base)
    try:
        ledger.track_claude(SimpleNamespace(model="claude-haiku-5-5", usage=usage(1000, 100)), "x")
        caplog.set_level(logging.INFO)
        ledger.track_claude(SimpleNamespace(model="m"), "m")      # בלי usage: אזהרה, לא נפילה
        assert any("בלי usage" in r.getMessage() for r in caplog.records)
        assert "claude 1100" in base.totals_text()
    finally:
        ledger.set_ledger(None)
    now = datetime.now(timezone(timedelta(hours=2)))
    assert ledger.costs_between(db, now - timedelta(hours=1), now + timedelta(hours=1))["claude"] > 0
    text = "\n".join(finance_lines(db, now, finance_settings({})))
    assert "לא נרשמה עלות" not in text


def test_report_warns_when_drafts_today_but_no_cost(tmp_path):
    import sqlite3
    from datetime import datetime, timedelta, timezone
    from src.finance.summary import finance_lines, finance_settings
    db = tmp_path / "a.db"
    now = datetime(2026, 12, 14, 21, 0, tzinfo=timezone(timedelta(hours=2)))
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE drafts (id INTEGER PRIMARY KEY, created_at TEXT)")
        conn.execute("INSERT INTO drafts (created_at) VALUES (?)", ((now - timedelta(hours=12)).isoformat(),))
        conn.execute("INSERT INTO drafts (created_at) VALUES (?)", ((now - timedelta(days=2)).isoformat(),))
    text = "\n".join(finance_lines(db, now, finance_settings({})))
    assert "נכתבו היום 1 טיוטות אבל לא נרשמה עלות" in text


@pytest.mark.parametrize("seconds, billed", [(1.6, 2), (1.95, 2), (2.0, 2), (2.0000001, 2), (2.01, 3),
                                             (0.2, 1), (0, 0)])
def test_lipsync_billed_per_started_second(seconds, billed):
    assert ledger.lipsync_cost(seconds, 0.0833) == (billed, round(billed * 0.0833, 4))


def test_talk_lipsync_cost_in_finance_log_is_ceil(active_ledger, tmp_path, monkeypatch):
    """נועה מדברת: 1.67s מ-fal נרשם ביומן ההוצאות כ-2 שניות × 0.0833 (כמו שנמדד ביתרת fal)."""
    from tests.test_talk import WORDS, FakeFal, _library
    from src.avatar import identity, talk
    monkeypatch.setattr(talk, "cut_audio", lambda voice, s, out, ffmpeg="ffmpeg": (out.write_bytes(b"a"), out)[1])

    class Fal(FakeFal):
        def run(self, model, payload):
            super().run(model, payload)
            return {"video": {"url": "https://fal.media/out.mp4", "duration": 1.67}}

    ok = identity.IdentityResult(True, 0.9, 0.85, 8, 8, method="x")
    m = talk.TalkOpening(Fal(), talk.talk_settings({}), talk.load_library(_library(tmp_path)),
                         tmp_path / "noa.png", tmp_path / "cache", sface=lambda p: ok,
                         consistency=lambda p, c: ok)
    intro = m.opening(WORDS, tmp_path / "voice.mp3", tmp_path / "work")
    assert intro["talk"]["cost_usd"] == pytest.approx(0.1666)
    with sqlite3.connect(active_ledger) as conn:
        rows = conn.execute("SELECT service, units, unit, amount_usd FROM costs").fetchall()
    assert rows == [("fal", 2.0, "seconds", pytest.approx(0.1666))]
