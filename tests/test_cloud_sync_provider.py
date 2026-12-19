from datetime import datetime, timezone
import json
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from cloud_sync.providers import (
    ProviderAuthError,
    ProviderError,
    ProviderNotFoundError,
    ProviderPermissionError,
)
from cloud_sync.providers import google_drive as g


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
def google_env(monkeypatch):
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_ID", "client-id")
    monkeypatch.setenv("GOOGLE_OAUTH_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("GOOGLE_OAUTH_REDIRECT_URI", "http://localhost:5000/sync/google_drive/callback")
    monkeypatch.setenv("SYNC_HTTP_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("SYNC_HTTP_ATTEMPTS", "2")
    monkeypatch.setenv("SYNC_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", str(1024 * 1024))
    monkeypatch.setattr(g.time, "sleep", lambda seconds: None)


def test_authorization_url_uses_read_only_scope_and_no_secret(google_env):
    url = g.GoogleDriveProvider().authorization_url("state-123", "http://localhost/callback")
    query = parse_qs(urlparse(url).query)
    assert url.startswith(g.AUTH_URL)
    assert query["client_id"] == ["client-id"]
    assert query["redirect_uri"] == ["http://localhost/callback"]
    assert query["response_type"] == ["code"]
    assert query["scope"] == [g.DRIVE_READONLY_SCOPE]
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert query["include_granted_scopes"] == ["true"]
    assert query["state"] == ["state-123"]
    assert "client-secret" not in url


def test_missing_configuration_blocks_authorization(google_env, monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_ID")
    provider = g.GoogleDriveProvider()
    assert provider.is_configured() is False
    assert "GOOGLE_OAUTH_CLIENT_ID" in provider.missing_configuration()
    with pytest.raises(g.ProviderConfigurationError):
        provider.authorization_url("state", "http://localhost/callback")


def test_exchange_code_posts_expected_fields_and_returns_tokens(google_env, monkeypatch):
    calls = []

    def fake_post(url, data=None, timeout=None, headers=None):
        calls.append((url, data, timeout, headers))
        return FakeResponse(200, {
            "access_token": "access-1",
            "refresh_token": "refresh-1",
            "expires_in": 3600,
            "scope": g.DRIVE_READONLY_SCOPE,
        })

    monkeypatch.setattr(g.requests, "post", fake_post)
    tokens = g.GoogleDriveProvider().exchange_code("auth-code", "http://localhost/callback")
    assert tokens.access_token == "access-1"
    assert tokens.refresh_token == "refresh-1"
    assert tokens.scopes == g.DRIVE_READONLY_SCOPE
    assert tokens.expires_at.tzinfo is not None
    assert tokens.expires_at > datetime.now(timezone.utc)
    url, data, timeout, headers = calls[0]
    assert url == g.TOKEN_URL
    assert timeout == 5
    assert data == {
        "client_id": "client-id",
        "client_secret": "client-secret",
        "code": "auth-code",
        "redirect_uri": "http://localhost/callback",
        "grant_type": "authorization_code",
    }
    assert headers["Accept"] == "application/json"


def test_token_errors_map_to_auth_and_provider_errors(google_env, monkeypatch):
    provider = g.GoogleDriveProvider()
    monkeypatch.setattr(
        g.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(400, {"error": "invalid_grant"}),
    )
    with pytest.raises(ProviderAuthError):
        provider.exchange_code("code", "http://localhost/callback")
    with pytest.raises(ProviderAuthError):
        provider.refresh_access_token("refresh-token")

    monkeypatch.setattr(
        g.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(503, {"error": "backendError"}),
    )
    with pytest.raises(ProviderError) as exc:
        provider.exchange_code("code", "http://localhost/callback")
    assert exc.value.retryable is True
    assert "backendError" not in str(exc.value)

    with pytest.raises(ProviderAuthError):
        provider.refresh_access_token(None)


def test_refresh_access_token_handles_missing_refresh_token_in_response(google_env, monkeypatch):
    monkeypatch.setattr(
        g.requests,
        "post",
        lambda *args, **kwargs: FakeResponse(200, {"access_token": "new-access", "expires_in": 120}),
    )
    tokens = g.GoogleDriveProvider().refresh_access_token("old-refresh")
    assert tokens.access_token == "new-access"
    assert tokens.refresh_token is None
    assert tokens.expires_at > datetime.now(timezone.utc)


def test_list_pdf_files_paginates_and_filters(google_env, monkeypatch):
    responses = [
        FakeResponse(200, {
            "files": [
                {"id": "file-1", "name": "One.pdf", "mimeType": "application/pdf", "size": "12", "md5Checksum": "abc", "modifiedTime": "2026-01-01T00:00:00Z"},
                {"id": "doc-2", "name": "Doc", "mimeType": "application/vnd.google-apps.document"},
            ],
            "nextPageToken": "page-2",
        }),
        FakeResponse(200, {
            "files": [
                {"id": "file-2", "name": "Two.pdf", "mimeType": "application/pdf", "size": "not-a-number"},
            ],
        }),
    ]
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None, stream=False):
        calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        return responses.pop(0)

    monkeypatch.setattr(g.requests, "get", fake_get)
    files = g.GoogleDriveProvider().list_pdf_files("access-token", "folder-1")
    assert [item.id for item in files] == ["file-1", "file-2"]
    assert files[0].size == 12
    assert files[0].version == "md5:abc"
    assert files[1].size is None
    assert files[1].version == "modified::"
    assert len(calls) == 2
    assert calls[0]["url"] == f"{g.DRIVE_API_URL}/files"
    assert calls[0]["params"]["q"] == "'folder-1' in parents and mimeType='application/pdf' and trashed=false"
    assert "nextPageToken" in calls[0]["params"]["fields"]
    assert calls[1]["params"]["pageToken"] == "page-2"
    assert calls[0]["headers"]["Authorization"] == "Bearer access-token"
    assert calls[0]["timeout"] == 5


def test_list_folders_is_sorted_and_deduplicated(google_env, monkeypatch):
    payload = {
        "files": [
            {"id": "folder-b", "name": "zeta"},
            {"id": "folder-a", "name": "Alpha"},
            {"id": "folder-a", "name": "Alpha duplicate"},
        ]
    }
    monkeypatch.setattr(g.requests, "get", lambda *args, **kwargs: FakeResponse(200, payload))
    folders = g.GoogleDriveProvider().list_folders("token")
    assert [(f.id, f.name) for f in folders] == [("folder-a", "Alpha"), ("folder-b", "zeta")]


def test_drive_id_validation_rejects_injected_queries(google_env, monkeypatch):
    monkeypatch.setattr(g.requests, "get", lambda *args, **kwargs: pytest.fail("HTTP should not be called"))
    provider = g.GoogleDriveProvider()
    with pytest.raises(ProviderError):
        provider.list_pdf_files("token", "bad' or name contains '")
    with pytest.raises(ProviderError):
        provider.download_file("token", "../file", "unused")


def test_drive_api_error_mapping_and_get_retries(google_env, monkeypatch):
    provider = g.GoogleDriveProvider()
    responses = [FakeResponse(500, {}), FakeResponse(200, {"files": []})]
    calls = []

    def fake_get(*args, **kwargs):
        calls.append(kwargs["params"])
        return responses.pop(0)

    monkeypatch.setattr(g.requests, "get", fake_get)
    assert provider.list_folders("token") == []
    assert len(calls) == 2

    cases = [
        (FakeResponse(401, {}), ProviderAuthError),
        (FakeResponse(403, {"error": {"message": "denied"}}), ProviderPermissionError),
        (FakeResponse(403, {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}}), ProviderError),
        (FakeResponse(404, {}), ProviderNotFoundError),
    ]
    for response, expected in cases:
        monkeypatch.setattr(g.requests, "get", lambda *args, r=response, **kwargs: r)
        with pytest.raises(expected) as exc:
            provider.list_folders("token")
        if expected is ProviderError and not isinstance(exc.value, (ProviderAuthError, ProviderPermissionError, ProviderNotFoundError)):
            assert exc.value.retryable is True


def test_download_file_streams_valid_pdf(google_env, monkeypatch, tmp_path):
    response = FakeResponse(chunks=[b"%PDF-1.4 ", b"body"], headers={"Content-Length": "14"})
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None, stream=False):
        calls.append({"url": url, "params": params, "headers": headers, "stream": stream})
        return response

    monkeypatch.setattr(g.requests, "get", fake_get)
    destination = tmp_path / "download.pdf"
    g.GoogleDriveProvider().download_file("access-token", "file-1", str(destination))
    assert destination.read_bytes() == b"%PDF-1.4 body"
    assert response.closed is True
    assert calls[0]["params"] == {"alt": "media", "supportsAllDrives": "true"}
    assert calls[0]["headers"]["Authorization"] == "Bearer access-token"
    assert calls[0]["stream"] is True


