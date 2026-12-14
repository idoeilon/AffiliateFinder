"""ערכים ששונו מטלגרם (register_overrides) לא דולפים בין טסטים."""

import pytest


@pytest.fixture(autouse=True)
def _no_runtime_overrides():
    from src.core import settings
    settings.register_overrides(None)
    yield
    settings.register_overrides(None)


@pytest.fixture(autouse=True)
def _no_aliexpress_call_interval(monkeypatch):
    """ההשהיה בין קריאות ל-AliExpress (0.5 שניות) כבויה בבדיקות; טסט ייעודי מדליק אותה."""
    from src.sources import aliexpress
    monkeypatch.setitem(aliexpress.DEFAULTS, "call_interval", 0)
