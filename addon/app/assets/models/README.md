# מודלים

- `face_detection_yunet_2023mar.onnx` - זיהוי פנים YuNet מ-[opencv_zoo](https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet) (רישיון MIT).
  משמש את `scripts/annotate_faces.py` (מיקום הפנים בקליפי התגובה של נועה) ואת הבדיקה הוויזואלית
  כש-OpenCV מותקן. ב-add-on (Alpine) אין OpenCV: הבדיקה נשענת על המיקום שנשמר ב-YAML.
