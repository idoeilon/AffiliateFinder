"""רישום המקורות הזמינים. מקור חדש = מחלקה חדשה + שורה כאן."""

from src.sources.aliexpress import AliExpressSource
from src.sources.mock import MockSource

SOURCE_REGISTRY = {
    MockSource.name: MockSource,
    AliExpressSource.name: AliExpressSource,
}
