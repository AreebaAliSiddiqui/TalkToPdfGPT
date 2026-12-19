"""Per-user authentication: password accounts, Flask sessions and signed bearer tokens.

Enabled with AUTH_ENABLED=true (requires DATABASE_URL). Browser clients use the
session cookie set by /auth/login; API clients may instead send the token returned
by /auth/login as `Authorization: Bearer <token>`.

When SMTP is configured (see mailer.py) and EMAIL_VERIFICATION_REQUIRED is true,
sign-up is two-step: details are held as a *pending* sign-up and the account is
only created once the 6-digit code emailed to that address is entered. Unverified
sign-ups therefore never reserve a username or email.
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
    bump_user_token_version,
    consume_pending_attempt,
    create_user,
    delete_pending_signup,
    get_pending_signup,
    get_user_by_email,
    get_user_by_id,
    get_user_by_username,
    refresh_pending_code,
    save_pending_signup,
    update_pending_signup_details,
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


def issue_token(user_id: str, token_version: int = 1) -> str:
    return _serializer().dumps({"uid": user_id, "tv": int(token_version)})


def _token_payload_from_token(token: str) -> tuple[str, int] | None:
    max_age = current_app.config.get("AUTH_TOKEN_MAX_AGE_SECONDS", AUTH_TOKEN_MAX_AGE_SECONDS)
    try:
        payload = _serializer().loads(token, max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None
    if not isinstance(payload, dict):
        return None
    uid = payload.get("uid")
    tv = payload.get("tv", 1)
    if not isinstance(uid, str) or not uid or not isinstance(tv, int):
        return None
    return uid, tv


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


def _validate_new_account(username, password, email) -> tuple[str, str, str | None]:
    """Validate sign-up input."""
    username, password = _validate_credentials(username, password)
    email = _validate_email(email)
    return username, password, email


def register_user(username, password, email=None) -> dict:
    """Create an account immediately (used when email verification is off)."""
    username, password, email = _validate_new_account(username, password, email)
    if get_user_by_username(username) is not None or (email and get_user_by_email(email) is not None):
        raise AuthError("Unable to create account with those details.")
    user = create_user(username, generate_password_hash(password), email=email)
    if user is None:
        raise AuthError("Unable to create account with those details.")
    return user


def authenticate(identifier, password) -> dict | None:
    """Check a username-or-email and password. Returns the user or None."""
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
        "token_version": user.get("token_version", 1),
    }


# ---------------------------------------------------------------- pending sign-ups

def _config(name: str, default):
    return current_app.config.get(name, default)


def code_ttl_seconds() -> int:
    return int(_config("EMAIL_VERIFICATION_CODE_TTL_SECONDS", EMAIL_VERIFICATION_CODE_TTL_SECONDS))


def _hash_code(email: str, code: str) -> str:
    # Keyed hash tied to the address, so a leaked table doesn't reveal pending codes.
    key = (current_app.secret_key or "").encode("utf-8")
    return hmac.new(key, f"{email}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def resend_wait_seconds(pending: dict | None) -> int:
    """Seconds until another code may be emailed for this pending sign-up (0 = now)."""
    sent_at = (pending or {}).get("sent_at")
    if not sent_at:
        return 0
    if sent_at.tzinfo is None:
        sent_at = sent_at.replace(tzinfo=timezone.utc)
    cooldown = int(_config("EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS", EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS))
    elapsed = (datetime.now(timezone.utc) - sent_at).total_seconds()
    return max(0, int(cooldown - elapsed + 0.999))


def start_signup(username, password, email, signup_token: str | None = None) -> dict:
    """Validate and hold a sign-up until its email is confirmed. No account is created here.

    Returns {"email", "username", "code", "signup_token"}; code is None when one was sent
    moments ago or when an existing account/active sign-up prevents starting a new one.
    """
    username, password, email = _validate_new_account(username, password, email)

    # Avoid account/email enumeration: return silently without creating a pending row or emailing.
    if get_user_by_username(username) is not None or (email and get_user_by_email(email) is not None):
        return {"email": email, "username": username, "code": None, "signup_token": None, "suppressed": True}

    password_hash = generate_password_hash(password)
    pending = get_pending_signup(email)
    if pending and not pending["expired"]:
        expected_token = pending.get("signup_token") or ""
        presented_token = signup_token or ""
        if not expected_token or not presented_token or not hmac.compare_digest(expected_token, presented_token):
            # Another caller must not overwrite an active pending sign-up's credentials.
            return {"email": email, "username": pending["username"], "code": None, "signup_token": None, "suppressed": True}
        if resend_wait_seconds(pending) > 0:
            update_pending_signup_details(email, username, password_hash)
            return {"email": email, "username": username, "code": None, "signup_token": expected_token}
        code = _new_code()
        save_pending_signup(
            email, username, password_hash, _hash_code(email, code), code_ttl_seconds(), signup_token=expected_token
        )
        return {"email": email, "username": username, "code": code, "signup_token": expected_token}

    new_token = secrets.token_urlsafe(24)
    code = _new_code()
    save_pending_signup(
        email, username, password_hash, _hash_code(email, code), code_ttl_seconds(), signup_token=new_token
    )
    return {"email": email, "username": username, "code": code, "signup_token": new_token}


def resend_signup_code(email) -> dict | None:
    """Issue a new code for a pending sign-up. Returns {"email", "username", "code"} or None."""
    email = normalize_email(email)
    pending = get_pending_signup(email) if email else None
    if not pending or resend_wait_seconds(pending) > 0:
        return None
    code = _new_code()
    if not refresh_pending_code(email, _hash_code(email, code), code_ttl_seconds()):
        return None
    return {"email": email, "username": pending["username"], "code": code}


def complete_signup(email, code) -> tuple[str, dict | None]:
    """Check the emailed code and, if right, create the (verified) account.

    Returns (result, user) where result is "verified", "invalid", "expired", "locked"
    or "taken" (the username/email was claimed by someone else in the meantime).
    """
    email = normalize_email(email)
    code = code.strip().replace(" ", "") if isinstance(code, str) else ""
    if not email or not _CODE_RE.match(code):
        return "invalid", None
    state = consume_pending_attempt(email)
    if state is None:
        return "invalid", None
    max_attempts = int(_config("EMAIL_VERIFICATION_MAX_ATTEMPTS", EMAIL_VERIFICATION_MAX_ATTEMPTS))
    if state["attempts"] > max_attempts:
        return "locked", None
    if state["expired"]:
        return "expired", None
    if not hmac.compare_digest(state["code_hash"], _hash_code(email, code)):
        return "invalid", None

    user = None
    if get_user_by_email(email) is None:
        user = create_user(state["username"], state["password_hash"], email=email, email_verified=True)
    delete_pending_signup(email)
    if user is None:
        return "taken", None
    return "verified", user


def login_session(user: dict) -> None:
    session.clear()
    session["user_id"] = user["id"]
    session.permanent = True


def logout_session() -> None:
    user = resolve_current_user()
    if user and user.get("id"):
        bump_user_token_version(user["id"])
    g.pop("current_user", None)
    session.clear()


def resolve_current_user() -> dict | None:
    """Return the authenticated user for this request (cached on flask.g), or None."""
    if "current_user" in g:
        return g.current_user

    user_id = None
    token_tv = None
    token = extract_bearer_token(request.headers.get("Authorization"))
    if token:
        parsed = _token_payload_from_token(token)
        if parsed is not None:
            user_id, token_tv = parsed
    if user_id is None:
        user_id = session.get("user_id")

    user = get_user_by_id(user_id) if user_id else None
    if user is not None and token_tv is not None:
        if int(user.get("token_version", 1)) != int(token_tv):
            user = None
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
