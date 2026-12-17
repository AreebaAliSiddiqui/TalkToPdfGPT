import pytest


@pytest.fixture(autouse=True)
def _isolate_tests_from_live_database(monkeypatch):
    """Ensure unit tests do not read/write the developer's live .env DATABASE_URL."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
