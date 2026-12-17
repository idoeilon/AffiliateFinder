# הכנה לאישור ול-audit של TikTok (Content Posting API)

המקבילה ל-[META_APP_REVIEW.md](META_APP_REVIEW.md) עבור TikTok for Developers.

> הדרישות והטפסים של TikTok משתנים. לפני ההגשה לבדוק את
> Content Posting API → Content Sharing Guidelines ואת דף ה-audit העדכני.

---

## 0. שני שלבים נפרדים

| שלב | מה נותן | מגבלות עד אליו |
|---|---|---|
| **App review** (אישור האפליקציה עם Login Kit + Content Posting API, scope `video.publish`) | אפשר לקבל refresh token ולפרסם דרך ה-API | עד ה-audit: פרסום **פרטי בלבד** (`SELF_ONLY`), ומספר מוגבל של משתמשים ביום |
| **Audit** של ה-API client | פרסום ציבורי (`PUBLIC_TO_EVERYONE` וכו') | — |

**מה כבר מוכן בקוד** (`src/publish/tiktok.py`):
- `privacy_level: SELF_ONLY` כברירת מחדל.
- `is_aigc: true` לתוכן AI.
- `brand_content` לקישורי שותפים. הוא כבוי אוטומטית ב-SELF_ONLY, כי TikTok לא מאפשרת תוכן ממותג פרטי.
- מצב ידני (`tiktok_manual`): עד שיש אישור, הבוט שולח לטלגרם את הסרטון ואת הכיתוב להעלאה מהנייד.

---

## 1. פרטי האפליקציה (developers.tiktok.com → Manage apps)

| שדה | ערך |
|---|---|
| App name / icon | Noa from the Kitchen, הלוגו 1024×1024 |
| Category | Lifestyle / Shopping |
| Description | ראו הטקסט בהמשך |
| Terms of Service URL | `https://shoppingtimeisrael.github.io/terms-en.html` |
| Privacy Policy URL | `https://shoppingtimeisrael.github.io/privacy-en.html` |
| Platform | Web. כתובת האתר = דף הביו |
| Products | Login Kit + Content Posting API (Direct Post) |
| Scopes | `user.info.basic`, `video.publish` |
| Redirect URI | כתובת שבשליטתך, לקבלת ה-code בהתחברות החד-פעמית |

**Description (להדבקה):**
> Noa from the Kitchen is an AI persona account that publishes short videos recommending home and
> kitchen products. The account owner reviews and approves every video in a private Telegram chat
> before it is published. The app uses the Content Posting API to upload the approved video to the
> owner's own TikTok account, marked as AI-generated content and as branded content (affiliate
> links). The app only posts to the account that authorized it and does not access other users' data.

---

## 2. ההגשה של app review

1. **סרטון הדגמה** (ב-sandbox), 1–3 דקות:
   1. התחברות עם Login Kit. במסך ההסכמה רואים את ה-scope `video.publish`.
   2. טיוטה מגיעה לטלגרם עם תצוגה מקדימה של הסרטון ושל הכיתוב, והבעלים לוחץ ✅.
   3. בלוג או בטלגרם: "🎵 TikTok: פורסם (SELF_ONLY)".
   4. הסרטון מופיע בחשבון כפרטי, עם התווית AI-generated.
2. **הסבר לכל scope** (להדבקה):
   - `user.info.basic`: "Identify the connected account and show its name before posting."
   - `video.publish`: "Upload owner-approved videos directly to the owner's own account."
3. **תשובה:** בדרך כלל תוך כמה ימים. דחייה מגיעה עם סיבה.

---

## 3. ה-audit (לפרסום ציבורי)

TikTok בודקת שהממשק עומד ב-**Content Sharing Guidelines**.
הדרישות העיקריות מול המצב שלנו:

