"""דפים משפטיים: מדיניות פרטיות ותנאי שימוש, בעברית ובאנגלית.

דפים סטטיים באותו עיצוב של דף הלינק בביו, שנדחפים לאותו repo (GitHub Pages) לצד index.html:
  privacy.html / privacy-en.html / terms.html / terms-en.html
Meta ו-TikTok דורשות כתובת למדיניות פרטיות ולתנאי שימוש כדי לאשר את האפליקציות.

התוכן נבנה מההגדרות ומשקף את מה שהקוד באמת שומר:
  - תגובה->לינק: מזהה המשתמש בפלטפורמה, מזהה התגובה, הפוסט, זמן ומצב התשובה.
    תוכן התגובה נקרא רק כדי לזהות מילת מפתח, ולא נשמר. נמחק אחרי retention_days.
  - בלי עוגיות, בלי אנליטיקס ובלי טפסים בדפים עצמם.
כבוי כברירת מחדל (bio.legal.enabled).
"""

from __future__ import annotations

import html
import logging

log = logging.getLogger(__name__)

LEGAL_DEFAULTS = {
    "enabled": False,
    "operator_name": "",        # שם המפעיל / העסק (חובה ל-Meta)
    "contact_email": "",        # כתובת לפניות ולבקשות מחיקה (חובה ל-Meta)
    "effective_date": "",       # תאריך תחילת התוקף, למשל 15.12.2026
    "deletion_days": 30,        # תוך כמה ימים מטפלים בבקשת מחיקה
}

PAGES = {
    "privacy.html": ("privacy", "he"),
    "privacy-en.html": ("privacy", "en"),
    "terms.html": ("terms", "he"),
    "terms-en.html": ("terms", "en"),
}

EXTRA_CSS = """
.doc{background:#fff;border-radius:18px;box-shadow:0 3px 12px rgba(80,40,20,.10);padding:20px 18px;
line-height:1.7;font-size:15px}
.doc h2{font-size:18px;font-weight:800;margin:18px 0 6px;color:#a8380b}
.doc h2:first-child{margin-top:0}
.doc p,.doc li{margin-bottom:6px}
.doc ul{padding-inline-start:20px}
.lang{text-align:center;margin-bottom:14px;font-size:14px}
.lang a,footer a{color:#a8380b}
a:focus-visible{outline:3px solid #1b4fd8;outline-offset:2px;border-radius:6px}
""".strip()


# אתר הקטלוג (bio.catalog): מה שהאתר באמת עושה בדפדפן - מועדפים ב-localStorage, חיפוש מקומי, בלי עוגיות מעקב
CATALOG_HE = [
    "אתר הקטלוג (Shopping time) והדפים המשפטיים הם דפים סטטיים: בלי עוגיות מעקב, בלי כלי מדידה ובלי טפסים.",
    ("list", ["מועדפים: כשמסמנים מוצר ב-❤️, רשימת המוצרים שסימנת נשמרת ב-localStorage בדפדפן שלך בלבד. "
              "היא לא נשלחת אלינו ולא לאף אחד אחר, ואפשר למחוק אותה בכל רגע: מבטלים את הסימון, "
              "או מוחקים את נתוני האתר בהגדרות הדפדפן.",
              "חיפוש וסינון: רצים בדפדפן שלך. מה שמקלידים בחיפוש לא נשלח לשום שרת ולא נשמר.",
              "תמונות וסרטונים של מוצרים נטענים משרתי החנות (למשל AliExpress), שעשויה לרשום את כתובת ה-IP "
              "לפי מדיניות הפרטיות שלה. הכפתורים לערוצי הטלגרם והוואטסאפ מעבירים לאפליקציות האלה."]),
    "האתר מתארח ב-GitHub Pages, שעשוי לרשום כתובות IP לפי מדיניות הפרטיות של GitHub. "
    "לחיצה על \"לקנייה\" מעבירה לאתר החנות, שחלה עליו מדיניות הפרטיות שלו.",
]
CATALOG_EN = [
    "The catalog site (Shopping time) and these legal pages are static: no tracking cookies, no analytics, no forms.",
    ("list", ["Favorites: when you tap ❤️ on a product, the list of products you marked is stored in your "
              "browser's localStorage only. It is never sent to us or to anyone else, and you can delete it at any "
              "time by un-marking the products or clearing the site data in your browser settings.",
              "Search and filters run in your browser. What you type in the search box is not sent to any server "
              "and is not stored.",
              "Product images and videos load from the store's servers (for example AliExpress), which may log your "
              "IP address under its own privacy policy. The Telegram and WhatsApp channel buttons take you to "
              "those apps."]),
    "The site is hosted on GitHub Pages, which may log IP addresses under GitHub's privacy statement. "
    "Tapping \"Buy\" takes you to the store, whose own privacy policy applies.",
]


