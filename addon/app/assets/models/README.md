# מודלים

- `face_detection_yunet_2023mar.onnx` - זיהוי פנים YuNet מ-[opencv_zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (רישיון MIT).
  משמש את מיקום הפנים בספריית נועה מדברת (`scripts/make_talk_library.py`), את בדיקת העיניים
  (`src/avatar/landmarks.py`) ואת הבדיקה הוויזואלית כש-OpenCV מותקן. ב-add-on (Alpine) אין OpenCV: הבדיקה נשענת על המיקום שנשמר ב-YAML.
