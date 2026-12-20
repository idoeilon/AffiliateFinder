"""מכין את addon/app/ עם עותק של הקוד, כדי שתיקיית addon/ תהיה עצמאית.

ה-Supervisor של Home Assistant בונה את ה-Docker מתוך תיקיית ה-add-on בלבד,
לכן הקוד חייב להיות בתוכה. הרץ מהשורש:  python scripts/build_addon.py
"""

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "addon" / "app"
FILES = ["main.py", "settings.yaml", "seasons.yaml", "requirements.txt"]
DIRS = ["src", "prompts", "assets"]
# לא נכנסים ל-add-on (משקל מת על ה-Pi): תמונת הבסיס הישנה של ספריית v1 - הספרייה הנוכחית מ-noa_canonical
EXCLUDE = ["assets/avatar/noa_neutral.png"]


def main() -> None:
    if TARGET.exists():
        shutil.rmtree(TARGET)
    TARGET.mkdir(parents=True)
    for name in FILES:
        shutil.copy2(ROOT / name, TARGET / name)
    for name in DIRS:
        shutil.copytree(ROOT / name, TARGET / name,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for rel in EXCLUDE:
        (TARGET / rel).unlink(missing_ok=True)
    print(f"addon/app מוכן: {TARGET}")


if __name__ == "__main__":
    main()