# סוכן המעורבות (engagement): מוצג רק כשהסוכן דלוק. משקף את src/engage/engagement.py:
# תוכן התגובה ושם המשתמש נשמרים עד scrub_days אחרי סיום הטיפול; מזהים, סיווג ותשובה עד retention_days
ENGAGEMENT_TITLE = {"he": "סוכן המעורבות", "en": "Engagement assistant"}
NOT_STORED = {"he": "לא נשמרים: תוכן התגובה, שם המשתמש, תמונת הפרופיל ותוכן ההודעות הפרטיות.",
              "en": "Not stored: the comment text, your username, your profile picture or the content of "
                    "private messages."}
NOT_STORED_ENGAGEMENT = {
    "he": "לא נשמרים: תמונת הפרופיל ותוכן ההודעות הפרטיות. תוכן התגובה ושם המשתמש נשמרים זמנית בלבד - "
          "ראו \"סוכן המעורבות\".",
    "en": "Not stored: your profile picture or the content of private messages. The comment text and your "
          "username are kept only temporarily - see \"Engagement assistant\".",
}


def _engagement_section(lang: str, scrub_days: int, retention_days: int) -> list:
    if lang == "he":
        return [
            "כשמגיבים על פוסט שלנו בפייסבוק או באינסטגרם, המערכת קוראת את התגובה ומסווגת אותה (למשל בקשת לינק, "
            "שאלה, מחמאה או ספאם) כדי לעשות לייק, להחליט אם לענות ולנסח תשובה קצרה בקול של נועה. "
            "הסיווג והניסוח נעשים בעזרת מודל בינה מלאכותית של Anthropic (Claude), שמקבל את תוכן התגובה "
            "ונתוני המוצר בלבד, רק לצורך הזה. תשובות לתלונות, לשאלות בלי נתון ולתוכן חשוד נבדקות על ידי אדם "
            "לפני שליחה.",
            ("list", [f"תוכן התגובה ושם המשתמש שמוצג בפלטפורמה נשמרים רק כדי לטפל בתגובה, ונמחקים אוטומטית "
                      f"{scrub_days} ימים אחרי שהטיפול הסתיים (תשובה, דילוג או הסתרה).",
                      f"מזהה המשתמש, מזהה התגובה, הסיווג והתשובה שנשלחה נשמרים עד {retention_days} ימים, "
                      "כדי לא לענות פעמיים לאותו אדם באותו פוסט.",
                      "תגובות שמסווגות כספאם או כתוכן פוגעני עשויות להיות מוסתרות בפלטפורמה.",
                      "אפשר לבקש מחיקה מוקדמת של הכול, לפי הסעיף \"בקשת מחיקה\"."]),
        ]
    return [
        "When you comment on one of our Facebook or Instagram posts, our system reads the comment and classifies it "
        "(for example a link request, a question, praise or spam) to like it, decide whether to reply and draft a "
        "short reply in Noa's voice. Classification and drafting use an AI model by Anthropic (Claude), which "
        "receives only the comment text and the product data, for this purpose only. Replies to complaints, "
        "questions without data and suspicious content are reviewed by a person before they are sent.",
        ("list", [f"The comment text and the username shown on the platform are kept only to handle the comment, "
                  f"and are deleted automatically {scrub_days} days after handling ends (reply, skip or hide).",
                  f"Your user ID, the comment ID, the category and the reply we sent are kept for up to "
                  f"{retention_days} days, so we never reply twice to the same person on the same post.",
                  "Comments classified as spam or abusive may be hidden on the platform.",
                  "You can ask for earlier deletion of everything, as described under \"Deletion requests\"."]),
    ]


def _with_engagement(sections: list, lang: str, eng: dict) -> list:
    """מדיניות הפרטיות כשסוכן המעורבות דלוק: "לא נשמרים" מתעדכן, וסעיף הסוכן נכנס אחרי "אילו נתונים"."""
    out = []
    for heading, paras in sections:
        paras = [("list", [NOT_STORED_ENGAGEMENT[lang] if item == NOT_STORED[lang] else item for item in p[1]])
                 if isinstance(p, tuple) else p for p in paras]
        out.append((heading, paras))
    scrub = int(eng.get("scrub_days") or 14)
    keep = int(eng.get("retention_days") or 90)
    out.insert(2, (ENGAGEMENT_TITLE[lang], _engagement_section(lang, scrub, keep)))
    return out