| דרישה | אצלנו (0.14, עם `tiktok_interactive: true`) |
|---|---|
| להציג למשתמש את שם החשבון (creator_info) לפני הפרסום | ✅ שם החשבון ו-@username בהודעת ההגדרות בטלגרם |
| המשתמש בוחר את רמת הפרטיות, **בלי ערך ברירת מחדל**, מתוך האפשרויות של creator_info | ✅ כפתור לכל רמה מ-`privacy_level_options`. שום רמה לא מסומנת מראש, ואי אפשר לפרסם בלי לבחור |
| אפשרויות Comment / Duet / Stitch כבויות כברירת מחדל, והמשתמש מדליק אותן | ✅ שלושה כפתורי הדלקה, כבויים בהתחלה. אפשרות שהחשבון חוסם לא מוצגת ונשלחת כבויה |
| גילוי תוכן מסחרי (Your brand / Branded content), עם הסבר על התוויות | ✅ כפתור "תוכן ממותג", כבוי בהתחלה, עם הסבר על התווית "Paid partnership". תוכן ממותג עם "רק אני" נחסם עם הסבר |
| הצהרת הסכמה: "By posting, you agree to TikTok's Music Usage Confirmation" (ועם Branded content גם Branded Content Policy) | ✅ בהודעה, מעל כפתור הפרסום. משתנה לפי מצב התוכן הממותג |
| מגבלת אורך הסרטון לפי `max_video_post_duration_sec` | ✅ נבדקת עם ffprobe לפני ההודעה ולפני כל פרסום (גם בלי interactive). סרטון ארוך מדי לא נשלח |
| תצוגה מקדימה של הסרטון לפני הפרסום | ✅ הסרטון נשלח לטלגרם עם הטיוטה |
| הודעה למשתמש שהפרסום עשוי לקחת כמה דקות, ומעקב אחרי הסטטוס | ✅ בהודעת ההגדרות, ו-`status/fetch` אחרי הפרסום |
| לא להוסיף לסרטון סימני מים או לוגו של האפליקציה | ✅ אין סימני מים |

**לפני ה-audit:**
1. להדליק `tiktok_interactive` (או `/enable tiktok_interactive`).
2. לצלם את הזרימה בטלגרם לסרטון ההדגמה: הודעת ההגדרות, בחירת פרטיות, הדלקת אפשרויות ותוכן ממותג, פרסום וסטטוס.
3. ב-Description של האפליקציה להסביר שהממשק הוא בוט טלגרם פרטי של בעל החשבון.

---|---|---|
| להציג למשתמש את שם החשבון (creator_info) לפני הפרסום | הקוד קורא ל-`creator_info` אבל לא מציג | להוסיף את שם החשבון להודעת האישור בטלגרם |
| המשתמש בוחר את רמת הפרטיות, **בלי ערך ברירת מחדל**, מתוך האפשרויות של creator_info | הערך קבוע ב-settings (`privacy_level`) | כפתורי בחירה בטלגרם לכל סרטון. בלי זה ה-audit צפוי להיכשל |
| אפשרויות Comment / Duet / Stitch כבויות כברירת מחדל, והמשתמש מדליק אותן | קבועות ב-settings | אותם כפתורים |
| גילוי תוכן מסחרי (Your brand / Branded content), עם הסבר על התוויות | `brand_content: true` קבוע | להציג בהודעת האישור את התווית שתופיע |
| הצהרת הסכמה: "By posting, you agree to TikTok's Music Usage Confirmation" (ועם Branded content גם Branded Content Policy) | אין | שורה בהודעת האישור, לפני הכפתור |
| תצוגה מקדימה של הסרטון לפני הפרסום | יש. הסרטון נשלח לטלגרם | — |
| הודעה למשתמש שהפרסום עשוי לקחת כמה דקות, ומעקב אחרי הסטטוס | יש. `status/fetch` והודעה בטלגרם | — |
| לא להוסיף לסרטון סימני מים או לוגו של האפליקציה | אין סימני מים | — |


---

## 4. אחרי האישור

1. התחברות חד-פעמית עם Login Kit, וקבלת refresh token.
2. הדבקה ב-add-on: `tiktok_refresh_token`, `tiktok_client_key`, `tiktok_client_secret`.
3. `tiktok_enabled: true`, `tiktok_manual: false`. לבדוק עם `/check` בטלגרם.
4. הטוקן מתחלף מעצמו. החדש נשמר ב-`/data/runtime_secrets.json` של ה-add-on, ולא ב-DB.
5. אחרי ה-audit: `tiktok.privacy_level: PUBLIC_TO_EVERYONE` ב-settings.yaml.
