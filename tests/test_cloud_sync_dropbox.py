from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
import pytest
import requests

import app as flask_app
from cloud_sync import config as sync_config
from cloud_sync import sync_engine
from cloud_sync.crypto import decrypt_token
from cloud_sync.providers import (
    ProviderAuthError,
    ProviderConfigurationError,
    ProviderError,
    ProviderNotFoundError,
    ProviderPermissionError,
    get_provider,
    list_providers,
)
from cloud_sync.providers import dropbox as d
from cloud_sync.store import get_sync_store, reset_sync_store_for_tests, utcnow


class FakeResponse:
    def __init__(self, status_code=200, payload=None, chunks=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self._chunks = chunks or []
        self.headers = headers or {}
        self.closed = False

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def iter_content(self, chunk_size=1024):
        for chunk in self._chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def close(self):
        self.closed = True


@pytest.fixture
def dropbox_env(monkeypatch):
    monkeypatch.setenv("DROPBOX_APP_KEY", "dropbox-client-id")
    monkeypatch.setenv("DROPBOX_APP_SECRET", "dropbox-client-secret")
    monkeypatch.setenv("DROPBOX_REDIRECT_URI", "http://localhost:5000/sync/dropbox/callback")
    monkeypatch.delenv("DROPBOX_OAUTH_CLIENT_ID", raising=False)
    monkeypatch.delenv("DROPBOX_OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("DROPBOX_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.setenv("SYNC_HTTP_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("SYNC_HTTP_ATTEMPTS", "2")
    monkeypatch.setenv("SYNC_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", str(1024 * 1024))
    monkeypatch.setattr(d.time, "sleep", lambda seconds: None)


@pytest.fixture
def dropbox_app_env(dropbox_env, monkeypatch):
    reset_sync_store_for_tests()
    monkeypatch.setenv("SYNC_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("SYNC_FILE_ATTEMPTS", "2")
    monkeypatch.delenv("SYNC_ALLOW_OWNER_OVERRIDE", raising=False)
    monkeypatch.setitem(flask_app.app.config, "API_AUTH_TOKEN", "")
    monkeypatch.setitem(flask_app.app.config, "TESTING", True)
    yield
    reset_sync_store_for_tests()


def _client():
    flask_app.app.config["TESTING"] = True
    return flask_app.app.test_client()


def _connect_dropbox(client, owner=None, code="drop-code"):
    headers = {"X-Sync-Owner-Id": owner} if owner else {}
    start = client.post("/sync/dropbox/connect", headers=headers)
    assert start.status_code == 200, start.get_data(as_text=True)
    query = parse_qs(urlparse(start.get_json()["authorization_url"]).query)
    assert start.get_json()["authorization_url"].startswith(d.AUTH_URL)
    assert query["client_id"] == ["dropbox-client-id"]
    assert "dropbox-client-secret" not in start.get_json()["authorization_url"]
    callback = client.get(
        "/sync/dropbox/callback",
        query_string={"state": query["state"][0], "code": code},
        headers=headers,
    )
    return callback, query


class FakeDropboxAPI:
    def __init__(self):
        self.calls = []
        self.account_email = "dana@example.com"
        self.root_entries = [
            {".tag": "folder", "id": "id:folder-reports", "name": "Reports", "path_display": "/Team/Reports", "path_lower": "/team/reports"},
            {".tag": "folder", "id": "id:folder-invoices", "name": "Invoices", "path_display": "/Invoices", "path_lower": "/invoices"},
            {".tag": "file", "id": "id:ignored-file", "name": "ignored.txt", "path_display": "/ignored.txt"},
        ]
        self.file_entries = {}
        self.contents = {}
        self.refresh_count = 0
        self.download_ids = []

    def _folder_metadata(self, folder_id):
        if folder_id == "id:folder-reports":
            return {".tag": "folder", "id": folder_id, "name": "Reports", "path_display": "/Team/Reports", "path_lower": "/team/reports"}
        if folder_id == "id:folder-invoices":
            return {".tag": "folder", "id": folder_id, "name": "Invoices", "path_display": "/Invoices", "path_lower": "/invoices"}
        return None

    def post(self, url, headers=None, data=None, timeout=None, stream=False, **kwargs):
        payload = kwargs.get("json")
        self.calls.append({
            "url": url,
            "headers": dict(headers or {}),
            "data": data,
            "json": payload,
            "timeout": timeout,
            "stream": stream,
        })
        if url == d.TOKEN_URL:
            form = data or {}
            if form.get("grant_type") == "refresh_token":
                self.refresh_count += 1
                return FakeResponse(200, {
                    "access_token": "drop-access-refreshed",
                    "expires_in": 3600,
                    "scope": d.DROPBOX_SCOPES,
                })
            return FakeResponse(200, {
                "access_token": "drop-access-initial",
                "refresh_token": "drop-refresh-initial",
                "expires_in": 3600,
                "scope": d.DROPBOX_SCOPES,
            })
        if url == d.CURRENT_ACCOUNT_URL:
            return FakeResponse(200, {"email": self.account_email, "account_id": "dbid:1"})
        if url == d.GET_METADATA_URL:
            metadata = self._folder_metadata((payload or {}).get("path"))
            if metadata is None:
                return FakeResponse(400, {"error_summary": "path/not_found/.."})
            return FakeResponse(200, metadata)
        if url == d.LIST_FOLDER_URL:
            payload = payload or {}
            entries = self.root_entries if payload.get("path") == "" else self.file_entries.get(payload.get("path"), [])
            return FakeResponse(200, {"entries": entries, "cursor": "cursor-1", "has_more": False})
        if url == d.LIST_FOLDER_CONTINUE_URL:
            return FakeResponse(200, {"entries": [], "cursor": "cursor-1", "has_more": False})
        if url == d.CONTENT_URL:
            arg = json.loads((headers or {}).get("Dropbox-API-Arg", "{}"))
            file_id = arg.get("path")
            self.download_ids.append(file_id)
            content = self.contents.get(file_id)
            if content is None:
                return FakeResponse(409, {"error_summary": "path/not_found/..."})
            return FakeResponse(
                200,
                chunks=[content[:8], content[8:]],
                headers={
                    "Content-Length": str(len(content)),
                    "Dropbox-API-Result": json.dumps({"path_display": file_id, "size": len(content)}),
                },
            )
        if url == d.REVOKE_URL:
            return FakeResponse(200, {})
        raise AssertionError(f"Unexpected Dropbox URL: {url}")


def _file_entry(file_id, name, rev="rev-1", size=18, path=None, **extra):
    entry = {
        ".tag": "file",
        "id": file_id,
        "name": name,
        "path_display": path or f"/Team/Reports/{name}",
        "path_lower": (path or f"/Team/Reports/{name}").lower(),
        "size": size,
        "rev": rev,
        "content_hash": "content-hash",
        "server_modified": "2026-01-02T03:04:05Z",
    }
    entry.update(extra)
    return entry


def test_authorization_url_uses_offline_read_only_scopes_and_no_secret(dropbox_env):
    url = d.DropboxProvider().authorization_url("state-123", "http://localhost/callback")
    query = parse_qs(urlparse(url).query)
    assert url.startswith(d.AUTH_URL)
    assert query["client_id"] == ["dropbox-client-id"]
    assert query["redirect_uri"] == ["http://localhost/callback"]
    assert query["response_type"] == ["code"]
    assert query["token_access_type"] == ["offline"]
    assert query["state"] == ["state-123"]
    assert set(query["scope"][0].split()) == {
        "account_info.read",
        "files.metadata.read",
        "files.content.read",
    }
    assert "dropbox-client-secret" not in url
    assert "mind_read" not in query["scope"][0]
    assert "files.content.write" not in query["scope"][0]


def test_missing_configuration_blocks_authorization_and_provider_listing(dropbox_env, monkeypatch):
    monkeypatch.delenv("DROPBOX_APP_KEY")
    monkeypatch.delenv("DROPBOX_APP_SECRET")
    provider = d.DropboxProvider()
    assert provider.is_configured() is False
    assert provider.missing_configuration() == [
        "DROPBOX_APP_KEY",
        "DROPBOX_APP_SECRET",
    ]
    with pytest.raises(ProviderConfigurationError):
        provider.authorization_url("state", "http://localhost/callback")
    with pytest.raises(ProviderConfigurationError):
        provider.exchange_code("code", "http://localhost/callback")
    with pytest.raises(ProviderConfigurationError):
        provider.refresh_access_token("refresh-token")

    monkeypatch.setenv("DROPBOX_APP_KEY", "id")
    monkeypatch.setenv("DROPBOX_APP_SECRET", "secret")
    providers = {item["name"]: item for item in list_providers()}
    assert providers["dropbox"]["label"] == "Dropbox"
    assert providers["dropbox"]["configured"] is True
    assert providers["dropbox"]["missing_configuration"] == []
    assert isinstance(get_provider("dropbox"), d.DropboxProvider)


def test_legacy_oauth_environment_names_are_still_supported(dropbox_env, monkeypatch):
    monkeypatch.delenv("DROPBOX_APP_KEY")
    monkeypatch.delenv("DROPBOX_APP_SECRET")
    monkeypatch.delenv("DROPBOX_REDIRECT_URI")
    assert d.DropboxProvider().is_configured() is False

    monkeypatch.setenv("DROPBOX_OAUTH_CLIENT_ID", "legacy-id")
    monkeypatch.setenv("DROPBOX_OAUTH_CLIENT_SECRET", "legacy-secret")
    monkeypatch.setenv("DROPBOX_OAUTH_REDIRECT_URI", "http://localhost:5000/sync/dropbox/callback")
    assert sync_config.dropbox_client_id() == "legacy-id"
    assert sync_config.dropbox_client_secret() == "legacy-secret"
    assert sync_config.dropbox_redirect_uri() == "http://localhost:5000/sync/dropbox/callback"
    assert d.DropboxProvider().is_configured() is True


def test_exchange_code_and_refresh_use_dropbox_token_endpoint(dropbox_env, monkeypatch):
    calls = []

    def fake_post(url, data=None, timeout=None, headers=None, **kwargs):
        calls.append({"url": url, "data": data, "timeout": timeout, "headers": headers})
        if data and data.get("grant_type") == "refresh_token":
            return FakeResponse(200, {
                "access_token": "access-2",
                "refresh_token": "refresh-rotated",
                "expires_in": 120,
                "scope": d.DROPBOX_SCOPES,
            })
        return FakeResponse(200, {
            "access_token": "access-1",
            "refresh_token": "refresh-1",
            "expires_in": 3600,
            "scope": d.DROPBOX_SCOPES,
        })

    monkeypatch.setattr(d.requests, "post", fake_post)
    provider = d.DropboxProvider()
    tokens = provider.exchange_code("auth-code", "http://localhost/callback")
    assert tokens.access_token == "access-1"
    assert tokens.refresh_token == "refresh-1"
    assert tokens.scopes == d.DROPBOX_SCOPES
    assert tokens.expires_at.tzinfo is not None
    assert tokens.expires_at > datetime.now(timezone.utc)
    assert calls[0] == {
        "url": d.TOKEN_URL,
        "data": {
            "client_id": "dropbox-client-id",
            "client_secret": "dropbox-client-secret",
            "code": "auth-code",
            "redirect_uri": "http://localhost/callback",
            "grant_type": "authorization_code",
        },
        "timeout": 5,
        "headers": {"Accept": "application/json"},
    }

    refreshed = provider.refresh_access_token("refresh-1")
    assert refreshed.access_token == "access-2"
    assert refreshed.refresh_token == "refresh-rotated"
    assert refreshed.expires_at > datetime.now(timezone.utc)
    assert calls[1]["url"] == d.TOKEN_URL
    assert calls[1]["data"] == {
        "client_id": "dropbox-client-id",
        "client_secret": "dropbox-client-secret",
        "refresh_token": "refresh-1",
        "grant_type": "refresh_token",
    }
    assert calls[1]["headers"] == {"Accept": "application/json"}


def test_refresh_without_rotated_refresh_token_reports_none(dropbox_env, monkeypatch):
    monkeypatch.setattr(
        d.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(200, {"access_token": "new-access", "expires_in": 60}),
    )
    tokens = d.DropboxProvider().refresh_access_token("old-refresh")
    assert tokens.access_token == "new-access"
    assert tokens.refresh_token is None
    assert tokens.expires_at > datetime.now(timezone.utc)


def test_token_errors_map_to_auth_and_retryable_errors(dropbox_env, monkeypatch):
    provider = d.DropboxProvider()
    monkeypatch.setattr(
        d.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(400, {"error": "invalid_grant", "error_summary": "invalid_grant/"}),
    )
    with pytest.raises(ProviderAuthError):
        provider.exchange_code("code", "http://localhost/callback")
    with pytest.raises(ProviderAuthError):
        provider.refresh_access_token("refresh-token")
    with pytest.raises(ProviderAuthError):
        provider.refresh_access_token(None)

    calls = []

    def failing_post(*args, **kwargs):
        calls.append(1)
        return FakeResponse(503, {"error_summary": "backendError/secret"})

    monkeypatch.setattr(d.requests, "post", failing_post)
    with pytest.raises(ProviderError) as exc:
        provider.exchange_code("code", "http://localhost/callback")
    assert exc.value.retryable is True
    assert len(calls) == 2
    assert "backendError" not in str(exc.value)


def test_list_folders_paginates_deduplicates_sorts_and_filters(dropbox_env, monkeypatch):
    responses = [
        FakeResponse(200, {
            "entries": [
                {".tag": "folder", "id": "id:folder-b", "name": "zeta", "path_display": "/zeta"},
                {".tag": "file", "id": "id:file-1", "name": "a.pdf"},
                {".tag": "folder", "id": "id:folder-a", "name": "Alpha", "path_display": "/Alpha"},
                {".tag": "folder", "id": "id:folder-a", "name": "Alpha duplicate", "path_display": "/Alpha duplicate"},
                {".tag": "folder", "id": "not-an-id", "name": "ignored"},
                {"tag": "folder", "id": "id:folder-fallback", "name": "Fallback", "path_display": "/Fallback"},
            ],
            "has_more": True,
            "cursor": "cursor-page-2",
        }),
        FakeResponse(200, {
            "entries": [
                {".tag": "folder", "id": "id:folder-d", "name": "Delta", "path_lower": "/delta"},
                {".tag": "deleted", "id": "id:folder-deleted", "name": "Deleted"},
            ],
            "has_more": False,
        }),
    ]
    calls = []

    def fake_post(url, headers=None, json=None, data=None, timeout=None, **kwargs):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        return responses.pop(0)

    monkeypatch.setattr(d.requests, "post", fake_post)
    folders = d.DropboxProvider().list_folders("access-token")
    assert [(folder.id, folder.name) for folder in folders] == [
        ("id:folder-a", "/Alpha"),
        ("id:folder-d", "/delta"),
        ("id:folder-fallback", "/Fallback"),
        ("id:folder-b", "/zeta"),
    ]
    assert calls[0]["url"] == d.LIST_FOLDER_URL
    assert calls[0]["json"] == {
        "path": "",
        "recursive": True,
        "include_deleted": False,
        "include_non_downloadable_files": False,
        "limit": 500,
    }
    assert calls[0]["headers"]["Authorization"] == "Bearer access-token"
    assert calls[0]["headers"]["Content-Type"] == "application/json"
    assert calls[0]["timeout"] == 5
    assert calls[1]["url"] == d.LIST_FOLDER_CONTINUE_URL
    assert calls[1]["json"] == {"cursor": "cursor-page-2"}


def test_list_pdf_files_resolves_folder_id_and_uses_metadata_versions(dropbox_env, monkeypatch):
    responses = [
        FakeResponse(200, {
            ".tag": "folder",
            "id": "id:folder-1",
            "name": "Reports",
            "path_lower": "/team/reports",
        }),
        FakeResponse(200, {
            "entries": [
                _file_entry(
                    "id:file-alpha",
                    "Alpha.PDF",
                    rev="rev-1",
                    size=123,
                    path="/Team/Reports/Alpha.PDF",
                    content_hash="hash-alpha",
                ),
                {".tag": "file", "id": "id:file-image", "name": "photo.png", "size": 10},
                {".tag": "file", "id": "id:file-nondl", "name": "blocked.pdf", "is_downloadable": False},
                {".tag": "file", "id": "id:file-alpha", "name": "Alpha duplicate.pdf"},
                {".tag": "file", "id": "id:bad id", "name": "Bad.pdf"},
                {".tag": "deleted", "id": "id:file-deleted", "name": "Deleted.pdf"},
                {
                    ".tag": "file",
                    "id": "id:file-content",
                    "name": "Content.pdf",
                    "size": "not-a-number",
                    "content_hash": "hash-content",
                    "path_display": "/Team/Reports/Content.pdf",
                },
                {
                    ".tag": "file",
                    "id": "id:file-modified",
                    "name": "Modified.pdf",
                    "size": 42,
                    "server_modified": "2026-03-04T05:06:07Z",
                    "path_display": "/Team/Reports/Modified.pdf",
                },
            ],
            "has_more": False,
        }),
    ]
    calls = []

    def fake_post(url, headers=None, json=None, data=None, timeout=None, **kwargs):
        calls.append({"url": url, "headers": headers, "json": json, "data": data})
        return responses.pop(0)

    monkeypatch.setattr(d.requests, "post", fake_post)
    files = d.DropboxProvider().list_pdf_files("access-token", "id:folder-1")
    assert [item.id for item in files] == [
        "id:file-alpha",
        "id:file-content",
        "id:file-modified",
    ]
    assert files[0].name == "Alpha.PDF"
    assert files[0].mime_type == "application/pdf"
    assert files[0].size == 123
    assert files[0].revision == "rev-1"
    assert files[0].content_hash == "hash-alpha"
    assert files[0].path == "/Team/Reports/Alpha.PDF"
    assert files[0].version == "rev:rev-1"
    assert files[1].size is None
    assert files[1].version == "content_hash:hash-content"
    assert files[2].modified_time == "2026-03-04T05:06:07Z"
    assert files[2].version == "modified:2026-03-04T05:06:07Z:42"
    assert calls[0]["url"] == d.GET_METADATA_URL
    assert calls[0]["json"] == {"path": "id:folder-1"}
    assert calls[1]["url"] == d.LIST_FOLDER_URL
    assert calls[1]["json"]["path"] == "/team/reports"
    assert calls[1]["json"]["recursive"] is False
    assert calls[1]["json"]["include_deleted"] is False
    assert calls[1]["json"]["include_non_downloadable_files"] is False


def test_list_pdf_files_rejects_invalid_ids_and_non_folders(dropbox_env, monkeypatch):
    provider = d.DropboxProvider()
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: pytest.fail("HTTP should not be called"))
    for bad_id in ("../folder", "folder-1", "id:bad id", "id:", "id:" + "x" * 300, None):
        with pytest.raises(ProviderError):
            provider.list_pdf_files("token", bad_id)

    responses = [
        FakeResponse(200, {".tag": "file", "id": "id:file-1", "path_lower": "/a.pdf"}),
        FakeResponse(404, {}),
    ]
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: responses.pop(0))
    with pytest.raises(ProviderNotFoundError):
        provider.list_pdf_files("token", "id:folder-1")
    with pytest.raises(ProviderNotFoundError):
        provider.list_pdf_files("token", "id:folder-1")


def test_dropbox_api_retries_rate_limit_and_honors_retry_after(dropbox_env, monkeypatch):
    sleeps = []
    monkeypatch.setattr(d.time, "sleep", sleeps.append)
    responses = [
        FakeResponse(429, {"error_summary": "too_many_requests/..."}, headers={"Retry-After": "3"}),
        FakeResponse(200, {"entries": [], "has_more": False}),
    ]
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        return responses.pop(0)

    monkeypatch.setattr(d.requests, "post", fake_post)
    assert d.DropboxProvider().list_folders("token") == []
    assert len(calls) == 2
    assert sleeps == [3.0]


def test_dropbox_api_error_mapping(dropbox_env, monkeypatch):
    monkeypatch.setenv("SYNC_HTTP_ATTEMPTS", "1")
    provider = d.DropboxProvider()
    cases = [
        (FakeResponse(401, {}), ProviderAuthError),
        (FakeResponse(403, {"error_summary": "access_denied/..."}), ProviderPermissionError),
        (FakeResponse(404, {}), ProviderNotFoundError),
        (FakeResponse(400, {"error_summary": "path/not_found/..."}), ProviderNotFoundError),
        (FakeResponse(400, {"error_summary": "insufficient_scope/..."}), ProviderPermissionError),
        (FakeResponse(400, {"error_summary": "too_many_requests/..."}), ProviderError),
        (FakeResponse(503, {}), ProviderError),
        (FakeResponse(418, {}), ProviderError),
    ]
    for response, expected in cases:
        monkeypatch.setattr(d.requests, "post", lambda *args, r=response, **kwargs: r)
        with pytest.raises(expected) as exc:
            provider.list_folders("token")
        if expected is ProviderError and type(exc.value) is ProviderError:
            assert exc.value.retryable is (response.status_code in (400, 503))
        if response.status_code == 400:
            assert response._payload["error_summary"] not in str(exc.value)
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: FakeResponse(500, {}))
    with pytest.raises(ProviderError) as exc:
        d.DropboxProvider().list_folders("token")
    assert exc.value.retryable is True


def test_download_streams_valid_pdf_with_dropbox_api_arg(dropbox_env, monkeypatch, tmp_path):
    body = b"%PDF-1.7 hello"
    response = FakeResponse(
        chunks=[body[:5], body[5:]],
        headers={
            "Content-Length": str(len(body)),
            "Dropbox-API-Result": json.dumps({"name": "alpha.pdf", "size": len(body)}),
        },
    )
    calls = []

    def fake_post(url, headers=None, timeout=None, stream=False, **kwargs):
        calls.append({"url": url, "headers": headers, "timeout": timeout, "stream": stream})
        return response

    monkeypatch.setattr(d.requests, "post", fake_post)
    destination = tmp_path / "download.pdf"
    result = d.DropboxProvider().download_file("access-token", "id:file-1", str(destination))
    assert result == str(destination)
    assert destination.read_bytes() == body
    assert response.closed is True
    assert calls[0]["url"] == d.CONTENT_URL
    assert calls[0]["headers"]["Authorization"] == "Bearer access-token"
    assert calls[0]["headers"]["Accept"] == "application/octet-stream"
    assert json.loads(calls[0]["headers"]["Dropbox-API-Arg"]) == {"path": "id:file-1"}
    assert calls[0]["timeout"] == 5
    assert calls[0]["stream"] is True


def test_download_enforces_declared_and_streaming_size_limits(dropbox_env, monkeypatch, tmp_path):
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", "8")
    provider = d.DropboxProvider()

    header_response = FakeResponse(chunks=[b"%PDF-1.4"], headers={"Content-Length": "9"})
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: header_response)
    with pytest.raises(ProviderError) as exc:
        provider.download_file("token", "id:file-1", str(tmp_path / "a.pdf"))
    assert "limit" in str(exc.value)
    assert exc.value.retryable is False
    assert header_response.closed is True
    assert not (tmp_path / "a.pdf").exists()

    metadata_response = FakeResponse(
        chunks=[b"%PDF-1.4"],
        headers={
            "Content-Length": "7",
            "Dropbox-API-Result": json.dumps({"size": 9}),
        },
    )
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: metadata_response)
    with pytest.raises(ProviderError):
        provider.download_file("token", "id:file-1", str(tmp_path / "b.pdf"))
    assert metadata_response.closed is True

    stream_response = FakeResponse(chunks=[b"%PDF-1.4 too long"], headers={})
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: stream_response)
    with pytest.raises(ProviderError) as exc:
        provider.download_file("token", "id:file-1", str(tmp_path / "c.pdf"))
    assert "limit" in str(exc.value)
    assert stream_response.closed is True


