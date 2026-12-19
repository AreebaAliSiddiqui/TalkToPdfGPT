from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading
import time
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
import pytest

import app as flask_app
from cloud_sync import config as sync_config
from cloud_sync import routes as sync_routes
from cloud_sync import service as sync_service
from cloud_sync import sync_engine
from cloud_sync.crypto import decrypt_token, encrypt_token, SyncConfigurationError
from cloud_sync.providers import (
    ProviderAuthError,
    ProviderError,
    ProviderTokens,
    RemoteFile,
    RemoteFolder,
)
from cloud_sync.store import get_sync_store, reset_sync_store_for_tests, utcnow
import cloud_sync.worker as sync_worker


class FakeProvider:
    name = "google_drive"
    label = "Google Drive"

    def __init__(self):
        self.account_email = "alice@example.com"
        self.folders = [RemoteFolder("folder-1", "Reports"), RemoteFolder("folder-2", "Invoices")]
        self.pdfs = {"folder-1": [], "folder-2": []}
        self.downloads = {}
        self.download_attempts = {}
        self.exchange_calls = []
        self.refresh_calls = []
        self.revoked = []
        self.token_counter = 0
        self.revoked_refresh = False

    @classmethod
    def is_configured(cls):
        return True

    @classmethod
    def missing_configuration(cls):
        return []

    def authorization_url(self, state, redirect_uri):
        return f"https://accounts.example.test/oauth?state={state}&redirect_uri={redirect_uri}"

    def exchange_code(self, code, redirect_uri):
        self.exchange_calls.append((code, redirect_uri))
        return ProviderTokens(
            access_token="access-token-1",
            refresh_token="refresh-token-1",
            expires_at=utcnow() + timedelta(hours=1),
            scopes="drive.readonly",
        )

    def get_account_email(self, access_token):
        return self.account_email

    def refresh_access_token(self, refresh_token):
        self.refresh_calls.append(refresh_token)
        if self.revoked_refresh:
            raise ProviderAuthError("Google Drive authorization is no longer valid.")
        self.token_counter += 1
        return ProviderTokens(
            access_token=f"refreshed-access-{self.token_counter}",
            refresh_token=None,
            expires_at=utcnow() + timedelta(hours=1),
            scopes="drive.readonly",
        )

    def revoke(self, access_token=None, refresh_token=None):
        self.revoked.append((access_token, refresh_token))

    def list_folders(self, access_token):
        return list(self.folders)

    def list_pdf_files(self, access_token, folder_id):
        return list(self.pdfs.get(folder_id, []))

    def download_file(self, access_token, file_id, destination):
        attempt = self.download_attempts.get(file_id, 0) + 1
        self.download_attempts[file_id] = attempt
        behavior = self.downloads.get(file_id)
        if behavior is None:
            raise ProviderError("File is missing.", retryable=False)
        if isinstance(behavior, list):
            item = behavior.pop(0) if behavior else behavior
        else:
            item = behavior
        if isinstance(item, Exception):
            raise item
        Path(destination).write_bytes(item)
        return destination


