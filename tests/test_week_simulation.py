"""סימולציית שבוע: 7 ימים רצופים מקצה לקצה, עם שעון מזויף ו-mock לכל שירות חיצוני.

מה רץ אמיתי: main.configure_bot (כל החיווט), לולאת הבוט (ApprovalBot.tick), המפקח, run_cycle
(איתור מ-MockSource + מחולל התוכן + העורך), רינדור (render_one, בלי ffmpeg), פרסום (MetaPublisher,
TikTokPublisher), תגובה->לינק, אנליסט, דוח יומי, סיכום שבועי, גיבוי, דף ביו, רינדור מראש בלילה.

מה מדומה: השעון, ו-HTTP בלבד (Graph, TikTok, טלגרם, GitHub) דרך requests.Session מזויף.
כל כתובת אחרת = כשל בטסט (אין רשת אמיתית). Claude = לקוח מזויף שעונה לפי ההודעה.

התסריט (שעון ישראל, שני 14.12 עד ראשון 20.12):
  שני    - יום רגיל במצב auto, עם רינדור מראש ורינדור לפני הסלוט
  שלישי  - /pause ב-10:00, /resume ב-18:00; ❌ ביטול לפרסום אוטומטי אחרי התזכורת
  רביעי  - הבוט "קורס" באמצע פרסום (אחרי פייסבוק, לפני אינסטגרם) ומופעל מחדש
  חמישי  - Graph API נופל 12:00-13:00 (השגיאה כוללת את הטוקן); 🔁 ב-14:00
  שישי   - Claude נופל במחזור הבוקר: אין טיוטות, המפקח מתריע
  שבת    - /mode approve לפני המחזור: רינדור לפני האישור, ✅ ו-❌ ידניים, רינדור איטי (התראה)
  ראשון  - /mode auto; סיכום שבועי

ה-invariants נבדקים בסוף (ראו test_week_simulation).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import requests

TZ = ZoneInfo("Asia/Jerusalem")
START = datetime(2026, 12, 14, 0, 0, tzinfo=TZ)   # יום שני
DAYS = 7
TICK = timedelta(minutes=10)
SLOTS = ("12:30", "17:30", "20:30")

CHAT = "4242"
META_TOKEN = "EAAGmetaSECRET0001"
PAGE_TOKEN = "EAAGpageSECRET0002"
TG_TOKEN = "777000:TGsecret0003"
ANTHROPIC_KEY = "sk-ant-SECRET0004"
TT_KEY, TT_SECRET = "ttkeySECRET0005", "ttsecretSECRET0006"
TT_REFRESH, TT_ACCESS = "rftSECRET0007", "actSECRET0008"
GH_TOKEN = "github_pat_SECRET0009"
SECRETS = (META_TOKEN, PAGE_TOKEN, TG_TOKEN, ANTHROPIC_KEY, TT_SECRET, TT_REFRESH, TT_ACCESS, GH_TOKEN)

OPTIONS = {
    "run_time": "06:00", "content_enabled": True, "publish_enabled": True, "publish_mode": "auto",
    "report_time": "21:00", "telegram_control": True,
    "telegram_bot_token": TG_TOKEN, "telegram_chat_id": CHAT, "anthropic_api_key": ANTHROPIC_KEY,
    "meta_access_token": META_TOKEN, "meta_page_id": "PAGE1", "meta_ig_user_id": "IG1",
    "comment_links_enabled": True,
    "tiktok_enabled": True, "tiktok_client_key": TT_KEY, "tiktok_client_secret": TT_SECRET,
    "tiktok_refresh_token": TT_REFRESH,
    "prerender_enabled": True, "render_alerts_enabled": True,
    "bio_enabled": True, "bio_repo": "noa/bio", "bio_github_token": GH_TOKEN, "bio_extras_enabled": True,
}


class Crash(BaseException):
    """התהליך נעצר באמצע (לא Exception - הבוט לא תופס אותו)."""


def resp(payload, status=200):
    return SimpleNamespace(status_code=status, json=lambda: payload, text=json.dumps(payload))


# ---------------------------------------------------------------- שירותים מדומים

class World:
    """כל השירותים החיצוניים. requests.Session() מחזיר את זה, וכל קריאה מנותבת לפי הכתובת."""

    def __init__(self, clock):
        self.clock = clock
        self.meta_down = False
        self.crash_after_facebook = False
        self.n = 0
        self.reels: list[dict] = []        # פרסומים בפייסבוק: {video_id, description, at}
        self.ig_posts: list[dict] = []     # פרסומים באינסטגרם
        self.tiktok_posts: list[dict] = []
        self.containers: dict[str, dict] = {}
        self.uploads: dict[str, str] = {}  # upload id -> נתיב הקובץ (לפי ה-header)
        self.github: dict[str, str] = {}
        self.github_deleted: list[str] = []
        self.tg_calls: list[tuple[str, dict]] = []
        self.tg_at: list[datetime] = []
        self.tg_updates: list[dict] = []
        self.update_id = 0
        self.fb_replies: list[str] = []
        self.ig_dms: list[str] = []
        self.requests: list[str] = []       # כל הכתובות (לבדיקת סודות ב-URL)

    def _id(self, prefix):
        self.n += 1
        return f"{prefix}{self.n}"

    # ----- requests.Session -----
    def request(self, method, url, **kw):
        self.requests.append(url)
        if url.startswith("https://api.telegram.org/"):
            return self.telegram(url, kw)
        if url.startswith(("https://graph.facebook.com/", "https://rupload.facebook.com/")):
            return self.meta(method, url, kw)
        if url.startswith(("https://open.tiktokapis.com/", "https://upload.tiktok.example/")):
            return self.tiktok(method, url, kw)
        if url.startswith("https://api.github.com/"):
            return self.gh(method, url, kw)
        raise AssertionError(f"רשת אמיתית בסימולציה: {method} {url.split('?')[0]}")

    def post(self, url, **kw):
        return self.request("POST", url, **kw)

    def get(self, url, **kw):
        return self.request("GET", url, **kw)

    def put(self, url, **kw):
        return self.request("PUT", url, **kw)

    def mount(self, *a, **kw):
        pass

    # ----- טלגרם -----
    def telegram(self, url, kw):
        method = url.rsplit("/", 1)[1]
        data = dict(kw.get("data") or {})
        self.tg_calls.append((method, data))
        self.tg_at.append(self.clock.now)
        if method == "getUpdates":
            # כמו ב-API: offset מאשר את כל מה שלפניו (הם לא יחזרו), ובלי offset - כל מה שלא אושר
            offset = int(data.get("offset") or 0)
            self.tg_updates = [u for u in self.tg_updates if u["update_id"] >= offset]
            return resp({"ok": True, "result": list(self.tg_updates)})
        self.n += 1
        return resp({"ok": True, "result": {"message_id": self.n} if method != "answerCallbackQuery" else True})

    def push(self, update: dict):
        self.update_id += 1
        self.tg_updates.append({"update_id": self.update_id, **update})

    def command(self, text):
        self.push({"message": {"chat": {"id": int(CHAT)}, "text": text}})

    def click(self, action, draft_id):
        self.push({"callback_query": {"id": f"cb{self.update_id}", "data": f"{action}:{draft_id}",
                                      "message": {"message_id": 1, "chat": {"id": int(CHAT)}}}})

    def texts(self):
        return [d.get("text", "") or d.get("caption", "") for m, d in self.tg_calls
                if m in ("sendMessage", "editMessageText", "sendVideo", "sendPhoto")]

    def sent(self):
        return [d.get("text", "") for m, d in self.tg_calls if m == "sendMessage"]

    def sent_at(self):
        return [(at, d.get("text", "")) for (m, d), at in zip(self.tg_calls, self.tg_at) if m == "sendMessage"]

    # ----- Meta Graph -----
    def meta(self, method, url, kw):
        auth = (kw.get("headers") or {}).get("Authorization", "")
        token = auth.split(" ", 1)[-1]
        if self.meta_down:
            # Graph לפעמים מחזיר את הטוקן בהודעה - צריך להיות מוסתר בכל מקום
            return resp({"error": {"type": "OAuthException", "code": 2,
                                   "message": f"Service temporarily unavailable ({token})"}}, 500)
        params = kw.get("params") or {}
        data = kw.get("data") if isinstance(kw.get("data"), dict) else {}
        if url.startswith("https://rupload.facebook.com/"):
            return resp({"success": True})
        path = url.replace("https://graph.facebook.com/", "").split("?")[0]
        path = re.sub(r"^v\d+\.\d+/", "", path)
        if method == "GET" and path == "PAGE1":
            return resp({"access_token": PAGE_TOKEN, "id": "PAGE1"})
        if method == "GET" and path == "me/permissions":
            return resp({"data": [{"permission": p, "status": "granted"} for p in
                                  ("pages_manage_posts", "instagram_content_publish",
                                   "pages_messaging", "instagram_manage_messages")]})
        if path == "PAGE1/video_reels":
            if data.get("upload_phase") == "start":
                vid = self._id("V")
                return resp({"video_id": vid, "upload_url": f"https://rupload.facebook.com/video-upload/{vid}"})
            self.reels.append({"video_id": data.get("video_id"), "description": data.get("description", ""),
                               "at": self.clock.now})
            return resp({"success": True})
        if method == "GET" and re.fullmatch(r"V\d+", path):
            if params.get("fields") == "status":
                return resp({"status": {"video_status": "ready", "publishing_phase": {"status": "complete"}}})
            return resp({"permalink_url": f"/reel/{path}", "post_id": "P" + path[1:], "id": path})
        if method == "POST" and path.endswith("/comments") and path.startswith("PAGE1_P"):
            return resp({"id": self._id("FC")})
        if method == "GET" and re.fullmatch(r"FC\d+", path):
            return resp({"permalink_url": f"https://www.facebook.com/c/{path}"})
        if path == "IG1/media":
            if self.crash_after_facebook:
                raise Crash()
            cid = self._id("CONT")
            self.containers[cid] = dict(data)
            return resp({"id": cid, "uri": f"https://rupload.facebook.com/ig-api-upload/{cid}"})
        if method == "GET" and path.startswith("CONT"):
            return resp({"status_code": "FINISHED", "status": "FINISHED", "id": path})
        if path == "IG1/media_publish":
            mid = self._id("M")
            self.ig_posts.append({"media_id": mid, "caption": self.containers[data["creation_id"]].get("caption", ""),
                                  "at": self.clock.now})
            return resp({"id": mid})
        if method == "GET" and re.fullmatch(r"M\d+", path):
            return resp({"permalink": f"https://www.instagram.com/reel/{path}/"})
        # תגובות: כל פוסט מקבל "לינק" ממשתמש אחד בכל פלטפורמה (ותגובה שלא מבקשת לינק)
        if method == "GET" and path.endswith("/comments") and path.startswith("PAGE1_P"):
            post = path.split("_", 1)[1].split("/")[0]
            return resp({"data": [{"id": f"c{post}a", "message": "לינק בבקשה", "from": {"id": f"u{post}"}},
                                  {"id": f"c{post}b", "message": "יפה!", "from": {"id": "fan"}}]})
        if method == "GET" and re.fullmatch(r"M\d+/comments", path):
            media = path.split("/")[0]
            return resp({"data": [{"id": f"i{media}", "text": "לינק", "username": "x",
                                   "from": {"id": f"iu{media}", "username": "x"}}]})
        if method == "POST" and re.fullmatch(r"c\w+/comments", path):
            self.fb_replies.append(path)
            return resp({"id": self._id("R")})
        if method == "POST" and path.endswith("/messages"):
            self.ig_dms.append(json.dumps(kw.get("json") or {}))
            return resp({"recipient_id": "x", "message_id": self._id("DM")})
        if method == "POST" and path.endswith("/replies"):
            return resp({"id": self._id("R")})
        # אנליסט
        if method == "GET" and path.endswith("/video_insights"):
            return resp({"data": [{"name": "fb_reels_total_plays", "values": [{"value": 1000 + self.n}]}]})
        if method == "GET" and path.startswith("PAGE1_P"):
            return resp({"comments": {"summary": {"total_count": 2}}, "shares": {"count": 1}})
        if method == "GET" and path.endswith("/insights"):
            return resp({"data": [{"name": n, "values": [{"value": 50}]} for n in
                                  ("views", "reach", "likes", "comments", "shares", "saved")]})
        raise AssertionError(f"Graph לא מוכר: {method} {path}")

    # ----- TikTok -----
    def tiktok(self, method, url, kw):
        if method == "PUT":
            return resp({}, 201)
        path = url.replace("https://open.tiktokapis.com", "")
        if path == "/v2/oauth/token/":
            return resp({"access_token": TT_ACCESS, "expires_in": 86400, "refresh_token": TT_REFRESH})
        if path.endswith("creator_info/query/"):
            return resp({"data": {"privacy_level_options": ["SELF_ONLY"], "creator_nickname": "noa",
                                  "max_video_post_duration_sec": 600}, "error": {"code": "ok"}})
        if path.endswith("video/init/"):
            pid = self._id("PUB")
            self.tiktok_posts.append({"publish_id": pid, "at": self.clock.now,
                                      "title": kw["json"]["post_info"]["title"]})
            return resp({"data": {"publish_id": pid, "upload_url": "https://upload.tiktok.example/u"},
                         "error": {"code": "ok"}})
        if path.endswith("status/fetch/"):
            return resp({"data": {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [7]},
                         "error": {"code": "ok"}})
        raise AssertionError(path)

    # ----- GitHub (דף הביו) -----
    def gh(self, method, url, kw):
        path = url.split("/contents/", 1)[1]
        if method == "GET":
            return resp({"sha": "s-" + path}) if path in self.github else resp({"message": "Not Found"}, 404)
        if method == "PUT":
            self.github[path] = kw["json"]["content"]
            return resp({"commit": {"sha": "abc1234"}, "content": {"html_url": "u"}}, 201)
        if method == "DELETE":
            self.github.pop(path, None)
            self.github_deleted.append(path)
            return resp({}, 200)
        raise AssertionError(method)


class FakeClaude:
    """כותבת (נועה) ועורך: התשובה נבנית מנתוני המוצר שבהודעה, כך שהיא עוברת את בדיקות הכללים."""

    def __init__(self):
        self.down = False
        self.calls = 0
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))
        self.messages = self.beta.messages

    def create(self, **kw):
        from tests.test_content import good_data, response
        from tests.test_editor import verdict
        self.calls += 1
        if self.down:
            raise RuntimeError("Claude API: overloaded (529)")
        system = json.dumps(kw.get("system"), ensure_ascii=False)
        if "העורך השיווקי" in system:
            return verdict(8)
        message = kw["messages"][0]["content"]
        message = message if isinstance(message, str) else json.dumps(message, ensure_ascii=False)
        payload = json.loads(message.split("\n", 1)[1].split("\n\n", 1)[0])
        price = int(re.sub(r"\D", "", payload["price_text"]))
        return response(good_data(price=price, orders=payload["orders_text"]))


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


# ---------------------------------------------------------------- הסימולציה

class Simulation:
    def __init__(self, tmp_path: Path, monkeypatch):
        import main
        from src.content import runner, video
        from src.core import settings as core_settings
        from src.core.pipeline import run_pipeline
        from src.sources.mock import MockSource
        from tests.test_content import BOI_OK

        self.tmp = tmp_path
        self.out = tmp_path / "output"
        self.out.mkdir()
        self.db = self.out / "affiliate_finder.db"
        self.clock = Clock(START)
        self.world = World(self.clock)
        self.claude = FakeClaude()
        self.options = dict(OPTIONS)
        self.slow_render = False
        self.main = main

        for name in ("META_ACCESS_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "NOA_ANTHROPIC_KEY",
                     "PUBLISH_MODE", "TELEGRAM_CONTROL", "BIO_GITHUB_TOKEN", "ELEVENLABS_API_KEY",
                     "TIKTOK_CLIENT_KEY", "TIKTOK_CLIENT_SECRET", "TIKTOK_REFRESH_TOKEN",
                     "ALIEXPRESS_APP_KEY", "ALIEXPRESS_APP_SECRET", "ALIEXPRESS_TRACKING_ID", "FAL_KEY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("AF_SECRETS_DIR", str(tmp_path / "secrets"))
        monkeypatch.chdir(Path(__file__).resolve().parent.parent)   # settings.yaml, prompts, seasons.yaml

        # רשת: כל requests.Session() / requests.get / post -> World
        world = self.world
        monkeypatch.setattr(requests, "Session", lambda: world)
        monkeypatch.setattr(requests, "get", world.get)
        monkeypatch.setattr(requests, "post", world.post)
        monkeypatch.setattr(requests, "request", world.request)

        # options של ה-add-on (וערכים מטלגרם מעליהם, כמו ב-load_ha_options האמיתי)
        def load_options(*_a, **_k):
            return {**self.options, **core_settings.runtime_overrides()}
        monkeypatch.setattr(core_settings, "load_ha_options", load_options)
        monkeypatch.setattr(main, "load_ha_options", load_options)
        monkeypatch.setattr("src.publish.queue.local_now", lambda tz: self.clock.now)
        monkeypatch.setattr("time.sleep", lambda s: None)
        # ההשהיה בין תשובות (sleep כברירת מחדל של הפרמטר - נקבע בזמן ה-import)
        monkeypatch.setattr("src.engage.comment_links.CommentResponder._pause", lambda self: None)
        clock = self.clock

        class SimDatetime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.now.astimezone(tz) if tz else clock.now.astimezone().replace(tzinfo=None)
        monkeypatch.setattr("src.core.pipeline.datetime", SimDatetime)

        # ffmpeg: render_reel מדומה (render_one אמיתי, עם מדידה והתראות)
        self.renders: list[tuple[datetime, str]] = []

        def fake_render_reel(draft, out, *a, timings=None, **kw):
            self.renders.append((self.clock.now, draft.product.id))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"\x00" * 4096)
            if timings is not None:
                timings.update({"media": 3.0, "scenes": 40.0, "final": 12.0,
                                "total": 700.0 if self.slow_render else 55.0})
            return out
        monkeypatch.setattr(video, "render_reel", fake_render_reel)

        # מחולל התוכן: אותו run_content, עם Claude מזויף, שער דולר מדומה והשעון של הסימולציה
        original = runner.run_content

        def run_content(products, config, db_path, output_dir, credentials, send=True, **kw):
            kw.update(now=self.clock.now, client=self.claude, fx_session=BOI_OK)
            return original(products, config, db_path, output_dir, credentials, send=send, **kw)
        monkeypatch.setattr(runner, "run_content", run_content)

        self.config = main.load_config("settings.yaml")
        self.config["output"] = {"dir": str(self.out)}
        self.config.setdefault("voice", {})["enabled"] = False
        self.config["content"]["music_dir"] = ""
        self.config["sources"] = {"mock": {"enabled": True}}
        main.prepare_accounts(self.config, self.db)
        core_settings.register_overrides(self.db)
        self.job = lambda: run_pipeline({"mock": MockSource()}, self.config, self.out, 50)
        self.supervisor = None
        self.bot = None
        self.restarts = 0
        self.pauses: list[tuple[datetime, datetime | None]] = []
        self.logs: list[str] = []
        self.cancelled: set[int] = set()
        self.skipped: set[int] = set()
        self.manual: list[datetime] = []    # רגעים שבהם נלחץ "פרסם עכשיו" / 🔁 (מותר מחוץ לסלוט)
        self.crashed_id = None

    # ----- הפעלה / הפעלה מחדש -----
    def start_bot(self):
        from src.delivery.approval_bot import ApprovalBot
        from src.delivery.telegram import TelegramSender
        from src.supervisor.watchdog import Supervisor, drafts_deadline_for, settings as sup_settings
        main = self.main
        settings = main.bot_settings(self.config)
        sender = TelegramSender(TG_TOKEN, CHAT)
        bot = ApprovalBot(sender, self.db, settings, now_fn=self.clock)
        main.configure_bot(bot, self.config, self.db)
        bot.control = main.build_control(bot, self.config, self.db, cycle=None)
        bot.control.background = False
        bot.offset = None
        bot.startup()
        self.bot = bot
        # המפקח: thread משלו ב-add-on; כאן - סבב כל 10 דקות של השעון
        cfg = sup_settings(self.config)
        cfg["drafts_deadline"] = drafts_deadline_for(str(cfg["drafts_deadline"]), "06:00")
        sup_sender = TelegramSender(TG_TOKEN, CHAT)
        from src.publish.meta import build_publisher
        self.supervisor = Supervisor(self.db, sup_sender.send_text, cfg,
                                     publisher=build_publisher(settings))
        self.supervisor.content_on = main.content_on

    def restart(self):
        """הבוט נעצר (בלי ניקוי) ועולה מחדש: כל מה שבזיכרון נעלם."""
        self.restarts += 1
        self.bot = None
        self.start_bot()

    # ----- סבב -----
    def join_background(self):
        for thread in threading.enumerate():
            if thread.name in ("prerender", "render-before-publish") and thread is not threading.current_thread():
                thread.join(timeout=30)
                assert not thread.is_alive(), "רינדור ברקע לא הסתיים"

    def tick(self):
        now = self.clock.now
        if now.hour == 6 and now.minute == 0:
            self.main.run_cycle(self.job, self.config, self.db, self.out)
        try:
            self.bot.tick()
        finally:
            self.join_background()
        self.join_background()
        self.supervisor.run(now)

    def drafts(self):
        with sqlite3.connect(self.db) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute("SELECT * FROM drafts ORDER BY id")]

    def status(self, draft_id):
        return next(d for d in self.drafts() if d["id"] == draft_id)["status"]

    def find(self, status, auto=None):
        return [d for d in self.drafts() if d["status"] == status and (auto is None or bool(d["auto"]) == auto)]

    # ----- התסריט -----
    def at(self, day, hhmm):
        h, m = (int(x) for x in hhmm.split(":"))
        return START + timedelta(days=day, hours=h, minutes=m)

    def run(self):
        self.start_bot()
        end = START + timedelta(days=DAYS)
        script = {
            self.at(1, "10:00"): self.pause,
            self.at(1, "18:00"): self.resume,
            self.at(1, "19:40"): self.cancel_after_reminder,
            self.at(2, "12:20"): lambda: self.world.command("/status"),
            self.at(2, "13:00"): self.retry_crashed,
            self.at(3, "12:00"): self.meta_outage,
            self.at(3, "13:00"): self.meta_back,
            self.at(3, "14:00"): self.retry_failed,
            self.at(4, "05:50"): self.claude_down,
            self.at(4, "07:00"): self.claude_back,
            self.at(5, "05:00"): lambda: self.world.command("/mode approve"),
            self.at(5, "05:50"): self.slow_on,
            self.at(5, "07:00"): self.approve_some,
            self.at(5, "08:00"): self.slow_off,
            self.at(5, "09:00"): self.publish_now_one,
            self.at(6, "05:00"): lambda: self.world.command("/mode auto"),
        }
        while self.clock.now < end:
            action = script.get(self.clock.now)
            if action:
                action()
            if self.clock.now in (self.at(2, "12:30"),):
                self.tick_with_crash()
            else:
                self.tick()
            self.clock.now += TICK

    def pause(self):
        self.world.command("/pause")
        self.pauses.append((self.clock.now, None))

    def resume(self):
        self.world.command("/resume")
        start, _ = self.pauses[-1]
        # /resume נקלט בסבב הזה; עד אז מושהה
        self.pauses[-1] = (start, self.clock.now + TICK)

    def cancel_after_reminder(self):
        reminded = [d for d in self.find("queued", auto=True) if d["reminder_sent_at"]]
        assert reminded, "אמורה להיות תזכורת לפני הפרסום האוטומטי של 20:30"
        self.cancelled.add(reminded[0]["id"])
        self.world.click("cancel", reminded[0]["id"])

    def tick_with_crash(self):
        due = [d for d in self.find("queued") if datetime.fromisoformat(d["scheduled_for"]) <= self.clock.now]
        assert due, "אמורה להיות טיוטה לפרסום ב-12:30 ביום רביעי"
        self.world.crash_after_facebook = True
        with pytest.raises(Crash):
            self.bot.tick()
        self.world.crash_after_facebook = False
        self.join_background()
        self.crashed_id = next(d["id"] for d in self.drafts() if d["status"] == "publishing")
        self.restart()
        self.supervisor.run(self.clock.now)

    def retry_crashed(self):
        """מה שמשתמש יעשה אחרי "הפרסום נקטע": 🔁 על מה שמוצע לו."""
        d = by_id = {x["id"]: x for x in self.drafts()}[self.crashed_id]
        action = "retry" if d["status"] == "failed" else "retryig"
        self.world.click(action, self.crashed_id)
        self.manual.append(self.clock.now)

    def meta_outage(self):
        self.world.meta_down = True

    def meta_back(self):
        self.world.meta_down = False

    def retry_failed(self):
        failed = [d for d in self.find("failed") if d["id"] != self.crashed_id]
        assert failed, "אמורה להיות טיוטה שנכשלה בזמן הנפילה של Graph"
        for d in failed:
            self.world.click("retry", d["id"])
            self.manual.append(self.clock.now)

    def claude_down(self):
        self.claude.down = True

    def claude_back(self):
        self.claude.down = False

    def slow_on(self):
        self.slow_render = True

    def slow_off(self):
        self.slow_render = False

    def approve_some(self):
        pending = [d for d in self.find("pending") if d["created_at"].startswith(self.clock.now.date().isoformat())]
        assert len(pending) >= 2, f"במצב approve הטיוטות של הבוקר מחכות לאישור ({len(pending)})"
        for d in pending[:-1]:
            assert d["video_path"], "ב-approve הריל מרונדר לפני האישור"
            self.world.click("pub", d["id"])
        self.skipped.add(pending[-1]["id"])
        self.world.click("skip", pending[-1]["id"])

    def publish_now_one(self):
        queued = self.find("queued")
        assert queued
        self.world.click("now", queued[0]["id"])
        self.manual.append(self.clock.now)


# ---------------------------------------------------------------- הטסט

def _all_db_text(db: Path) -> str:
    with sqlite3.connect(db) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return "\n".join(json.dumps(list(map(list, conn.execute(f"SELECT * FROM {t}"))), ensure_ascii=False,
                                    default=str) for t in tables)


@pytest.fixture
def simulation(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.DEBUG)
    sim = Simulation(tmp_path, monkeypatch)
    sim.run()
    formatter = logging.Formatter("%(name)s %(levelname)s %(message)s")
    sim.logs = [formatter.format(r) for r in caplog.records]
    return sim


def test_week_simulation(simulation):
    sim = simulation
    world = sim.world
    drafts = sim.drafts()
    by_id = {d["id"]: d for d in drafts}

    # ---- התסריט באמת רץ ----
    assert len(drafts) >= 15, f"נוצרו רק {len(drafts)} טיוטות"
    published = [d for d in drafts if d["fb_video_id"] or d["ig_media_id"]]
    assert len(published) >= 10
    assert world.fb_replies and world.ig_dms, "תגובה->לינק לא רץ"
    assert world.tiktok_posts, "TikTok לא רץ"
    assert any(p.startswith("p/") for p in world.github), "דף הביו לא נדחף"
    assert sim.restarts == 1
    backups = sorted((sim.out / "backups").glob("*.db"))
    assert len(backups) >= 7, f"גיבוי יומי: {len(backups)}"

    # ---- אין פרסום כפול ----
    descriptions = [r["description"] for r in world.reels]
    reel_owner = {}
    for d in drafts:
        data = json.loads(d["data"] or "{}")
        reel_owner.setdefault(data.get("facebook_post"), []).append(d["id"])
    for d in published:
        assert d["status"] == "published"
    fb_ids = [d["fb_video_id"] for d in drafts if d["fb_video_id"]]
    ig_ids = [d["ig_media_id"] for d in drafts if d["ig_media_id"]]
    assert len(fb_ids) == len(set(fb_ids)) and len(ig_ids) == len(set(ig_ids))
    # כל פרסום בפועל ב-Graph שייך לטיוטה אחת, ולא יותר ממספר הטיוטות עם אותו טקסט
    from collections import Counter
    for text, count in Counter(descriptions).items():
        assert count <= len(reel_owner.get(text, [])), f"ריל פורסם {count} פעמים"
    assert len(world.ig_posts) == len(ig_ids)
    assert len(world.reels) == len(fb_ids), "ריל בפייסבוק שלא נרשם ב-DB (או פורסם פעמיים)"
    crashed = by_id[sim.crashed_id]
    assert crashed["fb_video_id"] and crashed["ig_media_id"], "אחרי הקריסה: פייסבוק נשמר, ו-🔁 השלים רק אינסטגרם"
    tiktok_drafts = [d for d in drafts if d["tt_status"]]
    assert len(world.tiktok_posts) == len(tiktok_drafts)

    # ---- אין פרסום ב-pause ----
    events = [r["at"] for r in world.reels] + [p["at"] for p in world.ig_posts] + \
             [p["at"] for p in world.tiktok_posts]
    for start, end in sim.pauses:
        assert end, "/resume לא נקלט"
        during = [at for at in events if start < at < end]
        assert not during, f"פרסום בזמן השהיה: {during}"

    # ---- לא מתפרסם מה שבוטל / דולג ----
    assert sim.cancelled and sim.skipped
    for draft_id in sim.cancelled | sim.skipped:
        d = by_id[draft_id]
        assert not (d["fb_video_id"] or d["ig_media_id"] or d["tt_status"]), f"טיוטה {draft_id} בוטלה ופורסמה"
        assert d["status"] in ("pending", "expired", "skipped")

    # ---- כל דוח נשלח פעם אחת ביום ----
    sent = world.sent()
    reports = [t for t in sent if t.startswith("📊 <b>דוח יומי</b>")]
    days = [re.search(r"\d\d\.\d\d\.\d{4}", t).group(0) for t in reports]
    assert len(days) == DAYS and len(set(days)) == DAYS, days
    weekly = [t for t in sent if t.startswith("🧠 <b>סיכום שבועי")]
    assert len(weekly) == 1
    # התראת המפקח "אין טיוטות": רק ביום שבו Claude נפל, ולכל היותר פעם ב-repeat_hours (6)
    no_drafts = [at for at, t in world.sent_at() if "מפקח" in t and "לא נוצרו טיוטות" in t]
    assert no_drafts and {at.date() for at in no_drafts} == {sim.at(4, "00:00").date()}, no_drafts
    assert all(b - a >= timedelta(hours=6) for a, b in zip(no_drafts, no_drafts[1:]))

    # ---- אין חריגה מסלוטים ----
    slot_times = {tuple(int(x) for x in s.split(":")) for s in SLOTS}
    per_slot = Counter()
    for d in published:
        at = datetime.fromisoformat(d["published_at"])
        manual = any(abs((at - m).total_seconds()) <= TICK.total_seconds() for m in sim.manual)
        if manual:
            continue
        assert (at.hour, at.minute) in slot_times, f"טיוטה {d['id']} פורסמה מחוץ לסלוט: {at}"
        per_slot[(at.date(), at.hour, at.minute)] += 1
    assert per_slot and max(per_slot.values()) == 1, per_slot
    # גם בתור: לא שתי טיוטות באותו סלוט
    taken = Counter(d["scheduled_for"] for d in drafts if d["status"] in ("queued", "publishing", "published")
                    and d["scheduled_for"])
    assert max(taken.values()) == 1, taken

    # ---- אין סודות בלוגים, ב-DB (כולל גיבויים) ובהודעות טלגרם ----
    haystacks = {"לוג": "\n".join(sim.logs), "DB": _all_db_text(sim.db),
                 "טלגרם": "\n".join(json.dumps(d, ensure_ascii=False) for _, d in world.tg_calls)}
    for backup in backups:
        haystacks[f"גיבוי {backup.name}"] = _all_db_text(backup)
    for name, text in haystacks.items():
        for secret in SECRETS:
            assert secret not in text, f"סוד ב{name}"
    # וגם לא ב-URL, חוץ מהטוקן של טלגרם שה-API מחייב בנתיב
    for url in world.requests:
        for secret in SECRETS:
            if secret != TG_TOKEN:
                assert secret not in url

    # ---- update מטלגרם מטופל פעם אחת, גם אחרי הפעלה מחדש ----
    statuses = [t for t in sent if t.startswith("ℹ️ <b>מצב פרסום</b>")]
    assert len(statuses) == 1, f"/status טופל {len(statuses)} פעמים"
    answers = [d["callback_query_id"] for m, d in world.tg_calls if m == "answerCallbackQuery"]
    assert len(answers) == len(set(answers)), "לחיצה טופלה פעמיים"

    # ---- רינדור: בלילה (02:00-05:00) ולפני הסלוט, אף פעם לא פעמיים לאותה טיוטה ----
    night = [pid for at, pid in sim.renders if 2 <= at.hour < 5]
    assert night, "רינדור מראש בלילה לא רץ"
    assert len(sim.renders) == len({pid for _, pid in sim.renders}), sim.renders
    for d in published:
        assert d["video_path"]

    # ---- ההתנהגויות של התסריט ----
    texts = "\n".join(sent)
    assert "הפרסום מושהה" in texts and "הפרסום חודש" in texts
    assert "רינדור איטי" in texts                    # שבת: רינדור של יותר מ-10 דקות
    assert "הפרסום נכשל" in texts and "Service temporarily unavailable (***)" in texts
    assert "בדיקת הטוקן של Meta נכשלה" in texts and "הטוקן של Meta לא תקין" not in texts
