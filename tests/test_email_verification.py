"""Email verification with 6-digit codes (PR #45 follow-up)."""
from datetime import datetime, timedelta, timezone
import smtplib
import sys
from unittest.mock import MagicMock, patch

import pytest

if "gradio" not in sys.modules:
    sys.modules["gradio"] = MagicMock()

import app as app_module
import mailer
from app import app
from tests.test_auth import FakeUserStore

_STORE_FUNCS = (
    "create_user",
    "get_user_by_username",
    "get_user_by_id",
    "get_user_by_email",
    "mark_email_verified",
    "set_verification_code",
    "consume_verification_attempt",
)


def _patch_store(monkeypatch, store):
    for name in _STORE_FUNCS:
        monkeypatch.setattr(f"auth.{name}", getattr(store, name))
    monkeypatch.setattr("app.is_db_configured", lambda: True)


@pytest.fixture
def verify_app(monkeypatch):
    """Auth + email verification enabled, with an in-memory user store and outbox."""
    store = FakeUserStore()
    _patch_store(monkeypatch, store)
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("MAIL_FROM", "noreply@example.com")

    outbox = []
    monkeypatch.setattr(
        app_module,
        "send_verification_code_email",
        lambda to, username, code, ttl: outbox.append({"to": to, "username": username, "code": code, "ttl": ttl}),
    )
    app.config.update(AUTH_ENABLED=True, TESTING=True, EMAIL_VERIFICATION_REQUIRED=True)
    app_module.resend_limiter.reset()
    app_module.verify_code_limiter.reset()
    try:
        yield store, outbox
    finally:
        app.config.update(AUTH_ENABLED=False)
        for key in ("EMAIL_VERIFICATION_REQUIRED", "EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS"):
            app.config.pop(key, None)


def _register(client, username="alice", email="Alice@Example.com", password="correct-horse"):
    return client.post("/auth/register", json={"username": username, "email": email, "password": password})


def _verify(client, code, identifier="alice"):
    return client.post("/auth/verify-code", json={"identifier": identifier, "code": code})


def _wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


def test_register_requires_valid_email(verify_app):
    client = app.test_client()
    resp = client.post("/auth/register", json={"username": "alice", "password": "correct-horse"})
    assert resp.status_code == 400 and "Email is required" in resp.get_json()["error"]
    assert _register(client, email="not-an-email").status_code == 400


