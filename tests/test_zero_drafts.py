"""ריצת תוכן שנגמרת ב-0 טיוטות אף פעם לא שקטה: הודעה בטלגרם עם הספירה לכל שלב ו-3 הסיבות העיקריות.

הבאג בייצור (0.20.x, מ-23.12): המאגר היומי (~28 מוצרים) כמעט קבוע, רק ~16 מתאימים לקהל, ו-cooldown של
30 יום - אחרי ~5 ימים כל המתאימים ב-cooldown, השאר audience_fit=false, ו-run_content החזיר [] בשקט.
"""

from datetime import datetime, timedelta
from pathlib import Path

from src.content.funnel import Funnel
from src.content.runner import run_content
from src.core.storage import record_posts
from tests.test_audience import day_with_wildcards, verdicts
from tests.test_content import BOI_OK, CFG, FakeClient, good_data, product, response

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 23, 9, 0)


class Sender:
    def __init__(self):
        self.texts = []

    def send_text(self, text):
        self.texts.append(text)


def config(**content):
    return {"content": {**CFG, "prompt_file": str(ROOT / "prompts" / "noa.md"), "video_enabled": False,
                        "editor": {"enabled": False}, "audience": {"enabled": True}, **content}}


def events(db):
    from src.core.events import events as all_events
    return [e["message"] for e in all_events(db) if e["kind"] == "תוכן"]


def run(products, tmp_path, client, sender=None, send=True, now=NOW, **content):
    return run_content(products, config(**content), tmp_path / "db.sqlite", tmp_path, {"anthropic_api_key": "x"},
                       send=send, now=now, client=client, fx_session=BOI_OK, sender=sender)


def test_pool_used_up_by_cooldown_and_audience_sends_the_reasons(tmp_path):
    """התרחיש מהייצור: המתאימים כבר פורסמו, השאר לא מתאימים לקהל -> הודעה, לא 0 שקט."""
    fit = [product(id=f"f{i}", category=f"c{i}", orders=16000 - i) for i in range(4)]
    unfit = [product(id=f"u{i}", category=f"d{i}", orders=15000 - i) for i in range(3)]
    record_posts(tmp_path / "db.sqlite", fit, NOW - timedelta(days=3))
    client = FakeClient(verdicts(*[(p.id, False, False) for p in unfit]))
    sender = Sender()

    assert run(fit + unfit, tmp_path, client, sender) == []
    [message] = sender.texts
    assert "0 טיוטות" in message and "מוצרים מהאיתור: 7" in message
    assert "cooldown 4" in message and "קהל 3" in message                      # ספירה לכל שלב
    assert "• 4 נפסלו: פורסמו ב-30 הימים האחרונים (cooldown)" in message       # הסיבה העיקרית ראשונה
    assert "• 3 נפסלו: לא מתאים לקהל (audience_fit)" in message
    assert any("0 טיוטות מתוך 7" in e for e in events(tmp_path / "db.sqlite"))   # גם לדוח היומי


def test_failed_audience_classification_is_reported(tmp_path):
    products = [product(id="a", category="x"), product(id="b", category="y")]
    sender = Sender()
    assert run(products, tmp_path, FakeClient(RuntimeError("overloaded")), sender) == []
    [message] = sender.texts
    assert "• 2 נפסלו: לא סווגו (סיווג הקהל ב-Claude נכשל)" in message


def test_unverified_commission_and_cooldown_before_claude(tmp_path):
    """כולם נופלים לפני Claude (אין קריאה בכלל) - עדיין הודעה."""
    a = product(id="a", category="x", commission_verified=False)
    b = product(id="b", category="y")
    record_posts(tmp_path / "db.sqlite", [b], NOW - timedelta(days=1))
    client, sender = FakeClient(), Sender()
    assert run([a, b], tmp_path, client, sender) == []
    assert client.calls == []
    assert "עמלה 1 · cooldown 1" in sender.texts[0]


def test_dry_run_does_not_send_but_logs_the_reason(tmp_path, caplog):
    b = product(id="b", category="y")
    record_posts(tmp_path / "db.sqlite", [b], NOW - timedelta(days=1))
    sender = Sender()
    with caplog.at_level("WARNING"):
        assert run([b], tmp_path, FakeClient(), sender, send=False) == []
    assert sender.texts == []
    assert any("0 טיוטות מתוך 1" in r.getMessage() and "cooldown 1" in r.getMessage() for r in caplog.records)


