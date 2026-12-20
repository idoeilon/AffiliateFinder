"""הכנת התמונות לתבנית התמונות: הפרדת מוצר מרקע, טקסט (OCR מדומה), אזור נקי ודירוג."""

import shutil
from pathlib import Path

import pytest

from PIL import Image, ImageDraw

from src.content import image_prep as ip

TSV_HEAD = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"


def plain_product(path: Path, hole: bool = True) -> Path:
    img = Image.new("RGB", (800, 800), (250, 250, 250))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((250, 200, 550, 650), 40, fill=(60, 120, 200))
    if hole:   # חלק לבן בתוך המוצר - לא אמור להפוך לשקוף
        d.ellipse((330, 300, 470, 440), fill=(250, 250, 250))
    img.save(path)
    return path


def busy_product(path: Path) -> Path:
    img = Image.new("RGB", (800, 800))
    d = ImageDraw.Draw(img)
    for i in range(0, 800, 40):
        for j in range(0, 800, 40):
            d.rectangle((i, j, i + 39, j + 39), fill=((i * 7) % 256, (j * 5) % 256, (i + j) % 256))
    img.save(path)
    return path


def test_parse_boxes_keeps_confident_words():
    tsv = (TSV_HEAD
           + "5\t1\t1\t1\t1\t1\t10\t20\t100\t40\t91\tSALE\n"
           + "5\t1\t1\t1\t1\t2\t0\t0\t10\t10\t30\tNOISE\n"
           + "5\t1\t1\t1\t1\t3\t0\t0\t10\t10\t95\t|:\n")
    assert ip.parse_boxes(tsv) == [(10, 20, 110, 60)]


