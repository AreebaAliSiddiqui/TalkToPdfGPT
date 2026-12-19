"""Email verification: accounts are only created after the emailed 6-digit code is confirmed."""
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
    "bump_user_token_version",
    "save_pending_signup",
    "update_pending_signup_details",
    "refresh_pending_code",
    "get_pending_signup",
    "consume_pending_attempt",
    "delete_pending_signup",
)

EMAIL = "alice@example.com"


def _patch_store(monkeypatch, store):
    for name in _STORE_FUNCS:
        monkeypatch.setattr(f"auth.{name}", getattr(store, name))
    monkeypatch.setattr("app.is_db_configured", lambda: True)


@pytest.fixture
def verify_app(monkeypatch):
    """Auth + email verification enabled, with an in-memory store and outbox."""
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


def _signup(client, username="alice", email="Alice@Example.com", password="correct-horse"):
    return client.post("/auth/register", json={"username": username, "email": email, "password": password})


def _verify(client, code, email=EMAIL):
    return client.post("/auth/verify-code", json={"email": email, "code": code})


def _wrong(code):
    return f"{(int(code) + 1) % 1_000_000:06d}"


def test_signup_requires_valid_email(verify_app):
    client = app.test_client()
    resp = client.post("/auth/register", json={"username": "alice", "password": "correct-horse"})
    assert resp.status_code == 400 and "Email is required" in resp.get_json()["error"]
    assert _signup(client, email="not-an-email").status_code == 400


