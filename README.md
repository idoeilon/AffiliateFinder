# Affiliate Finder

מערכת לאיתור מוצרים נמכרים מאתרי אפיליאייט, בדיקת עמלה ויצירת לינקי שותפים.
מקור ראשון: AliExpress (נישת בית ומטבח). המוצרים מדורגים לפי **רווח משוער בדולר**:

```
est_commission_per_sale = price × commission_rate        (עמלה למכירה אחת)
score                   = orders × est_commission_per_sale
```

`commission_rate` נשמר באחוזים, כלומר 7.5 = 7.5%. לכן מוצר במחיר $10 עם עמלה של 7.5% מניב $0.75 למכירה.

## מבנה

```
main.py                  נקודת כניסה (CLI)
settings.yaml            מקורות פעילים, קטגוריות וספי סינון
src/core/models.py       מודל Product אחיד
src/core/pipeline.py     הרצת מקורות → סינון → דירוג → לינקים → שמירה
src/core/storage.py      SQLite + CSV
src/core/scheduler.py    מתזמן יומי (ל-add-on)
src/sources/base.py      הממשק האחיד AffiliateSource
src/sources/aliexpress.py  AliExpress Affiliate API
src/sources/mock.py      20 מוצרי דמה לבדיקות
repository.yaml          הגדרת ה-add-on repository של HA
addon/                   Add-on ל-Home Assistant (aarch64): config.yaml, Dockerfile, run.sh, app/
.githooks/pre-commit     בונה מחדש את addon/app/ לפני כל commit
src/content/selector.py  בחירת 3 מוצרים ביום לתוכן (גיוון קטגוריות, צינון 30 יום)
src/content/writer.py    כתיבת טיוטות עם Claude API + בדיקת כללי האמת
src/content/fx.py        שער דולר-שקל מבנק ישראל (עם גיבוי מ-settings)
src/content/video.py     ריל אוטומטי עם ffmpeg (1080x1920, טקסט עברי על המסך)
src/content/runner.py    תזמור מחולל התוכן
src/delivery/telegram.py שליחת הטיוטות לטלגרם
prompts/noa.md           פרומפט הפרסונה "נועה מהמטבח" (לעריכה חופשית)
assets/fonts/            הפונט העברי לריל (Heebo, רישיון OFL ב-OFL.txt)
tests/                   בדיקות pytest
```

## התקנה מקומית (Windows)