def legal_settings(bio_cfg: dict) -> dict:
    return {**LEGAL_DEFAULTS, **(bio_cfg.get("legal") or {})}


def missing_fields(cfg: dict) -> list[str]:
    """שדות חובה שחסרים (בלעדיהם הדף לא יעבור App Review)."""
    return [k for k in ("operator_name", "contact_email", "effective_date") if not str(cfg.get(k) or "").strip()]


def _sections(kind: str, lang: str, cfg: dict, retention_days: int) -> tuple[str, list]:
    """(כותרת, [(כותרת סעיף, [פסקאות או ("list", [פריטים])])])"""
    op = cfg.get("operator_name") or ("מפעיל הדף" if lang == "he" else "the page operator")
    mail = cfg.get("contact_email") or ""
    contact = mail or ("כתובת הקשר בפרופיל" if lang == "he" else "the contact address in our profile")
    days = int(cfg.get("deletion_days") or 30)
    persona = cfg.get("persona") or "נועה מהמטבח"
    if kind == "privacy" and lang == "he":
        return "מדיניות פרטיות", [
            ("מי אנחנו", [f"הדף והחשבונות של \"{persona}\" ברשתות מופעלים על ידי {op}. "
                          f"לכל שאלה או בקשה: {contact}."]),
            ("אילו נתונים נאספים", [
                "כשמגיבים על פוסט שלנו בפייסבוק או באינסטגרם עם מילה כמו \"לינק\", המערכת שולחת את הלינק למוצר. "
                "לשם כך היא קוראת את תוכן התגובה דרך ה-API של Meta, רק כדי לזהות את מילת המפתח.",
                ("list", ["נשמרים: מזהה המשתמש בפלטפורמה (מספר שהפלטפורמה מקצה, לא שם ולא תמונה), "
                          "מזהה התגובה, הפוסט שעליו הגבת, מועד התשובה והאם נשלחה.",
                          NOT_STORED["he"],
                          "סטטיסטיקה מצטברת על הפוסטים (חשיפות, צפיות, תגובות) - מספרים בלבד, בלי פרטים אישיים.",
                          "נתוני הזמנות מתוכנית השותפים (סכום, מוצר, סטטוס) - בלי פרטי הקונה."])]),
            ("למה", ["כדי לשלוח לך את הלינק שביקשת, ולא לשלוח אותו פעמיים. "
                     "הנתונים לא נמכרים, לא משמשים לפרסום ממוקד ולא מועברים לאחרים."]),
            ("כמה זמן נשמרים", [f"רשומות התשובות לתגובות נמחקות אוטומטית אחרי {retention_days} ימים."]),
            ("בקשת מחיקה", [f"אפשר לבקש מחיקה של כל מידע שקשור אליך: שולחים ל-{contact} את שם המשתמש "
                            "ואת הקישור לתגובה. נמחק את הרשומות תוך "
                            f"{days} ימים ונאשר במייל. מחיקת התגובה עצמה נעשית בפלטפורמה."]),
            ("הדפים האלה", CATALOG_HE if cfg.get("catalog") else [
                "דף הלינק בביו והדפים המשפטיים הם דפים סטטיים: בלי עוגיות, בלי כלי מדידה ובלי טפסים. "
                "הם מתארחים ב-GitHub Pages, שעשוי לרשום כתובות IP לפי מדיניות הפרטיות של GitHub. "
                "לחיצה על \"לקנייה\" מעבירה לאתר החנות (למשל AliExpress), שחלה עליו מדיניות הפרטיות שלו."]),
            ("קישורי שותפים", ["הקישורים לחנויות הם קישורי שותפים: על קנייה דרכם אנחנו עשויים לקבל עמלה, "
                               "בלי עלות נוספת לך. כל פוסט מסומן #פרסומת."]),
            ("דמות AI", [f"{persona} היא דמות שנוצרה בבינה מלאכותית. הטקסטים, הקול והדמות בסרטונים "
                         "נוצרים בעזרת כלי AI ונבדקים לפני פרסום."]),
        ]
    if kind == "privacy":
        return "Privacy Policy", [
            ("Who we are", [f"The \"{persona}\" page and social accounts are operated by {op}. "
                            f"Questions or requests: {contact}."]),
            ("What we collect", [
                "When you comment on one of our Facebook or Instagram posts with a word like \"link\", our system "
                "replies with the product link. To do that it reads the comment text through Meta's API, only to "
                "detect the keyword.",
                ("list", ["Stored: your platform user ID (a number assigned by the platform, not your name or "
                          "photo), the comment ID, the post you commented on, the reply time and whether it was sent.",
                          NOT_STORED["en"],
                          "Aggregate post statistics (reach, views, comments) - numbers only, no personal details.",
                          "Affiliate order data (amount, product, status) - without any buyer details."])]),
            ("Why", ["To send you the link you asked for, and to avoid sending it twice. The data is not sold, "
                     "not used for targeted advertising and not shared with third parties."]),
            ("Retention", [f"Comment-reply records are deleted automatically after {retention_days} days."]),
            ("Deletion requests", [f"You can ask us to delete any data related to you: email {contact} with "
                                   "your username and a link to the comment. We will delete the records within "
                                   f"{days} days and confirm by email. Deleting the comment itself is done on the "
                                   "platform."]),
            ("These pages", CATALOG_EN if cfg.get("catalog") else [
                "The link-in-bio page and these legal pages are static: no cookies, no analytics, no "
                "forms. They are hosted on GitHub Pages, which may log IP addresses under GitHub's "
                "privacy statement. Tapping \"Buy\" takes you to the store (for example AliExpress), "
                "whose own privacy policy applies."]),
            ("Affiliate links", ["Store links are affiliate links: we may earn a commission on purchases made "
                                 "through them, at no extra cost to you. Every post is marked #ad."]),
            ("AI persona", [f"{persona} is an AI-generated character. Texts, voice and the character in videos "
                            "are created with AI tools and reviewed before publishing."]),
        ]
    if lang == "he":
        return "תנאי שימוש", [
            ("כללי", [f"השימוש בדף ובחשבונות של \"{persona}\" ({op}) כפוף לתנאים האלה. "
                      "התוכן נועד להמלצה ולמידע כללי בלבד."]),
            ("מוצרים ומחירים", ["אנחנו לא מוכרים מוצרים. הרכישה נעשית ישירות מול החנות, לפי התנאים שלה "
                                "(משלוח, אחריות, החזרות). המחירים בש\"ח משוערים ועשויים להשתנות."]),
            ("קישורי שותפים", ["חלק מהקישורים הם קישורי שותפים, ואנחנו עשויים לקבל עמלה על קנייה דרכם, "
                               "בלי עלות נוספת לך. התוכן מסומן #פרסומת."]),
            ("דמות AI", [f"{persona} היא דמות AI. התוכן נוצר בעזרת בינה מלאכותית ונבדק לפני פרסום, "
                         "אבל ייתכנו טעויות. לפני קנייה כדאי לבדוק את פרטי המוצר בחנות."]),
            ("תגובה ולינק", ["מי שמגיב על פוסט עם מילת מפתח מקבל את הלינק בתגובה או בהודעה פרטית. "
                             "פרטי הנתונים בעמוד מדיניות הפרטיות."]),
            ("אחריות", ["התוכן ניתן כמו שהוא (AS IS). איננו אחראים לנזק שנגרם משימוש במוצרים או מרכישה בחנות."]),
            ("שינויים ויצירת קשר", [f"התנאים עשויים להתעדכן, והתאריך בראש הדף משתנה בהתאם. פניות: {contact}. "
                                    "על התנאים חל הדין הישראלי."]),
        ]
    return "Terms of Use", [
        ("General", [f"Use of the \"{persona}\" page and accounts ({op}) is subject to these terms. "
                     "The content is for general information and recommendations only."]),
        ("Products and prices", ["We do not sell products. Purchases are made directly with the store under its "
                                 "own terms (shipping, warranty, returns). Prices in ILS are estimates and may change."]),
        ("Affiliate links", ["Some links are affiliate links, and we may earn a commission on purchases made "
                             "through them at no extra cost to you. Such content is marked #ad."]),
        ("AI persona", [f"{persona} is an AI character. Content is created with AI and reviewed before publishing, "
                        "but mistakes are possible. Check the product details in the store before buying."]),
        ("Comment for a link", ["If you comment on a post with a keyword, you get the link as a reply or a private "
                                "message. See the Privacy Policy for the data involved."]),
        ("Liability", ["Content is provided as is. We are not liable for damage arising from use of the products "
                       "or from purchases made in a store."]),
        ("Changes and contact", [f"These terms may be updated; the date at the top changes accordingly. "
                                 f"Contact: {contact}. These terms are governed by the laws of Israel."]),
    ]


