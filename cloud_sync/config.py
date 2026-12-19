import os

from config import FLASK_SECRET_KEY, MAX_PDF_SIZE_BYTES


def _int_env(name, default):
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_value(*names):
    for name in names:
        value = (os.getenv(name) or "").strip()
        if value:
            return value
    return ""


def google_client_id():
    return os.getenv("GOOGLE_OAUTH_CLIENT_ID", "").strip()


def google_client_secret():
    return os.getenv("GOOGLE_OAUTH_CLIENT_SECRET", "").strip()


def google_redirect_uri():
    return os.getenv("GOOGLE_OAUTH_REDIRECT_URI", "").strip()


def dropbox_client_id():
    return _env_value("DROPBOX_APP_KEY", "DROPBOX_OAUTH_CLIENT_ID")


def dropbox_client_secret():
    return _env_value("DROPBOX_APP_SECRET", "DROPBOX_OAUTH_CLIENT_SECRET")


def dropbox_redirect_uri():
    return _env_value("DROPBOX_REDIRECT_URI", "DROPBOX_OAUTH_REDIRECT_URI")


def notion_client_id():
    return os.getenv("NOTION_CLIENT_ID", "").strip()


def notion_client_secret():
    return os.getenv("NOTION_CLIENT_SECRET", "").strip()


def notion_redirect_uri():
    return os.getenv("NOTION_REDIRECT_URI", "").strip()


def token_encryption_key():
    return os.getenv("SYNC_TOKEN_ENCRYPTION_KEY", "").strip()


def flask_secret_key():
    return os.getenv("FLASK_SECRET_KEY", FLASK_SECRET_KEY)


def max_sync_file_bytes():
    return max(1, _int_env("SYNC_MAX_FILE_BYTES", MAX_PDF_SIZE_BYTES))


def http_timeout_seconds():
    return max(1, _int_env("SYNC_HTTP_TIMEOUT_SECONDS", 20))


def http_attempts():
    return max(1, min(6, _int_env("SYNC_HTTP_ATTEMPTS", 3)))


def file_attempts():
    return max(1, min(5, _int_env("SYNC_FILE_ATTEMPTS", 2)))


def retry_backoff_seconds():
    try:
        return max(0.0, float(os.getenv("SYNC_RETRY_BACKOFF_SECONDS", "0.5")))
    except ValueError:
        return 0.5


def claim_ttl_seconds():
    return max(30, _int_env("SYNC_CLAIM_TTL_SECONDS", 900))


def oauth_state_ttl_seconds():
    return max(60, _int_env("SYNC_OAUTH_STATE_TTL_SECONDS", 600))


def sync_interval_seconds():
    return max(30, _int_env("SYNC_INTERVAL_SECONDS", 900))


def allow_owner_override():
    return os.getenv("SYNC_ALLOW_OWNER_OVERRIDE", "").strip().lower() in ("1", "true", "yes")


def frontend_redirect():
    value = os.getenv("SYNC_FRONTEND_REDIRECT", "/").strip()
    return value if value.startswith("/") and not value.startswith("//") else "/"
