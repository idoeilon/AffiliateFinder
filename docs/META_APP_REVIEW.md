# הכנה ל-App Review של Meta

מסמך עבודה להגשת האפליקציה של "נועה מהמטבח" ל-Meta. הוא כולל:

- use case לכל הרשאה, בטקסט מוכן להדבקה באנגלית
- תסריט לסרטון ההדגמה
- השלבים של אימות העסק (Business Verification)

> הממשק והדרישות של Meta משתנים לעיתים קרובות. לפני ההגשה כדאי לפתוח את
> App Dashboard → App Review → Permissions and Features ולוודא את שמות ההרשאות והדרישות העדכניות.

---

## 0. האם בכלל צריך App Review?

| רמת גישה | מה היא מאפשרת | מה צריך |
|---|---|---|
| **Standard Access** | גישה לנתונים של חשבונות **שיש להם תפקיד באפליקציה** (Admin / Developer / Tester), כלומר הדף והאינסטגרם שלך | כלום. זמין מיד |
| **Advanced Access** | גישה לנתונים של **כל משתמש**, וגם שליחת הודעות למשתמשים בלי תפקיד | App Review + Business Verification |

מה זה אומר בפועל אצלנו:
- **פרסום, תגובות על הפוסטים שלך ונתוני ביצועים:** כולם על נכסים שלך. בדרך כלל Standard Access מספיק.
  לבדוק עם `/check` בטלגרם אחרי חיבור הטוקן.
- **DM לאינסטגרם (`instagram_manage_messages`) למי שהגיב:**
  - המגיבים הם משתמשים זרים, בלי תפקיד באפליקציה. במצב Development ההודעה לא תגיע אליהם.
  - כאן צריך Advanced Access, כלומר App Review ואימות עסק.
  - עד אז, תגובה→לינק עונה באינסטגרם רק בתגובה ציבורית: "הלינק בביו 🔗".
- **האפליקציה צריכה להיות במצב Live** כדי שהתוכן יהיה ציבורי. מצב Live דורש כתובת מדיניות פרטיות.

**סדר מומלץ:**
1. דפים משפטיים: `bio.legal.enabled`, ראו README.
2. Business Verification (סעיף 3).
3. App Review רק ל-`instagram_manage_messages`, ולשאר ההרשאות רק אם `/check` מראה שחסר.

---

## 1. פרטי האפליקציה (App Settings → Basic)

| שדה | ערך |
|---|---|
| Privacy Policy URL | `https://shoppingtimeisrael.github.io/privacy-en.html` |
| Terms of Service URL | `https://shoppingtimeisrael.github.io/terms-en.html` |
| User data deletion | "Data deletion instructions URL" → `https://shoppingtimeisrael.github.io/privacy-en.html` (הסעיף Deletion requests) |
| App icon | הלוגו של נועה, 1024×1024 |
| Category | Shopping / Business and Pages |
| Contact email | אותה כתובת שמופיעה ב-`bio.legal.contact_email` |

---

## 2. use case לכל הרשאה

הטקסטים באנגלית, מוכנים להדבקה בטופס. כל אחד מתאר את הזרימה כפי שהיא בקוד.

### instagram_manage_comments
**מה הקוד עושה:** `src/engage/comment_links.py`
1. קורא את התגובות על הריילס של החשבון ב-7 הימים האחרונים.
2. מזהה מילת מפתח ("לינק", "קישור", "איפה קונים").
3. עונה פעם אחת לכל משתמש בכל פוסט.

> Our Instagram business account ("Noa from the Kitchen") posts short product-recommendation Reels
> for home and kitchen items. Followers often comment "link" to ask where to buy the product.
> We use instagram_manage_comments to read comments on our own media, detect such requests
> (keyword match only), and reply once to that comment - either with a private reply carrying
> the affiliate link, or publicly with "the link is in our bio". We only read comments on media
> owned by our account. We do not store comment text; we keep the commenter's ID and the comment
> ID for up to 90 days only to avoid replying twice. Replies are rate-limited (max 30 per hour).

### instagram_manage_messages
**מה הקוד עושה:** private reply על תגובה (`POST /{ig-user-id}/messages` עם `recipient.comment_id`).
הודעה אחת, רק למי שביקש את הלינק בתגובה. אין שיחה ואין הודעות יזומות.

> When a user comments on our Reel asking for the product link, we send exactly one private
> reply to that comment with the affiliate link and an affiliate disclosure. This is the
> "comment-to-DM" flow: it is always initiated by the user's comment, uses the private-reply
> endpoint tied to that comment, and we never send unsolicited or promotional messages,
> follow-ups or bulk messages. Message content is not stored. Without this permission users
> would have to search our bio page for the product, which is a worse experience.

### instagram_manage_insights
**מה הקוד עושה:** `src/analytics/insights.py`
- מושך פעם ביום מדדים של הריילס שלנו: views, reach, likes, comments, saves, shares.
- הנתונים משמשים לדוח היומי ולבחירה איזה סוג מוצר ופתיח לפרסם.

> We read insights (views, reach, likes, comments, saves, shares) for Reels published by our own
> Instagram account, once a day. The numbers feed a private daily report to the account owner and
> help decide which product categories and video openings perform better. Only aggregate metrics
> of our own media are read; no data about individual users is collected.