def build_page(kind: str, lang: str, cfg: dict, bio_cfg: dict | None = None, retention_days: int = 90) -> str:
    from src.publish.bio_page import CSS, favicon
    esc = html.escape
    bio_cfg = bio_cfg or {}
    catalog = bool((bio_cfg.get("catalog") or {}).get("enabled"))
    cfg = {**LEGAL_DEFAULTS, **cfg, "persona": bio_cfg.get("title") or "נועה מהמטבח", "catalog": catalog}
    title, sections = _sections(kind, lang, cfg, retention_days)
    engagement = bio_cfg.get("engagement") or {}   # main.build_bio_updater ממלא כשהסוכן דלוק
    if kind == "privacy" and engagement.get("enabled"):
        sections = _with_engagement(sections, lang, engagement)
    parts = []
    for heading, paras in sections:
        parts.append(f"<h2>{esc(heading)}</h2>")
        for para in paras:
            if isinstance(para, tuple):
                parts.append("<ul>" + "".join(f"<li>{esc(i)}</li>" for i in para[1]) + "</ul>")
            else:
                parts.append(f"<p>{esc(para)}</p>")
    he = lang == "he"
    other = f"{kind}-en.html" if he else f"{kind}.html"
    switch = f'<p class="lang"><a href="{other}">{"English" if he else "עברית"}</a></p>'
    date = str(cfg.get("effective_date") or "")
    sub = (f"{'בתוקף מ-' if he else 'Effective '}{esc(date)}" if date else "")
    persona = esc(str(cfg["persona"]))
    back = "חזרה למציאות" if he else "Back to the finds"
    a11y = ' · <a href="accessibility.html">הצהרת נגישות</a>' if catalog else ""   # באתר הקטלוג
    return (
        f'<!DOCTYPE html>\n<html lang="{lang}" dir="{"rtl" if he else "ltr"}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<title>{esc(title)} · {persona}</title>\n'
        f'{_og(bio_cfg, title, kind, lang) if catalog else favicon(bio_cfg)}'
        f'<style>{CSS}\n{EXTRA_CSS}</style>\n</head>\n<body>\n<div class="wrap">\n'
        f'<header><h1>{esc(title)}</h1><p class="sub">{persona}{" · " + sub if sub else ""}</p></header>\n'
        f'{switch}<main class="doc">{"".join(parts)}</main>\n'
        f'<footer><a href="index.html">{back}</a>'
        f'{a11y}</footer>\n</div>\n</body>\n</html>\n')