def test_download_rejects_non_pdf_and_empty_responses(dropbox_env, monkeypatch, tmp_path):
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", "1024")
    provider = d.DropboxProvider()

    html_response = FakeResponse(chunks=[b"<html>not a pdf</html>"], headers={})
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: html_response)
    with pytest.raises(ProviderError) as exc:
        provider.download_file("token", "id:file-1", str(tmp_path / "a.pdf"))
    assert "not a valid PDF" in str(exc.value)
    assert html_response.closed is True

    empty = FakeResponse(chunks=[], headers={})
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: empty)
    with pytest.raises(ProviderError) as exc:
        provider.download_file("token", "id:file-1", str(tmp_path / "b.pdf"))
    assert "empty" in str(exc.value)
    assert empty.closed is True


def test_download_retries_transient_stream_failure_but_not_auth(dropbox_env, monkeypatch, tmp_path):
    first = FakeResponse(
        chunks=[requests.exceptions.ChunkedEncodingError("connection reset")],
        headers={"Content-Length": "11"},
    )
    second = FakeResponse(chunks=[b"%PDF-1.4 ok"], headers={"Content-Length": "11"})
    responses = [first, second]
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        return responses.pop(0)

    monkeypatch.setattr(d.requests, "post", fake_post)
    destination = tmp_path / "retry.pdf"
    d.DropboxProvider().download_file("token", "id:file-1", str(destination))
    assert destination.read_bytes() == b"%PDF-1.4 ok"
    assert first.closed is True
    assert len(calls) == 2

    auth = FakeResponse(401, {})
    calls.clear()
    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: calls.append(1) or auth)
    with pytest.raises(ProviderAuthError):
        d.DropboxProvider().download_file("token", "id:file-1", str(tmp_path / "auth.pdf"))
    assert len(calls) == 1
    assert auth.closed is True


