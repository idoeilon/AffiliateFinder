# בדיקה אמיתית: מעבר מ-0.9.1 ל-0.12.x

צ'קליסט לערב אחד. העיקרון: **הכול כבוי בהתחלה**, מדליקים רכיב אחד בכל פעם, בודקים אותו
בפקודה שלו, ורק אז ממשיכים לרכיב הבא. `publish_mode` נשאר `approve` עד הסוף.

סמנו `[x]` בכל שלב שעבר.

---

## 0. איך מריצים פקודות בדיקה

יש שתי דרכים:

**א. בתוך ה-add-on ב-HA.** צריך את התוסף Advanced SSH & Web Terminal, עם Protection mode כבוי.

```bash
docker ps --format '{{.Names}}' | grep affiliate_finder
```

```bash
docker exec -it <שם-המכולה> python3 /app/main.py --report --output /share/affiliate-finder
```

בכל הפקודות בהמשך, `python main.py ...` פירושו `docker exec -it <שם-המכולה> python3 /app/main.py ... --output /share/affiliate-finder`.

**ב. ב-Windows.** עובדים עם `.env` מקומי ועם עותק של ה-DB:

```bash
python main.py --report --output C:\temp\af-test
```

> ⚠️ **לא להריץ `--bot` או `--schedule` בזמן שה-add-on פועל.** שני תהליכים שקוראים
> getUpdates מאותו בוט טלגרם מתנגשים (HTTP 409), ולחיצות על ✅/❌ עלולות ללכת לאיבוד.
> `--report`, `--supervisor --once`, `--list-categories` ו-`--content --dry-run` בטוחות לצד ה-add-on.

---

## 1. לפני העדכון (על 0.9.1)

- [ ] **גיבוי HA חלקי.** Settings → System → Backups → Create backup → Partial. לסמן את
      add-on Affiliate Finder **ואת תיקיית share**.
- [ ] **עותק ידני של ה-DB.** להעתיק את `/share/affiliate-finder/affiliate_finder.db` ל-
      `/share/affiliate-finder-091-backup/` (אפשר דרך Samba או File editor). זו רשת הביטחון לחזרה.
- [ ] **צילום מסך של ה-options הנוכחיים.** האפשרויות הישנות נשמרות בעדכון, אבל טוב שיהיו בצד.
- [ ] **לרשום מה מצב הפרסום עכשיו.** אם ב-0.9.1 `publish_enabled` דלוק, לכבות אותו לפני העדכון.

## 2. התקנת 0.12.x

`main` עדיין על 0.9.1. הגרסה החדשה נמצאת ב-branch `feature/batch-dec14-d` (0.12.1).

- [ ] **להחליף את כתובת המאגר.** Settings → Add-ons → Add-on Store → ⋮ → Repositories:
  1. להסיר את `https://github.com/idoeilon/AffiliateFinder`
  2. להוסיף `https://github.com/idoeilon/AffiliateFinder#feature/batch-dec14-d`
- [ ] **לרענן ולעדכן.** ⋮ → Check for updates. ה-add-on אמור להציע 0.12.1. Update.
      הבנייה על ה-Pi לוקחת כמה דקות.
- [ ] **לא להפעיל עדיין.** קודם לעבור על ה-options בסעיף 3.

## 3. אפשרויות ה-add-on: מצב התחלה

אפשרויות חדשות מאז 0.9.1 מופיעות עם ברירות מחדל בטוחות. לוודא שזה המצב לפני ההפעלה הראשונה:

| אפשרות | ערך התחלתי | הערה |
|---|---|---|
| `run_on_start` | `false` | |
| `content_enabled` | `false` | |
| `publish_enabled` | `false` | |
| `publish_mode` | `approve` | **ברירת המחדל שונתה מ-auto ל-approve ב-0.12.1** |
| `report_time` | `21:00` | ריק = בלי דוח. העבודות היומיות (אנליסט, הזמנות) רצות גם אז, ב-21:00 |
| `bio_enabled` | `false` | |
| `avatar_enabled` | `false` | |
| `comment_links_enabled` | `false` | |
| `tiktok_enabled` | `false` | |
| `tiktok_manual` | `false` | |

המפתחות הקיימים (`app_key`, `app_secret`, `tracking_id`, `telegram_*`, `anthropic_api_key`,
`elevenlabs_api_key`, `meta_*`) נשארים כמו שהם. המפתחות החדשים (`bio_github_token`, `fal_key`,
`tiktok_*`) נשארים ריקים עד השלב שלהם.

- [ ] להפעיל את ה-add-on (Start) ולפתוח את ה-Log.

## 4. הפעלה ראשונה: מיגרציה של ה-DB

