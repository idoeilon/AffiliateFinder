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
config.yaml              מקורות פעילים, קטגוריות וספי סינון
src/core/models.py       מודל Product אחיד
src/core/pipeline.py     הרצת מקורות → סינון → דירוג → לינקים → שמירה
src/core/storage.py      SQLite + CSV
src/core/scheduler.py    מתזמן יומי (ל-add-on)
src/sources/base.py      הממשק האחיד AffiliateSource
src/sources/aliexpress.py  AliExpress Affiliate API
src/sources/mock.py      20 מוצרי דמה לבדיקות
addon/                   Add-on ל-Home Assistant (aarch64)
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
python main.py                        # כל המקורות הפעילים ב-config.yaml
python main.py --source aliexpress    # מקור אחד בלבד
python main.py --list-categories      # מזהי הקטגוריות של AliExpress
python main.py --top 10 -v            # להציג 10 מובילים, עם לוג מפורט
pytest                                # בדיקות
```

הפלט נכתב לתיקייה `output/` (ב-`--dry-run`: לתיקייה `output/dry-run/`):
- `affiliate_finder.db`: SQLite. הטבלה `products` שומרת את המצב האחרון של כל מוצר,
  והטבלה `snapshots` שומרת היסטוריה לפי ריצה.
- `latest.csv` ו-`products_YYYYMMDD_HHMMSS.csv`

### ספי סינון (config.yaml)

| סף | משמעות |
|---|---|
| `min_rating` | דירוג כוכבים מינימלי. AliExpress לא מחזיר דירוג כוכבים |
| `min_positive_rate` | אחוז פידבק חיובי מינימלי (השדה `evaluate_rate` של AliExpress) |
| `min_orders` | מספר הזמנות מינימלי |
| `min_commission` | עמלה מינימלית באחוזים |
| `min_price` / `max_price` | טווח מחירים בדולרים |

כל סף נבדק רק אם למוצר יש את הנתון. מוצר בלי שום נתון דירוג נפסל.

### הערות על AliExpress
- כל קריאה נשלחת עם `ship_to_country=IL`.
- החתימה היא `sha256` (HMAC). אם השרת דוחה אותה, הקוד עובר אוטומטית ל-`md5`.
- את מזהי הקטגוריות ב-config.yaml כדאי לעדכן לפי `--list-categories`.
- שמות שדות התשובה לא אומתו מול התיעוד הרשמי. מומלץ לבדוק אותם בריצה הראשונה עם מפתחות אמיתיים (`-v`).

## התקנה ב-Home Assistant (Raspberry Pi 4)

1. במחשב הפיתוח מכינים את תיקיית ה-add-on (מעתיקים את הקוד לתוך `addon/app/`):
   ```powershell
   python scripts/build_addon.py
   ```
2. מעתיקים את כל התיקייה `addon/` ל-HA, לתיקייה `/addons/affiliate_finder/`
   (למשל דרך ה-add-on **Samba share**, שבו התיקייה מופיעה כ-`\\homeassistant\addons`).
3. ב-HA: **Settings → Add-ons → Add-on Store → ⋮ → Check for updates**.
   **Affiliate Finder** יופיע תחת **Local add-ons**. לוחצים **Install**. הבנייה על ה-Pi לוקחת כמה דקות.
4. בלשונית **Configuration** ממלאים:
   - `app_key`, `app_secret`, `tracking_id`
   - `run_time`: שעת הריצה היומית (למשל `06:00`, לפי אזור הזמן של HA)
   - `run_on_start`: האם להריץ מיד כשה-add-on עולה (שימושי לבדיקה)
5. לוחצים **Start**, ובלשונית **Log** אפשר לעקוב אחרי הריצה.

הפלט נכתב ל-`/share/affiliate-finder/`, שגלויה גם דרך Samba.
אחרי שינוי בקוד: מריצים שוב את `build_addon.py`, מעתיקים, מעלים את `version` בקובץ `addon/config.yaml`
ולוחצים **Rebuild**.

## הוספת מקור חדש

1. יוצרים מחלקה ב-`src/sources/` שיורשת מ-`AffiliateSource` ומממשת את
   `search_products`, `get_commission` ו-`generate_link`.
2. רושמים אותה ב-`src/sources/__init__.py`.
3. מוסיפים לה רשומה תחת `sources:` ב-config.yaml.

## גילוי נאות

כל תוכן שהמערכת תפיק בעתיד יכלול גילוי נאות: הקישורים הם קישורי שותפים, והתוכן נוצר ע"י פרסונת AI.