def test_get_account_email_and_revocation(dropbox_env, monkeypatch):
    responses = [
        FakeResponse(200, {"email": "dana@example.com", "account_id": "dbid:1"}),
        FakeResponse(403, {"error_summary": "access_denied/..."}),
    ]
    calls = []

    def account_post(url, headers=None, data=None, timeout=None, **kwargs):
        calls.append({"url": url, "headers": headers, "data": data, "timeout": timeout})
        return responses.pop(0)

    monkeypatch.setattr(d.requests, "post", account_post)
    provider = d.DropboxProvider()
    assert provider.get_account_email("access-token") == "dana@example.com"
    assert provider.get_account_email("bad-token") is None
    assert calls[0]["url"] == d.CURRENT_ACCOUNT_URL
    assert calls[0]["data"] == "null"
    assert calls[0]["headers"]["Content-Type"] == "application/json"

    revoke_calls = []

    def revoke_post(url, headers=None, data=None, timeout=None, **kwargs):
        revoke_calls.append({"url": url, "headers": headers, "data": data, "timeout": timeout})
        if url == d.TOKEN_URL:
            return FakeResponse(200, {
                "access_token": "access-refreshed",
                "expires_in": 3600,
                "scope": d.DROPBOX_SCOPES,
            })
        return FakeResponse(200, {})

    monkeypatch.setattr(d.requests, "post", revoke_post)
    assert provider.revoke(access_token="access-1", refresh_token="refresh-1") is None
    assert len(revoke_calls) == 1
    assert revoke_calls[0]["url"] == d.REVOKE_URL
    assert revoke_calls[0]["headers"]["Authorization"] == "Bearer access-1"
    assert revoke_calls[0]["data"] == "null"

    revoke_calls.clear()
    assert provider.revoke(access_token=None, refresh_token="refresh-1") is None
    assert [call["url"] for call in revoke_calls] == [d.TOKEN_URL, d.REVOKE_URL]
    assert revoke_calls[0]["data"]["grant_type"] == "refresh_token"
    assert revoke_calls[0]["data"]["refresh_token"] == "refresh-1"
    assert revoke_calls[1]["headers"]["Authorization"] == "Bearer access-refreshed"

    revoke_calls.clear()
    revoke_attempts = []

    def expired_access_post(url, headers=None, data=None, timeout=None, **kwargs):
        revoke_calls.append({"url": url, "headers": headers, "data": data, "timeout": timeout})
        if url == d.TOKEN_URL:
            return FakeResponse(200, {
                "access_token": "access-refreshed",
                "expires_in": 3600,
                "scope": d.DROPBOX_SCOPES,
            })
        revoke_attempts.append(headers["Authorization"])
        if len(revoke_attempts) == 1:
            return FakeResponse(401, {"error_summary": "expired_access_token/..."})
        return FakeResponse(200, {})

    monkeypatch.setattr(d.requests, "post", expired_access_post)
    assert provider.revoke(access_token="expired-access", refresh_token="refresh-1") is None
    assert [call["url"] for call in revoke_calls] == [d.REVOKE_URL, d.TOKEN_URL, d.REVOKE_URL]
    assert revoke_attempts == ["Bearer expired-access", "Bearer access-refreshed"]

    revoke_calls.clear()

    def invalid_refresh_post(url, headers=None, data=None, timeout=None, **kwargs):
        revoke_calls.append(url)
        if url == d.TOKEN_URL:
            return FakeResponse(400, {"error": "invalid_grant"})
        return FakeResponse(200, {})

    monkeypatch.setattr(d.requests, "post", invalid_refresh_post)
    assert provider.revoke(refresh_token="revoked-refresh") is None
    assert revoke_calls == [d.TOKEN_URL]

    assert provider.revoke() is None

    monkeypatch.setattr(d.requests, "post", lambda *args, **kwargs: (_ for _ in ()).throw(requests.ConnectionError("down")))
    assert provider.revoke(access_token="access-1", refresh_token="refresh-1") is None


