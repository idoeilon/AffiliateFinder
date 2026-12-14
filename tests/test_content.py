"""בדיקות למחולל התוכן ולטלגרם - בלי רשת (לקוח Claude וטלגרם מזויפים)."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.content import fx
from src.content.runner import run_content
from src.content.selector import select_for_content
from src.content.text import price_spoken
from src.content.writer import (
    DISCLOSURE, ContentError, OUTPUT_SCHEMA, make_client, validate, write_draft,
)
from src.core.models import Product
from src.core.pipeline import run_pipeline
from src.core.storage import load_latest_top, record_posts, recently_posted
from src.delivery.telegram import TelegramSender, split_text
from src.sources.mock import MockSource

ROOT = Path(__file__).resolve().parent.parent
PROMPT = (ROOT / "prompts" / "noa.md").read_text(encoding="utf-8")
CFG = {"model": "claude-opus-5-5", "effort": "medium"}
RATE = 3.8  # 6.59$ × 3.8 = 25.04 → ₪25


def product(**kw) -> Product:
    base = dict(source="aliexpress", id="1", title="Sink Drain Rack", price=6.59, orders=15448,
                positive_rate=98.0, commission_rate=7.0, category="kitchen_storage",
                image_url="https://img.example/1.jpg", affiliate_url="https://s.click.example/1",
                commission_verified=True)  # רק מוצר עם עמלה מאומתת נכנס לטיוטות
    base.update(kw)
    return Product(**base)


HASHTAGS = ["#מטבח", "#טיפים_למטבח", "#סדר_בבית", "#אלי_אקספרס", "#מציאות", "#בית",
            "#kitchen", "#kitchenhacks", "#homeorganization", "#aliexpressfinds", "#cleaning",
            "#organization"]


def good_data(price: int = 25, orders: str = "15,000+ הזמנות בחודש") -> dict:
    return {
        "short_name": "מתקן לספוג לכיור",
        "facebook_post": (f"מי עוד מאבדת את הספוג בכיור כל ערב? 🙋‍♀️ מצאתי מתקן קטן שעושה סדר. "
                          f"{orders}, 98% פידבק חיובי. "
                          f"₪{price} נכון לעכשיו."),
        "instagram_caption": f"הכיור שלכם יגיד תודה 😅 בערך ₪{price}",
        "instagram_hashtags": list(HASHTAGS),
        "reel_caption": "כיור מסודר בלי מאמץ 😅",
        "voiceover": ("מכירים את הספוג שנשאר רטוב בכיור כל ערב? יש מתקן קטן שמחזיק אותו "
                      "יבש ומסודר. נצמד לכיור בשנייה, לא תופס מקום, ונראה טוב. "
                      f"ורק {price_spoken(price)}. כל הפרטים בלינק."),
        "reel_scenes": [
            {"start_sec": 0, "end_sec": 2, "on_screen_text": "מכירים את זה?", "media": "image_1"},
            {"start_sec": 2, "end_sec": 7, "on_screen_text": "מתקן לספוג", "media": "image_1"},
            {"start_sec": 7, "end_sec": 12, "on_screen_text": orders, "media": "image_1"},
            {"start_sec": 12, "end_sec": 17, "on_screen_text": "הלינק בביו", "media": "image_1"},
        ],
        "hook_type": "question",
        "alt_hook": {"text": "ספוג רטוב בכיור?", "type": "problem"},
    }


def response(data: dict, stop_reason: str = "end_turn"):
    return SimpleNamespace(stop_reason=stop_reason, stop_details=None, content=[
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text=json.dumps(data, ensure_ascii=False))])


class FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeTelegramSession:
    def __init__(self, fail_photo: bool = False, errors: dict | None = None):
        self.calls = []
        self.fail_photo = fail_photo
        self.errors = errors or {}  # שיטה -> רשימת חריגות שייזרקו בקריאות הראשונות

    def post(self, url, data, timeout, files=None):
        method = url.rsplit("/", 1)[1]
        self.calls.append((method, data))
        if self.errors.get(method):
            raise self.errors[method].pop(0)
        if files:
            self.files = {k: v[0] for k, v in files.items()}
        ok = not (self.fail_photo and method == "sendPhoto")
        payload = {"ok": ok} if ok else {"ok": False, "description": "wrong file identifier"}
        return SimpleNamespace(status_code=200, json=lambda: payload)


class FakeFxSession:
    def __init__(self, payload=None, error=None):
        self.payload, self.error = payload, error

    def get(self, url, timeout, headers):
        if self.error:
            raise self.error
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: self.payload)


BOI_OK = FakeFxSession({"key": "USD", "currentExchangeRate": RATE, "unit": 1,
                        "lastUpdate": "2026-12-11T10:22:05Z"})


# ---------- בחירת מוצרים ----------

def test_selector_one_per_category_by_strength():
    products = [product(id="a1", category="a", orders=9000), product(id="a2", category="a", orders=8000),
                product(id="b1", category="b", orders=5000), product(id="c1", category="c", orders=1000),
                product(id="d1", category="d", orders=500)]
    assert [p.id for p in select_for_content(products, 3)] == ["a1", "b1", "c1"]


def test_selector_skips_recently_posted():
    products = [product(id="a1", category="a", orders=9000), product(id="a2", category="a", orders=8000),
                product(id="b1", category="b", orders=5000)]
    chosen = select_for_content(products, 2, exclude={("aliexpress", "a1")})
    assert [p.id for p in chosen] == ["a2", "b1"]


def test_selector_repeats_category_only_when_needed():
    products = [product(id="a1", category="a", orders=9000), product(id="a2", category="a", orders=8000),
                product(id="b1", category="b", orders=5000)]
    assert [p.id for p in select_for_content(products, 3)] == ["a1", "b1", "a2"]


# ---------- שער ----------

def test_fx_from_bank_of_israel():
    rate, source = fx.get_usd_to_ils(3.3, session=BOI_OK)
    assert rate == RATE and "בנק ישראל" in source and "2026-12-11" in source


@pytest.mark.parametrize("session", [
    FakeFxSession(error=ConnectionError("down")),
    FakeFxSession({"currentExchangeRate": 330.0, "unit": 1}),  # לא סביר
    FakeFxSession({"unexpected": True}),
])
def test_fx_falls_back_to_settings(session, caplog):
    rate, source = fx.get_usd_to_ils(3.3, session=session)
    assert rate == 3.3 and "settings" in source
    assert "גיבוי" in caplog.text


def test_to_ils_rounds_to_whole_shekel():
    assert fx.to_ils(6.59, RATE) == 25
    assert fx.to_ils(0.1, 3.3) == 1


# ---------- בדיקות הכללים ----------

def test_validate_good_draft_passes():
    assert validate(good_data(), 25, CFG) == []


@pytest.mark.parametrize("phrase", ["קניתי את זה", "בביקורות כותבים שזה מעולה", "אצלי במטבח זה",
                                    "לקוחות אומרים", "וניסיתי"])
def test_validate_banned_phrases(phrase):
    data = good_data()
    data["facebook_post"] += " " + phrase
    assert any("ביטוי אסור" in p for p in validate(data, 25, CFG))


def test_validate_banned_phrase_in_reel_and_caption():
    data = good_data()
    data["reel_scenes"][1]["on_screen_text"] = "השתמשתי בזה כל יום"
    data["reel_caption"] = "בביקורות כותבים שזה מעולה"
    problems = validate(data, 25, CFG)
    assert any("reel_scenes: ביטוי אסור" in p for p in problems)
    assert any("reel_caption: ביטוי אסור" in p for p in problems)


def test_validate_limited_phrases_once_per_day():
    data = good_data()
    data["facebook_post"] += " שווה הצצה"
    data["instagram_caption"] += " שווה הצצה"
    assert any('"שווה הצצה" מופיע 2 פעמים' in p for p in validate(data, 25, CFG))
    # פעם אחת בטיוטה - בסדר, אלא אם כבר הופיע היום בטיוטה אחרת
    data["instagram_caption"] = data["instagram_caption"].replace(" שווה הצצה", "")
    assert validate(data, 25, CFG) == []
    assert any("כבר הופיע היום" in p for p in validate(data, 25, CFG, used_today=["שווה הצצה"]))


def test_validate_unknown_media():
    data = good_data()
    data["reel_scenes"][0]["media"] = "video"
    assert any("חומר לא קיים" in p for p in validate(data, 25, CFG, media=["image_1", "image_2"]))
    assert validate(data, 25, CFG, media=["video", "image_1"]) == []


def test_validate_invented_or_missing_price():
    data = good_data()
    data["facebook_post"] = data["facebook_post"].replace("₪25", "רק 19 ש\"ח")
    problems = validate(data, 25, CFG)
    assert any("מחיר 19" in p for p in problems)
    assert any("facebook_post: חסר המחיר" in p for p in problems)


def test_validate_hashtags_count_and_languages():
    data = good_data()
    data["instagram_hashtags"] = ["#kitchen"] * 5
    problems = validate(data, 25, CFG)
    assert any("5 האשטגים" in p for p in problems)
    assert any("גם עברית וגם אנגלית" in p for p in problems)


def test_validate_reel_timing():
    data = good_data()
    data["reel_scenes"][0]["end_sec"] = 4      # hook ארוך מדי + רווח מול הסצנה הבאה
    data["reel_scenes"][-1]["end_sec"] = 13    # קצר מ-15
    problems = validate(data, 25, CFG)
    assert any("hook" in p for p in problems)
    assert any("רווח" in p for p in problems)
    assert any("אורך 13" in p for p in problems)


# ---------- כתיבה ----------

def test_write_draft_request_and_assembly():
    client = FakeClient(response(good_data()))
    draft = write_draft(client, product(), RATE, PROMPT, CFG, structure="three_reasons",
                        used_today=["נתקלתי"])

    call = client.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["fallbacks"] == "default"
    assert call["output_config"]["format"]["schema"] == OUTPUT_SCHEMA
    assert call["output_config"]["effort"] == "medium"
    assert call["system"] == PROMPT
    message = call["messages"][0]["content"]
    assert '"price_text": "₪25"' in message and '"available_media": [\n    "image_1"' in message
    assert "three_reasons" in message and '"נתקלתי"' in message

    assert draft.price_ils == 25 and draft.warnings == [] and draft.structure == "three_reasons"
    for text in (draft.facebook_post, draft.instagram_caption, draft.reel_caption):
        assert text.endswith("\n#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI")  # שורה אחת בסוף
    assert "#פרסומת" not in draft.reel_script  # הריל עצמו: רק טקסטים למסך
    assert "https://" not in draft.facebook_post  # בלי לינק בגוף הפוסט
    assert draft.facebook_post.endswith("הלינק בתגובה הראשונה 👇\n#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI")
    assert draft.facebook_first_comment == ("👈 לפרטים ולהזמנה: https://s.click.example/1\n"
                                            "#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI")
    assert "הלינק בביו" in draft.instagram_caption and "#kitchenhacks" in draft.instagram_caption
    assert "https://" not in draft.instagram_caption
    assert "הלינק בביו" in draft.reel_caption and "#kitchenhacks" in draft.reel_caption
    assert draft.reel_script.startswith("[0-2 שנ׳] · תמונה 1\nמכירים את זה?")
    assert "🎬" not in draft.reel_script and "🎙️" not in draft.reel_script
    assert draft.scenes[0]["media"] == "image_1"


def test_write_draft_retries_once_with_problems():
    bad = good_data()
    bad["facebook_post"] += " קניתי אחד"
    client = FakeClient(response(bad), response(good_data()))
    draft = write_draft(client, product(), RATE, PROMPT, CFG)

    assert len(client.calls) == 2
    assert "קניתי" in client.calls[1]["messages"][0]["content"]  # הבעיה נמסרה למודל
    assert draft.warnings == [] and "קניתי" not in draft.facebook_post


def test_write_draft_marks_warnings_after_second_failure():
    bad = good_data()
    bad["facebook_post"] += " קניתי אחד"
    client = FakeClient(response(bad), response(bad))
    draft = write_draft(client, product(), RATE, PROMPT, CFG)
    assert len(client.calls) == 2
    assert any("קניתי" in w for w in draft.warnings)


def test_write_draft_refusal_raises():
    client = FakeClient(response({}, stop_reason="refusal"))
    with pytest.raises(ContentError):
        write_draft(client, product(), RATE, PROMPT, CFG)


def test_make_client_requires_key():
    with pytest.raises(ContentError):
        make_client("")


def test_standard_sdk_key_variable_never_used():
    # המפתח נקרא NOA_ANTHROPIC_KEY; השם הסטנדרטי לא מופיע בשום קובץ של הפרויקט
    forbidden = "ANTHROPIC" + "_API_KEY"
    files = [ROOT / "main.py", ROOT / "settings.yaml", ROOT / ".env.example", ROOT / "README.md",
             ROOT / "addon" / "config.yaml", ROOT / "addon" / "run.sh", ROOT / "addon" / "Dockerfile"]
    files += list((ROOT / "src").rglob("*.py")) + list((ROOT / "prompts").rglob("*"))
    offenders = [str(f) for f in files if f.is_file() and forbidden in f.read_text(encoding="utf-8")]
    assert offenders == []


# ---------- טלגרם ----------

def test_telegram_sends_photo_blocks_and_video(tmp_path):
    session = FakeTelegramSession()
    draft = write_draft(FakeClient(response(good_data())), product(title="Rack <Pro> & Co"),
                        RATE, PROMPT, CFG)
    video = tmp_path / "reel.mp4"
    video.write_bytes(b"fake mp4")
    draft.video_path = str(video)
    TelegramSender("TOKEN", "123", session=session).send_draft(draft, 1, 3)

    methods = [m for m, _ in session.calls]
    assert methods == ["sendPhoto", "sendMessage", "sendMessage", "sendMessage", "sendVideo"]
    assert session.calls[-1][1]["caption"] == draft.reel_caption
    assert session.files == {"video": "reel.mp4"}
    photo = session.calls[0][1]
    assert photo["chat_id"] == "123" and photo["photo"] == "https://img.example/1.jpg"
    assert "Rack &lt;Pro&gt; &amp; Co" in photo["caption"] and "₪25" in photo["caption"]
    blocks = [data["text"] for _, data in session.calls[1:4]]
    assert all("<pre>" in b and b.endswith("</pre>") for b in blocks)
    assert "פייסבוק" in blocks[0] and "תגובה ראשונה" in blocks[1] and "אינסטגרם" in blocks[2]
    assert "s.click.example/1" in blocks[1]


def test_telegram_without_video_sends_reel_texts_as_blocks():
    session = FakeTelegramSession()
    draft = write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    TelegramSender("TOKEN", "123", session=session).send_draft(draft, 1, 1)
    texts = [data.get("text", "") for m, data in session.calls if m == "sendMessage"]
    assert any("כיתוב לריל" in x for x in texts) and any("טקסטים למסך" in x for x in texts)
    assert any("קריינות" in x and "כל הפרטים בלינק" in x for x in texts)


def test_telegram_photo_failure_falls_back_to_text():
    session = FakeTelegramSession(fail_photo=True)
    draft = write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    TelegramSender("TOKEN", "123", session=session).send_draft(draft, 1, 1)
    # תמונה→טקסט, פייסבוק, תגובה ראשונה, אינסטגרם, כיתוב לריל, טקסטים למסך, קריינות
    assert [m for m, _ in session.calls] == ["sendPhoto"] + ["sendMessage"] * 7


def test_telegram_warnings_sent_separately():
    session = FakeTelegramSession()
    bad = good_data()
    bad["facebook_post"] += " קניתי"
    draft = write_draft(FakeClient(response(bad), response(bad)), product(), RATE, PROMPT, CFG)
    TelegramSender("TOKEN", "123", session=session).send_draft(draft, 1, 1)
    assert any("לבדוק לפני פרסום" in data.get("text", "") for _, data in session.calls)


def test_telegram_requires_token_and_chat():
    with pytest.raises(Exception):
        TelegramSender("", "123")


def test_split_text_respects_limit_and_keeps_content():
    text = "\n".join(f"שורה {i} " + "x" * 50 for i in range(200))
    parts = split_text(text, limit=1000)
    assert all(len(p) <= 1000 for p in parts) and len(parts) > 1
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


# ---------- תזמור + posts ----------

def run(products, tmp_path, send=True, client=None, sender=None, now=None, credentials=None):
    # העורך השיווקי כבוי כאן (הבדיקות שלו ב-test_editor.py), כדי שכל תשובה = טיוטה אחת
    config = {"content": {**CFG, "prompt_file": str(ROOT / "prompts" / "noa.md"),
                          "video_enabled": False, "editor": {"enabled": False}}}
    return run_content(products, config, tmp_path / "db.sqlite", tmp_path,
                       credentials if credentials is not None else {"anthropic_api_key": "x"},
                       send=send, now=now or datetime(2026, 12, 12, 6, 0),
                       client=client, sender=sender, fx_session=BOI_OK)


def three_categories():
    # כולם בטווח "15,000+" כדי שהטקסט של good_data יתאים לכולם
    return [product(id="a", category="a", orders=15900), product(id="b", category="b", orders=15600),
            product(id="c", category="c", orders=15300), product(id="d", category="d", orders=15000)]


def test_run_content_sends_records_and_respects_cooldown(tmp_path):
    session = FakeTelegramSession()
    sender = TelegramSender("T", "1", session=session)
    client = FakeClient(*[response(good_data()) for _ in range(3)])
    drafts = run(three_categories(), tmp_path, client=client, sender=sender)

    assert [d.product.id for d in drafts] == ["a", "b", "c"]
    assert len({d.structure for d in drafts}) == 3  # מבנה שונה לכל מוצר
    assert "שער דולר: 3.800 (בנק ישראל" in session.calls[0][1]["text"]
    assert recently_posted(tmp_path / "db.sqlite", 30, datetime(2026, 12, 13)) == {
        ("aliexpress", "a"), ("aliexpress", "b"), ("aliexpress", "c")}
    saved = json.loads(next((tmp_path / "content").glob("drafts_*.json")).read_text(encoding="utf-8"))
    assert saved["usd_to_ils"] == RATE and set(saved["drafts"][0]) >= {
        "facebook_post", "instagram_caption", "reel_script"}

    # למחרת: a, b, c בצינון → נבחר רק d
    client2 = FakeClient(response(good_data()))
    drafts2 = run(three_categories(), tmp_path, client=client2, sender=sender,
                  now=datetime(2026, 12, 13, 6, 0))
    assert [d.product.id for d in drafts2] == ["d"]


def test_cooldown_expires_after_30_days(tmp_path):
    db = tmp_path / "db.sqlite"
    record_posts(db, [product(id="a")], datetime(2026, 11, 1))
    assert recently_posted(db, 30, datetime(2026, 11, 30)) == {("aliexpress", "a")}
    assert recently_posted(db, 30, datetime(2026, 12, 2)) == set()


def test_run_content_dry_run_does_not_send_or_record(tmp_path):
    client = FakeClient(*[response(good_data()) for _ in range(3)])
    drafts = run(three_categories(), tmp_path, send=False, client=client)
    assert len(drafts) == 3
    assert recently_posted(tmp_path / "db.sqlite", 30, datetime(2026, 12, 13)) == set()


def test_run_content_dry_run_without_key_prints_prompt(tmp_path, capsys):
    drafts = run(three_categories(), tmp_path, send=False, credentials={})
    assert drafts == []
    out = capsys.readouterr().out
    assert "NOA_ANTHROPIC_KEY" in out and "נועה מהמטבח" in out and '"price_text": "₪25"' in out


def test_run_content_send_without_key_fails(tmp_path):
    with pytest.raises(ContentError):
        run(three_categories(), tmp_path, credentials={})


def test_one_failed_draft_does_not_stop_others(tmp_path):
    session = FakeTelegramSession()
    client = FakeClient(response({}, stop_reason="refusal"), response(good_data()), response(good_data()))
    drafts = run(three_categories(), tmp_path, client=client,
                 sender=TelegramSender("T", "1", session=session))
    assert [d.product.id for d in drafts] == ["b", "c"]
    assert "נכשלו" in session.calls[-1][1]["text"]


def claude_timeout():
    import anthropic
    import httpx2
    return anthropic.APITimeoutError(request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))


def test_make_client_timeout_and_no_sdk_retries():
    client = make_client("sk-test")
    assert client.timeout == 120 and client.max_retries == 0


def test_claude_retry_logs_reason(monkeypatch, caplog):
    import src.content.writer as writer
    monkeypatch.setattr(writer, "CLAUDE_RETRY_DELAYS", [0, 0])
    caplog.set_level("INFO")
    client = FakeClient(claude_timeout(), response(good_data()))
    draft = write_draft(client, product(), RATE, PROMPT, CFG)
    assert draft.warnings == [] and len(client.calls) == 2
    assert "ניסיון 1/3 נכשל" in caplog.text and "APITimeoutError" in caplog.text
    assert "הצליח בניסיון 2/3" in caplog.text


def test_claude_gives_up_after_three_attempts(monkeypatch, caplog):
    import anthropic
    import src.content.writer as writer
    monkeypatch.setattr(writer, "CLAUDE_RETRY_DELAYS", [0, 0])
    client = FakeClient(claude_timeout(), claude_timeout(), claude_timeout())
    with pytest.raises(anthropic.APITimeoutError):
        write_draft(client, product(), RATE, PROMPT, CFG)
    assert len(client.calls) == 3 and "ניסיון 3/3 נכשל" in caplog.text


def test_claude_does_not_retry_bad_request():
    client = FakeClient(ValueError("bad"))
    with pytest.raises(ValueError):
        write_draft(client, product(), RATE, PROMPT, CFG)
    assert len(client.calls) == 1


def test_telegram_retries_timeout_once(caplog):
    import requests
    session = FakeTelegramSession(errors={"sendMessage": [requests.ReadTimeout("slow")]})
    sender = TelegramSender("SECRET", "1", session=session)
    sender.sleep = lambda s: None
    sender.send_text("hi")
    assert [m for m, _ in session.calls] == ["sendMessage", "sendMessage"]
    assert "ניסיון 1/2 נכשל" in caplog.text and "SECRET" not in caplog.text


def test_telegram_photo_timeout_falls_back_to_text():
    import requests
    session = FakeTelegramSession(errors={"sendPhoto": [requests.ReadTimeout("a"), requests.ReadTimeout("b")]})
    sender = TelegramSender("T", "1", session=session)
    sender.sleep = lambda s: None
    draft = write_draft(FakeClient(response(good_data())), product(), RATE, PROMPT, CFG)
    sender.send_draft(draft, 1, 1)
    methods = [m for m, _ in session.calls]
    assert methods[:3] == ["sendPhoto", "sendPhoto", "sendMessage"]


def test_send_failure_does_not_stop_other_drafts(tmp_path):
    class FlakySender(TelegramSender):
        def send_draft(self, draft, index, total):
            if draft.product.id == "a":
                raise RuntimeError("telegram down")
            super().send_draft(draft, index, total)

    session = FakeTelegramSession()
    client = FakeClient(response(good_data()), response(good_data()), response(good_data()))
    drafts = run(three_categories(), tmp_path, client=client, sender=FlakySender("T", "1", session=session))
    assert len(drafts) == 3
    posted = recently_posted(tmp_path / "db.sqlite", 30, datetime(2026, 12, 12, 7, 0))
    assert {pid for _, pid in posted} == {"b", "c"}  # a לא נשלחה, אז לא נרשמה
    last = session.calls[-1][1]["text"]
    assert "a: שליחה לטלגרם נכשלה" in last and "drafts_" in last


def test_load_latest_top_from_pipeline_db(tmp_path):
    config = {"sources": {"mock": {"filters": {"min_orders": 500}, "categories": [{"name": "kitchen"}]}},
              "pipeline": {"max_per_category": 0}}
    result = run_pipeline({"mock": MockSource()}, config, tmp_path, top_n=10)
    loaded = load_latest_top(tmp_path / "affiliate_finder.db")
    assert [p.id for p in loaded] == [p.id for p in result.products]
    assert loaded[0].affiliate_url and isinstance(loaded[0].commission_verified, bool)


# ---------- גיוון יומי ----------

def test_structures_differ_per_product_and_rotate_daily():
    from src.content.runner import structures_for_day
    from src.content.writer import POST_STRUCTURES
    day1 = structures_for_day(3, POST_STRUCTURES, datetime(2026, 12, 12))
    day2 = structures_for_day(3, POST_STRUCTURES, datetime(2026, 12, 13))
    assert len(set(day1)) == 3 and day1 != day2


def test_limited_phrase_from_first_draft_is_avoided_later(tmp_path):
    first = good_data()
    first["facebook_post"] += " שווה הצצה"
    client = FakeClient(response(first), response(good_data()), response(good_data()))
    run(three_categories(), tmp_path, send=False, client=client)
    assert '"שווה הצצה"' not in client.calls[0]["messages"][0]["content"]
    assert '"שווה הצצה"' in client.calls[1]["messages"][0]["content"]  # נמסר כביטוי להימנע ממנו


# ---------- חומרים מה-API ----------

def test_image_urls_round_trip_through_db(tmp_path):
    from src.core.storage import save_sqlite
    p = product(video_url="https://v.example/1.mp4", image_urls=["https://img.example/2.jpg"])
    db = tmp_path / "db.sqlite"
    save_sqlite([p], db, "2026-12-12T06:00:00")
    loaded = load_latest_top(db)[0]
    assert loaded.video_url == "https://v.example/1.mp4"
    assert loaded.image_urls == ["https://img.example/2.jpg"]
    assert loaded.media_images() == ["https://img.example/1.jpg", "https://img.example/2.jpg"]


def test_available_media_lists_video_and_images():
    from src.content.writer import available_media
    p = product(video_url="https://v.example/1.mp4", image_urls=["https://img.example/2.jpg",
                                                                 "https://img.example/1.jpg"])
    assert available_media(p) == ["video", "image_1", "image_2"]  # בלי כפילות של התמונה הראשית
    assert available_media(product(image_url="")) == ["image_1"]  # רקע גיבוי


# ---------- וידאו ----------

def test_resolve_media_falls_back():
    from src.content.video import resolve_media
    scenes = [{"media": "image_2"}, {"media": "video"}, {"media": "image_9"}]
    images_only = {"image_1": Path("a"), "image_2": Path("b")}
    # image_2 קיים; video לא קיים → תמונה לפי סבב הסצנות (2 → image_2); image_9 → (3 → image_1)
    assert resolve_media(scenes, images_only) == ["image_2", "image_2", "image_1"]
    with_video = {"video": Path("v"), "image_1": Path("a")}
    assert resolve_media(scenes, with_video) == ["video", "video", "video"]


def test_wrap_text_and_overlay(tmp_path):
    from PIL import Image
    from src.content.video import H, W, _font, render_overlay, wrap_text
    font_path = ROOT / "assets" / "fonts" / "Heebo.ttf"
    lines = wrap_text("טקסט ארוך מאוד שצריך להישבר לכמה שורות על המסך", _font(font_path, 84), 500)
    assert len(lines) > 1 and " ".join(lines) == "טקסט ארוך מאוד שצריך להישבר לכמה שורות על המסך"

    out = render_overlay("הוזמן 15,000+ פעמים", font_path, tmp_path / "t.png", price="₪25")
    with Image.open(out) as img:
        assert img.size == (W, H) and img.mode == "RGBA"
        alpha = img.getchannel("A")
        assert alpha.getpixel((5, 5)) == 0             # פינה שקופה
        assert alpha.getbbox() is not None             # יש טקסט/רקע


def test_cleanup_videos_removes_only_old(tmp_path):
    import os
    from src.content.video import cleanup_videos
    old, new = tmp_path / "old.mp4", tmp_path / "new.mp4"
    old.write_bytes(b"x"), new.write_bytes(b"x")
    now = 1_800_000_000
    os.utime(old, (now - 20 * 86400, now - 20 * 86400))
    os.utime(new, (now - 1 * 86400, now - 1 * 86400))
    assert cleanup_videos(tmp_path, 14, now=now) == 1
    assert not old.exists() and new.exists()


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg לא מותקן")
def test_render_reel_end_to_end(tmp_path):
    # בלי רשת: אין תמונות → רקע גיבוי. בודק שנוצר mp4 אנכי באורך הנכון
    import subprocess
    from src.content.video import render_reel
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 1, "on_screen_text": "מכירים?", "media": "image_1"},
                    {"start_sec": 1, "end_sec": 2, "on_screen_text": "הלינק בביו", "media": "image_1"}]
    out = render_reel(draft, tmp_path / "reel.mp4", ROOT / "assets" / "fonts" / "Heebo.ttf")
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height,pix_fmt,color_range:format=duration",
                            "-of", "default=nw=1", str(out)],
                           capture_output=True, text=True).stdout
    assert "width=1080" in probe and "height=1920" in probe
    # טווח סטנדרטי: yuvj420p (טווח מלא) לא מוצג בחלק מהנגנים - שומעים אודיו בלי תמונה
    assert "pix_fmt=yuv420p" in probe and "color_range=tv" in probe
    duration = float(probe.split("duration=")[1].split()[0])
    assert 1.9 <= duration <= 2.2


def test_render_reel_with_music_has_audio(tmp_path):
    import subprocess
    from src.content.video import render_reel
    draft = write_draft(FakeClient(response(good_data())), product(image_url=""), RATE, PROMPT, CFG)
    draft.scenes = [{"start_sec": 0, "end_sec": 2, "on_screen_text": "מכירים?", "media": "image_1"},
                    {"start_sec": 2, "end_sec": 3, "on_screen_text": "הלינק בביו", "media": "image_1"}]
    track = ROOT / "assets" / "music" / "freepd_funshine.mp3"
    out = render_reel(draft, tmp_path / "reel.mp4", ROOT / "assets" / "fonts" / "Heebo.ttf",
                      music=track, music_offset=10)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                            "stream=codec_type,codec_name:format=duration", "-of", "default=nw=1", str(out)],
                           capture_output=True, text=True).stdout
    assert "codec_type=audio" in probe and "codec_name=aac" in probe
    assert 2.9 <= float(probe.split("duration=")[1].split()[0]) <= 3.2


def test_pick_music_different_tracks_and_rotates_by_day(tmp_path):
    from src.content.video import pick_music
    for name in "abcde":
        (tmp_path / f"{name}.mp3").write_bytes(b"x")
    day = datetime(2026, 12, 12)
    today = [p.name for p in pick_music(tmp_path, 3, day)]
    assert len(set(today)) == 3
    assert today != [p.name for p in pick_music(tmp_path, 3, day + timedelta(days=1))]
    assert pick_music(tmp_path / "missing", 3, day) == []


def test_music_folder_has_tracks_and_credits():
    folder = ROOT / "assets" / "music"
    tracks = sorted(folder.glob("*.mp3"))
    assert len(tracks) == 10
    credits = (folder / "credits.txt").read_text(encoding="utf-8")
    assert "CC0 1.0" in credits and all(t.name in credits for t in tracks)


@pytest.mark.parametrize("orders,expected", [
    (15448, "15,000+ הזמנות בחודש"), (3999, "3,000+ הזמנות בחודש"), (1000, "1,000+ הזמנות בחודש"),
    (999, "900+ הזמנות בחודש"), (650, "600+ הזמנות בחודש"), (100, "100+ הזמנות בחודש"),
    (85, "85 הזמנות בחודש"), (0, "0 הזמנות בחודש"),
])
def test_orders_text_rounds_down(orders, expected):
    from src.content.text import orders_text
    assert orders_text(orders) == expected


def test_payload_uses_orders_text_only():
    from src.content.writer import product_payload
    payload = product_payload(product(), 25)
    assert payload["orders_text"] == "15,000+ הזמנות בחודש"
    assert 15448 not in payload.values()


@pytest.mark.parametrize("bad", [
    "15 אלף הזמנות בחודש", "הוזמן 15,448 פעמים", "הוזמן יותר מ-15,000 פעמים", "16,000+ הזמנות",
    "15448 הזמנות",
])
def test_validate_orders_format(bad):
    data = good_data()
    data["instagram_caption"] += " " + bad
    problems = validate(data, 25, {}, orders=15448)
    assert any(p.startswith("instagram_caption:") for p in problems), problems


def test_validate_orders_format_ok_and_on_screen():
    assert validate(good_data(), 25, {}, orders=15448) == []
    data = good_data()
    data["reel_scenes"][2]["on_screen_text"] = "15 אלף הזמנות"
    assert any(p.startswith("reel_scenes:") for p in validate(data, 25, {}, orders=15448))


def test_validate_hook_max_four_words():
    data = good_data()
    data["reel_scenes"][0]["on_screen_text"] = "מכירים את זה? 😅 כן"
    assert validate(data, 25, {}) == []  # 4 מילים, האימוג'י לא נספר
    data["reel_scenes"][0]["on_screen_text"] = "גם אתם מכירים את זה?"
    assert any("hook 5 מילים" in p for p in validate(data, 25, {}))


@pytest.mark.parametrize("text,problem", [
    ("סיר אוויר שחוסך זמן", "בישראל אומרים \"איירפרייר\""),
    ("מגהץ קיטור קטן", "מגהץ אדים"),
    ("כמו של Ninja בחצי מחיר", "Ninja"),
    ("כמו של נינג'ה בחצי מחיר", "Ninja"),
    ("ופיליפס עולה פי 3", "Philips"),
    ("רגע, לפני שאתם מגללים", "בישראל אומרים \"גוללים\""),
])
def test_validate_terms_and_brands(text, problem):
    data = good_data()
    data["instagram_caption"] += " " + text
    assert any(problem in p for p in validate(data, 25, {}, title="Sink Drain Rack"))


def test_validate_brand_hashtag_and_title_exception():
    data = good_data()
    data["instagram_hashtags"] = data["instagram_hashtags"][:-1] + ["#tefal"]
    assert any("Tefal" in p for p in validate(data, 25, {}, title="Pan"))
    assert validate(data, 25, {}, title="Tefal Compatible Pan Lid") == []
    data = good_data()
    data["instagram_caption"] += " #סיר_אוויר"
    assert any("איירפרייר" in p for p in validate(data, 25, {}))


def test_validate_no_false_brand_matches():
    data = good_data()
    data["facebook_post"] += " לבוש נקי, מבושל טוב, Bosching"  # לא מותגים
    assert validate(data, 25, {}, title="Pan") == []


def test_validate_english_term_in_parens():
    data = good_data()
    data["facebook_post"] += " מנגנון טחינה קוני (burr) "
    problems = validate(data, 25, {})
    assert any("(burr)" in p for p in problems) and any("טחינה אחידה" in p for p in problems)


def test_validate_rejects_links_in_texts():
    data = good_data()
    data["facebook_post"] += " https://s.click.aliexpress.com/e/_abc"
    assert any("אסור לינק" in p for p in validate(data, 25, {}))


def test_clean_screen_text_strips_emoji():
    from src.content.video import clean_screen_text
    assert clean_screen_text("הלינק בביו 👆") == "הלינק בביו"
    assert clean_screen_text("☕ קפה  ✨ בבית ❤️") == "קפה בבית"
    assert clean_screen_text("₪25 · 15,000+") == "₪25 · 15,000+"


@pytest.mark.parametrize("kwargs", [
    {"text": "מתקן לספוג"},
    {"text": "טקסט ארוך מאוד מאוד שצריך להישבר לכמה וכמה שורות על המסך כדי לבדוק גבולות"},
    {"text": "המקרר שלכם מבולגן? יש פתרון", "hook": True},
    {"text": "הלינק בביו", "price": "₪60"},
    {"text": "טקסט ארוך מאוד שצריך להישבר לכמה שורות לפני המחיר הגדול", "price": "₪1,250"},
])
def test_overlay_stays_inside_safe_zone(tmp_path, kwargs):
    from PIL import Image
    from src.content.video import SAFE_BOTTOM, SAFE_TOP, SAFE_X, W, render_overlay
    out = render_overlay(font_path=ROOT / "assets" / "fonts" / "Heebo.ttf", out=tmp_path / "o.png",
                         **kwargs)
    with Image.open(out) as img:
        left, top, right, bottom = img.getchannel("A").getbbox()
    assert top >= SAFE_TOP and bottom <= SAFE_BOTTOM
    assert left >= SAFE_X and right <= W - SAFE_X


def test_hook_is_bigger_and_at_top(tmp_path):
    from PIL import Image
    from src.content.video import SAFE_TOP, render_overlay
    font = ROOT / "assets" / "fonts" / "Heebo.ttf"
    boxes = {}
    for hook in (False, True):
        with Image.open(render_overlay("מכירים את זה?", font, tmp_path / f"{hook}.png", hook=hook)) as img:
            boxes[hook] = img.getchannel("A").getbbox()
    assert boxes[True][1] == SAFE_TOP                      # צמוד לראש ה-safe zone
    assert boxes[True][1] < boxes[False][1]                # מעל הטקסט הרגיל
    hook_h = boxes[True][3] - boxes[True][1]
    normal_h = boxes[False][3] - boxes[False][1]
    assert hook_h > normal_h * 1.3                         # גדול משמעותית (פי 1.5 בפונט)


def test_voiceover_scroll_verb_is_checked():
    data = good_data()
    data["voiceover"] = "רגע, לפני שאתם מגללים - " + data["voiceover"]
    assert any(p.startswith("voiceover:") and "גוללים" in p for p in validate(data, 25, {}))
    data["voiceover"] = data["voiceover"].replace("מגללים", "גוללים")
    assert not any("גוללים" in p for p in validate(data, 25, {}))
