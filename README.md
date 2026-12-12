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

## הוספת מקור חדש

1. יוצרים מחלקה ב-`src/sources/` שיורשת מ-`AffiliateSource` ומממשת את
   `search_products`, `get_commission` ו-`generate_link`.
2. רושמים אותה ב-`src/sources/__init__.py`.
3. מוסיפים לה רשומה תחת `sources:` ב-settings.yaml.

## גילוי נאות

כל תוכן שהמערכת תפיק בעתיד יכלול גילוי נאות: הקישורים הם קישורי שותפים, והתוכן נוצר ע"י פרסונת AI.