דרוש Python 3.11 ומעלה.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env      # ואז למלא את המפתחות ב-.env
```

את המפתחות (`app_key`, `app_secret`) מקבלים ב-[AliExpress Open Platform](https://openservice.aliexpress.com),
ואת ה-`tracking_id` בפורטל השותפים (portals.aliexpress.com).
**המפתחות נשמרים רק ב-.env, שלא נכנס ל-git.**

## הרצה

```powershell
python main.py --dry-run              # רק מקור הדמה, בלי רשת ובלי מפתחות
python main.py                        # כל המקורות הפעילים ב-settings.yaml
python main.py --source aliexpress    # מקור אחד בלבד
python main.py --list-categories      # מזהי הקטגוריות של AliExpress
python main.py --top 10 -v            # להציג 10 מובילים, עם לוג מפורט
pytest                                # בדיקות
```

הפלט נכתב לתיקייה `output/` (ב-`--dry-run`: לתיקייה `output/dry-run/`):
- `affiliate_finder.db`: SQLite. הטבלה `products` שומרת את המצב האחרון של כל מוצר,
  והטבלה `snapshots` שומרת היסטוריה לפי ריצה.
- `latest.csv` ו-`products_YYYYMMDD_HHMMSS.csv`

### ספי סינון (settings.yaml)

| סף | משמעות |
|---|---|
| `min_rating` | דירוג כוכבים מינימלי. AliExpress לא מחזיר דירוג כוכבים |
| `min_positive_rate` | אחוז פידבק חיובי מינימלי (השדה `evaluate_rate` של AliExpress) |
| `min_orders` | מספר הזמנות מינימלי |
| `min_commission` | עמלה מינימלית באחוזים |
| `min_price` / `max_price` | טווח מחירים בדולרים |

| `exclude_keywords` | מוצר נפסל אם אחת המילים מופיעה בכותרת שלו כמילה שלמה (`car` לא פוסל את `carbon`) |

כל סף נבדק רק אם למוצר יש את הנתון. מוצר בלי שום נתון דירוג נפסל.

### שלבי ה-pipeline
1. שליפה מכל קטגוריה של כל מקור, וסינון לפי הספים ולפי `exclude_keywords`.
2. איחוד כפילויות: כותרות מנורמלות שדומות ב-90% ומעלה ומחיר בטווח ±10% נחשבים אותו מוצר. מכל קבוצה נשאר זה עם הכי הרבה הזמנות.
3. אימות עמלה: לכל מקור נלקחים `verify_commission_top` המוצרים המובילים (ברירת מחדל 20), והעמלה שלהם נמשכת מפרטי המוצר. אחרי זה מסננים שוב, כי עמלה אמיתית יכולה לרדת מתחת לסף. בעמודה `commission_verified` רואים אם העמלה של מוצר אומתה.
4. דירוג סופי, יצירת לינקים ל-`top_n` המובילים, ושמירה.

**אם מקור נכשל או החזיר 0 מוצרים, לא נכתב פלט.** הקבצים הקודמים נשארים כמו שהם, ומודפסת אזהרה.
במקרה כזה main.py מחזיר exit code 1.

### הערות על AliExpress
- כל קריאה נשלחת עם `ship_to_country=IL`.
- המקור הראשי הוא `hotproduct.query`. אם הוא מחזיר פחות מ-`fallback_min_results` מוצרים, או נכשל, הקוד משלים מ-`product.query`.
  `hotproduct` דורש הרשאה מיוחדת לאפליקציה, ובלעדיה מתקבלת השגיאה `InsufficientPermission`.
- ה-API חושף רק שתי רמות של קטגוריות. לכן תת-נישה מוגדרת כקטגוריה ברמה 2 יחד עם מילות מפתח.
- החתימה היא `sha256` (HMAC). אם השרת דוחה אותה, הקוד עובר אוטומטית ל-`md5`.
- timeout או שגיאת רשת: עד 3 ניסיונות חוזרים, עם המתנה של 5, 15 ו-30 שניות (`retry_delays`), ולוג לכל ניסיון.
- את מזהי הקטגוריות ב-settings.yaml כדאי לעדכן לפי `--list-categories`.
- שמות שדות התשובה לא אומתו מול התיעוד הרשמי. מומלץ לבדוק אותם בריצה הראשונה עם מפתחות אמיתיים (`-v`).

## התקנה ב-Home Assistant (Raspberry Pi 4)

ה-repo הזה הוא add-on repository של HA (`repository.yaml` בשורש, ה-add-on בתיקייה `addon/`).

1. ב-HA: **Settings → Add-ons → Add-on Store → ⋮ (למעלה מימין) → Repositories**.
2. מדביקים `https://github.com/idoeilon/AffiliateFinder`, לוחצים **Add** ואז **Close**.
3. מרעננים את הדף. **Affiliate Finder** יופיע תחת **Affiliate Finder Add-ons**.
   לוחצים עליו ואז **Install**. הבנייה על ה-Pi לוקחת כמה דקות.