def test_dropbox_oauth_routes_encrypt_tokens_and_disconnect_revokes(dropbox_app_env, monkeypatch):
    api = FakeDropboxAPI()
    monkeypatch.setattr(d.requests, "post", api.post)
    client = _client()
    callback, query = _connect_dropbox(client)
    assert query["redirect_uri"] == [sync_config.dropbox_redirect_uri()]
    assert callback.status_code == 302
    assert callback.headers["Location"].startswith("/?sync=connected&provider=dropbox")
    assert "drop-access" not in callback.headers["Location"]
    assert "drop-refresh" not in callback.headers["Location"]

    store = get_sync_store()
    connections = store.list_connections("local")
    assert len(connections) == 1
    connection = connections[0]
    assert connection["provider"] == "dropbox"
    assert connection["account_email"] == "dana@example.com"
    assert "drop-access-initial" not in connection["access_token_encrypted"]
    assert "drop-refresh-initial" not in connection["refresh_token_encrypted"]
    assert decrypt_token(connection["access_token_encrypted"]) == "drop-access-initial"
    assert decrypt_token(connection["refresh_token_encrypted"]) == "drop-refresh-initial"
    exchange = next(call for call in api.calls if call["url"] == d.TOKEN_URL)
    assert exchange["data"]["grant_type"] == "authorization_code"
    assert exchange["data"]["redirect_uri"] == sync_config.dropbox_redirect_uri()

    response = client.get("/sync/connections")
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert response.get_json()["connections"][0]["provider"] == "dropbox"
    assert "drop-access" not in body
    assert "drop-refresh" not in body
    assert "encrypted" not in body

    providers = client.get("/sync/providers").get_json()["providers"]
    dropbox = next(item for item in providers if item["name"] == "dropbox")
    assert dropbox["configured"] is True
    assert dropbox["missing_configuration"] == []

    deleted = client.delete(f"/sync/connections/{connection['connection_id']}")
    assert deleted.status_code == 200
    revoke = next(call for call in api.calls if call["url"] == d.REVOKE_URL)
    assert revoke["headers"]["Authorization"] == "Bearer drop-access-initial"
    assert store.list_connections("local") == []


