# תמונת הבסיס של נועה

`noa_canonical.png` היא הדמות הקנונית של נועה, כמו בלוגו: שיער פזור עד הכתפיים וטישירט לבן.
התמונה עצמה היא `output/stage4e_demo/noa9_smile_4.png`.

מעכשיו היא תמונת הבסיס של כל קליפ:
- ספריית "נועה מדברת" (`talk_library/`, פתיחת ברירת המחדל של כל ריל).
- קליפ התגובה `reactions/wait.mp4` (ה-fallback).
- הפתיחה של fal (talking-head) ו"נועה מדברת" במעבדת התוכן.

שני הראשונים נוצרים עם `scripts/make_talk_library.py` (library / reaction), עם תקרת עלות ובדיקת זהות.

בדיקת זהות (`src/lab/identity.py`): דמיון פנים של SFace בין הקליפ לתמונה הזו. אותה דמות מקבלת
0.67-0.88, ודמויות אחרות 0.30-0.55. הסף הוא 0.60.

הנתיב מוגדר ב-`avatar.image_path` ב-settings.yaml, או ב-`avatar_image_path` ב-add-on.
הפתיחה כבויה כברירת מחדל (`avatar_enabled: false`).
