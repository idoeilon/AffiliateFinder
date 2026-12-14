"""ריבוי חשבונות (תשתית): חשבון = פרסונה, נישות, שפה, פלטפורמות ו-credentials.

כל החשבונות חולקים את אותו מנוע (איתור, תוכן, פרסום). כל טבלה ב-DB כוללת account_id.
החשבון "default" נבנה מהקונפיגורציה הקיימת (content, pipeline, publish, tiktok), ו-account_config
מחזיר לו את אותה קונפיגורציה בדיוק, כך שאין שום שינוי בהתנהגות.

חשבונות נוספים ב-settings.yaml תחת accounts: (למשל noa_en עם prompts/persona_en.md).
חשבון עם active: false נטען ונבדק, אבל לא רץ. credentials של חשבון = מיפוי משם מפתח
לשם משתנה סביבה / option (למשל meta_access_token: META_ACCESS_TOKEN_EN). הערכים עצמם
אף פעם לא ב-settings.yaml.
"""

from __future__ import annotations

import copy
import logging
from dataclasses import dataclass, field
from pathlib import Path

from src.core.migrations import DEFAULT_ACCOUNT

log = logging.getLogger(__name__)

LANGUAGES = ("he", "en")
PLATFORMS = ("facebook", "instagram", "tiktok")


class AccountError(ValueError):
    pass


@dataclass
class Account:
    id: str
    name: str = ""
    persona: str = "prompts/noa.md"          # קובץ הפרומפט של הפרסונה
    language: str = "he"
    niches: list[str] = field(default_factory=list)
    platforms: list[str] = field(default_factory=list)
    voice_profile: str = ""
    credentials: dict[str, str] = field(default_factory=dict)   # שם מפתח -> שם משתנה סביבה
    active: bool = True

    @property
    def is_default(self) -> bool:
        return self.id == DEFAULT_ACCOUNT


def default_account(config: dict) -> Account:
    """החשבון הקיים, מתוך ההגדרות הנוכחיות."""
    content = config.get("content") or {}
    pipeline = config.get("pipeline") or {}
    platforms = list((config.get("publish") or {}).get("platforms") or ["facebook", "instagram"])
    if (config.get("tiktok") or {}).get("enabled") or (config.get("tiktok") or {}).get("manual"):
        platforms.append("tiktok")
    niches = [k for k, v in (pipeline.get("niche_split") or {}).items() if float(v) > 0]
    return Account(id=DEFAULT_ACCOUNT, name="נועה מהמטבח",
                   persona=str(content.get("prompt_file") or "prompts/noa.md"), language="he",
                   niches=niches, platforms=platforms,
                   voice_profile=str(content.get("voice_profile") or ""), active=True)


def _parse(item: dict) -> Account:
    if not isinstance(item, dict) or not item.get("id"):
        raise AccountError("לכל חשבון צריך id")
    account = Account(
        id=str(item["id"]), name=str(item.get("name") or item["id"]),
        persona=str(item.get("persona") or "prompts/noa.md"),
        language=str(item.get("language") or "he"),
        niches=[str(n) for n in item.get("niches") or []],
        platforms=[str(p) for p in item.get("platforms") or []],
        voice_profile=str(item.get("voice_profile") or ""),
        credentials={str(k): str(v) for k, v in (item.get("credentials") or {}).items()},
        active=bool(item.get("active", True)),
    )
    if account.is_default:
        raise AccountError("'default' שמור לחשבון שנבנה מההגדרות הקיימות")
    if account.language not in LANGUAGES:
        raise AccountError(f"{account.id}: שפה לא נתמכת {account.language} (נתמכות: {LANGUAGES})")
    bad = [p for p in account.platforms if p not in PLATFORMS]
    if bad:
        raise AccountError(f"{account.id}: פלטפורמות לא מוכרות {bad}")
    return account


def load_accounts(config: dict) -> list[Account]:
    """default תמיד ראשון, ואחריו החשבונות מ-accounts:. id כפול = שגיאה."""
    accounts = [default_account(config)]
    for item in config.get("accounts") or []:
        account = _parse(item)
        if any(a.id == account.id for a in accounts):
            raise AccountError(f"id כפול: {account.id}")
        accounts.append(account)
    return accounts


def active_accounts(config: dict) -> list[Account]:
    return [a for a in load_accounts(config) if a.active]


def get_account(config: dict, account_id: str = DEFAULT_ACCOUNT) -> Account:
    for account in load_accounts(config):
        if account.id == account_id:
            return account
    raise AccountError(f"אין חשבון {account_id}")


def account_config(config: dict, account: Account) -> dict:
    """הקונפיגורציה שהמנוע מקבל לחשבון. default = אותו אובייקט בדיוק (בלי שינוי)."""
    if account.is_default:
        return config
    result = copy.deepcopy(config)
    content = result.setdefault("content", {})
    content["prompt_file"] = account.persona
    content["language"] = account.language
    if account.voice_profile:
        content["voice_profile"] = account.voice_profile
    if account.niches:
        split = (result.setdefault("pipeline", {}).get("niche_split") or {})
        kept = {k: v for k, v in split.items() if k in account.niches}
        result["pipeline"]["niche_split"] = kept or {n: 100 // len(account.niches) for n in account.niches}
    if account.platforms:
        result.setdefault("publish", {})["platforms"] = [p for p in account.platforms if p != "tiktok"]
        result.setdefault("tiktok", {})["enabled"] = ("tiktok" in account.platforms
                                                       and bool(result["tiktok"].get("enabled")))
    result["account_id"] = account.id
    return result


def credential_keys(account: Account, base: dict[str, str]) -> dict[str, str]:
    """מיפוי מפתח -> משתנה סביבה לחשבון: ברירת המחדל, ומעליה מה שהחשבון הגדיר."""
    unknown = sorted(set(account.credentials) - set(base))
    if unknown:
        log.warning("%s: מפתחות לא מוכרים ב-credentials: %s", account.id, unknown)
    return {**base, **{k: v for k, v in account.credentials.items() if k in base}}


def check_personas(accounts: list[Account], root: Path = Path(".")) -> list[str]:
    """בעיות: קובץ פרסונה חסר לחשבון פעיל."""
    return [f"{a.id}: אין קובץ פרסונה {a.persona}" for a in accounts
            if a.active and not (root / a.persona).exists()]