4. בלשונית **Configuration** ממלאים:
   - `app_key`, `app_secret`, `tracking_id`
   - `run_time`: שעת הריצה היומית (למשל `06:00`, לפי אזור הזמן של HA)
   - `run_on_start`: האם להריץ מיד כשה-add-on עולה (שימושי לבדיקה)
   - מחולל התוכן (לא חובה): `content_enabled`, `anthropic_api_key`, `telegram_bot_token`,
     `telegram_chat_id`. ראו [מחולל התוכן](#מחולל-התוכן-נועה-מהמטבח).
5. לוחצים **Start**, ובלשונית **Log** אפשר לעקוב אחרי הריצה.

הפלט נכתב ל-`/share/affiliate-finder/`, שגלויה גם דרך Samba.

### עדכון גרסה

`addon/app/` הוא עותק של הקוד שה-Supervisor בונה ממנו. hook של pre-commit
(`.githooks/pre-commit`) מריץ את `scripts/build_addon.py` ומוסיף את `addon/app/` לכל commit.
אחרי clone מפעילים אותו פעם אחת:

```powershell
git config core.hooksPath .githooks
```

כדי לשחרר גרסה: מעלים את `version` בקובץ `addon/config.yaml`, עושים commit ו-push.
ב-HA: **Add-on Store → ⋮ → Check for updates**, ואז **Update** ב-add-on.

## מחולל התוכן: נועה מהמטבח

כל יום, מיד אחרי האיתור, המחולל בוחר 3 מוצרים מה-Top 50, כותב לכל אחד טיוטות
עם Claude, ושולח אותן לצ'אט פרטי בטלגרם. **שום דבר לא מתפרסם אוטומטית**: מעתיקים ומפרסמים ידנית.

### מה מקבלים בטלגרם
לכל מוצר: תמונה עם שם, מחיר בש"ח, הזמנות ולינק, ואחריה:
- **פייסבוק** (בלוק להעתקה): פוסט בלי לינק, שמסתיים ב-"הלינק בתגובה הראשונה 👇" + גילוי נאות.
- **תגובה ראשונה בפייסבוק** (בלוק להעתקה): לינק השותפים הקצר + גילוי נאות.
- **אינסטגרם** (בלוק להעתקה): כיתוב + "הלינק בביו" + 10–15 האשטגים בעברית ובאנגלית + גילוי נאות.
- **ריל**: סרטון מוכן, עם כיתוב קצר + "הלינק בביו" + האשטגים + גילוי נאות.
  אם הרינדור נכשל, מקבלים במקום זה את הכיתוב ואת הטקסטים למסך כבלוקים.

### גיוון
- לכל מוצר ביום מבנה פוסט אחר: שאלה, סיפור קצר, "3 סיבות", השוואה למחיר של משהו יומיומי,
  עובדה מפתיעה (רק מתוך הנתונים). נקודת ההתחלה בסבב זזה מיום ליום.
- "נתקלתי", "מה תפס אותי" ו"שווה הצצה" מופיעים לכל היותר פעם אחת בכל הטיוטות של יום.
  ביטוי שהופיע בטיוטה הראשונה נמסר למודל כביטוי אסור בטיוטות הבאות, ונבדק בקוד.
- המבנים והביטויים ניתנים לשינוי ב-settings.yaml (`post_structures`, `limited_phrases`),
  ותיאור המבנים ב-prompts/noa.md.

### ריל אוטומטי
בלי צילום, בלי קריינות ובלי אודיו (מוזיקה מוסיפים בהעלאה לרשת):
- 1080x1920, 15–20 שניות. לכל סצנה: קטע מסרטון המוצר אם יש, אחרת תמונה של המוצר
  עם zoom עדין. המוצר במרכז, ומאחוריו אותו חומר מוגדל ומטושטש.
- טקסט עברי על המסך על רקע חצי שקוף. סצנת ה-hook (עד 4 מילים): טקסט גדול פי 1.5 למעלה, בצהוב כמו המחיר.
  בסצנה האחרונה המחיר בגדול.
- safe zone: כל הטקסטים בין 15% ל-70% מגובה הפריים, ו-12% מהצדדים (כפתורי הפלטפורמה מימין).
- הסרטון והתמונות הנוספות נשלפים מה-API (`product_video_url`, `product_small_image_urls`).
  מוצר בלי שום חומר מקבל רקע צבעוני.
- הקבצים נשמרים ב-`content/videos/` בתיקיית הפלט, ונמחקים אחרי `video_keep_days` (14) ימים.
- הטקסט מצויר עם Pillow ו-python-bidi (לא עם drawtext של ffmpeg), כדי שהעברית תוצג
  נכון בכל התקנה של ffmpeg.

להרצה מקומית צריך ffmpeg: `winget install Gyan.FFmpeg` (ואז לפתוח טרמינל חדש).
ב-add-on הוא מותקן ב-Dockerfile.

הטיוטות נשמרות גם ב-`content/drafts_*.json` בתיקיית הפלט.

### איך נבחרים המוצרים
- מגוון: כל מוצר מקטגוריה אחרת (קטגוריה חוזרת רק אם אין מספיק קטגוריות).
- מוצר שנשלח בטלגרם לא חוזר במשך `cooldown_days` (ברירת מחדל 30). הרישום בטבלה `posts` ב-SQLite.

### כללי אמת (נאכפים בקוד, לא רק בפרומפט)
- נועה היא דמות AI: אסור לטעון שקנתה, ניסתה או משתמשת במוצר.
- אסור לצטט ביקורות ("בביקורות כותבים..."): ה-API לא מחזיר טקסט ביקורות, אז זו תהיה המצאה.
  מותר רק נתונים אמיתיים: מספר הזמנות ואחוז פידבק חיובי.
  מונחים בעברית שישראלים משתמשים בה (איירפרייר, לא "סיר אוויר"), ובלי שמות מותגים
  אלא אם הם בכותרת המוצר. אסור לינק בטקסטים שהמודל כותב – הקוד מוסיף אותו.
  בלי מונחים באנגלית בסוגריים ("מנגנון טחינה קוני (burr)") – מסבירים בעברית פשוטה.
  מספר ההזמנות תמיד בפורמט "3,000+ הזמנות בחודש" (מעוגל כלפי מטה לאלף, או למאה מתחת ל-1,000),
  בפוסטים, בכיתובים ובטקסט על המסך; הבדיקה דוחה "3 אלף" או מספר מדויק.
- המחיר בש"ח מחושב בקוד וחייב להופיע בדיוק כך. מחיר אחר בטקסט = שגיאה.
- גילוי הנאות והקישור מתווספים ע"י הקוד בסוף כל טקסט, תמיד.

טיוטה שלא עומדת בכללים נכתבת מחדש פעם אחת. אם גם אז לא עמדה, היא נשלחת עם
אזהרה ⚠️ "לבדוק לפני פרסום" ורשימת הבעיות.

### שער הדולר
כל ריצה מושכת את השער היציג מבנק ישראל. אם המשיכה נכשלת, משתמשים ב-`content.usd_to_ils`
מ-settings.yaml. הלוג וההודעה הראשונה בטלגרם מציינים איזה שער שימש.

### הגדרות (settings.yaml, בחלק `content`)
| הגדרה | ברירת מחדל | משמעות |
|---|---|---|
| `model` | `claude-opus-5-5` | המודל של Claude |
| `effort` | `medium` | עומק החשיבה: `low` / `medium` / `high` |
| `posts_per_day` | 3 | כמה מוצרים ביום |
| `cooldown_days` | 30 | אחרי כמה ימים מוצר יכול לחזור |
| `usd_to_ils` | 3.3 | שער גיבוי |
| `prompt_file` | `prompts/noa.md` | פרומפט הפרסונה |
| `post_structures` | 5 מבנים | מבני הפוסט, בסבב |
| `limited_phrases` | 3 ביטויים | ביטויים שמותרים פעם אחת ביום |
| `video_enabled` | `true` | רינדור ריל |
| `font_file` | `assets/fonts/Heebo.ttf` | הפונט לטקסט על המסך |
| `video_keep_days` | 14 | אחרי כמה ימים ריל נמחק |

עלות משוערת: כמה סנטים למוצר, בערך 3–5 דולר בחודש ל-3 מוצרים ביום.

### מפתחות
- **מקומית**, ב-`.env`: `NOA_ANTHROPIC_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.
- **ב-add-on**, ב-Configuration: `anthropic_api_key`, `telegram_bot_token`, `telegram_chat_id`,
  ו-`content_enabled` כדי להפעיל.

המפתח ל-Claude נקרא `NOA_ANTHROPIC_KEY` בכוונה, ולא בשם הסטנדרטי של ה-SDK, כדי שלא יתנגש
בהתחברות של Claude Code. הקוד מעביר אותו ישירות ל-`Anthropic(api_key=...)`.
את המפתח יוצרים ב-[Claude Console](https://console.anthropic.com) → **API Keys**.

### הרצה ידנית
```powershell
python main.py --content --dry-run   # טיוטות + ריל ממוצרי הדמה, בלי טלגרם ובלי posts
python main.py --content             # מהטופ האחרון ב-DB, שליחה לטלגרם ורישום ב-posts
```
בלי `NOA_ANTHROPIC_KEY`, ה-dry-run מדפיס את הפרומפט שהיה נשלח, בלי לקרוא ל-Claude.

### פתיחת בוט טלגרם ומציאת ה-chat_id
1. בטלגרם, פותחים שיחה עם **@BotFather** (עם וי כחול) ושולחים `/newbot`.
2. בוחרים שם תצוגה (למשל `Noa Drafts`) ושם משתמש שנגמר ב-`bot` (למשל `noa_drafts_ido_bot`).
3. BotFather שולח **token** בצורה `123456789:AA...`. זה `telegram_bot_token`. שומרים אותו בסוד.
4. פותחים שיחה עם הבוט החדש ולוחצים **Start** (או שולחים לו הודעה כלשהי).
   בלי זה הבוט לא יכול לשלוח לך הודעות.
5. בדפדפן פותחים (עם ה-token במקום `<TOKEN>`):
   `https://api.telegram.org/bot<TOKEN>/getUpdates`
6. בתשובה מחפשים `"chat":{"id":123456789,...`. המספר הזה הוא `telegram_chat_id`.
   אם התשובה ריקה (`"result":[]`), שולחים לבוט עוד הודעה ומרעננים.

## הוספת מקור חדש

1. יוצרים מחלקה ב-`src/sources/` שיורשת מ-`AffiliateSource` ומממשת את
   `search_products`, `get_commission` ו-`generate_link`.
2. רושמים אותה ב-`src/sources/__init__.py`.
3. מוסיפים לה רשומה תחת `sources:` ב-settings.yaml.

## ניסיונות חוזרים

- **Claude:** timeout של 2 דקות לקריאה (טיוטה לוקחת בדרך כלל 20–30 שניות), עד 3 ניסיונות
  (המתנה 5 ואז 15 שניות) על timeout, ניתוק, עומס ושגיאות שרת. כל כישלון נרשם ללוג עם הסיבה
  ומשך הזמן.
- **טלגרם:** timeout של 60 שניות וניסיון חוזר אחד על timeout/ניתוק. תמונה שלא נשלחה
  מוחלפת בהודעת טקסט. טיוטה שלא נשלחה לא עוצרת את השאר: היא מופיעה בהודעת "טיוטות שנכשלו",
  שמורה בקובץ הטיוטות, ולא נרשמת כפורסמה (כך שתיבחר שוב בהמשך).

## לינקים קצרים

לינק השותפים נוצר ב-`link.generate` מכתובת מוצר נקייה
(`https://www.aliexpress.com/item/<id>.html`), וכך מתקבל הפורמט הקצר
`https://s.click.aliexpress.com/e/_xxx`. אם הקריאה נכשלת נשאר הלינק הארוך מחיפוש המוצרים.

## גילוי נאות

כל טקסט שהמערכת מפיקה (פוסט פייסבוק, כיתוב אינסטגרם, כיתוב לריל) מסתיים בשורה אחת:

```
#פרסומת | קישור שותפים AliExpress · נועה היא דמות AI
```

שם החנות נלקח מהמקור של המוצר (`STORE_NAMES` ב-`src/content/writer.py`).