def test_dropbox_route_reports_missing_configuration(dropbox_app_env, monkeypatch):
    monkeypatch.delenv("DROPBOX_APP_SECRET")
    client = _client()
    response = client.post("/sync/dropbox/connect")
    assert response.status_code == 503
    assert response.get_json()["code"] == "provider_not_configured"
    dropbox = next(
        item for item in client.get("/sync/providers").get_json()["providers"]
        if item["name"] == "dropbox"
    )
    assert dropbox["configured"] is False
    assert dropbox["missing_configuration"] == ["DROPBOX_APP_SECRET"]


def test_dropbox_folders_sync_incrementality_rename_and_deleted_file_preservation(dropbox_app_env, monkeypatch):
    api = FakeDropboxAPI()
    monkeypatch.setattr(d.requests, "post", api.post)
    client = _client()
    callback, _ = _connect_dropbox(client)
    assert callback.status_code == 302
    connection_id = get_sync_store().list_connections("local")[0]["connection_id"]

    folders_response = client.get(f"/sync/connections/{connection_id}/folders")
    assert folders_response.status_code == 200
    assert folders_response.get_json()["folders"] == [
        {"id": "id:folder-invoices", "name": "/Invoices"},
        {"id": "id:folder-reports", "name": "/Team/Reports"},
    ]
    list_call = next(call for call in api.calls if call["url"] == d.LIST_FOLDER_URL)
    assert list_call["json"]["path"] == ""
    assert list_call["json"]["recursive"] is True
    assert list_call["headers"]["Authorization"] == "Bearer drop-access-initial"

    source_response = client.post(
        f"/sync/connections/{connection_id}/sources",
        json={"folder_id": "id:folder-reports"},
    )
    assert source_response.status_code == 201, source_response.get_data(as_text=True)
    source = source_response.get_json()["source"]
    assert source["provider"] == "dropbox"
    assert source["name"] == "/Team/Reports"

    api.file_entries["/team/reports"] = [
        _file_entry("id:file-alpha", "alpha.pdf", rev="rev-1", size=18, path="/Team/Reports/alpha.pdf"),
        _file_entry("id:file-beta", "beta.pdf", rev="rev-1", size=17, path="/Team/Reports/beta.pdf"),
        {".tag": "file", "id": "id:file-notes", "name": "notes.txt"},
        {".tag": "file", "id": "id:file-blocked", "name": "blocked.pdf", "is_downloadable": False},
        {".tag": "deleted", "id": "id:file-deleted", "name": "deleted.pdf"},
        _file_entry("id:file-alpha", "alpha-duplicate.pdf", rev="rev-1"),
    ]
    api.contents["id:file-alpha"] = b"%PDF-1.4 alpha"
    api.contents["id:file-beta"] = b"%PDF-1.4 beta"
    ingest_calls = []

    def ingest(file_path, filename=None, owner_id=None):
        ingest_calls.append((filename, owner_id, Path(file_path).read_bytes()))
        return f"doc-{len(ingest_calls)}"

    first = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert first["status"] == "success"
    assert (first["discovered"], first["imported"], first["updated"], first["skipped"], first["failed"]) == (2, 2, 0, 0, 0)
    assert [call[0] for call in ingest_calls] == ["alpha.pdf", "beta.pdf"]
    assert [call[2] for call in ingest_calls] == [b"%PDF-1.4 alpha", b"%PDF-1.4 beta"]
    assert api.download_ids == ["id:file-alpha", "id:file-beta"]
    metadata_call = next(call for call in api.calls if call["url"] == d.GET_METADATA_URL)
    assert metadata_call["json"] == {"path": "id:folder-reports"}
    list_call = [call for call in api.calls if call["url"] == d.LIST_FOLDER_URL][-1]
    assert list_call["json"]["path"] == "/team/reports"
    assert list_call["json"]["recursive"] is False

    rows = {row["provider_file_id"]: row for row in get_sync_store().list_external_files(source["source_id"], "local")}
    assert set(rows) == {"id:file-alpha", "id:file-beta"}
    assert rows["id:file-alpha"]["remote_version"] == "rev:rev-1"
    assert rows["id:file-beta"]["remote_version"] == "rev:rev-1"
    alpha_doc = rows["id:file-alpha"]["document_id"]
    beta_doc = rows["id:file-beta"]["document_id"]

    api.download_ids.clear()
    second = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert second["status"] == "success"
    assert (second["discovered"], second["imported"], second["updated"], second["skipped"], second["failed"]) == (2, 0, 0, 2, 0)
    assert api.download_ids == []
    assert len(ingest_calls) == 2

    api.file_entries["/team/reports"][0] = _file_entry(
        "id:file-alpha", "alpha-renamed.pdf", rev="rev-2", size=20, path="/Team/Reports/alpha-renamed.pdf"
    )
    api.contents["id:file-alpha"] = b"%PDF-1.7 alpha v2"
    third = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert third["status"] == "success"
    assert (third["discovered"], third["imported"], third["updated"], third["skipped"], third["failed"]) == (2, 0, 1, 1, 0)
    assert ingest_calls[-1][2] == b"%PDF-1.7 alpha v2"
    rows = {row["provider_file_id"]: row for row in get_sync_store().list_external_files(source["source_id"], "local")}
    assert len(rows) == 2
    assert rows["id:file-alpha"]["name"] == "alpha-renamed.pdf"
    assert rows["id:file-alpha"]["remote_version"] == "rev:rev-2"
    assert rows["id:file-alpha"]["document_id"] != alpha_doc
    assert rows["id:file-beta"]["document_id"] == beta_doc
    assert rows["id:file-beta"]["name"] == "beta.pdf"

    api.file_entries["/team/reports"] = [api.file_entries["/team/reports"][0]]
    api.download_ids.clear()
    fourth = sync_engine.run_source_sync(source["source_id"], ingest_fn=ingest)
    assert fourth["status"] == "success"
    assert (fourth["discovered"], fourth["imported"], fourth["updated"], fourth["skipped"], fourth["failed"]) == (1, 0, 0, 1, 0)
    assert api.download_ids == []
    rows = {row["provider_file_id"]: row for row in get_sync_store().list_external_files(source["source_id"], "local")}
    assert set(rows) == {"id:file-alpha", "id:file-beta"}
    assert rows["id:file-beta"]["document_id"] == beta_doc


