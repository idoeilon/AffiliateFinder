"""ערכים ששונו מטלגרם (register_overrides) לא דולפים בין טסטים."""

import pytest


@pytest.fixture(autouse=True)
def _no_runtime_overrides():
    from src.core import settings
    settings.register_overrides(None)
    yield
    settings.register_overrides(None)
