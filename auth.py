"""Per-user authentication: password accounts, Flask sessions and signed bearer tokens.

Enabled with AUTH_ENABLED=true (requires DATABASE_URL). Browser clients use the
session cookie set by /auth/login; API clients may instead send the token returned
by /auth/login as `Authorization: Bearer <token>`.

When SMTP is configured (see mailer.py) and EMAIL_VERIFICATION_REQUIRED is true,
new accounts must confirm their email address with a 6-digit emailed code before
they can sign in.
"""
from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets

from flask import current_app, g, request, session
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash

from config import (
    AUTH_ENABLED,
    AUTH_TOKEN_MAX_AGE_SECONDS,
    EMAIL_VERIFICATION_CODE_TTL_SECONDS,
    EMAIL_VERIFICATION_MAX_ATTEMPTS,
    EMAIL_VERIFICATION_REQUIRED,
    EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS,
)
from db.database import (
    consume_verification_attempt,
    create_user,
    get_user_by_email,
    get_user_by_id,
    get_user_by_username,
    mark_email_verified,
    set_verification_code,
)
from mailer import is_mail_configured
from security import extract_bearer_token

_TOKEN_SALT = "talktopdf-user-auth"
_CODE_RE = re.compile(r"^\d{6}$")
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]{2,}$")
MAX_EMAIL_LENGTH = 254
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


def is_email_verification_enabled() -> bool:
    required = current_app.config.get("EMAIL_VERIFICATION_REQUIRED", EMAIL_VERIFICATION_REQUIRED)
    return bool(required) and is_mail_configured()


def normalize_email(email) -> str:
    return email.strip().lower() if isinstance(email, str) else ""


def _validate_email(email) -> str | None:
    email = normalize_email(email)
    if not email:
        if is_email_verification_enabled():
            raise AuthError("Email is required.")
        return None
    if len(email) > MAX_EMAIL_LENGTH or not _EMAIL_RE.match(email):
        raise AuthError("Enter a valid email address.")
    return email


def public_user(user: dict) -> dict:
    return {"id": user["id"], "username": user["username"], "email": user.get("email")}


def register_user(username, password, email=None) -> dict:
    username, password = _validate_credentials(username, password)
    email = _validate_email(email)
    if email and get_user_by_email(email) is not None:
        raise AuthError("An account with this email already exists.")
    user = create_user(username, generate_password_hash(password), email=email)
    if user is None:
        raise AuthError("Username is already taken.")
    return user


def authenticate(identifier, password) -> dict | None:
    """Check a username-or-email and password. Returns the user row (with email_verified) or None."""
    identifier = identifier.strip() if isinstance(identifier, str) else ""
    password = password if isinstance(password, str) else ""
    if not identifier:
        user = None
    elif "@" in identifier:
        user = get_user_by_email(identifier)
    else:
        user = get_user_by_username(identifier)
    if user is None:
        check_password_hash(_DUMMY_HASH, password or "x")
        return None
    if not check_password_hash(user["password_hash"], password):
        return None
    return {
        "id": user["id"],
        "username": user["username"],
        "email": user.get("email"),
        "email_verified": bool(user.get("email_verified")),
    }


def needs_email_verification(user: dict) -> bool:
    """Accounts created before verification existed (no email) are not blocked."""
    return is_email_verification_enabled() and bool(user.get("email")) and not user.get("email_verified")


def find_user_for_resend(identifier) -> dict | None:
    identifier = identifier.strip() if isinstance(identifier, str) else ""
    if not identifier:
        return None
    return get_user_by_email(identifier) if "@" in identifier else get_user_by_username(identifier)


def _config(name: str, default):
    return current_app.config.get(name, default)


def code_ttl_seconds() -> int:
    return int(_config("EMAIL_VERIFICATION_CODE_TTL_SECONDS", EMAIL_VERIFICATION_CODE_TTL_SECONDS))


def _hash_code(user_id: str, code: str) -> str:
    # Keyed hash tied to the user, so a leaked users table doesn't reveal pending codes.
    key = (current_app.secret_key or "").encode("utf-8")
    return hmac.new(key, f"{user_id}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def resend_wait_seconds(user: dict) -> int:
    """Seconds until another code may be sent to this user (0 = now)."""
    sent_at = user.get("verification_code_sent_at")
    if not sent_at:
        return 0
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=timezone.utc)
    cooldown = int(_config("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS))
    elapsed = (datetime.now(timezone.utc) - sent_at).total_seconds()
    return max(0, int(cooldown - elapsed + 0.999))


def issue_verification_code(user: dict) -> str:
    """Create, store (hashed) and return a fresh 6-digit code for user."""
    code = f"{secrets.randbelow(1_000_000):06d}"
    set_verification_code(user["id"], _hash_code(user["id"], code), code_ttl_seconds())
    return code


def check_verification_code(user: dict, code) -> str:
    """Check a submitted code and mark the account verified on success.

    Returns "verified", "invalid", "expired" or "locked" (too many attempts / no code pending).
    """
    code = code.strip().replace(" ", "") if isinstance(code, str) else ""
    if not _CODE_RE.match(code):
        return "invalid"
    state = consume_verification_attempt(user["id"])
    if state is None:
        return "locked"
    max_attempts = int(_config("EMAIL_VERIFICATION_MAX_ATTEMPTS", EMAIL_VERIFICATION_MAX_ATTEMPTS))
    if state["attempts"] > max_attempts:
        return "locked"
    if state["expired"]:
        return "expired"
    if not hmac.compare_digest(state["code_hash"], _hash_code(user["id"], code)):
        return "invalid"
    mark_email_verified(user["id"])
    return "verified"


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