def test_plain_background_gives_cutout_with_filled_holes(tmp_path):
    info = ip.analyze("image_1", plain_product(tmp_path / "p.jpg"), tmp_path)
    assert info.plain_bg and info.cutout and info.cutout.exists()
    x0, y0, x1, y1 = info.bbox
    assert abs(x0 - 250) < 12 and abs(y0 - 200) < 12 and abs(x1 - 551) < 12 and abs(y1 - 651) < 12
    with Image.open(info.cutout) as cut:
        alpha = cut.getchannel("A")
        assert alpha.getpixel((cut.width // 2, 170)) == 255     # החור הלבן בתוך המוצר מלא
        assert alpha.getpixel((2, 2)) == 0                      # הרקע שקוף
    assert info.full_frame_ok and not info.big_text


def test_light_product_on_white_is_not_hollow(tmp_path):
    """מוצר בהיר (נירוסטה) עם קו מתאר חלש על לבן: ה-cutout מלא, לא "חלול"."""
    img = Image.new("RGB", (800, 800), (255, 255, 255))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((200, 100, 600, 700), 50, fill=(236, 236, 238), outline=(226, 226, 228), width=2)
    d.rectangle((200, 100, 600, 150), fill=(120, 120, 125))       # פס כהה למעלה
    d.rectangle((260, 600, 540, 660), fill=(30, 40, 90))          # צג למטה
    img.save(tmp_path / "s.jpg")
    info = ip.analyze("image_1", tmp_path / "s.jpg", tmp_path)
    assert info.white_bg and info.cutout_box
    with Image.open(info.cutout) as cut:
        alpha = cut.getchannel("A")
        x0, y0 = info.cutout_box[:2]
        assert alpha.getpixel((400 - x0, 400 - y0)) == 255       # מרכז המוצר הבהיר לא שקוף
        assert alpha.getpixel((2, 2)) == 0


def test_busy_background_has_no_cutout_but_has_bbox(tmp_path):
    info = ip.analyze("image_1", busy_product(tmp_path / "b.jpg"), tmp_path)
    assert not info.plain_bg and info.cutout is None
    x0, y0, x1, y1 = info.bbox
    assert 0 <= x0 < x1 <= 800 and 0 <= y0 < y1 <= 800


def test_big_text_allows_only_clean_crop(tmp_path):
    path = plain_product(tmp_path / "t.jpg")
    ocr = lambda p: [(40, 40, 760, 130)]       # שורת טקסט גדולה בראש התמונה
    info = ip.analyze("image_1", path, tmp_path, ocr)
    assert info.big_text and not info.full_frame_ok and info.usable
    assert info.cutout is None                                 # cutout היה מביא את הטקסט
    assert not ip.intersects(info.clean_box, (40, 40, 760, 130))
    assert info.clean_box[1] >= 130
    for box in ip.detail_boxes(info):
        assert not ip.intersects(box, (40, 40, 760, 130))


def test_small_text_is_kept_out_of_details_only(tmp_path):
    path = plain_product(tmp_path / "s.jpg")
    info = ip.analyze("image_1", path, tmp_path, lambda p: [(600, 740, 660, 760)])
    assert not info.big_text and info.clean_box == (0, 0, 800, 800)
    assert all(not ip.intersects(b, (600, 740, 660, 760)) for b in ip.detail_boxes(info))


def test_ranking_prefers_clean_images_and_drops_text_without_clean_area(tmp_path):
    media = {"image_1": plain_product(tmp_path / "a.jpg"), "image_2": plain_product(tmp_path / "b.jpg"),
             "image_3": busy_product(tmp_path / "c.jpg")}
    text = {"a.jpg": [(40, 40, 760, 130)],                    # טקסט גדול, יש אזור נקי
            "b.jpg": [(0, y, 800, y + 60) for y in range(0, 800, 110)]}   # טקסט בכל מקום
    infos = ip.prepare_images(media, tmp_path / "w", lambda p: text.get(Path(p).name, []))
    assert [i.key for i in infos] == ["image_3", "image_1"]
    assert infos[0].full_frame_ok and not infos[1].full_frame_ok


def test_all_text_images_fall_back_to_best_crop(tmp_path):
    media = {"image_1": plain_product(tmp_path / "a.jpg")}
    rows = [(0, y, 800, y + 60) for y in range(0, 800, 110)]
    infos = ip.prepare_images(media, tmp_path / "w", lambda p: rows)
    assert len(infos) == 1 and infos[0].clean_box


def test_small_text_under_8_percent_gets_product_crop_not_rejected(tmp_path):
    """מידות / חיצים מפוזרים בכל התמונה (פחות מ-8%, בלי כותרת): אין אזור נקי של 22%, אבל
    יש crop קטן יותר בלי טקסט שמשאיר את המוצר."""
    path = plain_product(tmp_path / "d.jpg")
    labels = [(x, y, x + 70, y + 40) for x in (60, 330, 600) for y in (60, 700)] + \
             [(60, 380, 130, 420), (600, 380, 670, 420)]           # 8 תוויות של 2800 פיקסל = 3.5%
    info = ip.analyze("image_1", path, tmp_path, lambda p: labels)
    assert info.big_text and info.usable and 0.03 < info.text_area < 0.08
    assert all(not ip.intersects(info.clean_box, b) for b in labels)
    assert ip.overlap(info.clean_box, (250, 200, 550, 650)) > 0


def test_infographic_with_headline_stays_rejected(tmp_path):
    path = plain_product(tmp_path / "i.jpg")
    boxes = [(40, 40, 760, 100)] + [(x, y, x + 40, y + 20) for x in (100, 400, 700)
                                    for y in (250, 450, 650)]     # כותרת + 9 תוויות קטנות בכל התמונה
    info = ip.analyze("image_1", path, tmp_path, lambda p: boxes)
    assert info.text_area < 0.08 and not ip.small_text(info.size, info.text_boxes)   # כותרת של 6.75%
    assert not info.usable


def test_filter_boxes_drops_tiny_and_giant_false_text():
    boxes = [(0, 0, 100, 10),       # 1% מגובה 1000 - כתב זעיר
             (0, 0, 200, 40),       # 4% - טקסט אמיתי
             (0, 0, 600, 330)]      # 33% - חפץ שזוהה כאותיות (קווי מתקן)
    assert ip.filter_boxes((1000, 1000), boxes) == [(0, 0, 200, 40)]
    assert ip.OCR_MIN_CONF == 80


def test_ocr_failure_is_not_fatal(tmp_path):
    def broken(path):
        raise RuntimeError("tesseract boom")
    info = ip.analyze("image_1", plain_product(tmp_path / "p.jpg"), tmp_path, broken)
    assert info.text_boxes == [] and info.usable


def test_tesseract_missing_returns_none(monkeypatch):
    monkeypatch.setattr(ip.shutil, "which", lambda name: None)
    assert ip.tesseract_boxes() is None


def test_rapidocr_quads_become_boxes_and_noise_is_dropped(monkeypatch):
    import sys
    import types

    class FakeRapid:
        def __call__(self, path):
            return [([[10, 20], [110, 22], [109.6, 60.4], [9, 58]], "HOT SALE", 0.93),
                    ([[0, 0], [5, 0], [5, 5], [0, 5]], "ab", 0.99),            # רעש (פחות מ-3 תווים)
                    ([[0, 0], [50, 0], [50, 20], [0, 20]], "BRAND", 0.40)], 0.1  # ביטחון נמוך
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", types.SimpleNamespace(RapidOCR=FakeRapid))
    assert ip.rapidocr_boxes()(Path("x.jpg")) == [(9, 20, 110, 60)]
    assert ip.make_ocr_boxes() is not None


def test_make_ocr_boxes_falls_back_to_tesseract_and_none(monkeypatch):
    monkeypatch.setattr(ip, "rapidocr_boxes", lambda min_conf=60: None)
    monkeypatch.setattr(ip, "tesseract_boxes", lambda langs="", min_conf=60: "tesseract")
    assert ip.make_ocr_boxes() == "tesseract"
    assert ip.make_ocr_boxes(engine="rapidocr") is None
    monkeypatch.setattr(ip, "tesseract_boxes", lambda langs="", min_conf=60: None)
    assert ip.make_ocr_boxes() is None


FIXTURES = Path(__file__).resolve().parent / "fixtures" / "image_template"


def _has_rapidocr() -> bool:
    try:
        import rapidocr_onnxruntime  # noqa: F401
    except ImportError:
        return False
    return True


@pytest.mark.skipif(not _has_rapidocr(), reason="rapidocr לא מותקן")
def test_real_rapidocr_finds_sale_banner_and_not_products(tmp_path):
    ocr = ip.rapidocr_boxes()
    for name in ("sponge_3", "spice_3", "box_3"):
        info = ip.analyze("image_1", FIXTURES / f"{name}.jpg", tmp_path, ocr)
        assert info.big_text and info.clean_box[1] >= 121, name
    for name in ("sponge_1", "spice_1", "spice_2"):
        assert not ip.analyze("image_1", FIXTURES / f"{name}.jpg", tmp_path, ocr).big_text, name


@pytest.mark.skipif(not shutil.which("tesseract"), reason="tesseract לא מותקן")
def test_real_tesseract_finds_sale_banner_and_not_products(tmp_path):
    """באנר "HOT SALE" (לבן על אדום) מזוהה; תוויות הצנצנות לא נחשבות טקסט."""
    ocr = ip.tesseract_boxes()
    for name in ("sponge_3", "spice_3", "box_3"):
        info = ip.analyze("image_1", FIXTURES / f"{name}.jpg", tmp_path, ocr)
        assert info.big_text and info.clean_box[1] >= 121, name
    for name in ("sponge_1", "spice_1", "spice_2"):
        assert not ip.analyze("image_1", FIXTURES / f"{name}.jpg", tmp_path, ocr).big_text, name


# ---------- פסים בשוליים וקולאז'ים ----------

def noisy_photo(size=(800, 800), seed=0) -> Image.Image:
    """"צילום" עמוס (רעש צבעוני) - אין בו שורות שטוחות."""
    import random
    rnd = random.Random(seed)
    small = Image.new("RGB", (size[0] // 8, size[1] // 8))
    small.putdata([(rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
                   for _ in range(small.width * small.height)])
    return small.resize(size, Image.NEAREST)


def test_white_band_under_photo_is_trimmed(tmp_path):
    img = Image.new("RGB", (800, 800), (255, 255, 255))
    img.paste(noisy_photo((800, 680)), (0, 0))          # צילום + פס לבן של 15% למטה
    img.save(tmp_path / "band.jpg")
    info = ip.analyze("image_1", tmp_path / "band.jpg", tmp_path)
    assert info.trimmed is not None and info.trimmed[3] <= 690
    assert info.path.name == "image_1.trim.jpg" and info.size[1] == info.trimmed[3]
    assert info.usable and not info.collage


def test_studio_background_is_not_trimmed(tmp_path):
    info = ip.analyze("image_1", plain_product(tmp_path / "p.png"), tmp_path)
    assert info.trimmed is None and info.plain_bg and not info.collage


def test_before_after_collage_is_rejected(tmp_path):
    img = Image.new("RGB", (800, 800), (255, 255, 255))
    img.paste(noisy_photo((800, 390), 1), (0, 0))
    img.paste(noisy_photo((800, 395), 2), (0, 405))      # קו הפרדה לבן דק באמצע
    img.save(tmp_path / "collage.jpg")
    info = ip.analyze("image_1", tmp_path / "collage.jpg", tmp_path)
    assert info.collage and not info.usable
    side = Image.new("RGB", (800, 800), (255, 255, 255))   # גם צד-לצד
    side.paste(noisy_photo((392, 800), 3), (0, 0))
    side.paste(noisy_photo((392, 800), 4), (408, 0))
    side.save(tmp_path / "side.jpg")
    assert ip.analyze("image_2", tmp_path / "side.jpg", tmp_path).collage


def test_single_photo_with_wide_wall_is_not_a_collage(tmp_path):
    img = noisy_photo()
    img.paste(Image.new("RGB", (800, 120), (240, 240, 240)), (0, 300))   # קיר בהיר רחב באמצע
    img.save(tmp_path / "wall.jpg")
    assert not ip.analyze("image_1", tmp_path / "wall.jpg", tmp_path).collage
    assert not ip.analyze("image_2", busy_product(tmp_path / "grid.png"), tmp_path).collage


def test_collage_never_used_even_as_fallback(tmp_path):
    img = Image.new("RGB", (800, 800), (255, 255, 255))
    img.paste(noisy_photo((800, 390), 1), (0, 0))
    img.paste(noisy_photo((800, 395), 2), (0, 405))
    img.save(tmp_path / "collage.jpg")
    assert ip.prepare_images({"image_1": tmp_path / "collage.jpg"}, tmp_path / "w") == []
    found = ip.prepare_images({"image_1": tmp_path / "collage.jpg",
                               "image_2": busy_product(tmp_path / "ok.png")}, tmp_path / "w2")
    assert [i.key for i in found] == ["image_2"]


def test_logo_strip_cuts_the_thinnest_side():
    # לוגו בפינה שמאלית עליונה, רחב ונמוך: הפס העליון (10%) ולא השמאלי (22%)
    assert ip.logo_strip((800, 800), (0.02, 0.02, 0.2, 0.08)) == (0, 80, 800, 800)
    # לוגו צר וגבוה בצד ימין: הפס הימני
    assert ip.logo_strip((800, 800), (0.92, 0.3, 0.98, 0.6)) == (0, 0, 720, 800)


def test_logo_hint_crops_image_and_keeps_focus(tmp_path):
    path = busy_product(tmp_path / "b.jpg")
    hint = {"logo": (0.02, 0.02, 0.2, 0.08), "scene": "in_use", "detail": (0.5, 0.5, 0.7, 0.7)}
    info = ip.analyze("image_1", path, tmp_path, hint=hint)
    assert info.size == (800, 720) and info.path.name == "image_1.nologo.jpg"
    assert info.scene == "in_use"
    assert info.focus == (400, 320, 560, 480)                      # מוזז לפי החיתוך
    first = ip.detail_boxes(info)[0]                                # התקריב הראשון = הפרט
    assert first[0] <= 400 and first[1] <= 320 and first[2] >= 560 and first[3] >= 480


def test_in_use_images_come_first(tmp_path):
    media = {"image_1": plain_product(tmp_path / "a.jpg"), "image_2": busy_product(tmp_path / "b.jpg")}
    infos = ip.prepare_images(media, tmp_path / "w")
    assert [i.key for i in infos] == ["image_1", "image_2"]        # בלי hints: לפי הציון (רקע נקי)
    infos = ip.prepare_images(media, tmp_path / "w2", hints={"image_2": {"scene": "in_use"}})
    assert [i.key for i in infos] == ["image_2", "image_1"]


def test_in_use_image_keeps_scene_and_details_only_on_product(tmp_path):
    """צילום בשימוש על רקע אחיד בצבע (שולחן עץ): בלי cutout, ותקריב רק על הפרט מה-vision."""
    img = Image.new("RGB", (800, 800), (178, 157, 126))
    ImageDraw.Draw(img).rounded_rectangle((250, 200, 550, 650), 40, fill=(60, 120, 200))
    img.save(tmp_path / "u.jpg")
    hint = {"scene": "in_use", "detail": (0.4, 0.7, 0.6, 0.8)}
    info = ip.analyze("image_1", tmp_path / "u.jpg", tmp_path, hint=hint)
    assert info.cutout is None and info.scene == "in_use"
    boxes = ip.detail_boxes(info)
    assert len(boxes) == 1 and boxes[0][1] <= 560 and boxes[0][3] >= 640


def test_vision_product_box_centers_busy_image(tmp_path):
    path = busy_product(tmp_path / "b.jpg")
    info = ip.analyze("image_1", path, tmp_path, hint={"scene": "in_use", "product": (0.5, 0.5, 0.9, 0.9)})
    assert info.bbox == (400, 400, 720, 720)


def test_text_inside_product_detail_is_not_marketing_text(tmp_path):
    """ספרות בצג של המשקל (OCR מזהה אותן) בתוך הפרט מה-vision: לא "טקסט גדול", והפרט נשאר לתקריב."""
    path = busy_product(tmp_path / "b.jpg")
    screen = (300, 560, 400, 620)                 # "186" בצג
    hint = {"scene": "in_use", "detail": (0.35, 0.68, 0.55, 0.8)}
    info = ip.analyze("image_1", path, tmp_path, lambda p: [screen], hint)
    assert not info.big_text and info.text_boxes == [] and info.focus == (280, 544, 440, 640)
    other = ip.analyze("image_2", path, tmp_path, lambda p: [screen])      # בלי hint - כמו קודם
    assert other.text_boxes == [screen]
    # שטח הטקסט "הגולמי" (לאישור text_graphic) נמדד לפני הפטור של הפרט
    assert info.raw_text_area == other.raw_text_area > 0


def test_text_graphic_flag_counts_only_the_shown_region(tmp_path):
    """כותרת גדולה למעלה והריל מציג רק את החלק הנקי - לא "text_graphic"; כותרת בתוך הפרט (פטורה
    כטקסט של המוצר ולכן מוצגת) - כן."""
    path = busy_product(tmp_path / "b.jpg")
    title = (100, 20, 700, 120)
    shown_clean = ip.analyze("image_1", path, tmp_path, lambda p: [title])
    assert shown_clean.raw_text_area > ip.TEXT_GRAPHIC_AREA and not shown_clean.text_graphic
    inside = ip.analyze("image_2", path, tmp_path, lambda p: [title], {"detail": (0.1, 0.0, 0.9, 0.2)})
    assert inside.text_graphic
