"""קבצי הזהות של נועה בלי המרת סיומות שורה (.gitattributes): ה-sha256 בדיסק = ה-sha256 ב-git."""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FILES = ["assets/avatar/noa_identity.yaml", "assets/avatar/noa_words.yaml",
         "assets/avatar/talk_library/talk_library.yaml",
         "assets/avatar/voice_reference.words.json", "assets/avatar/noa_canonical.png",
         "addon/app/assets/avatar/noa_identity.yaml", "addon/app/assets/avatar/talk_library/talk_library.yaml"]


@pytest.mark.skipif(not shutil.which("git") or not (ROOT / ".git").exists(), reason="בלי git")
def test_avatar_assets_have_no_eol_conversion():
    out = subprocess.run(["git", "check-attr", "text", "--", *FILES], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout
    values = dict(line.rsplit(": ", 1) for line in out.strip().splitlines())
    assert all(v.endswith("unset") for v in values.values()), values
