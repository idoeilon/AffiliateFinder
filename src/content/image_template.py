"""תבנית התמונות (למוצרים בלי וידאו שמיש): ריל בקצב של יוצרת תוכן, לא מצגת.

- קצב: חיתוך כל 1-1.5 שניות, בהפסקות בין המילים בקריינות. מעברים קצרים: whip (תנועה מהירה
  עם טשטוש תנועה) ו-zoom-punch (כניסה בזום שנבלם).
- תנועה: parallax / 2.5D כשאפשר להפריד את המוצר מהרקע (src/content/image_prep.py, Pillow בלבד):
  הרקע זז לאט לכיוון אחד והמוצר (עם צל) מתקרב וזז לכיוון השני. בלי הפרדה - zoom/pan חכם
  לכיוון מלבן המוצר.
- סצנות: תקריב פרטים (crop), "בעיה ← פתרון" (חלק הבעיה דהוי וקר, הפתרון נכנס ב-punch בצבע מלא),
  וכרטיס מחיר בסוף.
- 3 תבניות משנה (VARIANTS) שמתחלפות בסבב; השם נשמר בטיוטה (template_variant) ולולאת הלמידה
  משווה ביניהן.
- כללי הפריסה הקיימים נשמרים: שכבת טקסט אחת (עם כתוביות אין קופסאות טקסט בסצנות, והכתוביות
  נעצרות כשכרטיס המחיר עולה), הכל בתוך ה-safe zone, ו-manifest לבדיקה הוויזואלית.
- גם ל"וידאו קודם": כשהסרטון של המוכר נגמר לפני הקריינות, ההשלמה היא סצנות מהתבנית הזו
  (shots_between) במקום לחזור על אותם קטעים.

כל shot מרונדר לקטע נפרד (כמו הסצנות הקיימות), כך שהחיבור, הקריינות והכתוביות לא משתנים.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from src.content.image_prep import Box, ImageInfo, detail_boxes

log = logging.getLogger(__name__)

VARIANTS = {
    "img_parallax": "תמונות · parallax",
    "img_problem": "תמונות · בעיה ← פתרון",
    "img_details": "תמונות · תקריבים",
}
# מעבדה בלבד (feature/greenscreen), לא בסבב של הייצור: חיתוכים על הביטים + callout
LAB_VARIANTS = {"img_beat": "תמונות · על הביט",
                # feature/ai-product-video: קליפ AI של המוצר (שעבר את שער הנאמנות) אחרי הפתיחה, ואז parallax
                "img_aivideo": "וידאו AI · תמונות"}
STATE_KEY = "image_variant_next"

SHOT_MIN, SHOT_TARGET, SHOT_MAX = 1.0, 1.25, 1.5
BROLL_SECONDS = 2.0   # קליפ B-roll בלי אורך מפורש
CARD_MIN, CARD_MAX = 1.5, 2.5
WHIP = 0.10          # אורך תנועת ה-whip (בסוף shot ובתחילת הבא)
WHIP_BLUR = 0.08     # הטשטוש בכל צד של החיתוך: יחד לכל היותר MAX_WHIP_BLUR (המוצר לא נשאר מטושטש)
MAX_WHIP_BLUR = 0.2
PUNCH = 0.22         # אורך ה-zoom-punch בכניסה
PUNCH_ZOOM = 0.18
WHIP_ZOOM = 0.25
# סוג המעברים: whip_punch (ברירת המחדל) / punch (רק zoom-punch) / cut (חיתוך נקי, בלי מעברים)
TRANSITIONS = "whip_punch"


@dataclass
class Shot:
    start: float
    duration: float
    kind: str               # hidden / parallax / hero / detail / problem / solution / card
    image: str = ""         # image_1 ...
    box: Box | None = None  # חלון התקריב (detail)
    enter: str = ""         # "" / whip / punch
    exit: str = ""          # "" / whip
    scene: int = 0          # הסצנה בתסריט שה-shot שייך לה (לטקסט על המסך)
    direction: int = 1      # כיוון התנועה (מתחלף)
    video: str = ""         # broll: קובץ הווידאו
    video_start: float = 0.0  # broll: מאיזו שנייה בקליפ
    callout: Box | None = None  # img_beat: טבעת סביב הפרט מה-vision (בקואורדינטות התמונה)

    @property
    def end(self) -> float:
        return round(self.start + self.duration, 3)


# ---------- סבב התבניות ----------

def next_variant(db_path: Path | None, key: str = "") -> str:
    """התבנית הבאה בסבב (נשמר ב-state). בלי DB - לפי המזהה, כדי שיהיה יציב."""
    names = list(VARIANTS)
    if not db_path:
        return names[sum(map(ord, key)) % len(names)]
    from src.core.events import get_state, set_state
    try:
        current = get_state(db_path, STATE_KEY) or names[0]
        index = names.index(current) if current in names else 0
        set_state(db_path, STATE_KEY, names[(index + 1) % len(names)])
        return names[index]
    except Exception as exc:
        log.warning("סבב תבניות התמונות: %s", type(exc).__name__)
        return names[sum(map(ord, key)) % len(names)]


# ---------- קצב ----------

def _frames(seconds: float) -> float:
    from src.content.video import FPS
    return round(seconds * FPS) / FPS


def word_gaps(words: list, voice_offset: float = 0.0) -> list[float]:
    """אמצע ההפסקה בין כל שתי מילים (בזמן הריל)."""
    return [voice_offset + (a.end + b.start) / 2 for a, b in zip(words, words[1:])]


def pace_cuts(start: float, end: float, gaps: list[float], lo: float | None = None,
              hi: float | None = None, target: float | None = None) -> list[float]:
    """נקודות חיתוך בין start ל-end: כל קטע 1-1.5 שניות, נצמד להפסקה בין מילים כשיש.
    השארית בסוף לא קצרה מ-lo: 1.5-2 שניות = קטע אחרון אחד, 2-2.5 = שני קטעים שווים.
    בלי lo / hi / target - הערכים של המודול (מעבדת התוכן יכולה לשנות אותם)."""
    lo = SHOT_MIN if lo is None else lo
    hi = SHOT_MAX if hi is None else hi
    target = SHOT_TARGET if target is None else target
    cuts: list[float] = []
    t = start
    while end - t > hi:
        remaining = end - t
        if remaining <= 2 * lo:          # 1.5-2: קטע אחרון אחד (עדיף על שניים קצרים משנייה)
            break
        if remaining < hi + lo:          # 2-2.5: שני קטעים שווים בערך
            middle = t + remaining / 2
            near = [g for g in gaps if t + lo <= g <= end - lo]
            cut = min(near, key=lambda g: abs(g - middle)) if near else middle
            cuts.append(_frames(cut))
            break
        options = [g for g in gaps if t + lo <= g <= min(t + hi, end - lo)]
        cut = min(options, key=lambda g: abs(g - (t + target))) if options else t + target
        cut = _frames(cut)
        cuts.append(cut)
        t = cut
    return cuts


def card_start(total: float, gaps: list[float], last_scene: float) -> float:
    """תחילת כרטיס המחיר: 1.5-2.5 שניות מהסוף (לפי אורך הסצנה האחרונה), בהפסקה בין מילים אם יש."""
    length = min(CARD_MAX, max(CARD_MIN, last_scene))
    target = total - length
    near = [g for g in gaps if total - CARD_MAX <= g <= total - CARD_MIN]
    if near:
        target = min(near, key=lambda g: abs(g - target))
    return _frames(target)


def scene_at(bounds: list[float], t: float) -> int:
    """אינדקס הסצנה בתסריט שהזמן t נופל בה (bounds = זמני ההתחלה)."""
    index = 0
    for i, b in enumerate(bounds):
        if t + 1e-6 >= b:
            index = i
    return index


# ---------- תכנון ----------

class _Picker:
    """מחלק את התמונות בין ה-shots: גיבורים מתמונות שמותר להציג במלואן, תקריבים מכולן."""

    def __init__(self, infos: list[ImageInfo]):
        self.infos = infos
        self.full = [i for i in infos if i.full_frame_ok] or infos
        self.cut = [i for i in self.full if i.cutout]
        # תקריבים לסירוגין בין התמונות (לא כל התקריבים של אותה תמונה ברצף)
        self.boxes = {i.key: detail_boxes(i) for i in infos}
        per_image = [[(i.key, b) for b in self.boxes[i.key]] for i in infos]
        self.details = [row[k] for k in range(max(map(len, per_image), default=0))
                        for row in per_image if k < len(row)]
        self.n_hero = self.n_cut = self.n_detail = self.n_wide = 0

    def hero(self) -> ImageInfo:
        info = self.full[self.n_hero % len(self.full)]
        self.n_hero += 1
        return info

    def parallax(self) -> ImageInfo | None:
        if not self.cut:
            return None
        info = self.cut[self.n_cut % len(self.cut)]
        self.n_cut += 1
        return info

    def detail(self) -> tuple[str, Box]:
        found = self.details[self.n_detail % len(self.details)]
        self.n_detail += 1
        return found


def _hero_shot(picker: _Picker, kind: str = "hero", prefer_parallax: bool = False) -> tuple[str, str, Box | None]:
    """shot "רחב" של המוצר: parallax כשהתמונה מופרדת, אחרת zoom/pan חכם.
    prefer_parallax (תבנית img_parallax) = תמיד parallax כשיש; אחרת מתחלפים בין כל התמונות."""
    picker.n_wide += 1
    # img_parallax: כל shot רחב שני הוא parallax (גם כשיש רק תמונה מופרדת אחת), והשאר מתחלפים
    info = picker.parallax() if prefer_parallax and picker.n_wide % 2 == 1 else None
    if not info and prefer_parallax:   # התור של "לא parallax": תמונה אחרת (בלי הפרדה), אם יש
        others = [i for i in picker.full if not i.cutout]
        if others:
            info = others[picker.n_hero % len(others)]
            picker.n_hero += 1
            return kind, info.key, None
    if not info:
        info = picker.hero()
    if info.cutout:
        return "parallax", info.key, None
    return kind, info.key, None


def _kinds(variant: str, count: int, problem_shots: int) -> list[str]:
    """סדר סוגי ה-shots בגוף הריל לפי התבנית."""
    if variant == "img_problem":
        problem = max(1, min(problem_shots, count - 1)) if count > 1 else 0
        rest = ["solution"] + [("detail" if i % 2 == 0 else "hero") for i in range(count)]
        return (["problem"] * problem + rest)[:count]
    if variant == "img_details":
        return [("hero" if i % 3 == 2 else "detail") for i in range(count)]
    return [("hero" if i % 2 == 0 else "detail") for i in range(count)]   # img_parallax


def _transitions(shots: list[Shot]) -> None:
    """מעבר לכל חיתוך: whip בין shots מאותו סוג "רחב", punch כשנכנסים לתקריב / לפתרון / למחיר.
    TRANSITIONS = punch: רק punch; cut: בלי מעברים בכלל."""
    if TRANSITIONS == "cut":
        for shot in shots:
            shot.enter = shot.exit = ""
        return
    for prev, cur in zip(shots, shots[1:]):
        if prev.kind == "hidden" or cur.kind == "broll":
            continue                      # מהפתיחה (crossfade) ואל וידאו: חיתוך נקי
        if prev.kind == "broll" or cur.kind in ("detail", "solution", "card") or TRANSITIONS == "punch":
            cur.enter = "punch"
        else:
            prev.exit, cur.enter = "whip", "whip"


def plan_body(start: float, end: float, gaps: list[float], kinds: list[str] | None,
              picker: _Picker, bounds: list[float], variant: str = "img_parallax",
              direction: int = 1) -> list[Shot]:
    """ה-shots בין start ל-end (בלי כרטיס מחיר)."""
    edges = [start, *pace_cuts(start, end, gaps), end]
    count = len(edges) - 1
    if kinds is None:
        first_scene_end = bounds[1] if len(bounds) > 1 else end
        problem = sum(1 for a in edges[:-1] if a < first_scene_end - 0.3)
        kinds = _kinds(variant, count, problem)
    shots = []
    for i, (a, b) in enumerate(zip(edges, edges[1:])):
        kind = kinds[i % len(kinds)]
        box = None
        if kind == "detail":
            key, box = picker.detail()
        elif kind in ("hero", "solution"):
            kind_used, key, box = _hero_shot(picker, kind, variant == "img_parallax")
            kind = "solution" if kind == "solution" else kind_used
        else:   # problem
            key = picker.hero().key
        shots.append(Shot(start=round(a, 3), duration=round(b - a, 3), kind=kind, image=key, box=box,
                          scene=scene_at(bounds, a), direction=direction if i % 2 == 0 else -direction))
    return shots


MAX_REPEAT = 2    # אותה תמונה לכל היותר פעמיים ברצף
MAX_PER_VIDEO = 3   # ואותה תמונה לכל היותר ב-3 shots בכל הסרטון (כשיש תמונות אחרות)


def _look(shot: Shot) -> tuple:
    """מה רואים ב-shot: התמונה + המסגור (תקריב לפי החלון; אחרת הסוג)."""
    return shot.image, shot.box if shot.box else shot.kind


MAX_WIDE_IN_USE = 1   # צילום בשימוש עם פרט מה-vision (צג, כפתורים): לכל היותר shot רחב אחד


def _to_detail(shot: Shot, box: Box) -> None:
    """shot -> תקריב על box (shot של "בעיה" נשאר בגוון הבעיה)."""
    shot.box = box
    if shot.kind != "problem":
        shot.kind = "detail"


def diversify(shots: list[Shot], picker: _Picker) -> None:
    """חוקי ה-shots אחרי התכנון, לפי הסדר:
    0. אותה תמונה לכל היותר ב-MAX_PER_VIDEO shots בכל הסרטון: מעבר לזה - תמונה שעוד לא הגיעה לתקרה
       (רחב אם מותר להציג אותה במלואה, אחרת תקריב). כשכל התמונות בתקרה - נשאר (אין ברירה).
    1. אותה תמונה לא יותר מ-MAX_REPEAT פעמים ברצף (מחליפים לתמונה הכי פחות בשימוש; אין תמונה
       שמותר להציג במלואה - תקריב מתמונה אחרת).
    2. צילום בשימוש עם פרט (המשקל מתחת לצלחת): לכל היותר MAX_WIDE_IN_USE shots רחבים, השאר על הפרט
       - אחרת רואים בעיקר את האוכל ולא את המוצר.
    3. שני shots רצופים לא נראים אותו דבר: חלון תקריב אחר של אותה תמונה, או תקריב מתמונה אחרת.
    shots מוסתרים (פתיחה) וכרטיס המחיר לא נספרים."""
    by_key = {i.key: i for i in picker.infos}
    wide: dict[str, int] = {}

    def capped(key: str) -> bool:
        info = by_key.get(key)
        return bool(info and info.scene == "in_use" and info.focus and picker.boxes.get(key))

    def wide_ok(key: str) -> bool:
        return not capped(key) or wide.get(key, 0) < MAX_WIDE_IN_USE

    body = [s for s in shots if s.kind not in ("hidden", "card")]

    def room(used: list[str], exclude: str) -> list:
        return [x for x in picker.infos if x.key != exclude and picker.boxes.get(x.key)
                and used.count(x.key) < MAX_PER_VIDEO]

    for i, shot in enumerate(body):
        used = [b.image for b in body[:i]]
        if used.count(shot.image) >= MAX_PER_VIDEO and room(used, shot.image):
            alt = min(room(used, shot.image), key=lambda x: used.count(x.key))
            wide_alt = not shot.box and alt in picker.full and wide_ok(alt.key)
            shot.image = alt.key
            if not wide_alt:
                _to_detail(shot, picker.boxes[alt.key][0])
            if shot.kind == "parallax" and not alt.cutout:
                shot.kind = "hero"
        recent = body[max(0, i - MAX_REPEAT):i]
        if len(recent) == MAX_REPEAT and all(r.image == shot.image for r in recent):
            pool = picker.infos if shot.box else picker.full
            others = [x for x in pool if x.key != shot.image and picker.boxes.get(x.key)
                      and (shot.box or wide_ok(x.key))]
            close = [x for x in picker.infos if x.key != shot.image and picker.boxes.get(x.key)]
            others = [x for x in others if used.count(x.key) < MAX_PER_VIDEO] or others
            close = [x for x in close if used.count(x.key) < MAX_PER_VIDEO] or close
            if others or close:
                alt = min(others or close, key=lambda x: used.count(x.key))   # הכי פחות בשימוש
                shot.image = alt.key
                if shot.box or not others:
                    _to_detail(shot, picker.boxes[alt.key][0])
                if shot.kind == "parallax" and not alt.cutout:
                    shot.kind = "hero"
        if not shot.box and capped(shot.image):
            if wide_ok(shot.image):
                wide[shot.image] = wide.get(shot.image, 0) + 1
            else:
                _to_detail(shot, picker.boxes[shot.image][0])      # הפרט (הצג) מה-vision
        prev = body[i - 1] if i else None
        if prev and _look(prev) == _look(shot):
            boxes = [b for b in picker.boxes.get(shot.image, []) if b != prev.box]
            if boxes:
                taken = [b.box for b in body[:i] if b.image == shot.image]
                _to_detail(shot, min(boxes, key=lambda b: taken.count(b)))
            else:
                alts = [x for x in picker.infos if x.key != shot.image and picker.boxes.get(x.key)]
                alts = [x for x in alts if used.count(x.key) < MAX_PER_VIDEO] or alts
                if alts:
                    alt = min(alts, key=lambda x: used.count(x.key))
                    shot.image = alt.key
                    _to_detail(shot, picker.boxes[alt.key][0])


def callout_window(info: ImageInfo, focus: Box, aspect: float = 9 / 16) -> Box:
    """חלון ביחס המסך סביב הפרט: פי 2.2 מהפרט (לפחות 45% מרוחב התמונה), בתוך התמונה."""
    iw, ih = info.size
    fx0, fy0, fx1, fy1 = focus
    w = min(iw, max((fx1 - fx0) * 2.2, iw * 0.45, (fy1 - fy0) * 2.2 * aspect))
    h = w / aspect
    if h > ih:
        h, w = ih, ih * aspect
    cx, cy = (fx0 + fx1) / 2, (fy0 + fy1) / 2
    x0 = min(max(0, cx - w / 2), iw - w)
    y0 = min(max(0, cy - h / 2), ih - h)
    return (round(x0), round(y0), round(x0 + w), round(y0 + h))


def add_callout(shots: list[Shot], by_key: dict[str, ImageInfo], bounds: list[float]) -> Shot | None:
    """img_beat: shot אחד בסצנת התכונות (מ-bounds[1], שם הקריינות מתארת את המוצר) הופך לתקריב
    עם טבעת סביב הפרט מה-vision. heuristic: ה-vision לא נותן שם לפרט, אז לא בודקים מילה מסוימת."""
    feature_start = bounds[1] if len(bounds) > 1 else 0.0
    body = [s for s in shots if s.kind not in ("hidden", "broll", "card")]
    for shot in sorted(body, key=lambda s: (s.start < feature_start - 1e-6, s.start)):
        info = by_key.get(shot.image)
        focus = getattr(info, "focus", None) if info else None
        if focus:
            shot.kind, shot.box, shot.callout = "detail", callout_window(info, focus), focus
            return shot
    for shot in body:   # הפרט לא בתמונה של אף shot: התמונה הראשונה שיש לה פרט
        info = next((i for i in by_key.values() if getattr(i, "focus", None)), None)
        if info:
            shot.kind, shot.image, shot.box, shot.callout = "detail", info.key, callout_window(info, info.focus), info.focus
            return shot
    return None


def plan_shots(variant: str, infos: list[ImageInfo], total: float, bounds: list[float],
               words: list | None = None, voice_offset: float = 0.0, hidden: float = 0.0,
               with_card: bool = True, broll: list[dict] | None = None,
               beats: list[float] | None = None) -> list[Shot]:
    """כל ה-shots של הריל: (פתיחה מוסתרת) + (B-roll) + גוף בקצב הקריינות + כרטיס מחיר.

    bounds = זמני ההתחלה של סצנות התסריט (לטקסט על המסך ולשלב ה"בעיה").
    hidden = הזמן שקליפ הפתיחה של נועה מכסה: shot אחד סטטי וזול (לא רואים אותו).
    broll = קליפי וידאו אחרי הפתיחה (img_broll): [{"file", "start", "seconds"}], כל אחד shot אחד;
    אחריהם התמונות כמו ב-img_parallax."""
    picker = _Picker(infos)
    gaps = word_gaps(words or [], voice_offset)
    if variant == "img_beat" and beats:
        gaps = sorted(beats)     # החיתוכים נצמדים לביטים במקום להפסקות בין מילים
    total = _frames(total)
    shots: list[Shot] = []
    body_start = 0.0
    if hidden >= SHOT_MIN:
        body_start = _frames(hidden)
        shots.append(Shot(start=0.0, duration=body_start, kind="hidden", image=picker.full[0].key))
    last_scene = total - (bounds[-1] if len(bounds) > 1 else 0.0)
    card = card_start(total, gaps, last_scene) if with_card else total
    for clip in broll or []:
        seconds = _frames(min(float(clip.get("seconds") or BROLL_SECONDS), card - body_start - SHOT_MIN))
        if seconds < SHOT_MIN:
            break
        shots.append(Shot(start=body_start, duration=seconds, kind="broll", video=str(clip["file"]),
                          video_start=float(clip.get("start") or 0.0), scene=scene_at(bounds, body_start)))
        body_start = round(body_start + seconds, 3)
    card = max(card, body_start + SHOT_MIN) if with_card else card
    if card - body_start >= SHOT_MIN:
        # img_aivideo: אחרי קליפ ה-AI - התמונות כמו ב-img_parallax
        body_variant = "img_parallax" if variant == "img_aivideo" else variant
        body = plan_body(body_start, card, gaps, None, picker, bounds, body_variant)
        diversify(body, picker)
        if not hidden and not broll and TRANSITIONS != "cut":
            body[0].enter = "punch"    # פתיחה ב-zoom-punch: עוצר את הגלילה
        if variant == "img_beat":
            add_callout(body, {i.key: i for i in infos}, bounds)
        shots += body
    if with_card:
        info = picker.cut[0] if picker.cut else picker.full[0]
        shots.append(Shot(start=card, duration=round(total - card, 3), kind="card", image=info.key,
                          scene=len(bounds) - 1))
    _transitions(shots)
    return shots


def shots_between(start: float, end: float, infos: list[ImageInfo], words: list | None = None,
                  voice_offset: float = 0.0, direction: int = 1) -> list[Shot]:
    """השלמה ל"וידאו קודם" (הסרטון נגמר): תקריבים ו-parallax של אותו מוצר, בקצב הקריינות."""
    picker = _Picker(infos)
    shots = plan_body(start, end, word_gaps(words or [], voice_offset), ["detail", "hero"], picker,
                      [0.0], direction=direction)
    diversify(shots, picker)
    if TRANSITIONS != "cut":
        shots[0].enter = "punch"
    _transitions(shots)
    return shots


# ---------- לוחות (Pillow) ----------

def fill_window(region: Box, product: Box, aspect: float) -> Box:
    """crop חכם: החלון הגדול ביותר ביחס המסך (9:16) בתוך region, ממורכז על המוצר.

    התמונה ממלאת תמיד את כל המסך (בלי פסים ובלי רקע מטושטש). מוצר רחב מהחלון - ראו wide_window."""
    rx0, ry0, rx1, ry1 = region
    rw, rh = rx1 - rx0, ry1 - ry0
    h = rh
    w = h * aspect
    if w > rw:
        w, h = rw, rw / aspect
    fx0, fy0, fx1, fy1 = product
    cx, cy = (fx0 + fx1) / 2, (fy0 + fy1) / 2
    x0 = min(max(rx0, cx - w / 2), rx1 - w)
    y0 = min(max(ry0, cy - h / 2), ry1 - h)
    return round(x0), round(y0), round(x0 + w), round(y0 + h)


MAX_WIDE = 1.35    # לוח רחב לכל היותר פי 1.35 מהמסך (pan של Ken Burns על מוצר רחב)


def wide_window(region: Box, product: Box, window: Box, max_wide: float = MAX_WIDE) -> Box:
    """מוצר רחב מחלון ה-9:16: מרחיבים את החלון (עד max_wide, באותו גובה) כדי שהמוצר ייכנס,
    וה-Ken Burns עובר עליו מצד לצד. מוצר שנכנס - אותו חלון."""
    x0, y0, x1, y1 = window
    w = x1 - x0
    need = min(max_wide, (product[2] - product[0]) * 1.06 / w)
    if need <= 1.0:
        return window
    rx0, _, rx1, _ = region
    nw = min(w * need, rx1 - rx0)
    cx = (product[0] + product[2]) / 2
    nx0 = min(max(rx0, cx - nw / 2), rx1 - nw)
    return round(nx0), y0, round(nx0 + nw), y1


# ---------- סטודיו: מוצר על רקע לבן -> חתוך על רקע מעוצב ----------
# תמונה על רקע לבן לא מוצגת כמו שהיא (פסים לבנים, מוצר קטן): המוצר חתוך (בלי הרקע הלבן) על רקע
# מעוצב, וממלא לפחות MIN_FILL מגובה המסך. הגדלה פרופורציונלית בלבד (בלי מתיחה), ובלי רקע מטושטש.
STUDIO_FILL = 0.62      # גובה המוצר מגובה המסך (היעד)
MIN_FILL = 0.60         # המינימום שמותר (מוצר רחב: הלוח מתרחב, ה-pan עובר לאורכו)
STUDIO_CY = 0.40        # מרכז המוצר (חלק מגובה המסך) - מעל הכתוביות (~66%)
STUDIO_MARGIN = 0.92    # המוצר תופס לכל היותר כזה מרוחב הלוח
# רקעים: (למעלה, למטה, הילה מאחורי המוצר). מוצר בלי צבע (נירוסטה, לבן, שחור) - הראשון;
# מוצר צבעוני - הרקע עם הגוון הרחוק ביותר משלו
PALETTES = {
    "peach": ((252, 230, 212), (226, 168, 136), (255, 243, 232)),
    "sage": ((222, 234, 218), (150, 176, 150), (244, 250, 240)),
    "sky": ((222, 234, 248), (142, 172, 210), (244, 249, 255)),
    "butter": ((252, 240, 204), (222, 196, 122), (255, 250, 230)),
}
PALETTE_HUES = {"peach": 0.06, "sage": 0.33, "sky": 0.6, "butter": 0.13}


def product_palette(cut) -> str:
    """בחירת רקע לפי הגוון הממוצע של המוצר (פיקסלים לא שקופים)."""
    import colorsys
    small = cut.copy()
    small.thumbnail((64, 64))
    load = small.load()
    px = [load[x, y] for y in range(small.height) for x in range(small.width) if load[x, y][3] > 200]
    if not px:
        return "peach"
    r, g, b = (sum(p[c] for p in px) / len(px) / 255 for c in range(3))
    h, s, _ = colorsys.rgb_to_hsv(r, g, b)
    if s < 0.18:
        return "peach"
    return max(PALETTE_HUES, key=lambda k: min(abs(h - PALETTE_HUES[k]), 1 - abs(h - PALETTE_HUES[k])))


def studio_background(size: tuple[int, int], palette: str = "peach", cy: float = STUDIO_CY):
    """רקע מעוצב: מעבר צבע מלמעלה למטה, הילה בהירה מאחורי המוצר ו"משטח" בתחתית.
    מחושב ברזולוציה נמוכה ומוגדל (מעברי צבע רכים - בלי טשטוש של תמונה)."""
    from PIL import Image
    top, bottom, glow = PALETTES.get(palette, PALETTES["peach"])
    w, h = size
    sw, sh = max(2, w // 8), max(2, h // 8)
    img = Image.new("RGB", (sw, sh))
    px = img.load()
    gx, gy = sw / 2, sh * cy
    reach = max(sw, sh) * 0.55
    floor = 0.80
    for y in range(sh):
        v = y / (sh - 1)
        base = [a + (b - a) * v for a, b in zip(top, bottom)]
        if v > floor:   # משטח: קצת כהה יותר, כדי שלמוצר יהיה "על מה לעמוד"
            base = [c * (1 - 0.10 * (v - floor) / (1 - floor)) for c in base]
        for x in range(sw):
            d = min(1.0, ((x - gx) ** 2 + ((y - gy) * 0.8) ** 2) ** 0.5 / reach)
            k = (1 - d) ** 2 * 0.85
            px[x, y] = tuple(round(c + (g - c) * k) for c, g in zip(base, glow))
    return img.resize((w, h), Image.BICUBIC)


def studio_product(cut, plate_w: int, fill: float = STUDIO_FILL):
    """המוצר החתוך בגודל הלוח (פרופורציונלי) עם צל רך מתחתיו. מחזיר (שכבה, שוליים, גובה המוצר)."""
    from PIL import Image, ImageFilter
    from src.content.video import H
    box = cut.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox() or (0, 0, *cut.size)
    cut = cut.crop(box)
    scale = min(H * fill / cut.height, plate_w * STUDIO_MARGIN / cut.width)
    size = (max(1, round(cut.width * scale)), max(1, round(cut.height * scale)))
    cut = cut.resize(size, Image.LANCZOS)
    if scale > 1.25:   # הגדלה: חידוד קל, כדי שהמוצר לא ייראה רך
        cut = cut.filter(ImageFilter.UnsharpMask(radius=2, percent=70, threshold=2))
    pad = 70
    canvas = Image.new("RGBA", (cut.width + 2 * pad, cut.height + 2 * pad), (0, 0, 0, 0))
    shadow = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    alpha = cut.getchannel("A").point(lambda v: round(v * 0.34))
    shadow.paste(Image.new("RGBA", cut.size, (60, 40, 30, 255)), (pad + 10, pad + 26), alpha)
    canvas = Image.alpha_composite(canvas, shadow.filter(ImageFilter.GaussianBlur(20)))
    canvas.alpha_composite(cut, (pad, pad))
    return canvas, pad, cut.height


def studio_width(cut) -> int:
    """רוחב הלוח: 1080, או רחב יותר (עד MAX_WIDE) כשמוצר רחב לא מגיע ל-MIN_FILL בגובה."""
    from src.content.video import H, W
    box = cut.getchannel("A").point(lambda v: 255 if v > 40 else 0).getbbox() or (0, 0, *cut.size)
    aspect = (box[2] - box[0]) / max(1, box[3] - box[1])
    need = H * MIN_FILL * aspect / STUDIO_MARGIN
    return W if need <= W else min(round(W * MAX_WIDE / 2) * 2, round(need / 2) * 2 + 2)


def _problem_tone(plate):
    """שלב ה"בעיה": דהוי, כהה וקר יותר."""
    from PIL import Image, ImageEnhance
    plate = ImageEnhance.Brightness(ImageEnhance.Color(plate).enhance(0.25)).enhance(0.82)
    r, g, b = plate.split()
    return Image.merge("RGB", (r.point(lambda v: v * 0.94), g, b.point(lambda v: min(255, v * 1.06 + 6))))


def studio_plate(info: ImageInfo, out: Path, problem: bool = False) -> tuple[Path, tuple[float, float], bool]:
    """הלוח של תמונה על רקע לבן: המוצר חתוך על רקע מעוצב, ממלא לפחות MIN_FILL מהגובה."""
    from PIL import Image
    from src.content.video import H, W
    with Image.open(info.cutout) as raw:
        cut = raw.convert("RGBA")
    pw = studio_width(cut)
    plate = studio_background((pw, H), product_palette(cut)).convert("RGBA")
    layer, _, _ = studio_product(cut, pw)
    # השכבה סימטרית (אותם שוליים מכל צד), אז מרכז השכבה = מרכז המוצר
    plate.alpha_composite(layer, (round(pw / 2 - layer.width / 2), round(H * STUDIO_CY - layer.height / 2)))
    plate = plate.convert("RGB")
    if problem:
        plate = _problem_tone(plate)
    plate.save(out, "JPEG", quality=92)
    return out, (0.5, STUDIO_CY), pw > W + 2


def hero_plate(info: ImageInfo, out: Path, problem: bool = False) -> tuple[Path, tuple[float, float], bool]:
    """לוח שהתמונה ממלאת (crop חכם סביב המוצר), נקודת המוקד (מרכז המוצר, 0-1), והאם הלוח רחב
    מהמסך (מוצר רחב: pan מצד לצד). גובה הלוח תמיד 1920; רוחב 1080 עד 1080*MAX_WIDE.
    רקע לבן: המוצר חתוך על רקע מעוצב (studio_plate).
    problem = דהוי, כהה וקר יותר (שלב ה"בעיה")."""
    from PIL import Image
    from src.content.video import H, W
    if info.white_bg:
        return studio_plate(info, out, problem)
    with Image.open(info.path) as raw:
        img = raw.convert("RGB")
    region = info.clean_box or (0, 0, *img.size)
    window = fill_window(region, info.bbox, W / H)
    window = wide_window(region, info.bbox, window)
    bx0, by0, bx1, by1 = info.bbox
    sx = H / (window[3] - window[1])
    pw = max(W, round((window[2] - window[0]) * sx / 2) * 2)
    plate = img.crop(window).resize((pw, H), Image.LANCZOS)
    focus = (((bx0 + bx1) / 2 - window[0]) * sx / pw, ((by0 + by1) / 2 - window[1]) * sx / H)
    if problem:
        plate = _problem_tone(plate)
    plate.save(out, "JPEG", quality=92)
    return out, (min(1.0, max(0.0, focus[0])), min(1.0, max(0.0, focus[1]))), pw > W + 2


def _white_crop_on_studio(crop):
    """תקריב שהרקע שלו לבן ואחיד (גם מתמונה שכולה לא "רקע לבן", למשל שרטוט / צילום עם טקסט):
    המוצר מופרד מהרקע הלבן של החלון עצמו ומונח על הרקע המעוצב. אחרת None."""
    from PIL import Image
    from src.content.image_prep import is_white, product_mask
    from src.content.video import H, W
    found = product_mask(crop)
    if not found or not is_white(found[2]):
        return None
    rgba = crop.convert("RGBA")
    rgba.putalpha(found[0])
    plate = studio_background((W, H), product_palette(rgba)).convert("RGBA")
    plate.alpha_composite(rgba.resize((W, H), Image.LANCZOS))
    return plate.convert("RGB")


def detail_plate(info: ImageInfo, box: Box, out: Path, problem: bool = False) -> Path:
    """תקריב (crop ביחס המסך). רקע לבן: הרקע הלבן שנכנס לתקריב מוחלף ברקע המעוצב.
    problem = בגוון של שלב ה"בעיה" (מסגור אחר כשיש מעט תמונות)."""
    from PIL import Image
    from src.content.video import H, W
    with Image.open(info.path) as raw:
        img = raw.convert("RGB")
    if not (info.white_bg and info.cutout_box):
        crop = img.crop(box)
        plate = _white_crop_on_studio(crop) or crop.resize((W, H), Image.LANCZOS)
        (_problem_tone(plate) if problem else plate).save(out, "JPEG", quality=92)
        return out
    with Image.open(info.cutout) as raw:
        cut = raw.convert("RGBA")
    alpha = Image.new("L", img.size, 0)
    alpha.paste(cut.getchannel("A"), info.cutout_box[:2])
    rgba = img.convert("RGBA")
    rgba.putalpha(alpha)
    plate = studio_background((W, H), product_palette(cut)).convert("RGBA")
    plate.alpha_composite(rgba.crop(box).resize((W, H), Image.LANCZOS))
    plate = plate.convert("RGB")
    (_problem_tone(plate) if problem else plate).save(out, "JPEG", quality=92)
    return out


def parallax_layers(info: ImageInfo, folder: Path) -> tuple[Path, Path, tuple[int, int]]:
    """שתי שכבות ל-2.5D: רקע "סטודיו" והמוצר המופרד עם צל רך, בגובה STUDIO_FILL מהמסך.
    רקע לבן - רקע מעוצב (studio_background); רקע אחיד בצבע - מעבר בצבע הרקע של התמונה.
    מחזיר (רקע, מוצר, מרכז המוצר על המסך)."""
    from PIL import Image
    from src.content.video import H, W
    bg_path, fg_path = folder / f"{info.key}.studio.jpg", folder / f"{info.key}.fg.png"
    with Image.open(info.cutout) as raw:
        cut = raw.convert("RGBA")
    if info.white_bg:
        studio_background((W, H), product_palette(cut)).save(bg_path, "JPEG", quality=92)
    else:
        base = info.bg_color
        light = tuple(min(255, round(c + (255 - c) * 0.35)) for c in base)
        dark = tuple(round(c * 0.72) for c in base)
        # רדיאלי: בהיר במרכז-מעלה, כהה בשוליים (קטן ואז מוגדל - זול)
        small_w, small_h = W // 8, H // 8
        grad = Image.new("RGB", (small_w, small_h))
        px = grad.load()
        cx, cy = small_w / 2, small_h * 0.42
        reach = (small_w ** 2 + small_h ** 2) ** 0.5 * 0.6
        for y in range(small_h):
            for x in range(small_w):
                r = min(1.0, ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5 / reach)
                px[x, y] = tuple(round(a + (b - a) * r) for a, b in zip(light, dark))
        grad.resize((W, H), Image.BICUBIC).save(bg_path, "JPEG", quality=92)
    # שכבת המוצר זזה (drift) וה"מצלמה" מתקרבת: בלי לוח רחב, ועם מרווח קטן בצדדים
    layer, _, _ = studio_product(cut, round(W * 0.94))
    layer.save(fg_path)
    # overlay ממרכז את השכבה, והיא סימטרית - מרכז המוצר ב-STUDIO_CY
    center = (W // 2, round(H * STUDIO_CY))
    return bg_path, fg_path, center


# ---------- ffmpeg ----------

def _num(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".") or "0"


def motion(duration: float, z0: float, z1: float, fx: tuple[float, float], fy: tuple[float, float],
           enter: str = "", exit: str = "", direction: int = 1) -> str:
    """scale+crop על לוח בגובה 1920 (ברוחב 1080 או יותר): zoom מ-z0 ל-z1 ותנועה ממוקד (fx[0], fy[0]) ל-(fx[1], fy[1]),
    עם zoom-punch / whip בכניסה ו-whip ביציאה (+ טשטוש תנועה אופקי בזמן ה-whip)."""
    from src.content.video import FPS, H, W
    d = max(duration, 0.1)
    T = f"(n/{FPS})"
    p = f"clip({T}/{_num(d)},0,1)"
    ease = f"({p}*{p}*(3-2*{p}))"
    zoom = f"({_num(z0)}+{_num(z1 - z0)}*{ease})"
    win = f"max(0,1-{T}/{_num(WHIP)})" if enter == "whip" else "0"
    wout = f"clip(({T}-{_num(d - WHIP)})/{_num(WHIP)},0,1)" if exit == "whip" else "0"
    if enter == "punch":
        zoom += f"*(1+{_num(PUNCH_ZOOM)}*pow(max(0,1-{T}/{_num(PUNCH)}),2))"
    if enter == "whip":
        zoom += f"*(1+{_num(WHIP_ZOOM)}*{win})"
    if exit == "whip":
        zoom += f"*(1+{_num(WHIP_ZOOM)}*{wout})"
    px = f"({_num(fx[0])}+{_num(fx[1] - fx[0])}*{ease})"
    py = f"({_num(fy[0])}+{_num(fy[1] - fy[0])}*{ease})"
    # whip: יוצאים לקצה אחד (direction) ונכנסים מהקצה השני
    edge_out, edge_in = (1, 0) if direction > 0 else (0, 1)
    x = f"(iw-ow)*({px}*(1-{win})*(1-{wout})+{edge_in}*{win}+{edge_out}*{wout})"
    y = f"(ih-oh)*{py}"
    # לפי הגובה: לוח 9:16 - כמו קודם; לוח רחב - נשאר רחב, וה-pan עובר לאורכו
    parts = [f"scale=w=-2:h='trunc({H}*{zoom}/2)*2':eval=frame", f"crop={W}:{H}:x='{x}':y='{y}'"]
    blur = []
    if enter == "whip":
        blur.append(f"lt(t,{_num(WHIP_BLUR)})")
    if exit == "whip":
        blur.append(f"gt(t,{_num(d - WHIP_BLUR)})")
    if blur:
        parts.append(f"avgblur=sizeX=36:sizeY=2:enable='{'+'.join(blur)}'")
    return ",".join(parts)


def whip_blur_seconds(shots: list[dict]) -> float:
    """הטשטוש הרציף הארוך ביותר סביב חיתוך (shots מ-describe): יציאת whip + כניסת whip."""
    longest = 0.0
    for prev, cur in zip(shots, shots[1:]):
        blur = (WHIP_BLUR if prev.get("exit") == "whip" else 0.0) + (WHIP_BLUR if cur.get("enter") == "whip" else 0.0)
        longest = max(longest, blur)
    return round(longest, 3)


def shot_graph(shot: Shot, focus: tuple[float, float] = (0.5, 0.5), parallax_pos: tuple[int, int] | None = None,
               text_fade: bool = True, wide: bool = False) -> str:
    """filter_complex ל-shot אחד. קלטים: [0] לוח/רקע, ([1] המוצר ב-parallax), ואחרון - שכבת הטקסט."""
    from src.content.video import FPS, H, TO_TV, W
    d = shot.duration
    fade = "fade=in:st=0:d=0.3:alpha=1," if text_fade else ""
    if shot.kind == "hidden":
        base = f"[0:v]fps={FPS},scale={W}:{H},setsar=1[base]"
        txt = 1
    elif shot.kind == "broll":
        # וידאו: ממלא את הפריים (חיתוך לאמצע), בלי תנועת מצלמה - הקליפ כבר זז
        base = (f"[0:v]fps={FPS},scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},"
                f"setsar=1,setpts=PTS-STARTPTS[base]")
        txt = 1
    elif parallax_pos is not None:
        # 2.5D: הרקע מתרחק לאט וזז לכיוון אחד, המוצר זז לכיוון השני; מעל שניהם zoom-in של
        # "המצלמה" - כך המוצר גדל יחסית לרקע
        p = f"clip(n/{FPS}/{_num(d)},0,1)"
        cx, cy = parallax_pos
        drift = 40 * shot.direction
        bg = (f"[0:v]fps={FPS},scale=w='trunc({W}*(1.10-0.06*{p})/2)*2':h=-2:eval=frame,"
              f"crop={W}:{H}:x='(iw-ow)*(0.5-{0.5 * shot.direction:g}*{p})':y='(ih-oh)/2'[bg]")
        fg = f"[1:v]fps={FPS},format=rgba[fg]"
        tp = f"clip(t/{_num(d)},0,1)"
        over = (f"[bg][fg]overlay=x='{cx}-overlay_w/2+{drift}*{tp}':y='{cy}-overlay_h/2':"
                f"eval=frame:format=auto,setsar=1")
        camera = motion(d, 1.0, 1.08, (0.5, 0.5), (cy / H, cy / H), shot.enter, shot.exit, shot.direction)
        base = f"{bg};{fg};{over},{camera}[base]"
        txt = 2
    else:
        zooms = {"detail": (1.0, 1.08), "problem": (1.04, 1.12), "card": (1.0, 1.05)}
        z0, z1 = zooms.get(shot.kind, (1.0, 1.16))
        fx, fy = focus
        # Ken Burns: zoom איטי + pan לרוחב. לוח רחב (מוצר רחב) - מצד לצד לאורך כל המוצר;
        # אחרת מצד אחד (לפי כיוון ה-shot) אל מרכז המוצר
        if wide:
            fxs = (0.05, 0.95) if shot.direction > 0 else (0.95, 0.05)
        elif shot.kind in ("detail", "card"):
            fxs = (0.5, fx)
        else:
            fxs = (min(1.0, max(0.0, 0.5 - 0.3 * shot.direction)), fx)
        move = motion(d, z0, z1, fxs, (0.5, fy), shot.enter, shot.exit, shot.direction)
        base = f"[0:v]fps={FPS},setsar=1,{move}[base]"
        txt = 1
    return (f"{base};[{txt}:v]format=rgba,{fade}null[txt];"
            f"[base][txt]overlay=0:0,{TO_TV}[out]")


def render_shot(shot: Shot, info: ImageInfo, overlay: Path, out: Path, ffmpeg: str, folder: Path,
                preset: str = "veryfast", encode: list | None = None, text_fade: bool = True,
                cache: dict | None = None) -> Path:
    """מרנדר shot אחד לקטע mp4 (אותם הגדרות קידוד כמו הסצנות הרגילות)."""
    from src.content.video import COLOR_FLAGS, FPS, _run
    cache = cache if cache is not None else {}
    d = f"{shot.duration:.3f}"
    still = ["-loop", "1", "-framerate", str(FPS), "-t", d, "-i"]
    pos = None
    focus = (0.5, 0.5)
    wide = False
    if shot.kind == "broll":
        inputs = ["-ss", f"{shot.video_start:.3f}", "-t", d, "-i", shot.video]
    elif shot.kind == "parallax" or (shot.kind in ("card", "solution") and info.cutout):
        key = ("parallax", info.key)
        if key not in cache:
            cache[key] = parallax_layers(info, folder)
        bg, fg, pos = cache[key]
        inputs = [*still, str(bg), *still, str(fg)]
    elif shot.callout and shot.box:
        key = ("callout", info.key, shot.box)
        if key not in cache:
            cache[key] = callout_plate(info, shot.box, shot.callout, folder / f"{info.key}.callout{len(cache)}.jpg")
        inputs = [*still, str(cache[key])]
    elif shot.kind in ("detail", "problem") and shot.box:
        problem = shot.kind == "problem"
        key = ("detail", info.key, shot.box, problem)
        if key not in cache:
            cache[key] = detail_plate(info, shot.box, folder / f"{info.key}.detail{len(cache)}.jpg", problem)
        inputs = [*still, str(cache[key])]
    else:
        problem = shot.kind == "problem"
        key = ("hero", info.key, problem)
        if key not in cache:
            cache[key] = hero_plate(info, folder / f"{info.key}.{'problem' if problem else 'hero'}.jpg", problem)
        plate, focus, wide = cache[key]
        inputs = [*still, str(plate)]
    _run([ffmpeg, "-y", "-v", "error", *inputs, *still, str(overlay),
          "-filter_complex", shot_graph(shot, focus, pos, text_fade, wide), "-map", "[out]",
          "-t", d, "-r", str(FPS), "-an",
          "-c:v", "libx264", "-preset", "ultrafast" if shot.kind == "hidden" else preset, *(encode or []),
          "-crf", "22", "-pix_fmt", "yuv420p", *COLOR_FLAGS, str(out)])
    return out


def callout_plate(info: ImageInfo, box: Box, focus: Box, out: Path) -> Path:
    """תקריב (crop ישר ביחס המסך) עם טבעת לבנה-צהובה סביב הפרט."""
    from PIL import Image, ImageDraw
    from src.content.video import H, W
    with Image.open(info.path) as raw:
        img = raw.convert("RGB")
    plate = img.crop(box).resize((W, H), Image.LANCZOS)
    sx, sy = W / (box[2] - box[0]), H / (box[3] - box[1])
    x0, y0 = (focus[0] - box[0]) * sx, (focus[1] - box[1]) * sy
    x1, y1 = (focus[2] - box[0]) * sx, (focus[3] - box[1]) * sy
    # מרווח מהקצה: טבעת שנחתכת בשולי המסך נראית כמו פס (ה-vision פסל את זה) - מקטינים את הריפוד
    edge = 40
    pad = max(0.0, min(28.0, x0 - edge, y0 - edge, W - edge - x1, H - edge - y1))
    ring = (x0 - pad, y0 - pad, x1 + pad, y1 + pad)
    if ring[0] < edge / 2 or ring[1] < edge / 2 or ring[2] > W - edge / 2 or ring[3] > H - edge / 2:
        plate.save(out, "JPEG", quality=92)     # הפרט צמוד לקצה: תקריב בלי טבעת
        return out
    draw = ImageDraw.Draw(plate)
    draw.ellipse(ring, outline=(0, 0, 0), width=16)          # קו מתאר כהה: נראה על כל רקע
    draw.ellipse(ring, outline=(255, 214, 0), width=10)
    plate.save(out, "JPEG", quality=92)
    return out


def describe(shots: list[Shot]) -> list[dict]:
    """תיאור קצר של ה-shots (ל-manifest, לבדיקות ול-demo)."""
    return [{"start": s.start, "end": s.end, "kind": s.kind, "image": s.image,
             "enter": s.enter, "exit": s.exit, **({"video": Path(s.video).name} if s.video else {}),
             **({"callout": list(s.callout)} if s.callout else {})}
            for s in shots]