בהפעלה הראשונה ה-DB עובר מיגרציה. העמודה `account_id` נוספת לכל הטבלאות, ושום שורה לא נמחקת.

- [ ] **בלוג:** `מיגרציה v1: גיבוי לפני השינוי` ואחריה `מיגרציה v1: account_id נוסף ל-...`, ואין Traceback.
- [ ] **הגיבוי נוצר.** קיים קובץ `/share/affiliate-finder/backups/pre-migration-v1-affiliate_finder.db`.
- [ ] **המפקח עלה.** בלוג מופיעה השורה `המפקח פעיל (כל ... דקות)`. הוא רץ גם כש-`content_enabled` כבוי.

## 5. רכיב אחר רכיב

לכל שלב: מה מדליקים, פקודת בדיקה, ומה אמור לקרות. אם שלב נכשל, עוצרים ומכבים רק אותו.

### 5.1 AliExpress (האיתור)
- [ ] `python main.py --list-categories` מחזיר את רשימת הקטגוריות. זה מוכיח שהמפתחות והחתימה עובדים.
- [ ] `python main.py --dry-run` רץ על ה-mock, בלי API.
- [ ] `python main.py --source aliexpress --top 5` עושה ריצה אמיתית ומציג 5 מוצרים עם לינק קצר (`s.click.aliexpress.com/e/_...`).
- [ ] אופציונלי: `run_on_start: true` והפעלה מחדש. אחרי שזה עובד, להחזיר ל-`false`.

### 5.2 טלגרם והדוח
- [ ] `python main.py --report` מדפיס את הדוח וגם שולח אותו לטלגרם.
- [ ] בדוח יש "🔗 X מתוך Y הזמנות קושרו לפוסט לפי sub ID". בהתחלה זה 0 מתוך 0, וזה תקין.

### 5.3 המפקח
- [ ] `python main.py --supervisor --once` מריץ סבב אחד. אם יש בעיה, מגיעה התראה לטלגרם. נוצר גיבוי יומי ב-`backups/`.
- [ ] אם `content_enabled` כבוי, לא אמורה להגיע התראה על "לא נוצרו טיוטות".

### 5.4 מחולל התוכן (Claude)
- [ ] `python main.py --content --dry-run` עובד על mock, בלי שליחה ובלי API.
- [ ] להדליק `content_enabled: true` ולהפעיל מחדש.
- [ ] `python main.py --content` מייצר טיוטה אמיתית שמגיעה לטלגרם עם כפתורים.
      ⚠️ לא להריץ את זה ידנית אם ה-add-on כבר מריץ בוט. אפשר לחכות ל-`run_time`, או לשנות אותו לעוד כמה דקות.
- [ ] בטיוטה יש גילוי נאות: קישור שותפים ופרסונת AI.
- [ ] **sub ID:** בלוג אין "לינק עם sub ID נכשל". אם יש, ההזמנות יקושרו לפי זמן כמו קודם (ראו סעיף 7).

### 5.5 קול (ElevenLabs)
- [ ] יש `elevenlabs_api_key`. בטיוטה הבאה יש ריל עם קריינות.
- [ ] `python main.py --supervisor --once` לא מתריע על מכסה. אם מגיע 401, למפתח חסרה הרשאת `user_read`.

### 5.6 פרסום ב-Meta (פייסבוק), עדיין במצב approve
- [ ] להדליק `publish_enabled: true`. `publish_mode` נשאר `approve`.
- [ ] `python main.py --supervisor --once` לא מתריע על הטוקן של Meta.
- [ ] ללחוץ ✅ על טיוטה אחת. היא נכנסת לתור ומתפרסמת בסלוט הבא. לבדוק שהפוסט בדף נראה תקין.

### 5.7 אינסטגרם
- [ ] יש `meta_ig_user_id`. הטיוטה הבאה שמאושרת מתפרסמת גם כריל באינסטגרם.

### 5.8 דף הביו (GitHub Pages)
- [ ] `bio_enabled: true`, `bio_repo: owner/name`, `bio_branch`, `bio_github_token`.
- [ ] אחרי הפרסום הבא, הדף בריפו מתעדכן ומופיע בו המוצר.

### 5.9 תגובה → לינק
- [ ] `comment_links_enabled: true`.
- [ ] בדוח היומי מופיע סעיף תגובה→לינק.
- [ ] אם חסרה `instagram_manage_messages`, מופיע בדוח "📸 אינסטגרם בלי DM". באינסטגרם עונים רק
      בתגובה ציבורית "הלינק בביו 🔗", בלי DM.
- [ ] להגיב על פוסט מחשבון אחר בטריגר המוגדר. תוך כ-15 דקות מגיעה תשובה.