def test_dropbox_expired_access_token_refreshes_and_preserves_refresh_token(dropbox_app_env, monkeypatch):
    api = FakeDropboxAPI()
    monkeypatch.setattr(d.requests, "post", api.post)
    client = _client()
    callback, _ = _connect_dropbox(client)
    assert callback.status_code == 302
    store = get_sync_store()
    connection = store.list_connections("local")[0]
    store.update_connection_tokens(
        connection["connection_id"],
        connection["access_token_encrypted"],
        connection["refresh_token_encrypted"],
        utcnow() - timedelta(minutes=1),
    )

    response = client.get(f"/sync/connections/{connection['connection_id']}/folders")
    assert response.status_code == 200
    assert api.refresh_count == 1
    refresh = next(
        call for call in api.calls
        if call["url"] == d.TOKEN_URL and call["data"].get("grant_type") == "refresh_token"
    )
    assert refresh["data"]["refresh_token"] == "drop-refresh-initial"
    assert refresh["data"]["client_id"] == "dropbox-client-id"
    assert refresh["data"]["client_secret"] == "dropbox-client-secret"
    assert "drop-access-refreshed" not in response.get_data(as_text=True)

    updated = store.get_connection(connection["connection_id"], "local")
    assert decrypt_token(updated["access_token_encrypted"]) == "drop-access-refreshed"
    assert decrypt_token(updated["refresh_token_encrypted"]) == "drop-refresh-initial"
    assert updated["status"] == "connected"
    list_call = next(call for call in api.calls if call["url"] == d.LIST_FOLDER_URL)
    assert list_call["headers"]["Authorization"] == "Bearer drop-access-refreshed"