def _og(bio_cfg: dict, title: str, kind: str, lang: str) -> str:
    """Open Graph לדפים המשפטיים באתר הקטלוג (כמו בשאר הדפים)."""
    from src.publish.catalog import og_head
    name = f"{kind}.html" if lang == "he" else f"{kind}-en.html"
    return og_head(bio_cfg, title, str((bio_cfg.get("catalog") or {}).get("title") or ""), "", name)


def build_pages(bio_cfg: dict, retention_days: int = 90) -> dict[str, str]:
    """שם קובץ -> HTML, לכל ארבעת הדפים. ריק כשהדפים כבויים."""
    cfg = legal_settings(bio_cfg)
    if not cfg["enabled"]:
        return {}
    for field in missing_fields(cfg):
        log.warning("דפים משפטיים: חסר bio.legal.%s (נדרש לאישור האפליקציות)", field)
    return {name: build_page(kind, lang, cfg, bio_cfg, retention_days) for name, (kind, lang) in PAGES.items()}


def footer_links(bio_cfg: dict) -> str:
    """קישורים לתחתית דף הביו, כשהדפים פעילים."""
    if not legal_settings(bio_cfg)["enabled"]:
        return ""
    up = "../" * int(bio_cfg.get("_depth") or 0)   # דף של מוצר בתת-תיקייה
    return (f'<br><a href="{up}privacy.html">פרטיות</a> · <a href="{up}terms.html">תנאי שימוש</a> · '
            f'<a href="{up}privacy-en.html">Privacy</a> · <a href="{up}terms-en.html">Terms</a>')