### 5.10 אווטאר (fal / Kling)
- [ ] `avatar_image_path`: התמונה של נועה ב-`/share/...`. ממלאים גם `fal_key` ו-`avatar_enabled: true`.
- [ ] הריל הבא נפתח בקליפ של נועה, בלי אזהרת "אווטאר" בטיוטה. יש לזה עלות לכל קליפ חדש, ומשפט פתיחה שחוזר מגיע מה-cache.

### 5.11 TikTok
- [ ] **קודם ידני:** `tiktok_enabled: true`, `tiktok_manual: true`. אחרי פרסום, הבוט שולח לטלגרם את הסרטון ואת הכיתוב להעלאה ידנית.
- [ ] **ישיר, רק אחרי אישור האפליקציה ב-TikTok:**
  1. `tiktok_manual: false` ומילוי `tiktok_client_key`, `tiktok_client_secret` ו-`tiktok_refresh_token`.
  2. הפרסום הראשון הולך ל-SELF_ONLY.
  3. בדיקה: אחרי רענון, ה-refresh token החדש נשמר ב-DB, והפעלה מחדש לא מחייבת להדביק טוקן חדש.

### 5.12 מצב auto: אחרון, ורק אחרי כמה ימים תקינים
- [ ] `publish_mode: auto`, רק אחרי כמה ימים בלי שגיאות בדוח ובלי התראות מהמפקח.

---

## 6. חזרה ל-0.9.1 אם משהו נשבר

**למה צריך הכנה:** 0.9.1 כותב ל-`snapshots` ול-`posts` ב-`INSERT ... VALUES (...)` בלי רשימת
עמודות. אחרי המיגרציה יש בטבלאות עמודה נוספת (`account_id`), ולכן 0.9.1 ייכשל על DB משודרג.

### דרך א: להשאיר את הנתונים החדשים (מומלץ)
1. [ ] לעצור את ה-add-on (Stop).
2. [ ] להריץ את הפקודה עם 0.12.x. אפשר מתוך המכולה: להפעיל אותה לרגע ולהריץ דרך `docker exec`. אפשר גם ב-Windows על עותק של ה-DB:
   ```bash
   python main.py --downgrade-db --output /share/affiliate-finder
   ```
   - הפקודה יוצרת קודם גיבוי: `backups/pre-downgrade-affiliate_finder.db`.
   - אחר כך היא מסירה את `account_id` מכל הטבלאות ומחזירה את `user_version` ל-0.
   - טבלאות שנוספו ב-0.10 עד 0.12 (טיוטות, הזמנות, עלויות...) נשארות, ו-0.9.1 פשוט מתעלם מהן.
3. [ ] להחזיר את ה-add-on ל-0.9.1, באחת משתי דרכים:
   - **לשחזר את הגיבוי של HA** (סעיף 1). זה מחזיר את ה-add-on ואת ה-options. אם הגיבוי כלל את share, הוא מחזיר גם את ה-DB הישן.
   - **או להתקין מחדש:** להסיר את המאגר עם `#feature/batch-dec14-d`, להוסיף שוב את `https://github.com/idoeilon/AffiliateFinder` (main = 0.9.1), Uninstall/Install, ולהזין את ה-options מצילום המסך.
4. [ ] להפעיל ולוודא בלוג שהריצה היומית כותבת בלי שגיאות SQLite.

### דרך ב: לחזור למצב של לפני העדכון
- להעתיק בחזרה את `backups/pre-migration-v1-affiliate_finder.db`, או את העותק הידני מסעיף 1, אל
  `/share/affiliate-finder/affiliate_finder.db`.
- **מאבדים** כל מה שנאסף מאז העדכון: מוצרים, טיוטות והזמנות.

### אחרי חזרה
- אם רוצים לנסות שוב את 0.12.x, אין צורך בשום פעולה. המיגרציה תרוץ שוב בהפעלה הראשונה.

---

## 7. מה עדיין לא נבדק מול ה-API האמיתי

- **sub ID ב-link.generate:**
  - הפרמטר `custom_parameters` לא מופיע ב-SDK הרשמיים.
  - אם ה-API דוחה אותו, יוצא לינק רגיל, הטיוטה לא מסומנת, וההזמנות מקושרות לפי זמן כמו קודם.
  - לבדוק אחרי כמה ימים אם בדוח "X מתוך Y הזמנות קושרו לפי sub ID" ה-X גדול מ-0.
- **ה-refresh token של TikTok** נשמר ב-DB בטקסט רגיל, בתוך `/share`. מי שיש לו גישה ל-share יכול לקרוא אותו.
