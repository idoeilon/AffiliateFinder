"""בדיקת הזהות עברה ל-src/avatar/identity.py (משותפת למעבדה ולייצור). כאן רק הפניה."""

from src.avatar.identity import (  # noqa: F401
    SFACE_PATH, SFACE_SHA256, SFACE_URL, FaceMatcher, IdentityError, IdentityResult, check_clip, ensure_model,
    judge,
)
