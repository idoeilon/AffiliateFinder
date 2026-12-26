"""בדיקות לריבוי חשבונות: חשבון default מההגדרות הקיימות, תבנית באנגלית, ומיגרציה בטוחה של account_id."""

import re
import sqlite3
from pathlib import Path

import pytest
import yaml

from src.analytics import insights
from src.core import accounts, events, migrations, storage
from src.engage import comment_links
from src.finance import ledger, marketing, orders
from src.publish import queue
from tests.test_approval import a_draft, at

SCHEMAS = [storage.SCHEMA, storage.POSTS_SCHEMA, events.SCHEMA, queue.DRAFTS_SCHEMA, insights.SCHEMA,
           ledger.SCHEMA, orders.SCHEMA, marketing.SCHEMA, comment_links.SCHEMA]


def old_schema(schema: str) -> str:
    """הסכמה כמו בגרסה 0.11 (בלי account_id)."""
    lines = [line for line in schema.split("\n") if "account_id" not in line]
    return re.sub(r",(\s*--[^\n]*)?\n\);", r"\1\n);", "\n".join(lines))


def old_db(path: Path) -> Path:
    with sqlite3.connect(path) as conn:
        for schema in SCHEMAS:
            conn.executescript(old_schema(schema))
        conn.execute("INSERT INTO events (at, kind, level, message) VALUES ('2026-12-01', 'איתור', 'error', 'x')")
        conn.execute("INSERT INTO state (key, value) VALUES ('paused', '1')")
        conn.execute("INSERT INTO posts (source, product_id, posted_at, channel) VALUES ('aliexpress', '1', "
                     "'2026-12-01T10:00:00', 'telegram')")
    return path


def columns(db, table):
    with sqlite3.connect(db) as conn:
        return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def test_old_schema_helper_really_is_old(tmp_path):
    db = old_db(tmp_path / "a.db")
    for table in migrations.ACCOUNT_TABLES:
        assert "account_id" not in columns(db, table)


def test_migration_adds_account_id_with_backup_and_keeps_rows(tmp_path):
    db = old_db(tmp_path / "a.db")
    changed = migrations.migrate(db, tmp_path / "backups")
    assert sorted(changed) == sorted(migrations.ACCOUNT_TABLES)
    for table in migrations.ACCOUNT_TABLES:
        assert "account_id" in columns(db, table)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT message, account_id FROM events").fetchall() == [("x", "default")]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == migrations.SCHEMA_VERSION
    # גיבוי לפני השינוי, במבנה הישן
    backup = tmp_path / "backups" / "pre-migration-v1-a.db"
    assert backup.exists() and "account_id" not in columns(backup, "events")
    # אידמפוטנטי
    assert migrations.migrate(db, tmp_path / "backups") == []


def test_migration_failure_rolls_back(tmp_path, monkeypatch):
    db = old_db(tmp_path / "a.db")
    monkeypatch.setattr(migrations, "ACCOUNT_COLUMN", "account_id TEXT NOT NULL")  # בלי ברירת מחדל: נכשל
    with pytest.raises(sqlite3.OperationalError):
        migrations.migrate(db, tmp_path / "backups")
    for table in migrations.ACCOUNT_TABLES:
        assert "account_id" not in columns(db, table)
    with sqlite3.connect(db) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0


def test_everything_still_works_on_migrated_db(tmp_path):
    """אחרי מיגרציה כל הכתיבות עובדות כמו קודם, וכל שורה חדשה = default."""
    db = old_db(tmp_path / "a.db")
    migrations.migrate(db)
    events.record_event(db, "תוכן", "y", at=at(12, 9))
    events.set_state(db, "paused", "0")
    assert events.get_state(db, "paused") == "0"
    draft_id = queue.add_draft(db, a_draft(), at(12, 9))
    assert queue.get_draft(db, draft_id)["account_id"] == "default"
    insights.save_metrics(db, draft_id, "facebook", {"views": 10}, at(12, 21))
    comment_links.record(db, "facebook", draft_id, "u1", "c1", at(12, 13))
    ledger.CostLedger(db, now_fn=lambda: at(12, 9)).record("claude", 1, "call", 0.01)
    orders.save_orders(db, [{"sub_order_id": "s1", "order_id": "o1", "product_id": "1",
                             "paid_time": at(12, 10).isoformat(), "status": "Payment Completed",
                             "paid_amount": 5, "commission": 0.4, "currency": "USD"}], at(12, 22))
    storage.record_posts(db, [a_draft().product], at(12, 12))
    with sqlite3.connect(db) as conn:
        for table in migrations.ACCOUNT_TABLES:
            values = {r[0] for r in conn.execute(f"SELECT account_id FROM {table}")}
            assert values <= {"default"}, table