@pytest.fixture(autouse=True)
def sync_env(monkeypatch):
    reset_sync_store_for_tests()
    monkeypatch.setenv("SYNC_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "google-client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "google-client-secret")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:5000/sync/google_drive/callback")
    monkeypatch.setenv("SYNC_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("SYNC_FILE_ATTEMPTS", "2")
    monkeypatch.delenv("SYNC_ALLOW_OWNER_OVERRIDE", raising=False)
    monkeypatch.setitem(flask_app.app.config, "API_AUTH_TOKEN", "")
    monkeypatch.setitem(flask_app.app.config, "TESTING", True)
    yield
    reset_sync_store_for_tests()


@pytest.fixture
def provider(monkeypatch):
    fake = FakeProvider()
    for module in (sync_service, sync_engine, sync_routes):
        monkeypatch.setattr(module, "get_provider", lambda name, p=fake: p)
    return fake


def _client():
    flask_app.app.config["TESTING"] = True
    return flask_app.app.test_client()


def _connect(client, provider, owner=None, code="auth-code"):
    headers = {"X-Sync-Owner-Id": owner} if owner else {}
    response = client.post("/sync/google_drive/connect", headers=headers)
    assert response.status_code == 200, response.get_data(as_text=True)
    state = parse_qs(urlparse(response.get_json()["authorization_url"]).query)["state"][0]
    callback = client.get(
        "/sync/google_drive/callback",
        query_string={"state": state, "code": code},
        headers=headers,
    )
    return callback, state


def _connection_id(client, headers=None, provider="google_drive"):
    connections = client.get("/sync/connections", headers=headers or {}).get_json()["connections"]
    return next(item["connection_id"] for item in connections if item["provider"] == provider)


def _create_source(client, provider, owner=None, folder_id="folder-1"):
    headers = {"X-Sync-Owner-Id": owner} if owner else {}
    callback, _ = _connect(client, provider, owner=owner)
    assert callback.status_code == 302
    connection_id = _connection_id(client, headers=headers)
    response = client.post(
        f"/sync/connections/{connection_id}/sources",
        json={"folder_id": folder_id},
        headers=headers,
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    return response.get_json()["source"], connection_id


def _pdf(name, file_id, md5="hash-1"):
    return RemoteFile(
        id=file_id,
        name=name,
        mime_type="application/pdf",
        modified_time="2026-01-02T03:04:05Z",
        size=10,
        md5=md5,
    )


def test_oauth_start_callback_encrypts_tokens_and_never_exposes_them(provider):
    client = _client()
    start = client.post("/sync/google_drive/connect")
    assert start.status_code == 200
    url = start.get_json()["authorization_url"]
    query = parse_qs(urlparse(url).query)
    secret = sync_config.google_client_secret()
    assert secret not in url
    assert query["state"][0]

    state = query["state"][0]
    callback = client.get(
        "/sync/google_drive/callback",
        query_string={"state": state, "code": "auth-code"},
    )
    assert callback.status_code == 302
    assert callback.headers["Location"].startswith("/?sync=connected&provider=google_drive")
    assert provider.exchange_calls == [("auth-code", sync_config.google_redirect_uri())]

    store = get_sync_store()
    connection = store.list_connections("local")[0]
    assert connection["account_email"] == "alice@example.com"
    assert "access-token-1" not in connection["access_token_encrypted"]
    assert "refresh-token-1" not in connection["refresh_token_encrypted"]
    assert decrypt_token(connection["access_token_encrypted"]) == "access-token-1"
    assert decrypt_token(connection["refresh_token_encrypted"]) == "refresh-token-1"

    response = client.get("/sync/connections")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "access-token" not in body
    assert "refresh-token" not in body
    assert "encrypted" not in body
    assert response.get_json()["connections"][0]["status"] == "connected"

    replay = client.get(
        "/sync/google_drive/callback",
        query_string={"state": state, "code": "auth-code"},
    )
    assert replay.status_code == 302
    assert "sync=error" in replay.headers["Location"]
    assert "reason=invalid_state" in replay.headers["Location"]


def test_oauth_callback_handles_denial_invalid_state_and_bad_provider_config(provider, monkeypatch):
    client = _client()
    response = client.post("/sync/google_drive/connect")
    state = parse_qs(urlparse(response.get_json()["authorization_url"]).query)["state"][0]
    denied = client.get(
        "/sync/google_drive/callback",
        query_string={"state": state, "error": "access_denied"},
    )
    assert "reason=authorization_denied" in denied.headers["Location"]
    assert client.get("/sync/connections").get_json()["connections"] == []

    no_state = client.get("/sync/google_drive/callback", query_string={"code": "x"})
    assert "reason=invalid_state" in no_state.headers["Location"]

    real_get_provider = sync_routes.get_provider
    def fail_config(provider_name):
        real_get_provider(provider_name)
        raise sync_routes.ProviderConfigurationError("missing OAuth client")

    monkeypatch.setattr(sync_routes, "get_provider", fail_config)
    missing_config = client.post("/sync/google_drive/connect")
    assert missing_config.status_code == 503
    assert missing_config.get_json()["code"] == "provider_not_configured"


def test_oauth_callback_state_is_owner_bound(provider, monkeypatch):
    monkeypatch.setenv("SYNC_ALLOW_OWNER_OVERRIDE", "1")
    client = _client()
    start = client.post("/sync/google_drive/connect", headers={"X-Sync-Owner-Id": "alice"})
    state = parse_qs(urlparse(start.get_json()["authorization_url"]).query)["state"][0]
    stolen = client.get(
        "/sync/google_drive/callback",
        query_string={"state": state, "code": "auth-code"},
        headers={"X-Sync-Owner-Id": "mallory"},
    )
    assert "reason=invalid_state" in stolen.headers["Location"]
    assert get_sync_store().list_connections("mallory") == []
    assert get_sync_store().list_connections("alice") == []


def test_oauth_state_expires_and_is_single_use():
    store = get_sync_store()
    now = utcnow()
    store.save_oauth_state("hash", "local", "google_drive", "http://callback", now - timedelta(seconds=1))
    assert store.consume_oauth_state("hash", now=now) is None
    store.save_oauth_state("hash2", "local", "google_drive", "http://callback", now + timedelta(minutes=5))
    assert store.consume_oauth_state("hash2", now=now) is not None
    assert store.consume_oauth_state("hash2", now=now) is None


def test_token_encryption_roundtrip_and_misconfiguration(monkeypatch):
    ciphertext = encrypt_token("sensitive-token")
    assert "sensitive-token" not in ciphertext
    assert decrypt_token(ciphertext) == "sensitive-token"
    original = ciphertext
    monkeypatch.setenv("SYNC_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    with pytest.raises(SyncConfigurationError):
        decrypt_token(original)


def test_refresh_updates_encrypted_tokens_and_preserves_refresh_token(provider):
    client = _client()
    _connect(client, provider)
    store = get_sync_store()
    connection = store.list_connections("local")[0]
    store.update_connection_tokens(
        connection["connection_id"],
        encrypt_token("expired-access"),
        connection["refresh_token_encrypted"],
        utcnow() - timedelta(minutes=1),
    )

    response = client.get(f"/sync/connections/{connection['connection_id']}/folders")
    assert response.status_code == 200
    assert [folder["id"] for folder in response.get_json()["folders"]] == ["folder-1", "folder-2"]
    assert provider.refresh_calls == ["refresh-token-1"]
    updated = store.get_connection(connection["connection_id"], "local")
    assert decrypt_token(updated["access_token_encrypted"]) == "refreshed-access-1"
    assert decrypt_token(updated["refresh_token_encrypted"]) == "refresh-token-1"
    assert updated["status"] == "connected"


def test_revoked_refresh_marks_connection_needs_reauth(provider):
    client = _client()
    _connect(client, provider)
    store = get_sync_store()
    connection = store.list_connections("local")[0]
    store.update_connection_tokens(
        connection["connection_id"],
        encrypt_token("expired-access"),
        connection["refresh_token_encrypted"],
        utcnow() - timedelta(minutes=1),
    )
    provider.revoked_refresh = True

    response = client.get(f"/sync/connections/{connection['connection_id']}/folders")
    assert response.status_code == 409
    assert response.get_json()["code"] == "reconnect_required"
    assert store.get_connection(connection["connection_id"], "local")["status"] == "needs_reauth"

    again = client.get(f"/sync/connections/{connection['connection_id']}/folders")
    assert again.status_code == 409
    assert len(provider.refresh_calls) == 1


def test_unknown_expiry_token_is_reused_until_auth_failure_then_refreshed(provider):
    client = _client()
    _connect(client, provider)
    store = get_sync_store()
    connection = store.list_connections("local")[0]
    store.update_connection_tokens(
        connection["connection_id"],
        encrypt_token("opaque-access"),
        connection["refresh_token_encrypted"],
        None,
    )
    connection = store.get_connection(connection["connection_id"], "local")
    assert sync_service.get_valid_access_token(connection) == "opaque-access"
    assert provider.refresh_calls == []

    calls = []
    def list_folders(access_token):
        calls.append(access_token)
        if access_token == "opaque-access":
            raise ProviderAuthError("Access token was rejected.")
        return list(provider.folders)
    provider.list_folders = list_folders

    response = client.get(f"/sync/connections/{connection['connection_id']}/folders")
    assert response.status_code == 200
    assert [folder["id"] for folder in response.get_json()["folders"]] == ["folder-1", "folder-2"]
    assert calls == ["opaque-access", "refreshed-access-1"]
    assert provider.refresh_calls == ["refresh-token-1"]
    updated = store.get_connection(connection["connection_id"], "local")
    assert decrypt_token(updated["access_token_encrypted"]) == "refreshed-access-1"
    assert decrypt_token(updated["refresh_token_encrypted"]) == "refresh-token-1"


def test_add_source_refreshes_once_after_auth_failure(provider):
    client = _client()
    _connect(client, provider)
    store = get_sync_store()
    connection = store.list_connections("local")[0]
    store.update_connection_tokens(
        connection["connection_id"],
        encrypt_token("opaque-access"),
        connection["refresh_token_encrypted"],
        None,
    )

    calls = []
    def list_folders(access_token):
        calls.append(access_token)
        if access_token == "opaque-access":
            raise ProviderAuthError("Access token was rejected.")
        return list(provider.folders)
    provider.list_folders = list_folders

    response = client.post(
        f"/sync/connections/{connection['connection_id']}/sources",
        json={"folder_id": "folder-2"},
    )
    assert response.status_code == 201
    assert response.get_json()["source"]["name"] == "Invoices"
    assert calls == ["opaque-access", "refreshed-access-1"]
    assert provider.refresh_calls == ["refresh-token-1"]
    updated = store.get_connection(connection["connection_id"], "local")
    assert decrypt_token(updated["access_token_encrypted"]) == "refreshed-access-1"


def test_second_auth_failure_after_refresh_marks_needs_reauth(provider):
    client = _client()
    _connect(client, provider)
    store = get_sync_store()
    connection = store.list_connections("local")[0]
    store.update_connection_tokens(
        connection["connection_id"],
        encrypt_token("opaque-access"),
        connection["refresh_token_encrypted"],
        None,
    )

    calls = []
    def list_folders(access_token):
        calls.append(access_token)
        raise ProviderAuthError("Access token is still rejected.")
    provider.list_folders = list_folders

    response = client.get(f"/sync/connections/{connection['connection_id']}/folders")
    assert response.status_code == 409
    assert response.get_json()["code"] == "reconnect_required"
    assert calls == ["opaque-access", "refreshed-access-1"]
    assert provider.refresh_calls == ["refresh-token-1"]
    assert store.get_connection(connection["connection_id"], "local")["status"] == "needs_reauth"

    again = client.get(f"/sync/connections/{connection['connection_id']}/folders")
    assert again.status_code == 409
    assert calls == ["opaque-access", "refreshed-access-1"]
    assert provider.refresh_calls == ["refresh-token-1"]


def test_concurrent_refreshes_rotate_tokens_once(provider):
    client = _client()
    _connect(client, provider)
    store = get_sync_store()
    connection = store.list_connections("local")[0]
    store.update_connection_tokens(
        connection["connection_id"],
        encrypt_token("opaque-access"),
        connection["refresh_token_encrypted"],
        None,
    )
    connection = store.get_connection(connection["connection_id"], "local")

    calls = []
    refresh_started = threading.Event()
    release_refresh = threading.Event()
    def refresh_access_token(refresh_token):
        calls.append(refresh_token)
        if len(calls) == 1:
            refresh_started.set()
            release_refresh.wait(timeout=2)
            return ProviderTokens(
                access_token="winner-access",
                refresh_token="winner-refresh",
                expires_at=utcnow() + timedelta(hours=1),
                scopes="drive.readonly",
            )
        return ProviderTokens(
            access_token="loser-access",
            refresh_token="loser-refresh",
            expires_at=utcnow() + timedelta(hours=1),
            scopes="drive.readonly",
        )
    provider.refresh_access_token = refresh_access_token

    results = []
    errors = []
    def worker():
        try:
            results.append(
                sync_service.get_valid_access_token(connection, force_refresh=True)
            )
        except Exception as exc:
            errors.append(exc)

    first = threading.Thread(target=worker)
    first.start()
    assert refresh_started.wait(timeout=2)
    second = threading.Thread(target=worker)
    second.start()
    time.sleep(0.1)
    release_refresh.set()
    first.join(timeout=2)
    second.join(timeout=2)

    assert not errors
    assert not first.is_alive() and not second.is_alive()
    assert results == ["winner-access", "winner-access"]
    assert calls == ["refresh-token-1"]
    updated = store.get_connection(connection["connection_id"], "local")
    assert decrypt_token(updated["access_token_encrypted"]) == "winner-access"
    assert decrypt_token(updated["refresh_token_encrypted"]) == "winner-refresh"
    assert updated["status"] == "connected"


def test_owner_isolation_for_connections_sources_and_actions(provider, monkeypatch):
    monkeypatch.setenv("SYNC_ALLOW_OWNER_OVERRIDE", "1")
    client = _client()
    provider.pdfs["folder-1"] = [_pdf("report.pdf", "file-1")]
    source, alice_connection = _create_source(client, provider, owner="alice")
    alice_headers = {"X-Sync-Owner-Id": "alice"}
    bob_headers = {"X-Sync-Owner-Id": "bob"}

    assert len(client.get("/sync/connections", headers=alice_headers).get_json()["connections"]) == 1
    assert client.get("/sync/connections", headers=bob_headers).get_json()["connections"] == []
    assert client.get("/sync/sources", headers=bob_headers).get_json()["sources"] == []
    assert client.get(f"/sync/connections/{alice_connection}/folders", headers=bob_headers).status_code == 404
    assert client.get(f"/sync/sources/{source['source_id']}", headers=bob_headers).status_code == 404
    assert client.post(f"/sync/sources/{source['source_id']}/run", headers=bob_headers).status_code == 404
    assert client.delete(f"/sync/sources/{source['source_id']}", headers=bob_headers).status_code == 404
    assert client.delete(f"/sync/connections/{alice_connection}", headers=bob_headers).status_code == 404
    assert client.get("/sync/sources", headers=alice_headers).get_json()["sources"][0]["source_id"] == source["source_id"]


def test_connect_requires_owner_when_future_auth_enabled(provider, monkeypatch):
    import sys
    import types

    fake_auth = types.SimpleNamespace(
        is_auth_enabled=lambda: True,
        current_owner_id=lambda: None,
    )
    monkeypatch.setitem(sys.modules, "auth", fake_auth)
    client = _client()
    response = client.post("/sync/google_drive/connect")
    assert response.status_code == 401


def test_sync_imports_skips_and_updates_without_removing_old_documents(provider):
    client = _client()
    provider.pdfs["folder-1"] = [
        _pdf("alpha.pdf", "file-a", md5="md5-a1"),
        _pdf("beta.pdf", "file-b", md5="md5-b1"),
    ]
    provider.downloads["file-a"] = b"%PDF-1.4 alpha"
    provider.downloads["file-b"] = b"%PDF-1.4 beta"
    source, _ = _create_source(client, provider)

    ingest_calls = []
    results = {"alpha.pdf": ["doc-a1", "doc-a2"], "beta.pdf": ["doc-b1"]}
    def ingest(file_path, filename=None, owner_id=None):
        ingest_calls.append((filename, owner_id, Path(file_path).read_bytes()))
        return results[filename].pop(0)

    first = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert first["status"] == "success"
    assert (first["discovered"], first["imported"], first["updated"], first["skipped"], first["failed"]) == (2, 2, 0, 0, 0)
    assert ingest_calls == [
        ("alpha.pdf", None, b"%PDF-1.4 alpha"),
        ("beta.pdf", None, b"%PDF-1.4 beta"),
    ]

    second = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert second["status"] == "success"
    assert (second["discovered"], second["imported"], second["updated"], second["skipped"]) == (2, 0, 0, 2)
    assert len(ingest_calls) == 2

    provider.pdfs["folder-1"][0] = _pdf("alpha.pdf", "file-a", md5="md5-a2")
    provider.downloads["file-a"] = b"%PDF-1.4 alpha v2"
    third = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert third["status"] == "success"
    assert (third["discovered"], third["imported"], third["updated"], third["skipped"]) == (2, 0, 1, 1)
    assert ingest_calls[-1] == ("alpha.pdf", None, b"%PDF-1.4 alpha v2")

    store = get_sync_store()
    rows = {row["name"]: row for row in store.list_external_files(source["source_id"])}
    assert rows["alpha.pdf"]["document_id"] == "doc-a2"
    assert rows["alpha.pdf"]["remote_version"] == "md5:md5-a2"
    assert rows["beta.pdf"]["document_id"] == "doc-b1"
    detail = client.get(f"/sync/sources/{source['source_id']}")
    body = detail.get_data(as_text=True)
    assert detail.status_code == 200
    assert "claim_token" not in body
    assert detail.get_json()["runs"][0]["status"] == "success"


def test_sync_passes_non_local_owner_to_ingestion(provider, monkeypatch):
    monkeypatch.setenv("SYNC_ALLOW_OWNER_OVERRIDE", "1")
    client = _client()
    provider.pdfs["folder-1"] = [_pdf("alpha.pdf", "file-a")]
    provider.downloads["file-a"] = b"%PDF-1.4 alpha"
    source, _ = _create_source(client, provider, owner="alice")
    owners = []
    def ingest(file_path, filename=None, owner_id=None):
        owners.append(owner_id)
        return "doc-a"
    result = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert result["status"] == "success"
    assert owners == ["alice"]


def test_sync_retries_transient_download_failure(provider, monkeypatch):
    client = _client()
    provider.pdfs["folder-1"] = [_pdf("alpha.pdf", "file-a")]
    provider.downloads["file-a"] = [
        ProviderError("temporary failure", retryable=True),
        b"%PDF-1.4 alpha",
    ]
    source, _ = _create_source(client, provider)
    calls = []

    def ingest(file_path, filename=None, owner_id=None):
        calls.append(filename)
        return "doc-a"

    result = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert result["status"] == "success"
    assert result["imported"] == 1
    assert result["failed"] == 0
    assert provider.download_attempts["file-a"] == 2
    assert calls == ["alpha.pdf"]


def test_sync_partial_failure_then_retry_succeeds(provider):
    client = _client()
    provider.pdfs["folder-1"] = [
        _pdf("alpha.pdf", "file-a"),
        _pdf("beta.pdf", "file-b"),
    ]
    provider.downloads["file-a"] = ProviderError("corrupt upstream file", retryable=False)
    provider.downloads["file-b"] = b"%PDF-1.4 beta"
    source, _ = _create_source(client, provider)
    imported = []

    def ingest(file_path, filename=None, owner_id=None):
        imported.append(filename)
        return f"doc-{filename}"

    first = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert first["status"] == "partial"
    assert (first["failed"], first["imported"]) == (1, 1)
    assert "corrupt upstream file" in first["error"]
    store = get_sync_store()
    source_state = store.get_source(source["source_id"])
    assert source_state["status"] == "error"
    failed_row = store.get_external_file(source["source_id"], "file-a")
    assert failed_row["status"] == "failed"
    assert "corrupt upstream file" in failed_row["last_error"]

    provider.downloads["file-a"] = b"%PDF-1.4 alpha"
    second = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert second["status"] == "success"
    assert (second["imported"], second["failed"], second["skipped"]) == (1, 0, 1)
    assert store.get_source(source["source_id"])["status"] == "ready"


def test_sync_download_auth_failure_marks_needs_reauth_and_stops(provider):
    client = _client()
    provider.pdfs["folder-1"] = [
        _pdf("alpha.pdf", "file-a"),
        _pdf("beta.pdf", "file-b"),
    ]
    provider.downloads["file-a"] = ProviderAuthError("Google token revoked")
    provider.downloads["file-b"] = b"%PDF-1.4 beta"
    source, connection_id = _create_source(client, provider)
    called = []

    def ingest(file_path, filename=None, owner_id=None):
        called.append(filename)
        return "doc"

    result = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert result["status"] == "failed"
    assert result["failed"] == 1
    assert called == []
    store = get_sync_store()
    assert store.get_connection(connection_id)["status"] == "needs_reauth"
    assert store.get_external_file(source["source_id"], "file-a")["status"] == "failed"
    assert store.get_external_file(source["source_id"], "file-b") is None


def test_sync_listing_failure_does_not_create_files(provider):
    client = _client()
    source, _ = _create_source(client, provider)
    provider.pdfs = {}
    def broken(access_token, folder_id):
        raise sync_engine.ProviderPermissionError("Folder permission was revoked.")
    provider.list_pdf_files = broken
    result = sync_engine.run_source_sync(source["source_id"])
    assert result["status"] == "failed"
    assert "permission" in result["error"].lower()
    assert get_sync_store().list_external_files(source["source_id"]) == []
    assert get_sync_store().get_source(source["source_id"])["status"] == "error"


def test_file_claim_is_exclusive_until_expiry():
    store = get_sync_store()
    store.create_connection("local", "google_drive", "a@example.com", "a", "r", utcnow(), "scope")
    connection = store.list_connections("local")[0]
    source = store.create_source("local", connection["connection_id"], "google_drive", "folder-1", "Reports")
    row = store.record_discovered_file(source["source_id"], "local", "file-a", "alpha.pdf", None, "md5:a")
    now = utcnow()
    assert store.claim_file(row["file_id"], "claim-1", now, now + timedelta(minutes=5)) is True
    assert store.claim_file(row["file_id"], "claim-2", now, now + timedelta(minutes=5)) is False
    later = now + timedelta(minutes=6)
    assert store.claim_file(row["file_id"], "claim-2", later, later + timedelta(minutes=5)) is True


def test_worker_runs_only_due_sources_unless_forced(provider, monkeypatch):
    client = _client()
    provider.pdfs["folder-1"] = [_pdf("alpha.pdf", "file-a")]
    provider.downloads["file-a"] = b"%PDF-1.4 alpha"
    source, _ = _create_source(client, provider)
    calls = []
    monkeypatch.setattr(sync_engine, "run_source_sync", lambda source_id, **kwargs: calls.append(source_id) or {"source_id": source_id})
    sync_engine.run_due_syncs(interval_seconds=3600)
    assert calls == [source["source_id"]]

    store = get_sync_store()
    store.update_source(source["source_id"], last_synced_at=utcnow())
    sync_engine.run_due_syncs(interval_seconds=3600)
    assert calls == [source["source_id"]]
    sync_engine.run_due_syncs(force=True)
    assert calls == [source["source_id"], source["source_id"]]


def test_worker_once_cli_runs_and_returns_zero(provider, monkeypatch):
    called = []
    monkeypatch.setattr(sync_worker, "run_due_syncs", lambda **kwargs: called.append(kwargs) or [])
    assert sync_worker.worker_main(["--once", "--force"]) == 0
    assert called and called[0]["force"] is True


def test_delete_document_clears_mapping_and_next_sync_reimports(provider, monkeypatch):
    client = _client()
    provider.pdfs["folder-1"] = [_pdf("alpha.pdf", "file-a")]
    provider.downloads["file-a"] = b"%PDF-1.4 alpha"
    source, _ = _create_source(client, provider)
    imports = []

    def ingest(file_path, filename=None, owner_id=None):
        imports.append(filename)
        return "doc-a"

    assert sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)["status"] == "success"
    monkeypatch.setattr(flask_app, "delete_document", lambda doc_id: True)
    deleted = client.delete("/documents/doc-a")
    assert deleted.status_code == 200
    row = get_sync_store().get_external_file(source["source_id"], "file-a")
    assert row["document_id"] is None
    assert row["status"] == "discovered"

    again = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert again["status"] == "success"
    assert again["imported"] == 1
    assert imports == ["alpha.pdf", "alpha.pdf"]


def test_disconnect_revokes_and_removes_connection_but_keeps_sources_unlinked(provider):
    client = _client()
    source, connection_id = _create_source(client, provider)
    response = client.delete(f"/sync/connections/{connection_id}")
    assert response.status_code == 200
    assert provider.revoked == [("access-token-1", "refresh-token-1")]
    assert client.get("/sync/connections").get_json()["connections"] == []
    assert client.get(f"/sync/sources/{source['source_id']}").status_code == 404


def test_reconnect_same_account_keeps_sources_but_new_account_replaces_them(provider):
    client = _client()
    source, old_connection_id = _create_source(client, provider)
    provider.account_email = "alice@example.com"
    callback, _ = _connect(client, provider)
    assert callback.status_code == 302
    assert [item["source_id"] for item in get_sync_store().list_sources("local")] == [source["source_id"]]
    assert get_sync_store().list_runs(source["source_id"], "local") == []

    provider.account_email = "bob@example.com"
    callback, _ = _connect(client, provider)
    assert callback.status_code == 302
    connections = get_sync_store().list_connections("local")
    assert len(connections) == 1
    assert connections[0]["account_email"] == "bob@example.com"
    assert connections[0]["connection_id"] != old_connection_id
    assert get_sync_store().list_sources("local") == []
    assert provider.revoked


def test_ingest_pdf_scopes_lookup_metadata_and_database_owner(tmp_path):
    from pipeline import ingest

    sample = tmp_path / "alice.pdf"
    sample.write_bytes(b"%PDF-1.4 data")
    saved_meta = {}
    def fake_add_chunks(chunks, vectors, metadata):
        saved_meta["metadata"] = metadata
    find = MagicMock(return_value=None)
    add = MagicMock(side_effect=fake_add_chunks)
    upsert = MagicMock()
    with patch.object(ingest, "find_document_by_hash", find), \
         patch.object(ingest, "extract_text_from_pdf", return_value=[{"page_number": 1, "text": "hello"}]), \
         patch.object(ingest, "chunk_text", return_value=[{"page_number": 1, "chunk_number": 0, "text": "hello"}]), \
         patch.object(ingest, "embed_chunks", return_value=[[0.1, 0.2]]), \
         patch.object(ingest, "save_pdf"), \
         patch.object(ingest, "add_chunks", add), \
         patch.object(ingest, "upsert_document", upsert), \
         patch.object(ingest, "db_document_exists", return_value=False):
        document_id = ingest.ingest_pdf(str(sample), filename="alice.pdf", owner_id="alice")

    assert document_id
    find.assert_called_once()
    assert find.call_args.kwargs == {"owner_id": "alice"}
    assert all(meta["owner_id"] == "alice" for meta in saved_meta["metadata"])
    assert upsert.call_args.kwargs == {"owner_id": "alice"}


def test_chroma_hash_lookup_filters_by_owner(monkeypatch):
    from vectorstore import chroma_store

    collection = MagicMock()
    collection.get.return_value = {"metadatas": [{"document_id": "doc-a"}]}
    monkeypatch.setattr(chroma_store, "get_collection", lambda: collection)
    assert chroma_store.find_document_by_hash("hash-a", owner_id="alice") == "doc-a"
    collection.get.assert_called_once_with(
        where={"$and": [{"document_hash": "hash-a"}, {"owner_id": "alice"}]},
        include=["metadatas"],
    )


def test_init_db_declares_cloud_sync_tables_and_owner_migration(monkeypatch):
    from contextlib import contextmanager
    from db import database

    cursor = MagicMock()
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    @contextmanager
    def fake_connection():
        yield connection

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    monkeypatch.setattr(database, "_SCHEMA_INITIALIZED", False)
    monkeypatch.setattr(database, "get_connection", fake_connection)
    assert database.init_db() is True
    ddl = cursor.execute.call_args.args[0]
    for table in (
        "sync_connections",
        "sync_sources",
        "sync_external_files",
        "sync_runs",
        "sync_oauth_states",
    ):
        assert f"CREATE TABLE IF NOT EXISTS {table}" in ddl
    assert "ALTER TABLE documents ADD COLUMN IF NOT EXISTS owner_id" in ddl
    assert "CREATE UNIQUE INDEX IF NOT EXISTS idx_documents_owner_hash" in ddl


def test_upsert_document_with_owner_persists_owner_column(monkeypatch):
    from db import database

    cursor = MagicMock()
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor

    class FakeConnectionContext:
        def __enter__(self):
            return connection

        def __exit__(self, *args):
            return False

    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/db")
    monkeypatch.setattr(database, "_SCHEMA_INITIALIZED", True)
    monkeypatch.setattr(database, "get_connection", lambda: FakeConnectionContext())
    database.upsert_document("doc-a", "a.pdf", "hash-a", 1, 1, owner_id="alice")
    sql, params = cursor.execute.call_args.args
    assert "owner_id" in sql
    assert params == ("doc-a", "a.pdf", "hash-a", 1, 1, "alice")


def test_home_page_includes_cloud_sync_controls():
    response = _client().get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert 'id="cloud-sync-open-btn"' in html
    assert 'id="cloud-sync-modal"' in html
    assert 'id="cloud-connect-btn"' in html


def test_sync_routes_require_api_token_when_configured(provider, monkeypatch):
    monkeypatch.setitem(flask_app.app.config, "API_AUTH_TOKEN", "api-secret")
    client = _client()
    assert client.get("/sync/providers").status_code == 401
    authorized = client.get("/sync/providers", headers={"Authorization": "Bearer api-secret"})
    assert authorized.status_code == 200
    assert authorized.get_json()["providers"][0]["name"] == "google_drive"
    callback = client.get(
        "/sync/google_drive/callback",
        query_string={"state": "unknown", "code": "x"},
    )
    assert callback.status_code == 302
    assert "reason=invalid_state" in callback.headers["Location"]