def test_download_file_enforces_size_limit_and_pdf_signature(google_env, monkeypatch, tmp_path):
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", "8")
    response = FakeResponse(chunks=[b"%PDF-1.4 too large"], headers={})
    monkeypatch.setattr(g.requests, "get", lambda *args, **kwargs: response)
    with pytest.raises(ProviderError) as exc:
        g.GoogleDriveProvider().download_file("token", "file-1", str(tmp_path / "a.pdf"))
    assert "limit" in str(exc.value)
    assert exc.value.retryable is False
    assert response.closed is True

    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", "1024")
    html_response = FakeResponse(chunks=[b"<html>not a pdf</html>"], headers={})
    monkeypatch.setattr(g.requests, "get", lambda *args, **kwargs: html_response)
    with pytest.raises(ProviderError) as exc:
        g.GoogleDriveProvider().download_file("token", "file-1", str(tmp_path / "b.pdf"))
    assert "not a valid PDF" in str(exc.value)
    assert html_response.closed is True


def test_download_file_retries_transient_stream_failure(google_env, monkeypatch, tmp_path):
    first = FakeResponse(chunks=[requests.exceptions.ChunkedEncodingError("connection reset")])
    second = FakeResponse(chunks=[b"%PDF-1.4 ok"])
    responses = [first, second]
    monkeypatch.setattr(g.requests, "get", lambda *args, **kwargs: responses.pop(0))
    destination = tmp_path / "retry.pdf"
    g.GoogleDriveProvider().download_file("token", "file-1", str(destination))
    assert destination.read_bytes() == b"%PDF-1.4 ok"
    assert first.closed is True


def test_download_file_401_is_auth_error_without_retry(google_env, monkeypatch, tmp_path):
    calls = []
    response = FakeResponse(401, {})
    def fake_get(*args, **kwargs):
        calls.append(1)
        return response
    monkeypatch.setattr(g.requests, "get", fake_get)
    with pytest.raises(ProviderAuthError):
        g.GoogleDriveProvider().download_file("token", "file-1", str(tmp_path / "a.pdf"))
    assert len(calls) == 1
    assert response.closed is True


def test_get_account_email_failure_is_non_fatal(google_env, monkeypatch):
    provider = g.GoogleDriveProvider()
    monkeypatch.setattr(provider, "_get", lambda *args, **kwargs: (_ for _ in ()).throw(ProviderError("denied")))
    assert provider.get_account_email("token") is None