def test_voice_stop_is_not_reported_twice(tmp_path, monkeypatch):
    from src.content import runner
    monkeypatch.setattr(runner, "voice_gate", lambda *a: "🛑 הקול של נועה לא זמין")
    sender = Sender()
    assert run([product(id="a")], tmp_path, FakeClient(), sender, video_enabled=True) == []
    assert sender.texts == ["🛑 הקול של נועה לא זמין"]                         # ההודעה של הקול בלבד


def test_drafts_written_means_no_zero_message(tmp_path):
    products = [product(id="a", category="x")]
    client = FakeClient(verdicts(("a", True, True)), response(good_data()))
    drafts = run(products, tmp_path, client, send=False)
    assert len(drafts) == 1
    assert not any("0 טיוטות" in e for e in events(tmp_path / "db.sqlite"))


def test_funnel_message_top_three_and_escaping():
    f = Funnel(received=30)
    f.drop("cooldown", "פורסמו לאחרונה", 14)
    f.drop("קהל", "לא מתאים <לקהל>", 12)
    f.drop("תמונות", "פחות מ-2 תמונות שמישות", 2)
    f.drop("כתיבה", "כתיבת הטיוטה נכשלה (RuntimeError)", 1)
    text = f.zero_message()
    assert text.index("14 נפסלו") < text.index("12 נפסלו") < text.index("2 נפסלו")
    assert "RuntimeError" not in text.split("סיבות עיקריות")[1]                 # רק 3 הסיבות העיקריות
    assert "&lt;לקהל&gt;" in text
    assert "לפי שלב: cooldown 14 · תמונות 2 · קהל 12 · כתיבה 1" in text
    assert "לא נפסל אף מוצר" in Funnel(received=0).zero_message()


class DraftSender(Sender):
    """שולח מלא (טיוטות + אישור) - רק סופר מה נשלח."""
    def send_draft(self, *a, **k):
        return 1

    def send_approval(self, *a, **k):
        return 1


def test_low_supply_warns_before_it_hits_zero(tmp_path, monkeypatch):
    from src.content import runner
    monkeypatch.setattr(runner, "send_approval", lambda *a, **k: None)
    products = [product(id=f"f{i}", category=f"c{i}", orders=15900 - i) for i in range(5)]
    client = FakeClient(verdicts(*[(p.id, True, True) for p in products]), *[response(good_data()) for _ in range(3)])
    sender = DraftSender()
    drafts = run(products, tmp_path, client, sender, now=day_with_wildcards(0))
    assert len(drafts) == 3
    warning = [t for t in sender.texts if "מאגר התוכן כמעט נגמר" in t]
    assert warning and "נשארו 2 מוצרים" in warning[0]                       # 5 מתאימים - 3 היום = 2


def test_no_low_supply_warning_with_enough_products(tmp_path, monkeypatch):
    from src.content import runner
    monkeypatch.setattr(runner, "send_approval", lambda *a, **k: None)
    products = [product(id=f"f{i}", category=f"c{i}", orders=15900 - i) for i in range(20)]
    client = FakeClient(verdicts(*[(p.id, True, True) for p in products]), *[response(good_data()) for _ in range(3)])
    sender = DraftSender()
    assert len(run(products, tmp_path, client, sender, now=day_with_wildcards(0))) == 3
    assert not any("מאגר התוכן" in t for t in sender.texts)


def test_production_settings_supply_outlasts_the_cooldown():
    """רגרסיה לסיבה: top_n (המאגר של התוכן) מספיק ל-cooldown, ותקרת קטגוריה לא חותכת אותו.

    נמדד 26.12.2026: ~2/3 מהמוצרים שעוברים סינון מתאימים לקהל. צריך posts_per_day × cooldown_days מתאימים."""
    from src.core.settings import load_config
    cfg = load_config(ROOT / "settings.yaml")
    content = {**__import__("src.content.runner", fromlist=["x"]).CONTENT_DEFAULTS, **cfg["content"]}
    need_fit = int(content["posts_per_day"]) * int(content["cooldown_days"])
    top_n = int(cfg["output"]["top_n"])
    assert top_n * 2 / 3 >= need_fit, f"top_n={top_n} נותן ~{top_n * 2 // 3} מתאימים, צריך {need_fit}"
    cap = int(cfg["pipeline"]["max_per_category"] or 0)
    categories = len(cfg["sources"]["aliexpress"]["categories"])
    assert cap == 0 or cap * categories >= top_n * 2, "תקרת הקטגוריה חותכת את המאגר"
    filters = cfg["sources"]["aliexpress"]["filters"]
    assert filters["min_orders"] <= 200 and filters["min_price"] <= 2