def test_dropbox_owner_isolation_and_state_binding(dropbox_app_env, monkeypatch):
    monkeypatch.setenv("SYNC_ALLOW_OWNER_OVERRIDE", "1")
    api = FakeDropboxAPI()
    monkeypatch.setattr(d.requests, "post", api.post)
    client = _client()
    alice = {"X-Sync-Owner-Id": "alice"}
    bob = {"X-Sync-Owner-Id": "bob"}

    start = client.post("/sync/dropbox/connect", headers=alice)
    state = parse_qs(urlparse(start.get_json()["authorization_url"]).query)["state"][0]
    stolen = client.get(
        "/sync/dropbox/callback",
        query_string={"state": state, "code": "stolen-code"},
        headers=bob,
    )
    assert stolen.status_code == 302
    assert "reason=invalid_state" in stolen.headers["Location"]
    assert get_sync_store().list_connections("alice") == []
    assert get_sync_store().list_connections("bob") == []

    callback, _ = _connect_dropbox(client, owner="alice")
    assert callback.status_code == 302
    connection = get_sync_store().list_connections("alice")[0]
    added = client.post(
        f"/sync/connections/{connection['connection_id']}/sources",
        json={"folder_id": "id:folder-reports"},
        headers=alice,
    )
    assert added.status_code == 201
    source_id = added.get_json()["source"]["source_id"]

    assert client.get("/sync/connections", headers=bob).get_json()["connections"] == []
    assert client.get("/sync/sources", headers=bob).get_json()["sources"] == []
    assert client.get(f"/sync/connections/{connection['connection_id']}/folders", headers=bob).status_code == 404
    assert client.get(f"/sync/sources/{source_id}", headers=bob).status_code == 404
    assert client.post(f"/sync/sources/{source_id}/run", headers=bob).status_code == 404
    assert client.delete(f"/sync/sources/{source_id}", headers=bob).status_code == 404
    assert client.delete(f"/sync/connections/{connection['connection_id']}", headers=bob).status_code == 404

    assert len(client.get("/sync/connections", headers=alice).get_json()["connections"]) == 1
    assert client.get(f"/sync/sources/{source_id}", headers=alice).status_code == 200
