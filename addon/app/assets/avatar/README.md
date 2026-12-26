# תמונת הבסיס של נועה

`noa_canonical.png` היא הדמות הקנונית של נועה, כמו בלוגו: שיער פזור עד הכתפיים וטישירט לבן.
התמונה עצמה היא `output/stage4e_demo/noa9_smile_4.png`.

מעכשיו היא תמונת הבסיס של כל קליפ:
- ספריית "נועה מדברת" (`talk_library/`, פתיחת ברירת המחדל של כל ריל).
- הפתיחה של fal (talking-head) ו"נועה מדברת" במעבדת התוכן.

הספרייה נוצרת עם `scripts/make_talk_library.py library` (או `scripts/talk_library_v2.py`), עם תקרת עלות,
בדיקת זהות ובדיקת עיניים. קליפ התגובה `wait.mp4` יצא משימוש: `archive/reactions/`.

בדיקת זהות (`src/lab/identity.py`): דמיון פנים של SFace בין הקליפ לתמונה הזו. אותה דמות מקבלת
0.67-0.88, ודמויות אחרות 0.30-0.55. הסף הוא 0.60.

הנתיב מוגדר ב-`avatar.image_path` ב-settings.yaml, או ב-`avatar_image_path` ב-add-on.
הפתיחה כבויה כברירת מחדל (`avatar_enabled: false`).
