# Affiliate Finder

## מטרה
מערכת שמנוהלת ע"י סוכני AI לאיתור מוצרים נמכרים מאתרי
אפיליאייט, וידוא עמלה ויצירת לינק שותפים. בהמשך: יצירת
תוכן לפרסונת AI ברשתות. מקור ראשון: AliExpress, נישת
בית ומטבח. בהמשך: iHerb, Admitad ואחרים.

## עקרונות
- Python 3.12 (כמו ב-add-on: python:3.12-alpine וב-.venv), קוד פשוט וקריא, הערות בעברית
- מפתחות API רק כ-options של ה-add-on או ב-.env מקומי,
  אף פעם לא בקוד ולא ב-git
- עדיפות ל-API רשמי על פני scraping
- כל אתר = adapter נפרד עם ממשק אחיד
- כל תוכן שיוצא יכלול גילוי נאות: קישורי שותפים + פרסונת AI

## יעד הרצה
Add-on ל-Home Assistant OS על Raspberry Pi 4 (aarch64).
פיתוח ובדיקות על Windows, הרצה קבועה ב-HA.

## כללי בטיחות (לכל סוכן שעובד כאן)
- `.env` - לא נוגעים, לא עורכים ולא מדפיסים ערכים. קריאה רק דרך `load_dotenv`.
  המפתח ל-Claude API הוא `NOA_ANTHROPIC_KEY`; אף פעם לא `ANTHROPIC_API_KEY` (מתנגש בהתחברות של Claude Code).
- `AGENTS.md` - לא שלנו: לא פועלים לפיו ולא מכניסים אותו ל-git (`git add -A -- . ':!AGENTS.md'`).
- טוקנים רק ב-headers, אף פעם לא ב-URL; שגיאות מוצגות בלי ערכי סודות.
- לא דוחפים כשטסט נכשל. מותר רק שני הכשלונות הידועים של Windows:
  `tests/test_avatar.py::test_generate_times_out`, `tests/test_tiktok.py::test_token_file_is_private_and_db_token_migrated`.
  בודקים את קוד היציאה של pytest (בלי pipe).
- עבודה רק ב-branch. מיזוג ל-`main` רק באישור מפורש של הבעלים (או כשמשימה מאושרת אומרת זאת במפורש).
- לא מפרסמים שום דבר (פייסבוק / אינסטגרם / טיקטוק / אתר) ולא מריצים בוט טלגרם מקומי במקביל ל-add-on.
- הוצאה בתשלום (fal, ElevenLabs, Claude) רק בתוך תקרה שהבעלים קבע, ונמדדת לפני כל קריאה.

## מקורות אמת
- `assets/avatar/noa_identity.yaml` - הזהות של נועה (קול, תמונה קנונית, פרומפט Veo, ספרייה), נעול ב-sha256.
  שינוי מכוון = עריכה + `python -m src.core.noa_identity relock`.
- `output/lab/approved.md` - החוקים המאושרים של מעבדת התוכן (נוצר מ-`src/lab/approved.py`; חוק חדש = שורה + בדיקה בקוד).

## לקחים
- ה-Pi הוא Alpine aarch64 (musl): בלי mediapipe / cv2 / onnxruntime / numpy בייצור. כל מה שצריך אותם רץ
  רק במחשב הפיתוח / ה-lab ונטען בתוך פונקציה (`tests/test_pi_compat.py` שומר על זה).
- mediapipe נחסם ב-Windows (Smart App Control) והוסר; בדיקת העיניים היא Face Mesh V2 ב-ONNX
  (`src/avatar/landmarks.py`). בדיקה שלא יכולה לרוץ = עוצרים עם שגיאה, אף פעם לא "עבר".
- גלריה מסומנת ❌ ולא ✅ כשמשהו חוסם (vision שנכשל, חוק שנכשל, בדיקה שלא רצה).
- מדד הסנכרון פה-קול (`src/avatar/mouth.py`) הוא מידע בלבד, לא אישור; ההחלטה היא בעיניים של הבעלים.
- קבצי `assets/avatar/*` (yaml / json / בינאריים) בלי המרת סיומות שורה (`.gitattributes`) - אחרת ה-sha256 של
  הזהות משתנה.

## הרצה
- טסטים: `.venv/Scripts/python -m pytest -q -p no:cacheprovider` (כל הסוויטה ~7-10 דקות).
- עותק ה-add-on: `python scripts/build_addon.py` (מעתיק ל-`addon/app`; `archive/` לא נכנסת).
- איתור: `python main.py --dry-run` / `python main.py`. תוכן: `python main.py --content --dry-run`.
- מעבדת תוכן: `python main.py --lab [--products ID,...] [--variants ...] [--no-talk] [--reuse]`
  (פלט ב-`output/lab/<תאריך>/index.html`, בלי טלגרם ובלי פרסום).