def test_signup_creates_no_account_until_code_confirmed(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    resp = _signup(client)
    assert resp.status_code == 202
    body = resp.get_json()
    assert body["verification_required"] is True and body["email_sent"] is True
    assert body["email"] == "a****@example.com"
    assert "token" not in body

    # The core guarantee: nothing exists in users yet, and nobody is signed in.
    assert store.by_name == {}
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/login", json={"username": "alice", "password": "correct-horse"}).status_code == 401

    assert len(outbox) == 1
    sent = outbox[0]
    assert sent["to"] == EMAIL and sent["ttl"] == 15
    assert len(sent["code"]) == 6 and sent["code"].isdigit()
    stored = store.pending[EMAIL]["code_hash"]
    assert stored and sent["code"] not in stored  # only a keyed hash is kept


def test_correct_code_creates_verified_account_and_signs_in(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _signup(client)
    code = outbox[0]["code"]

    resp = _verify(client, f"{code[:3]} {code[3:]}", email="ALICE@example.com")  # spaces / case tolerated
    assert resp.status_code == 201
    assert resp.get_json()["user"]["username"] == "alice" and resp.get_json()["token"]
    assert store.by_name["alice"]["email"] == EMAIL
    assert store.by_name["alice"]["email_verified"] is True
    assert EMAIL not in store.pending
    assert client.get("/auth/me").status_code == 200

    # Single use, and normal sign-in (by username or email) works afterwards.
    assert _verify(app.test_client(), code).status_code == 400
    login = app.test_client().post("/auth/login", json={"username": EMAIL, "password": "correct-horse"})
    assert login.status_code == 200


def test_other_caller_cannot_overwrite_active_pending_signup(verify_app):
    store, outbox = verify_app
    victim_client = app.test_client()
    attacker_client = app.test_client()

    # Victim starts sign-up
    resp = _signup(victim_client, username="alice", password="victim-password")
    assert resp.status_code == 202
    assert len(outbox) == 1

    # Attacker tries to overwrite victim's active pending sign-up (both inside and after cooldown)
    app.config["EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS"] = 0
    atk_resp = _signup(attacker_client, username="attacker", password="attacker-password")
    assert atk_resp.status_code == 202
    assert len(outbox) == 1  # no new code sent to victim with attacker details
    assert store.pending[EMAIL]["username"] == "alice"

    # Completing with the victim's code creates the account with the victim's original credentials
    assert _verify(victim_client, outbox[0]["code"]).status_code == 201
    assert "alice" in store.by_name
    assert "attacker" not in store.by_name
    assert app.test_client().post("/auth/login", json={"username": "alice", "password": "victim-password"}).status_code == 200
    assert app.test_client().post("/auth/login", json={"username": "alice", "password": "attacker-password"}).status_code == 401


def test_expired_pending_signup_does_not_block_real_owner(verify_app):
    store, outbox = verify_app
    _signup(app.test_client(), username="squatter", password="squatter-pass")
    store.pending[EMAIL]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)

    resp = _signup(app.test_client(), username="alice")
    assert resp.status_code == 202
    assert store.pending[EMAIL]["username"] == "alice"
    assert _verify(app.test_client(), outbox[-1]["code"]).status_code == 201
    assert list(store.by_name) == ["alice"]


def test_pending_username_is_not_reserved(verify_app):
    store, outbox = verify_app
    _signup(app.test_client(), username="alice", email="first@example.com")
    resp = _signup(app.test_client(), username="alice", email="second@example.com")
    assert resp.status_code == 202  # neither pending sign-up owns "alice" yet


def test_conflict_at_completion_when_username_taken_meanwhile(verify_app):
    store, outbox = verify_app
    _signup(app.test_client(), username="alice", email="first@example.com")
    first_code = outbox[-1]["code"]
    _signup(app.test_client(), username="alice", email="second@example.com")
    second_code = outbox[-1]["code"]

    assert _verify(app.test_client(), second_code, email="second@example.com").status_code == 201
    resp = _verify(app.test_client(), first_code, email="first@example.com")
    assert resp.status_code == 409 and resp.get_json()["code"] == "signup_conflict"
    assert "first@example.com" not in store.pending


def test_existing_accounts_do_not_enumerate_at_signup(verify_app):
    store, outbox = verify_app
    store.create_user("alice", "hash", email=EMAIL, email_verified=True)
    # Uniform 202 response and /verify page prevent email/username enumeration, and no email/pending row is created.
    c1 = app.test_client()
    r1 = _signup(c1)
    r2 = _signup(app.test_client(), username="alice2")
    r_non_str = app.test_client().post("/auth/register", json={"username": "alice2", "email": 123, "password": "correct-horse"})
    assert r1.status_code == 202 and r1.get_json()["verification_required"] is True
    assert r2.status_code == 202 and r2.get_json()["verification_required"] is True
    assert c1.get("/verify").status_code == 200
    assert r_non_str.status_code == 400
    assert outbox == []
    assert store.pending == {}


def test_wrong_codes_lock_after_max_attempts(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _signup(client)
    code = outbox[0]["code"]
    for _ in range(5):
        resp = _verify(client, _wrong(code))
        assert resp.status_code == 400 and resp.get_json()["code"] == "invalid_code"
    assert _verify(client, code).get_json()["code"] == "code_locked"
    assert store.by_name == {}


def test_malformed_codes_do_not_use_attempts(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _signup(client)
    for bad in ("", "12345", "abcdef", "1234567"):
        assert _verify(client, bad).get_json()["code"] == "invalid_code"
    assert store.pending[EMAIL]["attempts"] == 0


def test_expired_code_rejected(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _signup(client)
    store.pending[EMAIL]["expires_at"] = datetime.now(timezone.utc) - timedelta(seconds=1)
    resp = _verify(client, outbox[0]["code"])
    assert resp.status_code == 400 and resp.get_json()["code"] == "code_expired"
    assert store.by_name == {}


def test_unknown_email_gets_generic_error(verify_app):
    assert _verify(app.test_client(), "123456", email="nobody@example.com").get_json()["code"] == "invalid_code"


def test_signing_up_again_within_cooldown_keeps_code_but_updates_details(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _signup(client, username="alice", password="first-password")
    resp = _signup(client, username="alice_b", password="second-password")
    assert resp.status_code == 202 and resp.get_json()["email_sent"] is True
    assert len(outbox) == 1  # no second email inside the cooldown
    assert store.pending[EMAIL]["username"] == "alice_b"

    assert _verify(client, outbox[0]["code"]).status_code == 201
    assert "alice_b" in store.by_name
    ok = app.test_client().post("/auth/login", json={"username": "alice_b", "password": "second-password"})
    assert ok.status_code == 200


def test_resend_replaces_code_with_cooldown(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    _signup(client)
    first = outbox[0]["code"]

    resp = client.post("/auth/resend-verification", json={"email": EMAIL})
    assert resp.status_code == 200 and len(outbox) == 1  # cooldown: nothing sent

    app.config["EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS"] = 0
    resp = client.post("/auth/resend-verification", json={"email": "ALICE@example.com"})
    assert resp.status_code == 200 and len(outbox) == 2
    second = outbox[1]["code"]
    if first != second:
        assert _verify(client, first).get_json()["code"] == "invalid_code"
    assert _verify(client, second).status_code == 201


def test_resend_is_generic_and_rate_limited(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    app.config["EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS"] = 0
    _signup(client)
    outbox.clear()

    for email in (EMAIL, "nobody@example.com"):
        resp = client.post("/auth/resend-verification", json={"email": email})
        assert resp.status_code == 200
        assert "If a sign-up is waiting for that email" in resp.get_json()["message"]
    assert [m["to"] for m in outbox] == [EMAIL]

    app.config["ENABLE_RATE_LIMIT_IN_TESTS"] = True
    try:
        app_module.resend_limiter.reset()
        codes = [client.post("/auth/resend-verification", json={"email": "x@y.zz"}).status_code for _ in range(6)]
        assert codes == [200] * 5 + [429]
        # Sign-ups share the same email-sending budget.
        assert _signup(client, username="bob", email="bob@example.com").status_code == 429
    finally:
        app.config.pop("ENABLE_RATE_LIMIT_IN_TESTS", None)
        app_module.resend_limiter.reset()


def test_verify_code_rate_limited_per_ip(verify_app):
    client = app.test_client()
    app.config["ENABLE_RATE_LIMIT_IN_TESTS"] = True
    try:
        codes = [_verify(client, "000000", email="nobody@example.com").status_code for _ in range(21)]
        assert codes[:20] == [400] * 20 and codes[20] == 429
    finally:
        app.config.pop("ENABLE_RATE_LIMIT_IN_TESTS", None)
        app_module.verify_code_limiter.reset()


def test_send_failure_reported_and_retryable(verify_app, monkeypatch):
    store, outbox = verify_app

    def boom(*args):
        raise mailer.MailError("smtp down")

    monkeypatch.setattr(app_module, "send_verification_code_email", boom)
    resp = _signup(app.test_client())
    assert resp.status_code == 202 and resp.get_json()["email_sent"] is False
    assert store.by_name == {} and EMAIL in store.pending


def test_existing_users_sign_in_normally(verify_app):
    store, _ = verify_app
    from werkzeug.security import generate_password_hash

    store.create_user("oldtimer", generate_password_hash("correct-horse"))  # no email, unverified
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
        assert "bob" in store.by_name
        assert client.post("/auth/resend-verification", json={"email": "b@x.io"}).status_code == 404
        assert client.post("/auth/verify-code", json={"email": "b@x.io", "code": "123456"}).status_code == 404
        assert b'id="auth-email"' not in client.get("/login").data
    finally:
        app.config["AUTH_ENABLED"] = False


def test_login_page_shows_email_field_with_code_wording(verify_app):
    page = app.test_client().get("/login").data
    assert b'id="auth-email"' in page
    assert b"6-digit code" in page
    assert b"link" not in page.lower().replace(b'<link rel="stylesheet"', b"")
    assert b'autocomplete="one-time-code"' not in page  # the code is entered on its own screen


def test_verify_screen_requires_a_pending_signup(verify_app):
    resp = app.test_client().get("/verify")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/login#register")


def test_signup_sends_browser_to_separate_verify_screen(verify_app):
    store, outbox = verify_app
    client = app.test_client()
    body = _signup(client).get_json()
    assert body["next"] == "/verify"

    page = client.get("/verify")
    assert page.status_code == 200
    html = page.data
    assert b'autocomplete="one-time-code"' in html
    assert b"a****@example.com" in html and EMAIL.encode() not in html  # only the masked address
    assert b'id="auth-form"' not in html

    # The browser flow needs no email in the body: the session remembers the pending sign-up.
    resp = client.post("/auth/verify-code", json={"code": outbox[0]["code"]})
    assert resp.status_code == 201
    assert store.by_name["alice"]["email_verified"] is True
    assert client.get("/verify").status_code == 302  # signed in now, so it goes home
    assert client.get("/verify").headers["Location"].endswith("/")


def test_verify_screen_resend_uses_session_email(verify_app):
    store, outbox = verify_app
    app.config["EMAIL_VERIFICATION_RESEND_COOLDOWN_SECONDS"] = 0
    client = app.test_client()
    _signup(client)
    assert client.post("/auth/resend-verification", json={}).status_code == 200
    assert [m["to"] for m in outbox] == [EMAIL, EMAIL]
    assert client.post("/auth/verify-code", json={"code": outbox[-1]["code"]}).status_code == 201


def test_verify_screen_shows_send_failure(verify_app, monkeypatch):
    def boom(*args):
        raise mailer.MailError("smtp down")

    monkeypatch.setattr(app_module, "send_verification_code_email", boom)
    client = app.test_client()
    _signup(client)
    assert b"We couldn't send the email" in client.get("/verify").data


def test_change_details_prefills_signup_form(verify_app):
    client = app.test_client()
    _signup(client, username="alice")
    page = client.get("/login").data
    assert b'"username": "alice"' in page and EMAIL.encode() in page
    assert b"correct-horse" not in page  # never echo the password back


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