def test_register_emails_code_and_does_not_sign_in(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    resp = _register(client)
    assert resp.status_code == 201
    body = resp.get_json()
    assert body["verification_required"] is True and body["email_sent"] is True
    assert body["email"] == "a****@example.com"
    assert "token" not in body
    assert client.get("/auth/me").status_code == 401

    assert len(outbox) == 1
    sent = outbox[0]
    assert sent["to"] == "alice@example.com"
    assert len(sent["code"]) == 6 and sent["code"].isdigit()
    assert sent["ttl"] == 15
    # Only a keyed hash is stored, never the code itself.
    stored = store.by_name["alice"]["verification_code_hash"]
    assert stored and sent["code"] not in stored


def test_duplicate_email_rejected(verify_app):
    client = app.test_client()
    assert _register(client).status_code == 201
    resp = _register(client, username="alice2", email="ALICE@example.com")
    assert resp.status_code == 409 and "email already exists" in resp.get_json()["error"]


def test_correct_code_verifies_and_signs_in(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _register(client)

    resp = client.post("/auth/login", json={"username": "alice", "password": "correct-horse"})
    assert resp.status_code == 403 and resp.get_json()["code"] == "email_unverified"
    # Wrong password still says "invalid", so the 403 never leaks account state.
    assert client.post("/auth/login", json={"username": "alice", "password": "wrong-pass"}).status_code == 401

    code = outbox[0]["code"]
    ok = _verify(client, f"{code[:3]} {code[3:]}", identifier="alice@example.com")  # spaces and email allowed
    assert ok.status_code == 200
    assert ok.get_json()["user"]["username"] == "alice" and ok.get_json()["token"]
    assert store.by_name["alice"]["email_verified"] is True
    assert store.by_name["alice"]["verification_code_hash"] is None
    assert client.get("/auth/me").status_code == 200

    # The code is single-use, and normal login now works.
    assert _verify(app.test_client(), code).status_code == 400
    assert app.test_client().post("/auth/login", json={"username": "alice", "password": "correct-horse"}).status_code == 200


def test_wrong_codes_lock_after_max_attempts(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _register(client)
    code = outbox[0]["code"]

    for _ in range(5):
        resp = _verify(client, _wrong(code))
        assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_code"
    # Even the right code is refused once the attempts are used up.
    resp = _verify(client, code)
    assert resp.get_json()["code"] == "code_locked"
    assert store.by_name["alice"]["email_verified"] is False


def test_malformed_codes_do_not_use_attempts(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _register(client)
    for bad in ("", "12345", "abcdef", "1234567"):
        assert _verify(client, bad).get_json()["code"] == "invalid_code"
    assert store.by_name["alice"]["verification_code_attempts"] == 0


def test_expired_code_rejected(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _register(client)
    store.by_name["alice"]["verification_code_expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    resp = _verify(client, outbox[0]["code"])
    assert resp.status_code == 400 and resp.get_json()["code"] == "code_expired"


def test_unknown_or_verified_accounts_get_generic_error(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    assert _verify(client, "123456", identifier="nobody").get_json()["code"] == "invalid_code"
    _register(client)
    store.by_name["alice"]["email_verified"] = True
    assert _verify(client, outbox[0]["code"]).get_json()["code"] == "invalid_code"


def test_resend_replaces_code_with_cooldown(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _register(client)
    first = outbox[0]["code"]

    # Within the cooldown nothing is sent, but the response is the same.
    resp = client.post("/auth/resend-verification", json={"identifier": "alice"})
    assert resp.status_code == 200 and len(outbox) == 1

    app.config["EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS"] = 0
    resp = client.post("/auth/resend-verification", json={"identifier": "alice@example.com"})
    assert resp.status_code == 200 and len(outbox) == 2
    second = outbox[1]["code"]

    if first != second:
        assert _verify(client, first).get_json()["code"] == "invalid_code"
    assert _verify(client, second).status_code == 200


def test_resend_is_generic_and_rate_limited(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    app.config["EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS"] = 0
    _register(client)
    outbox.clear()

    for identifier in ("alice", "nobody@example.com"):
        resp = client.post("/auth/resend-verification", json={"identifier": identifier})
        assert resp.status_code == 200
        assert "If that account still needs verifying" in resp.get_json()["message"]
    assert [m["to"] for m in outbox] == ["alice@example.com"]

    store.by_name["alice"]["email_verified"] = True
    client.post("/auth/resend-verification", json={"identifier": "alice"})
    assert len(outbox) == 1  # verified accounts get nothing

    app.config["ENABLE_RATE_LIMIT_IN_TESTS"] = True
    try:
        app_module.resend_limiter.reset()
        codes = [client.post("/auth/resend-verification", json={"identifier": "x"}).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
    finally:
        app.config.pop("ENABLE_RATE_LIMIT_IN_TESTS", None)
        app_module.resend_limiter.reset()


def test_verify_code_rate_limited_per_ip(verify_app):
    client = app.test_client()
    app.config["ENABLE_RATE_LIMIT_IN_TESTS"] = True
    try:
        codes = [_verify(client, "000000", identifier="nobody").status_code for _ in range(21)]
        assert codes[:20] == [400] * 20 and codes[20] == 429
    finally:
        app.config.pop("ENABLE_RATE_LIMIT_IN_TESTS", None)
        app_module.verify_code_limiter.reset()


def test_send_failure_still_creates_account(verify_app, monkeypatch):
    store, _ = verify_app

    def boom(*args):
        raise mailer.MailError("smtp down")

    monkeypatch.setattr(app_module, "send_verification_code_email", boom)
    resp = _register(app.test_client())
    assert resp.status_code == 201 and resp.get_json()["email_sent"] is False
    assert "alice" in store.by_name


def test_legacy_users_without_email_can_still_sign_in(verify_app):
    store, _ = verify_app
    from werkzeug.security import generate_password_hash

    store.create_user("oldtimer", generate_password_hash("correct-horse"))
    resp = app.test_client().post("/auth/login", json={"username": "oldtimer", "password": "correct-horse"})
    assert resp.status_code == 200


def test_verification_off_without_smtp(monkeypatch):
    store = FakeUserStore()
    _patch_store(monkeypatch, store)
    app.config["AUTH_ENABLED"] = True
    try:
        client = app.test_client()
        resp = client.post("/auth/register", json={"username": "bob", "password": "correct-horse"})
        assert resp.status_code == 201 and resp.get_json()["token"]
        assert client.post("/auth/resend-verification", json={"identifier": "bob"}).status_code == 404
        assert client.post("/auth/verify-code", json={"identifier": "bob", "code": "123456"}).status_code == 404
        assert b'id="auth-email"' not in client.get("/login").data
    finally:
        app.config["AUTH_ENABLED"] = False


def test_login_page_shows_email_and_code_fields(verify_app):
    page = app.test_client().get("/login").data
    assert b'id="auth-email"' in page
    assert b'autocomplete="one-time-code"' in page


def test_mailer_uses_starttls_and_login(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp-relay.brevo.com")
    monkeypatch.setenv("SMTP_PORT", "587")
    monkeypatch.setenv("SMTP_USERNAME", "user@smtp-brevo.com")
    monkeypatch.setenv("SMTP_PASSWORD", "secret")
    monkeypatch.setenv("MAIL_FROM", "me@example.com")
    server = MagicMock()
    with patch("mailer.smtplib.SMTP", return_value=server) as smtp:
        mailer.send_verification_code_email("to@example.com", "alice", "123456", 15)
    smtp.assert_called_once_with("smtp-relay.brevo.com", 587, timeout=15)
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("user@smtp-brevo.com", "secret")
    msg = server.send_message.call_args.args[0]
    assert msg["To"] == "to@example.com"
    assert msg["Subject"] == "123456 is your Talk to PDF verification code"
    assert "Talk to PDF" in msg["From"] and "me@example.com" in msg["From"]
    assert "123456" in msg.get_body(("plain",)).get_content()
    assert "123 456" in msg.get_body(("html",)).get_content()


def test_mailer_wraps_smtp_errors(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    monkeypatch.setenv("MAIL_FROM", "me@example.com")
    with patch("mailer.smtplib.SMTP", side_effect=smtplib.SMTPConnectError(421, "nope")):
        with pytest.raises(mailer.MailError):
            mailer.send_email("to@example.com", "s", "body")
