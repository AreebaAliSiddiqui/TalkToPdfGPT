"""Per-user authentication: password accounts, Flask sessions and signed bearer tokens.

Enabled with AUTH_ENABLED=true (requires DATABASE_URL). Browser clients use the
session cookie set by /auth/login; API clients may instead send the token returned
by /auth/login as `Authorization: Bearer <token>`.
"""
import re

from flask import current_app, g, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from config import AUTH_ENABLED, AUTH_TOKEN_MAX_AGE_SECONDS
from db.database import create_user, get_user_by_id, get_user_by_username
from security import extract_bearer_token

_TOKEN_SALT = "talktopdf-user-auth"
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 256

# Equalises response time for unknown usernames vs. wrong passwords.
_DUMMY_HASH = generate_password_hash("talktopdf-dummy-password")


class AuthError(ValueError):
    """Raised for invalid registration/login input."""


def is_auth_enabled() -> bool:
    return bool(current_app.config.get("AUTH_ENABLED", AUTH_ENABLED))


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.secret_key, salt=_TOKEN_SALT)


def issue_token(user_id: str) -> str:
    return _serializer().dumps({"uid": user_id})


def _user_id_from_token(token: str) -> str | None:
    max_age = current_app.config.get("AUTH_TOKEN_MAX_AGE_SECONDS", AUTH_TOKEN_MAX_AGE_SECONDS)
    try:
        payload = _serializer().loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None
    uid = payload.get("uid") if isinstance(payload, dict) else None
    return uid if isinstance(uid, str) and uid else None


def _validate_credentials(username, password) -> tuple[str, str]:
    username = username.strip() if isinstance(username, str) else ""
    password = password if isinstance(password, str) else ""
    if not _USERNAME_RE.match(username):
        raise AuthError("Username must be 3-32 characters: letters, numbers, '.', '_' or '-'.")
    if not (MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH):
        raise AuthError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters.")
    return username, password


def register_user(username, password) -> dict:
    username, password = _validate_credentials(username, password)
    user = create_user(username, generate_password_hash(password))
    if user is None:
        raise AuthError("Username is already taken.")
    return user


def authenticate(username, password) -> dict | None:
    username = username.strip() if isinstance(username, str) else ""
    password = password if isinstance(password, str) else ""
    user = get_user_by_username(username) if username else None
    if user is None:
        check_password_hash(_DUMMY_HASH, password or "x")
        return None
    if not check_password_hash(user["password_hash"], password):
        return None
    return {"id": user["id"], "username": user["username"]}


def login_session(user: dict) -> None:
    session.clear()
    session["user_id"] = user["id"]
    session.permanent = True


def logout_session() -> None:
    session.clear()


def resolve_current_user() -> dict | None:
    """Return the authenticated user for this request (cached on flask.g), or None."""
    if "current_user" in g:
        return g.current_user

    user_id = None
    token = extract_bearer_token(request.headers.get("Authorization"))
    if token:
        user_id = _user_id_from_token(token)
    if user_id is None:
        user_id = session.get("user_id")

    user = get_user_by_id(user_id) if user_id else None
    if user is None and session.get("user_id"):
        session.clear()
    g.current_user = user
    return user


def current_owner_id() -> str | None:
    """Owner id used to scope data access, or None when per-user auth is disabled."""
    if not is_auth_enabled():
        return None
    user = resolve_current_user()
    return user["id"] if user else None