### read_insights
**מה הקוד עושה:** אותו דבר בדף הפייסבוק: מספר הצפיות בריילס של הדף שלנו (`blue_reels_play_count`).

> We read video insights (Reel play count) for Reels published by our own
> Facebook Page, once a day, for a private performance report to the Page owner. Only aggregate
> metrics of our own Page content are used.

### הרשאות נוספות שהקוד משתמש בהן (לבדוק שהן קיימות בטוקן)
- **פרסום:** `pages_manage_posts`, `pages_read_engagement`, `instagram_basic`, `instagram_content_publish`, `business_management`
- **תגובה→לינק בפייסבוק:** `pages_read_user_content`, `pages_manage_engagement`
- **DM באינסטגרם:** `pages_messaging`, יחד עם `instagram_manage_messages`

---

## 3. אימות עסק (Business Verification)

1. **Meta Business Suite → Settings → Business info:** לוודא ששם העסק, הכתובת והטלפון
   **זהים בדיוק** למסמך הרשמי, כולל איות וסימני פיסוק.
2. **Settings → Security Center → Start verification.** אם הכפתור לא מופיע, קודם צריך לקשר
   את האפליקציה לתיק העסקי: App Dashboard → App Settings → Basic → Business portfolio.
3. **פרטי העסק:** בוחרים מדינה (ישראל), שם רשמי, כתובת, טלפון ואתר.
   האתר יכול להיות כתובת ה-GitHub Pages של דף הביו.
4. **מסמך רשמי** שבו מופיעים שם העסק והכתובת. לעוסק פטור או מורשה: תעודת עוסק ממע"מ, או אישור
   פתיחת תיק במס הכנסה. לחברה: תעודת התאגדות. אם הכתובת לא מופיעה במסמך, מוסיפים חשבון חשמל או
   טלפון על שם העסק.
5. **אימות קשר**, אחת מהשיטות שמוצעות:
   - קוד בטלפון או במייל של העסק
   - אימות דומיין: קובץ HTML או meta-tag בדף הביו. הדף נמצא ב-repo שלך, אז אפשר להוסיף קובץ בקלות.
6. **המתנה:** בדרך כלל כמה ימי עבודה. במקרה של דחייה מקבלים סיבה, ואפשר להגיש שוב עם מסמך מתאים יותר.

---

## 4. תסריט לסרטון ההדגמה (screencast)

Meta דורשת סרטון שמראה כל הרשאה בשימוש, מנקודת המבט של המשתמש.

**הכנות:**
- הקלטת מסך באנגלית, עם כתוביות או קריינות באנגלית. אם הממשק בעברית, להוסיף כתובית שמסבירה.
- חשבון אינסטגרם נוסף לבדיקה (טסטר באפליקציה), שממנו מגיבים.
- טיוטה שכבר פורסמה כריל. `comment_links_enabled: true`.
- אורך: 2–4 דקות. סרטון אחד לכל ההרשאות, או אחד לכל הרשאה.

**שלבים:**
1. **פתיחה (10 שניות):** כתובית: "Noa from the Kitchen - comment-to-link for product Reels".
2. **התחברות:** מראים את מסך ה-Facebook Login. בוחרים את הדף ואת חשבון האינסטגרם ומאשרים את ההרשאות.
   - מבצעים את זה דרך Graph API Explorer, או דרך מסך ההתחברות של ה-System User.
   - לפי הדרישות, ההרשאות המבוקשות צריכות להיראות על המסך.
3. **הריל:** מראים את הריל המפורסם בחשבון.
4. **instagram_manage_comments:**
   - מהחשבון השני כותבים בתגובה "link".
   - כתובית: "Our server checks new comments every 15 minutes (shortened for the demo)".
   - לצורך ההדגמה אפשר להוריד את `interval_minutes` ל-1.
5. **instagram_manage_messages:**
   - בחשבון השני מופיעה הודעה פרטית עם הלינק ושורת הגילוי.
   - בריל מופיעה תשובה ציבורית: "שלחתי לך בפרטי 💌".
   - כתובית: "One private reply per user, only after the user's own comment".
6. **הלינק:** לוחצים על הלינק בהודעה. נפתח דף המוצר ב-AliExpress.
7. **instagram_manage_insights + read_insights:**
   - מראים את הדוח היומי בטלגרם: שורות הביצועים (views, reach) של הריל ושל הפוסט בפייסבוק.
   - כתובית: "Daily private report for the account owner".
8. **פרטיות:** פותחים את `privacy-en.html` ומדגישים את הסעיפים "Not stored" ו-"Deletion requests".
9. **סיום:** כתובית: "No unsolicited messages · affiliate disclosure on every reply · AI persona disclosed".

**טעויות נפוצות שגורמות לדחייה:**
- הסרטון לא מראה את מסך ההתחברות עם ההרשאות.
- ההרשאה מוצגת אבל לא רואים בסרטון את התוצאה שלה, למשל ה-DM עצמו.
- הטקסט בטופס מתאר משהו שלא מופיע בסרטון.
- כתובת מדיניות הפרטיות לא נטענת, או שאין בה הוראות מחיקה.
