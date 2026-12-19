import base64
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet
import pytest
import requests

import app as flask_app
from cloud_sync.crypto import decrypt_token
from cloud_sync.providers import (
    ProviderAuthError,
    ProviderConfigurationError,
    ProviderError,
    get_provider,
    list_providers,
)
from cloud_sync.providers import notion as n
from cloud_sync.store import get_sync_store, reset_sync_store_for_tests


class FakeResponse:
    def __init__(self, status_code=200, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.closed = False

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def close(self):
        self.closed = True


@pytest.fixture
def notion_env(monkeypatch):
    monkeypatch.setenv("NOTION_CLIENT_ID", "notion-client-id")
    monkeypatch.setenv("NOTION_CLIENT_SECRET", "notion-client-secret")
    monkeypatch.setenv("NOTION_REDIRECT_URI", "http://localhost:5000/sync/notion/callback")
    monkeypatch.setenv("SYNC_HTTP_TIMEOUT_SECONDS", "5")
    monkeypatch.setenv("SYNC_HTTP_ATTEMPTS", "2")
    monkeypatch.setenv("SYNC_RETRY_BACKOFF_SECONDS", "0")
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", str(1024 * 1024))
    monkeypatch.setattr(n.time, "sleep", lambda seconds: None)


@pytest.fixture
def notion_app_env(notion_env, monkeypatch):
    reset_sync_store_for_tests()
    monkeypatch.setenv("SYNC_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("SYNC_ALLOW_OWNER_OVERRIDE", "true")
    monkeypatch.setitem(flask_app.app.config, "API_AUTH_TOKEN", "")
    monkeypatch.setitem(flask_app.app.config, "TESTING", True)
    yield
    reset_sync_store_for_tests()


def _client():
    flask_app.app.config["TESTING"] = True
    return flask_app.app.test_client()


def _expected_basic_auth():
    raw = b"notion-client-id:notion-client-secret"
    return "Basic " + base64.b64encode(raw).decode("ascii")


def _connect_notion(client, owner=None, code="notion-code"):
    headers = {"X-Sync-Owner-Id": owner} if owner else {}
    start = client.post("/sync/notion/connect", headers=headers)
    assert start.status_code == 200, start.get_data(as_text=True)
    auth_url = start.get_json()["authorization_url"]
    query = parse_qs(urlparse(auth_url).query)
    assert auth_url.startswith(n.AUTH_URL)
    assert query["owner"] == ["user"]
    assert query["client_id"] == ["notion-client-id"]
    assert query["response_type"] == ["code"]
    assert query["redirect_uri"] == ["http://localhost:5000/sync/notion/callback"]
    assert "scope" not in query
    assert "notion-client-secret" not in auth_url
    callback = client.get(
        "/sync/notion/callback",
        query_string={"state": query["state"][0], "code": code},
        headers=headers,
    )
    return callback, query


class FakeNotionAPI:
    def __init__(self):
        self.calls = []
        self.workspace_id = "ws-alpha"
        self.workspace_name = "Alpha Workspace"
        self.access_token = "ntn_access_1"
        self.refresh_token = "ntn_refresh_1"
        self.search_pages = [
            {
                "results": [
                    {
                        "object": "page",
                        "id": "page-1",
                        "properties": {
                            "title": {
                                "type": "title",
                                "title": [{"plain_text": "Handbook"}],
                            }
                        },
                    },
                    {
                        "object": "database",
                        "id": "db-ignored",
                    },
                ],
                "has_more": True,
                "next_cursor": "cursor-2",
            },
            {
                "results": [
                    {
                        "object": "page",
                        "id": "page-2",
                        "properties": {
                            "Name": {
                                "type": "title",
                                "title": [{"text": {"content": "Policies"}}],
                            }
                        },
                    },
                    {
                        "object": "page",
                        "id": "page-3",
                        "properties": {
                            "title": {"type": "title", "title": []},
                        },
                    },
                ],
                "has_more": False,
                "next_cursor": None,
            },
        ]
        self.search_index = 0
        self.revoke_status = 200
        self.revoke_exception = None

    def post(self, url, headers=None, json=None, timeout=None, **kwargs):
        self.calls.append({"method": "POST", "url": url, "headers": headers or {}, "json": json})
        if url == n.TOKEN_URL:
            assert (headers or {}).get("Authorization") == _expected_basic_auth()
            assert (headers or {}).get("Notion-Version") == n.NOTION_API_VERSION
            if json.get("grant_type") == "authorization_code":
                return FakeResponse(200, {
                    "access_token": self.access_token,
                    "refresh_token": self.refresh_token,
                    "workspace_id": self.workspace_id,
                    "workspace_name": self.workspace_name,
                })
            if json.get("grant_type") == "refresh_token":
                return FakeResponse(200, {
                    "access_token": "ntn_access_2",
                    "refresh_token": "ntn_refresh_2",
                    "workspace_id": self.workspace_id,
                    "workspace_name": self.workspace_name,
                })
            return FakeResponse(400, {"error": "unsupported_grant_type"})
        if url == n.REVOKE_URL:
            if self.revoke_exception is not None:
                raise self.revoke_exception
            return FakeResponse(self.revoke_status, {})
        if url == n.SEARCH_URL:
            assert (headers or {}).get("Authorization") == f"Bearer {self.access_token}"
            assert (headers or {}).get("Notion-Version") == n.NOTION_API_VERSION
            assert json.get("filter") == {"property": "object", "value": "page"}
            page = self.search_pages[min(self.search_index, len(self.search_pages) - 1)]
            self.search_index += 1
            return FakeResponse(200, page)
        raise AssertionError(f"Unexpected POST {url}")


def test_notion_provider_registered_with_metadata(notion_env):
    provider = get_provider("notion")
    assert provider.name == "notion"
    assert provider.label == "Notion"
    assert provider.is_configured() is True
    assert provider.item_label == "pages"
    assert provider.item_label_singular == "page"
    assert "share" in provider.help_text.lower()

    providers = {item["name"]: item for item in list_providers()}
    assert providers["notion"]["item_label"] == "pages"
    assert providers["notion"]["item_label_singular"] == "page"
    assert providers["google_drive"]["item_label"] == "folders"
    assert providers["dropbox"]["item_label"] == "folders"


def test_notion_authorization_url_params(notion_env):
    provider = get_provider("notion")
    url = provider.authorization_url("state-abc", "http://localhost:5000/sync/notion/callback")
    query = parse_qs(urlparse(url).query)
    assert url.startswith(n.AUTH_URL)
    assert query == {
        "owner": ["user"],
        "client_id": ["notion-client-id"],
        "redirect_uri": ["http://localhost:5000/sync/notion/callback"],
        "response_type": ["code"],
        "state": ["state-abc"],
    }
    assert "scope" not in query
    assert "notion-client-secret" not in url


def test_notion_missing_configuration_raises(monkeypatch):
    monkeypatch.delenv("NOTION_CLIENT_ID", raising=False)
    monkeypatch.delenv("NOTION_CLIENT_SECRET", raising=False)
    provider = get_provider("notion")
    assert provider.is_configured() is False
    with pytest.raises(ProviderConfigurationError):
        provider.authorization_url("state", "http://localhost:5000/sync/notion/callback")


def test_notion_exchange_and_refresh_basic_auth_and_rotation(notion_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    provider = get_provider("notion")

    tokens = provider.exchange_code("code-1", "http://localhost:5000/sync/notion/callback")
    assert tokens.access_token == "ntn_access_1"
    assert tokens.refresh_token == "ntn_refresh_1"
    assert tokens.expires_at is None
    assert tokens.provider_account_id == "ws-alpha"
    assert tokens.account_label == "Alpha Workspace"

    refreshed = provider.refresh_access_token("ntn_refresh_1")
    assert refreshed.access_token == "ntn_access_2"
    assert refreshed.refresh_token == "ntn_refresh_2"
    assert refreshed.expires_at is None

    token_calls = [c for c in api.calls if c["url"] == n.TOKEN_URL]
    assert len(token_calls) == 2
    assert token_calls[0]["json"] == {
        "grant_type": "authorization_code",
        "code": "code-1",
        "redirect_uri": "http://localhost:5000/sync/notion/callback",
    }
    assert token_calls[1]["json"] == {
        "grant_type": "refresh_token",
        "refresh_token": "ntn_refresh_1",
    }


def test_notion_search_pagination_and_title_extraction(notion_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    provider = get_provider("notion")

    folders = provider.list_folders("ntn_access_1")
    assert [(f.id, f.name) for f in folders] == [
        ("page-1", "Handbook"),
        ("page-2", "Policies"),
        ("page-3", "Untitled page"),
    ]
    search_calls = [c for c in api.calls if c["url"] == n.SEARCH_URL]
    assert len(search_calls) == 2
    assert "start_cursor" not in search_calls[0]["json"]
    assert search_calls[1]["json"]["start_cursor"] == "cursor-2"


def test_notion_429_respects_retry_after(notion_env, monkeypatch):
    sleeps = []
    monkeypatch.setattr(n.time, "sleep", sleeps.append)
    calls = {"count": 0}

    def fake_post(url, headers=None, json=None, timeout=None):
        calls["count"] += 1
        if calls["count"] == 1:
            return FakeResponse(429, {"code": "rate_limited"}, headers={"Retry-After": "3"})
        return FakeResponse(200, {"results": [], "has_more": False})

    monkeypatch.setattr(n.requests, "post", fake_post)
    provider = get_provider("notion")
    assert provider.list_folders("ntn_access_1") == []
    assert calls["count"] == 2
    assert sleeps == [3.0]


def test_notion_revoke_tries_both_tokens_and_swallows_errors(notion_env, monkeypatch):
    api = FakeNotionAPI()
    api.revoke_status = 500
    monkeypatch.setattr(n.requests, "post", api.post)
    provider = get_provider("notion")

    provider.revoke(access_token="ntn_access_1", refresh_token="ntn_refresh_1")
    revoke_calls = [c for c in api.calls if c["url"] == n.REVOKE_URL]
    assert len(revoke_calls) == 2
    assert revoke_calls[0]["json"] == {"token": "ntn_access_1"}
    assert revoke_calls[1]["json"] == {"token": "ntn_refresh_1"}
    assert all(c["headers"].get("Authorization") == _expected_basic_auth() for c in revoke_calls)


def test_notion_wrong_state_rejected(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    response = client.get(
        "/sync/notion/callback",
        query_string={"state": "wrong-state", "code": "abc"},
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert response.status_code == 302
    assert "reason=invalid_state" in response.headers["Location"]
    assert not any(c["url"] == n.TOKEN_URL for c in api.calls)


def test_notion_reconnect_same_and_different_workspace(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    cb1, _ = _connect_notion(client, owner="user-a")
    assert cb1.status_code == 302
    assert "sync=connected" in cb1.headers["Location"]
    conn = store.get_connection_by_provider("user-a", "notion")
    assert conn is not None
    assert conn["provider_account_id"] == "ws-alpha"
    assert conn["account_email"] == "Alpha Workspace"
    assert conn["token_expires_at"] is None
    assert decrypt_token(conn["access_token_encrypted"]) == "ntn_access_1"
    assert decrypt_token(conn["refresh_token_encrypted"]) == "ntn_refresh_1"

    # Add a page source
    add = client.post(
        f"/sync/connections/{conn['connection_id']}/sources",
        json={"folder_id": "page-1"},
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert add.status_code == 201
    assert len(store.list_sources("user-a")) == 1

    # Reconnect SAME workspace -> keeps sources
    api.access_token = "ntn_access_same"
    api.refresh_token = "ntn_refresh_same"
    api.search_index = 0
    cb2, _ = _connect_notion(client, owner="user-a")
    assert cb2.status_code == 302
    conn_same = store.get_connection_by_provider("user-a", "notion")
    assert conn_same["connection_id"] == conn["connection_id"]
    assert decrypt_token(conn_same["access_token_encrypted"]) == "ntn_access_same"
    assert decrypt_token(conn_same["refresh_token_encrypted"]) == "ntn_refresh_same"
    assert len(store.list_sources("user-a")) == 1

    # Reconnect DIFFERENT workspace -> revokes old & replaces sources
    api.workspace_id = "ws-beta"
    api.workspace_name = "Beta Workspace"
    api.access_token = "ntn_access_beta"
    api.refresh_token = "ntn_refresh_beta"
    cb3, _ = _connect_notion(client, owner="user-a")
    assert cb3.status_code == 302
    conn_beta = store.get_connection_by_provider("user-a", "notion")
    assert conn_beta["provider_account_id"] == "ws-beta"
    assert conn_beta["account_email"] == "Beta Workspace"
    assert conn_beta["connection_id"] != conn["connection_id"]
    assert store.list_sources("user-a") == []
    assert len([c for c in api.calls if c["url"] == n.REVOKE_URL]) == 2


def test_notion_disconnect_deletes_local_even_if_revoke_fails(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    _connect_notion(client, owner="user-a")
    conn = store.get_connection_by_provider("user-a", "notion")
    assert conn is not None

    api.revoke_exception = requests.ConnectionError("network down")
    resp = client.delete(
        f"/sync/connections/{conn['connection_id']}",
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert resp.status_code == 200
    assert store.get_connection_by_provider("user-a", "notion") is None


def test_notion_owner_isolation_and_no_tokens_in_responses(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    _connect_notion(client, owner="user-a")
    conn = store.get_connection_by_provider("user-a", "notion")
    cid = conn["connection_id"]

    # User A listing connections must not leak tokens
    list_a = client.get("/sync/connections", headers={"X-Sync-Owner-Id": "user-a"})
    assert list_a.status_code == 200
    body_a = list_a.get_data(as_text=True)
    assert "ntn_access_1" not in body_a
    assert "ntn_refresh_1" not in body_a

    # User B cannot access user A's connection
    assert client.get(f"/sync/connections/{cid}/folders", headers={"X-Sync-Owner-Id": "user-b"}).status_code == 404
    assert client.post(
        f"/sync/connections/{cid}/sources",
        json={"folder_id": "page-1"},
        headers={"X-Sync-Owner-Id": "user-b"},
    ).status_code == 404
    assert client.delete(f"/sync/connections/{cid}", headers={"X-Sync-Owner-Id": "user-b"}).status_code == 404


class FakeStreamResponse:
    def __init__(self, status_code=200, chunks=None, headers=None, payload=None):
        self.status_code = status_code
        self._chunks = chunks if chunks is not None else []
        self.headers = headers or {}
        self._payload = payload
        self.closed = False

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload

    def iter_content(self, chunk_size=1024):
        for chunk in self._chunks:
            yield chunk

    def close(self):
        self.closed = True


def test_notion_list_pdf_files_nested_child_pages_and_exclusions(notion_env, monkeypatch):
    pages = {
        "root-page": {
            "id": "root-page",
            "in_trash": False,
            "properties": {"title": {"type": "title", "title": [{"plain_text": "Root Docs"}]}},
        }
    }
    children = {
        "root-page": [
            {
                "id": "pdf-caption-1234",
                "type": "pdf",
                "in_trash": False,
                "last_edited_time": "2026-12-01T10:00:00.000Z",
                "pdf": {
                    "type": "file",
                    "file": {"url": "https://files.notion.example/a.pdf"},
                    "caption": [{"plain_text": "Quarterly Report: Q4/2026"}],
                },
            },
            {
                "id": "pdf-nocap-5678",
                "type": "pdf",
                "in_trash": False,
                "last_edited_time": "2026-12-01T11:00:00.000Z",
                "pdf": {
                    "type": "file",
                    "file": {"url": "https://files.notion.example/b.pdf"},
                    "caption": [],
                },
            },
            {
                "id": "pdf-external",
                "type": "pdf",
                "in_trash": False,
                "pdf": {"type": "external", "external": {"url": "https://example.com/ext.pdf"}},
            },
            {
                "id": "file-non-pdf",
                "type": "file",
                "in_trash": False,
                "file": {"type": "file", "name": "notes.docx", "file": {"url": "https://files.notion.example/n.docx"}},
            },
            {
                "id": "pdf-trashed",
                "type": "pdf",
                "in_trash": True,
                "pdf": {"type": "file", "file": {"url": "https://files.notion.example/t.pdf"}},
            },
            {
                "id": "db-1",
                "type": "child_database",
                "in_trash": False,
            },
            {
                "id": "toggle-1",
                "type": "toggle",
                "has_children": True,
                "in_trash": False,
            },
            {
                "id": "child-page-1",
                "type": "child_page",
                "child_page": {"title": "Nested Page"},
                "in_trash": False,
            },
            {
                "id": "inaccessible-page",
                "type": "child_page",
                "child_page": {"title": "Locked"},
                "in_trash": False,
            },
        ],
        "toggle-1": [
            {
                "id": "file-pdf-nested",
                "type": "file",
                "in_trash": False,
                "last_edited_time": "2026-12-02T09:00:00.000Z",
                "file": {
                    "type": "file",
                    "name": "Architecture Guide.PDF",
                    "file": {"url": "https://files.notion.example/arch.pdf"},
                },
            },
            # Cycle back to root-page
            {
                "id": "root-page",
                "type": "child_page",
                "child_page": {"title": "Root Docs"},
                "in_trash": False,
            },
        ],
        "child-page-1": [
            {
                "id": "pdf-in-child",
                "type": "pdf",
                "in_trash": False,
                "last_edited_time": "2026-12-03T12:00:00.000Z",
                "pdf": {
                    "type": "file",
                    "file": {"url": "https://files.notion.example/child.pdf"},
                    "caption": [],
                },
            },
        ],
    }

    def fake_get(url, headers=None, params=None, timeout=None, stream=False, allow_redirects=True):
        if url == f"{n.PAGES_URL}/root-page":
            return FakeResponse(200, pages["root-page"])
        if url == f"{n.BLOCKS_URL}/inaccessible-page/children":
            return FakeResponse(403, {"code": "restricted_resource"})
        for block_id, items in children.items():
            if url == f"{n.BLOCKS_URL}/{block_id}/children":
                return FakeResponse(200, {"results": items, "has_more": False})
        raise AssertionError(f"Unexpected GET {url}")

    monkeypatch.setattr(n.requests, "get", fake_get)
    provider = get_provider("notion")
    files = provider.list_pdf_files("ntn_access_1", "root-page")
    by_id = {f.id: f for f in files}
    assert set(by_id.keys()) == {"pdf-caption-1234", "pdf-nocap-5678", "file-pdf-nested", "pdf-in-child"}
    assert by_id["pdf-caption-1234"].name == "Quarterly Report Q4 2026.pdf"
    assert by_id["pdf-caption-1234"].version == "modified:2026-12-01T10:00:00.000Z"
    assert by_id["pdf-nocap-5678"].name == "Root Docs pdfnocap.pdf"
    assert by_id["file-pdf-nested"].name == "Architecture Guide.pdf"
    assert by_id["pdf-in-child"].name == "Nested Page pdfinchi.pdf"
    assert all(f.content_hash is None and f.md5 is None and f.revision is None for f in files)


def test_notion_list_pdf_files_respects_depth_cap(notion_env, monkeypatch):
    def fake_get(url, headers=None, params=None, timeout=None, **kwargs):
        if url.startswith(f"{n.PAGES_URL}/"):
            return FakeResponse(200, {"id": "p0", "properties": {"title": {"type": "title", "title": [{"plain_text": "P0"}]}}})
        if "/children" in url:
            current = url.split(f"{n.BLOCKS_URL}/")[1].split("/children")[0]
            depth = int(current[1:])
            return FakeResponse(200, {
                "results": [
                    {"id": f"p{depth + 1}", "type": "child_page", "child_page": {"title": f"P{depth + 1}"}}
                ],
                "has_more": False,
            })
        raise AssertionError(url)

    monkeypatch.setattr(n.requests, "get", fake_get)
    calls_made = []
    orig_get = fake_get

    def tracking_get(url, **kwargs):
        calls_made.append(url)
        return orig_get(url, **kwargs)

    monkeypatch.setattr(n.requests, "get", tracking_get)
    provider = get_provider("notion")
    assert provider.list_pdf_files("ntn_access_1", "p0") == []
    child_calls = [u for u in calls_made if "/children" in u]
    assert len(child_calls) == n.MAX_BLOCK_DEPTH + 1


def test_notion_download_refetches_block_and_strips_auth_header(notion_env, monkeypatch, tmp_path):
    block_fetches = {"count": 0}
    file_host_headers = []

    def fake_get(url, headers=None, params=None, timeout=None, stream=False, allow_redirects=True):
        if url == f"{n.BLOCKS_URL}/blk-1":
            block_fetches["count"] += 1
            return FakeResponse(200, {
                "id": "blk-1",
                "type": "pdf",
                "in_trash": False,
                "pdf": {
                    "type": "file",
                    "file": {"url": f"https://files.notion.example/signed-{block_fetches['count']}.pdf"},
                },
            })
        if url.startswith("https://files.notion.example/"):
            file_host_headers.append(dict(headers or {}))
            if url.endswith("signed-1.pdf"):
                # Simulate expired signed URL -> forces re-fetch of block
                return FakeStreamResponse(403, chunks=[])
            return FakeStreamResponse(200, chunks=[b"%PDF-1.4\nhello world"])
        raise AssertionError(f"Unexpected GET {url}")

    monkeypatch.setattr(n.requests, "get", fake_get)
    provider = get_provider("notion")
    dest = tmp_path / "out.pdf"
    result = provider.download_file("ntn_secret_token", "blk-1", str(dest))
    assert result == str(dest)
    assert dest.read_bytes() == b"%PDF-1.4\nhello world"
    assert block_fetches["count"] == 2
    assert len(file_host_headers) == 2
    for hdrs in file_host_headers:
        assert "Authorization" not in hdrs
        assert "Notion-Version" not in hdrs


def test_notion_download_rejects_oversized_empty_and_non_pdf(notion_env, monkeypatch, tmp_path):
    monkeypatch.setenv("SYNC_MAX_FILE_BYTES", "10")
    responses = [
        FakeStreamResponse(200, chunks=[b"%PDF-1234567890"]),  # oversized
        FakeStreamResponse(200, chunks=[]),  # empty
        FakeStreamResponse(200, chunks=[b"not a pdf"]),  # wrong header
    ]

    def fake_get(url, headers=None, params=None, timeout=None, stream=False, allow_redirects=True):
        if url == f"{n.BLOCKS_URL}/blk-1":
            return FakeResponse(200, {
                "id": "blk-1",
                "type": "pdf",
                "pdf": {"type": "file", "file": {"url": "https://files.notion.example/test.pdf"}},
            })
        return responses.pop(0)

    monkeypatch.setattr(n.requests, "get", fake_get)
    provider = get_provider("notion")
    dest = tmp_path / "bad.pdf"

    for _ in range(3):
        with pytest.raises(ProviderError):
            provider.download_file("ntn_access_1", "blk-1", str(dest))
        assert not dest.exists()


def test_notion_download_rejects_http_url(notion_env, monkeypatch, tmp_path):
    def fake_get(url, **kwargs):
        return FakeResponse(200, {
            "id": "blk-1",
            "type": "pdf",
            "pdf": {"type": "file", "file": {"url": "http://insecure.example/a.pdf"}},
        })

    monkeypatch.setattr(n.requests, "get", fake_get)
    provider = get_provider("notion")
    with pytest.raises(ProviderError):
        provider.download_file("ntn_access_1", "blk-1", str(tmp_path / "x.pdf"))


def test_notion_sync_unchanged_skipped_edited_updated_missing_kept(notion_app_env, monkeypatch, tmp_path):
    from cloud_sync import sync_engine

    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    _connect_notion(client, owner="user-a")
    conn = store.get_connection_by_provider("user-a", "notion")
    source = store.create_source("user-a", conn["connection_id"], "notion", "page-1", "Handbook")

    state = {"edited": "2026-12-01T10:00:00.000Z", "present": True}

    def fake_get(url, headers=None, params=None, timeout=None, stream=False, allow_redirects=True):
        if url == f"{n.PAGES_URL}/page-1":
            return FakeResponse(200, {"id": "page-1", "properties": {"title": {"type": "title", "title": [{"plain_text": "Handbook"}]}}})
        if url == f"{n.BLOCKS_URL}/page-1/children":
            results = []
            if state["present"]:
                results.append({
                    "id": "blk-sync-1",
                    "type": "pdf",
                    "last_edited_time": state["edited"],
                    "pdf": {
                        "type": "file",
                        "file": {"url": "https://files.notion.example/doc.pdf"},
                        "caption": [{"plain_text": "Handbook PDF"}],
                    },
                })
            return FakeResponse(200, {"results": results, "has_more": False})
        if url == f"{n.BLOCKS_URL}/blk-sync-1":
            return FakeResponse(200, {
                "id": "blk-sync-1",
                "type": "pdf",
                "last_edited_time": state["edited"],
                "pdf": {"type": "file", "file": {"url": "https://files.notion.example/doc.pdf"}},
            })
        if url == "https://files.notion.example/doc.pdf":
            return FakeStreamResponse(200, chunks=[b"%PDF-1.4\ncontent"])
        raise AssertionError(f"Unexpected GET {url}")

    monkeypatch.setattr(n.requests, "get", fake_get)
    ingested = []

    def fake_ingest(file_path, filename=None, owner_id=None):
        doc_id = f"doc-{len(ingested) + 1}"
        ingested.append((doc_id, filename, owner_id))
        return doc_id

    # First sync -> imported
    run1 = sync_engine.run_source_sync(source["source_id"], "user-a", store=store, ingest_fn=fake_ingest)
    assert run1["imported"] == 1
    assert run1["skipped"] == 0

    # Second sync unchanged -> skipped
    run2 = sync_engine.run_source_sync(source["source_id"], "user-a", store=store, ingest_fn=fake_ingest)
    assert run2["imported"] == 0
    assert run2["skipped"] == 1

    # Third sync edited block -> updated, no duplicate mapping
    state["edited"] = "2026-12-05T10:00:00.000Z"
    run3 = sync_engine.run_source_sync(source["source_id"], "user-a", store=store, ingest_fn=fake_ingest)
    assert run3["updated"] == 1
    assert len(store.list_external_files(source["source_id"], "user-a")) == 1

    # Fourth sync missing block -> does not delete document mapping
    state["present"] = False
    run4 = sync_engine.run_source_sync(source["source_id"], "user-a", store=store, ingest_fn=fake_ingest)
    assert run4["discovered"] == 0
    files = store.list_external_files(source["source_id"], "user-a")
    assert len(files) == 1
    assert files[0]["document_id"] == "doc-2"


def test_notion_sync_route_handles_provider_failure_without_500_or_secret_leak(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    _connect_notion(client, owner="user-a")
    conn = store.get_connection_by_provider("user-a", "notion")
    source = store.create_source("user-a", conn["connection_id"], "notion", "page-1", "Handbook")

    secret_token = "ntn_super_secret_token_value"
    signed_url = "https://prod-files-secure.s3.us-west-2.amazonaws.com/ws/doc.pdf?X-Amz-Signature=deadbeef&X-Amz-Credential=abc"

    # Case 1: failure inside run_source_sync (list_pdf_files raises with token + signed URL)
    def failing_list(self, access_token, page_id):
        raise RuntimeError(f"boom with Bearer {secret_token} at {signed_url}")

    monkeypatch.setattr(n.NotionProvider, "list_pdf_files", failing_list)
    resp = client.post(
        f"/sync/sources/{source['source_id']}/run",
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert resp.status_code != 500
    body = resp.get_data(as_text=True)
    assert secret_token not in body
    assert "X-Amz-Signature" not in body
    data = resp.get_json()
    assert data is not None
    updated_source = store.get_source(source["source_id"], "user-a")
    assert updated_source["last_error"]
    assert secret_token not in updated_source["last_error"]
    assert "X-Amz-Signature" not in updated_source["last_error"]

    # Case 2: failure escaping run_source_sync (e.g., before its try block) must NOT return raw 500
    def exploding_run(source_id, owner_id=None, **kwargs):
        raise RuntimeError(f"unexpected crash Bearer {secret_token} {signed_url}")

    monkeypatch.setattr("cloud_sync.routes.run_source_sync", exploding_run)
    resp2 = client.post(
        f"/sync/sources/{source['source_id']}/run",
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert resp2.is_json
    assert resp2.status_code == 502
    data2 = resp2.get_json()
    assert "error" in data2
    body2 = resp2.get_data(as_text=True)
    assert secret_token not in body2
    assert "X-Amz-Signature" not in body2
    updated_source2 = store.get_source(source["source_id"], "user-a")
    assert updated_source2["last_error"]
    assert secret_token not in updated_source2["last_error"]
    assert "X-Amz-Signature" not in updated_source2["last_error"]


def test_notion_sync_route_redacts_secrets_in_provider_error_message(notion_app_env, monkeypatch):
    api = FakeNotionAPI()
    monkeypatch.setattr(n.requests, "post", api.post)
    client = _client()
    store = get_sync_store()

    _connect_notion(client, owner="user-a")
    conn = store.get_connection_by_provider("user-a", "notion")
    source = store.create_source("user-a", conn["connection_id"], "notion", "page-1", "Handbook")

    secret_token = "ntn_secret_123456"
    signed_url = "https://files.notion.example/doc.pdf?X-Amz-Signature=secret999"

    def failing_provider_error(self, access_token, page_id):
        raise ProviderError(f"Failed calling {signed_url} with token {secret_token}")

    monkeypatch.setattr(n.NotionProvider, "list_pdf_files", failing_provider_error)
    resp = client.post(
        f"/sync/sources/{source['source_id']}/run",
        headers={"X-Sync-Owner-Id": "user-a"},
    )
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert secret_token not in body
    assert "X-Amz-Signature" not in body
    assert "secret999" not in body
    updated_source = store.get_source(source["source_id"], "user-a")
    assert updated_source["last_error"]
    assert secret_token not in updated_source["last_error"]
    assert "X-Amz-Signature" not in updated_source["last_error"]