def test_fresh_tables_have_account_id(tmp_path):
    db = tmp_path / "fresh.db"
    events.record_event(db, "x", "y")
    assert "account_id" in columns(db, "events")
    assert migrations.migrate(db) == []         # אין מה להוסיף, ואין גיבוי
    assert not (tmp_path / "backups").exists()


def test_default_account_from_current_settings_no_behavior_change():
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    loaded = accounts.load_accounts(config)
    default = loaded[0]
    assert default.id == "default" and default.active
    assert default.persona == config["content"]["prompt_file"]
    assert default.voice_profile == config["content"]["voice_profile"]
    assert default.niches == ["kitchen", "home", "gift"] and default.language == "he"
    assert accounts.account_config(config, default) is config
    assert [a.id for a in accounts.active_accounts(config)] == ["default"]


def test_english_template_inactive_and_config_override():
    config = yaml.safe_load(Path("settings.yaml").read_text(encoding="utf-8"))
    en = accounts.get_account(config, "noa_en")
    assert not en.active and en.language == "en" and Path(en.persona).exists()
    cfg = accounts.account_config(config, en)
    assert cfg["content"]["prompt_file"] == "prompts/persona_en.md"
    assert cfg["publish"]["platforms"] == ["instagram"] and cfg["account_id"] == "noa_en"
    assert config["content"]["prompt_file"] == "prompts/noa.md"     # המקור לא השתנה
    keys = accounts.credential_keys(en, {"meta_access_token": "META_ACCESS_TOKEN", "x": "X"})
    assert keys == {"meta_access_token": "META_ACCESS_TOKEN_EN", "x": "X"}
    text = Path(en.persona).read_text(encoding="utf-8")
    assert "AI character" in text and "Never" in text


def test_invalid_accounts():
    with pytest.raises(accounts.AccountError):
        accounts.load_accounts({"accounts": [{"id": "default"}]})
    with pytest.raises(accounts.AccountError):
        accounts.load_accounts({"accounts": [{"id": "a"}, {"id": "a"}]})
    with pytest.raises(accounts.AccountError):
        accounts.load_accounts({"accounts": [{"id": "a", "language": "fr"}]})
    with pytest.raises(accounts.AccountError):
        accounts.load_accounts({"accounts": [{"id": "a", "platforms": ["myspace"]}]})
    problems = accounts.check_personas([accounts.Account(id="a", persona="prompts/missing.md")])
    assert problems and "missing.md" in problems[0]


def test_main_prepares_accounts(tmp_path):
    import main
    db = old_db(tmp_path / "a.db")
    main.prepare_accounts({}, db)
    assert "account_id" in columns(db, "drafts")


def test_downgrade_for_rollback_to_091(tmp_path):
    """אחרי downgrade, הכתיבות של 0.9.1 (בלי רשימת עמודות) עובדות שוב, והנתונים נשמרים."""
    db = old_db(tmp_path / "a.db")
    migrations.migrate(db, tmp_path / "backups")
    old_snapshot = "INSERT INTO snapshots VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
    with sqlite3.connect(db) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(old_snapshot, ("t", 1, "aliexpress", "1", 1.0, 1, 1.0, 1.0))
    tables = migrations.downgrade(db, tmp_path / "backups")
    assert sorted(tables) == sorted(migrations.ACCOUNT_TABLES)
    with sqlite3.connect(db) as conn:
        conn.execute(old_snapshot, ("t", 1, "aliexpress", "1", 1.0, 1, 1.0, 1.0))
        conn.execute("INSERT INTO posts VALUES (?, ?, ?, ?)", ("aliexpress", "2", "t", "telegram"))
        assert conn.execute("SELECT message FROM events").fetchall() == [("x",)]
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    assert (tmp_path / "backups" / "pre-downgrade-a.db").exists()
    assert migrations.downgrade(db) == []
    # עלייה חוזרת אחר כך עובדת
    assert migrations.migrate(db, tmp_path / "backups")


def test_cli_downgrade(tmp_path, monkeypatch, capsys):
    import main
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    db = old_db(tmp_path / "affiliate_finder.db")
    migrations.migrate(db)
    assert main.main(["--downgrade-db", "--output", str(tmp_path)]) == 0
    assert "account_id" not in columns(db, "snapshots")


def test_add_column_tolerates_concurrent_add(tmp_path):
    """שני threads שמוסיפים את אותה עמודה ב-DB משודרג: השני לא נכשל."""
    with sqlite3.connect(tmp_path / "x.db") as conn:
        conn.execute("CREATE TABLE t (a TEXT)")
        migrations.add_column(conn, "t", "b TEXT")
        migrations.add_column(conn, "t", "b TEXT")
        assert [r[1] for r in conn.execute("PRAGMA table_info(t)")] == ["a", "b"]
