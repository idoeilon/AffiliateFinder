"""קליפ התגובה "רגע!" (wait.mp4) יצא משימוש: בארכיון, לא ב-add-on, ואף נתיב בייצור לא משתמש בו."""

import importlib
import re
from pathlib import Path

import pytest
import yaml

from src.avatar import talk
from src.content import runner

ROOT = Path(__file__).resolve().parents[1]


def test_clip_is_in_archive_not_in_assets():
    assert (ROOT / "archive/reactions/wait.mp4").is_file()
    assert (ROOT / "archive/reactions/wait.yaml").is_file()
    assert not (ROOT / "assets/avatar/reactions").exists()


def test_addon_build_has_no_reaction_clip():
    from scripts import build_addon
    assert "archive" not in build_addon.DIRS and "archive" not in build_addon.FILES
    app = ROOT / "addon" / "app"
    assert not (app / "assets/avatar/reactions").exists()
    assert not list(app.rglob("wait.mp4")) and not list(app.rglob("wait.yaml"))
    assert not (app / "src/avatar/reaction.py").exists()


def test_no_production_code_uses_reaction_clips():
    with pytest.raises(ImportError):
        importlib.import_module("src.avatar.reaction")
    assert not hasattr(runner, "opening_for")
    pattern = re.compile(r"avatar\.reaction|reactions/|wait\.mp4|wait\.yaml|reaction_settings|content\.reaction")
    for path in [ROOT / "main.py", *(ROOT / "src").rglob("*.py")]:
        text = path.read_text(encoding="utf-8")
        hits = [m.group(0) for m in pattern.finditer(text)]
        # אזכור בהערה / בחוק של המעבדה ("יצא משימוש") מותר; קוד שטוען את הקליפ - לא
        code = [line for line in text.splitlines()
                if pattern.search(line) and not line.lstrip().startswith("#") and "יצא משימוש" not in line]
        assert not code, f"{path.relative_to(ROOT)}: {hits}"


def test_settings_have_no_reaction_block():
    for rel in ("settings.yaml", "addon/app/settings.yaml"):
        cfg = yaml.safe_load((ROOT / rel).read_text(encoding="utf-8"))
        assert "reaction" not in (cfg.get("content") or {}), rel


def test_old_reactions_mode_means_no_noa_opening(tmp_path):
    assert talk.avatar_mode({"mode": "reactions"}) == "off"
    assert talk.build_talk({}, {"fal_key": "k"}, tmp_path, {"avatar_mode": "reactions"}) is None
    assert talk.build_talk({}, {"fal_key": "k"}, tmp_path, {"avatar_mode": "off"}) is None


def test_saved_addon_option_still_valid():
    """option שמור "reactions" לא ימנע מה-add-on לעלות (HA בודק מול ה-schema)."""
    schema = yaml.safe_load((ROOT / "addon/config.yaml").read_text(encoding="utf-8"))["schema"]["avatar_mode"]
    assert set(schema[len("list("):-1].split("|")) == {"talk", "off", "reactions"}
