import re

from cloud_sync import config

OWNER_RE = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")
LOCAL_OWNER = "local"


class OwnerResolutionError(RuntimeError):
    pass


def _future_auth_owner_id():
    try:
        import auth
    except ImportError:
        return None, False
    is_enabled = getattr(auth, "is_auth_enabled", None)
    if callable(is_enabled) and not is_enabled():
        return None, False
    resolver = getattr(auth, "current_owner_id", None)
    if not callable(resolver):
        return None, False
    try:
        return resolver(), True
    except Exception as exc:
        raise OwnerResolutionError("Authentication is required.") from exc


def validate_owner_id(value):
    owner = (value or "").strip() if isinstance(value, str) else ""
    if not OWNER_RE.fullmatch(owner):
        raise OwnerResolutionError("Invalid owner identifier.")
    return owner


def current_owner_id(request=None):
    auth_owner, auth_enabled = _future_auth_owner_id()
    if auth_enabled:
        if not auth_owner:
            raise OwnerResolutionError("Authentication is required.")
        return validate_owner_id(str(auth_owner))

    if request is not None and config.allow_owner_override():
        header_owner = request.headers.get("X-Sync-Owner-Id")
        if header_owner:
            return validate_owner_id(header_owner)
    return LOCAL_OWNER
