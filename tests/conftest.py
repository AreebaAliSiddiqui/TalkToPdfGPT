import sys

import pytest


@pytest.fixture(autouse=True)
def _isolate_tests_from_live_database(monkeypatch):
    """Ensure unit tests do not read/write the developer's live .env DATABASE_URL."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # Never send real email from tests, even if the developer's .env has SMTP settings.
    for name in ("SMTP_HOST", "SMTP_PORT", "SMTP_USERNAME", "SMTP_PASSWORD", "MAIL_FROM", "MAIL_FROM_NAME"):
        monkeypatch.delenv(name, raising=False)
    # The developer's .env may set AUTH_ENABLED=true; tests opt in explicitly instead.
    app_module = sys.modules.get("app")
    if app_module is not None and hasattr(app_module, "app"):
        monkeypatch.setitem(app_module.app.config, "AUTH_ENABLED", False)
